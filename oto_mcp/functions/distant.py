"""Le bac à sable DISTANT : le processus Deno tourne sur la ferme de recettes (28/11/2026).

Par défaut le bac à sable tourne ICI, sur la box de l'API (`executor`, `pont`). Avec
`OTO_FUNCTIONS_FERME` posée (`hôte:port`), seul le PROCESSUS part sur une box dédiée
(`ferme_recettes/agent.py`, réseau privé) : le serveur garde le pont, le budget et TOUTES
les gardes des appels d'outils (`recipes/pont.py`) — la box n'a aucun secret (ni base, ni
coffre), elle exécute du code de membre et rien d'autre. Une recette lourde ne pèse plus
sur l'API, et la capacité se gagne en ajoutant de la ferme, pas en élargissant l'API.

**Le lien est en TLS à authentification MUTUELLE** (revue #2020) : le serveur présente
son certificat client (`OTO_FUNCTIONS_FERME_TLS_CERT` / `_KEY`) et n'accepte de la ferme
qu'un certificat signé par l'autorité déclarée (`OTO_FUNCTIONS_FERME_TLS_CA`), au nom de
l'hôte de `OTO_FUNCTIONS_FERME` ; l'agent fait de même dans l'autre sens. TLS 1.3 au
moins. Le secret partagé reste, en plus. Sans ces trois fichiers, le serveur refuse de
démarrer (`verifier_configuration`) : jamais de TCP clair.

**Le protocole**, sur une connexion TLS par exécution :

1. le serveur écrit UNE ligne JSON — `secret` (comparé en temps constant par l'agent),
   `empreinte` (`executor.empreinte()` : Pyodide, verrou Deno, scripts et harnais —
   l'agent refuse une empreinte différente de la sienne), `script` (`aller` | `pont`),
   `requirements` (les dépendances de la liste blanche), `duree_max_s`, `attente_max_s`
   (ce que le serveur attendra sa réponse : l'agent n'attend pas plus) ;
2. l'agent attend une place (file FIFO bornée), puis répond UNE ligne JSON :
   `{"ok": true, "pyodide": …, "wheels": […]}` — les chemins chez LUI, que le serveur met
   dans la tâche — ou `{"ok": false, "code": …, "message": …, "retry_after": …}` ;
3. ensuite, dans les deux sens, des trames `canal (1 octet) + longueur (4 octets) +
   données`. Vers l'agent : `i` (l'entrée du processus), `c` (entrée fermée). Vers le
   serveur : `o` (sortie), `e` (sortie d'erreur), `x` (fin : JSON `{"returncode": …}`).
   Fermer l'entrée est une TRAME, jamais une demi-fermeture : la fin de la connexion
   veut toujours dire « coupée », et l'agent tue le processus tout de suite.

Une connexion coupée tue le processus côté agent ; l'agent le tue aussi à sa propre durée
maximale. **Avant le départ**, deux sortes de refus (revue #2020) :
- une SATURATION (ferme pleine, ou une empreinte différente depuis moins de
  `TOLERANCE_EMPREINTE_S` : un déploiement en cours) : le même `BacASableOccupe` qu'en
  local — 429 `sandbox_busy` avec `Retry-After`, une recette programmée est remise en
  file, jamais tuée ;
- une CONFIGURATION (ferme injoignable, secret ou certificat refusé, bac à sable absent
  chez elle, empreinte différente au-delà de la tolérance) : `FermeIndisponible`, servie
  503 `sandbox_unavailable` (`executor.BacASableAbsent`) — réessayer n'y changerait rien.
**Après le départ** : une mort est un échec, jamais rejouée.

**Ce qu'on attend la ferme** compte dans les bornes : `attente_ouverture_s()` (la
connexion, plus l'attente d'une place chez elle, `OTO_FUNCTIONS_FERME_ATTENTE_S`) s'ajoute
à la borne de dernier recours des recettes-code et à l'échéance de leur place.

Les places de `places.py` restent prises ici AVANT la ferme : elles portent la part
équitable par compte ; c'est l'agent qui fait foi pour la capacité de la box
(`OTO_FUNCTIONS_MAX_SIMULTANEES` se règle alors au nombre de places de la ferme).
"""
from __future__ import annotations

import asyncio
import functools
import hmac
import ipaddress
import json
import logging
import math
import os
import ssl
import struct
import time
from typing import Optional

from ..journal_erreurs import type_de
from . import places

logger = logging.getLogger(__name__)

ENV_FERME = "OTO_FUNCTIONS_FERME"
ENV_SECRET = "OTO_FUNCTIONS_FERME_SECRET"
ENV_TLS_CA = "OTO_FUNCTIONS_FERME_TLS_CA"
ENV_TLS_CERT = "OTO_FUNCTIONS_FERME_TLS_CERT"
ENV_TLS_KEY = "OTO_FUNCTIONS_FERME_TLS_KEY"
ENV_ATTENTE = "OTO_FUNCTIONS_FERME_ATTENTE_S"
#: Ce qu'on attend, au plus, une place sur la ferme (l'agent n'attend pas plus).
ATTENTE_FERME_DEFAUT = 20.0
#: Le secret partagé : au moins autant que ce que l'agent exige.
SECRET_MIN = 32
#: Ce qu'un refus conseille d'attendre quand les empreintes diffèrent : un déploiement
#: en cours (la box suit, ou l'API suit).
ATTENTE_EMPREINTE_S = 60
#: Une empreinte différente vue en continu depuis plus longtemps n'est plus un
#: déploiement : 503 `sandbox_unavailable` (une configuration).
TOLERANCE_EMPREINTE_S = 600.0
#: Le temps laissé à l'ouverture de la connexion (TCP et poignée de main TLS).
CONNEXION_S = 5.0
#: Depuis quand (`time.monotonic`) la ferme rend une autre empreinte, sans succès depuis.
_empreinte_differente_depuis: Optional[float] = None


class FermeIndisponible(RuntimeError):
    """La ferme ne peut pas servir, et attendre n'y changerait rien : une CONFIGURATION
    (injoignable, secret ou certificat refusé, empreinte durablement différente). Les
    appelants la servent en `executor.BacASableAbsent` : 503 `sandbox_unavailable`."""
#: L'en-tête d'une trame : le canal, puis la longueur des données.
TRAME = struct.Struct("!cI")
#: La plus longue trame admise : celle que l'agent envoie au plus (il lit la sortie par
#: blocs de cette taille). La box exécute le code des membres : une trame annoncée plus
#: longue (l'en-tête permet 4 Gio) ferait grossir la mémoire du serveur. Refusée, la
#: connexion est coupée.
TRAME_MAX = 64 * 1024


def adresse() -> Optional[tuple[str, int]]:
    """`(hôte, port)` de la ferme, ou None : le bac à sable reste local (le défaut).
    Validée au démarrage (`verifier_configuration`)."""
    brut = (os.environ.get("OTO_FUNCTIONS_FERME") or "").strip()
    if not brut:
        return None
    hote, _, port = brut.rpartition(":")
    if not hote or not port.isdigit() or not 0 < int(port) < 65536:
        raise ValueError(f"{ENV_FERME}={brut!r} illisible : `hôte:port`.")
    return hote.strip("[]"), int(port)


def actif() -> bool:
    """La ferme est-elle déclarée ? (sinon : bac à sable local, comme avant)."""
    return adresse() is not None


def _secret() -> str:
    secret = os.environ.get("OTO_FUNCTIONS_FERME_SECRET") or ""
    if len(secret) < SECRET_MIN:
        raise ValueError(f"{ENV_FERME} est posée sans {ENV_SECRET} d'au moins {SECRET_MIN} "
                         "caractères : la ferme refuserait tout appel.")
    return secret


@functools.cache
def attente_ferme_s() -> float:
    """Ce qu'on attend une place sur la ferme, lu une fois (`cache_clear()`)."""
    brut = (os.environ.get("OTO_FUNCTIONS_FERME_ATTENTE_S") or "").strip()
    if not brut:
        return ATTENTE_FERME_DEFAUT
    try:
        valeur = float(brut)
    except ValueError:
        valeur = -1.0
    if not (valeur >= 0 and math.isfinite(valeur)):
        raise ValueError(f"{ENV_ATTENTE}={brut!r} illisible : des secondes, au moins 0.")
    return valeur


def attente_ouverture_s() -> float:
    """Ce qu'une ouverture sur la ferme peut prendre au plus AVANT le départ : la
    connexion, puis l'attente d'une place chez elle (et sa réponse). 0 sans ferme.
    S'ajoute à la borne de dernier recours d'une recette-code et à l'échéance de sa
    place (revue #2020, point 4)."""
    return attente_ferme_s() + 2 * CONNEXION_S if actif() else 0.0


@functools.cache
def contexte_tls() -> ssl.SSLContext:
    """Le contexte TLS du serveur vers la ferme : TLS 1.3, certificat client présenté,
    certificat de la ferme vérifié contre l'autorité déclarée ET au nom de l'hôte. Lu
    une fois (`cache_clear()`)."""
    fichiers = {ENV_TLS_CA: (os.environ.get("OTO_FUNCTIONS_FERME_TLS_CA") or "").strip(),
                ENV_TLS_CERT: (os.environ.get("OTO_FUNCTIONS_FERME_TLS_CERT") or "").strip(),
                ENV_TLS_KEY: (os.environ.get("OTO_FUNCTIONS_FERME_TLS_KEY") or "").strip()}
    manquants = [nom for nom, chemin in fichiers.items() if not chemin]
    if manquants:
        raise ValueError(f"{ENV_FERME} est posée sans {', '.join(manquants)} : le lien vers "
                         "la ferme est en TLS mutuel, jamais en clair.")
    try:
        ctx = ssl.create_default_context(ssl.Purpose.SERVER_AUTH,
                                         cafile=fichiers[ENV_TLS_CA])
        ctx.minimum_version = ssl.TLSVersion.TLSv1_3
        ctx.load_cert_chain(fichiers[ENV_TLS_CERT], fichiers[ENV_TLS_KEY])
    except (OSError, ssl.SSLError) as e:
        raise ValueError(f"certificats de la ferme illisibles ({type(e).__name__}: {e}).") \
            from None
    return ctx


def verifier_configuration() -> None:
    """Au démarrage (`places.verifier_configuration`) : une ferme déclarée mais mal
    réglée (adresse, secret, certificats, attente) refuse de démarrer ICI, pas à la
    première exécution. Sans ferme : rien à vérifier."""
    if not actif():
        return
    _secret()
    contexte_tls()
    attente_ferme_s()


def _nom_tls(hote: str) -> str:
    """Le nom que le certificat de la ferme doit porter : l'hôte déclaré (nom ou IP)."""
    try:
        return str(ipaddress.ip_address(hote))
    except ValueError:
        return hote


def secrets_egaux(a: str, b: str) -> bool:
    """Comparaison en temps constant (partagée avec l'agent)."""
    return hmac.compare_digest(a.encode(), b.encode())


class _Vanne:
    """Le « transport » que voit un `StreamReader` alimenté à la main : il nous dit de
    suspendre la lecture de la connexion quand le lecteur n'avance plus (au-delà de
    2 × sa limite), puis de la reprendre — la contre-pression remonte jusqu'à l'agent
    (TCP), puis au processus (tube plein), au lieu de tout garder en mémoire ici."""

    def __init__(self) -> None:
        self.ouverte = asyncio.Event()
        self.ouverte.set()

    def pause_reading(self) -> None:
        self.ouverte.clear()

    def resume_reading(self) -> None:
        self.ouverte.set()


class _Ecrivain:
    """L'entrée du processus distant, avec la surface que le pont utilise."""

    def __init__(self, writer: asyncio.StreamWriter):
        self._w = writer

    def write(self, data: bytes) -> None:
        self._w.write(TRAME.pack(b"i", len(data)) + data)

    async def drain(self) -> None:
        await self._w.drain()

    def close(self) -> None:
        # L'entrée se ferme par une trame : une connexion fermée veut dire « coupée ».
        try:
            if not self._w.is_closing():
                self._w.write(TRAME.pack(b"c", 0))
        except (OSError, RuntimeError):
            pass


class ProcessusDistant:
    """Un processus du bac à sable sur la ferme, vu comme `asyncio.subprocess.Process`
    par le pont : `stdin` (write/drain/close), `stdout` et `stderr` (StreamReader),
    `returncode`, `kill()`, `wait()`."""

    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter,
                 limite: int):
        self._reader, self._writer = reader, writer
        self.stdin = _Ecrivain(writer)
        self.stdout = asyncio.StreamReader(limit=limite)
        self.stderr = asyncio.StreamReader(limit=limite)
        self._vannes = (_Vanne(), _Vanne())
        self.stdout.set_transport(self._vannes[0])
        self.stderr.set_transport(self._vannes[1])
        self.returncode: Optional[int] = None
        self._fin = asyncio.Event()
        self._tache = asyncio.ensure_future(self._lire())

    async def _lire(self) -> None:
        try:
            while True:
                # Contre-pression : on ne lit la trame suivante que si ses lecteurs
                # suivent (`_Vanne`).
                for vanne in self._vannes:
                    await vanne.ouverte.wait()
                tete = await self._reader.readexactly(TRAME.size)
                canal, longueur = TRAME.unpack(tete)
                if longueur > TRAME_MAX:
                    logger.warning("ferme : trame de %d octets annoncée (au plus %d) — "
                                   "connexion coupée", longueur, TRAME_MAX)
                    raise ConnectionError("trame trop longue")
                donnees = await self._reader.readexactly(longueur) if longueur else b""
                if canal == b"o":
                    self.stdout.feed_data(donnees)
                elif canal == b"e":
                    self.stderr.feed_data(donnees)
                elif canal == b"x":
                    try:
                        self.returncode = int(json.loads(donnees).get("returncode", -1))
                    except (ValueError, AttributeError):
                        self.returncode = -1
                    break
        except (asyncio.IncompleteReadError, ConnectionError, OSError):
            # Connexion perdue : le processus est mort côté agent (il le tue).
            if self.returncode is None:
                self.returncode = -1
        finally:
            self.stdout.feed_eof()
            self.stderr.feed_eof()
            self._fin.set()
            self._fermer()

    def _fermer(self) -> None:
        try:
            self._writer.close()
        except (OSError, RuntimeError):
            pass

    def kill(self) -> None:
        """Couper la connexion : l'agent tue le processus."""
        if self.returncode is None:
            self.returncode = -9
        self._tache.cancel()
        self._fermer()

    async def wait(self) -> int:
        try:
            await self._tache
        except asyncio.CancelledError:
            pass
        self.stdout.feed_eof()
        self.stderr.feed_eof()
        return self.returncode if self.returncode is not None else -1


class Ouverture:
    """Ce que la ferme rend à l'ouverture : le processus et les chemins chez elle."""

    def __init__(self, proc: ProcessusDistant, pyodide: str, wheels: list[str]):
        self.proc, self.pyodide, self.wheels = proc, pyodide, wheels


def _occupe(message: str, attente: int) -> places.BacASableOccupe:
    return places.BacASableOccupe(f"sandbox_busy: {message}", retry_after=max(1, attente))


def _indisponible(message: str) -> FermeIndisponible:
    return FermeIndisponible(f"sandbox_unavailable: {message}")


def _empreinte_differente(message: str) -> Exception:
    """Une autre empreinte : un déploiement en cours (429, réessayable) tant qu'elle dure
    moins de `TOLERANCE_EMPREINTE_S`, une configuration (503) au-delà."""
    global _empreinte_differente_depuis
    maintenant = time.monotonic()
    if _empreinte_differente_depuis is None:
        _empreinte_differente_depuis = maintenant
    depuis = maintenant - _empreinte_differente_depuis
    if depuis > TOLERANCE_EMPREINTE_S:
        logger.error("ferme de recettes : empreinte différente depuis %.0f s (%s)",
                     depuis, message)
        return _indisponible(f"the recipe farm has run another sandbox version for "
                             f"{int(depuis)} s ({message}).")
    logger.warning("ferme de recettes : empreinte différente (%s)", message)
    return _occupe(f"the recipe farm runs another sandbox version ({message}); "
                   f"retry in {ATTENTE_EMPREINTE_S} s.", ATTENTE_EMPREINTE_S)


def _fermer(writer: asyncio.StreamWriter) -> None:
    try:
        writer.close()
    except (OSError, RuntimeError):
        pass


async def ouvrir(*, script: str, requirements: list[str], duree_max_s: float,
                 empreinte: str, limite: int) -> Ouverture:
    """Ouvre une exécution sur la ferme. Lève, avant tout départ, `BacASableOccupe`
    pour une saturation (ferme pleine, empreinte différente depuis peu),
    `FermeIndisponible` pour une configuration (injoignable, secret ou certificat
    refusé, empreinte durablement différente), `ValueError` si la demande est refusée
    comme invalide (une dépendance hors liste blanche, la même erreur qu'en local).
    Toute sortie avant le départ, annulation comprise, ferme la connexion."""
    global _empreinte_differente_depuis
    hote, port = adresse()  # type: ignore[misc]
    try:
        reader, writer = await asyncio.wait_for(
            asyncio.open_connection(hote, port, limit=limite, ssl=contexte_tls(),
                                    server_hostname=_nom_tls(hote)), CONNEXION_S)
    except ssl.SSLError as e:
        logger.error("ferme de recettes (%s:%s) : TLS refusé : %s", hote, port, type_de(e))
        raise _indisponible(f"the TLS handshake with the recipe farm failed "
                            f"({type(e).__name__}).") from None
    except (OSError, asyncio.TimeoutError) as e:
        logger.warning("ferme de recettes injoignable (%s:%s) : %s", hote, port, type_de(e))
        raise _indisponible(f"the recipe farm is unreachable ({type(e).__name__}).") \
            from None
    attente = attente_ferme_s()
    entete = {"secret": _secret(), "empreinte": empreinte, "script": script,
              "requirements": list(requirements), "duree_max_s": float(duree_max_s),
              "attente_max_s": attente}
    try:
        try:
            writer.write((json.dumps(entete) + "\n").encode())
            await writer.drain()
            # L'agent peut faire attendre une place : au plus `attente` (il le sait),
            # plus de quoi répondre. Compté dans `attente_ouverture_s()`.
            brut = await asyncio.wait_for(reader.readline(), attente + CONNEXION_S)
        except (OSError, asyncio.TimeoutError, asyncio.IncompleteReadError,
                ValueError) as e:
            raise _indisponible(f"the recipe farm did not answer "
                                f"({type(e).__name__}).") from None
        try:
            reponse = json.loads(brut or b"{}")
        except ValueError:
            reponse = {}
        if not reponse.get("ok"):
            code = reponse.get("code") or "no_answer"
            message = reponse.get("message") or code
            if code == "bad_request":
                raise ValueError(message)
            if code == "version_mismatch":
                raise _empreinte_differente(message)
            if code == "busy":
                delai = int(reponse.get("retry_after") or ATTENTE_EMPREINTE_S)
                raise _occupe(f"the recipe farm is full ({message}); retry in {delai} s.",
                              delai)
            if code == "unauthorized":
                logger.error("ferme de recettes : secret refusé")
            raise _indisponible(f"the recipe farm refused ({code}: {message}).")
        _empreinte_differente_depuis = None
        proc = ProcessusDistant(reader, writer, limite)
    except BaseException:
        # Refus, panne, ou annulation pendant l'attente d'une place : la connexion est
        # fermée ici (l'agent rend alors la place qu'il aurait donnée).
        _fermer(writer)
        raise
    return Ouverture(proc, str(reponse.get("pyodide") or ""),
                     [str(w) for w in reponse.get("wheels") or []])


def jouer_aller(*, requirements: list[str], tache, duree_max_s: float, empreinte: str,
                limite_sortie: int, queue_erreurs: int) -> tuple[int, bytes, bytes]:
    """L'aller simple (`executor.executer`) sur la ferme, depuis un FIL (l'appelant joue
    dans `run_in_threadpool`) : sa propre boucle. `tache(pyodide, wheels)` rend la tâche
    à envoyer. Rend `(code, sortie, erreurs)` comme `executor._jouer` ; lève
    `BacASableOccupe` ou `FermeIndisponible` avant le départ, `TimeoutError` au-delà de la durée,
    `OverflowError` si la sortie dépasse `limite_sortie`."""
    return asyncio.run(_aller(requirements, tache, duree_max_s, empreinte, limite_sortie,
                              queue_erreurs))


async def _aller(requirements, tache, duree_max_s, empreinte, limite_sortie,
                 queue_erreurs):
    ouverture = await ouvrir(script="aller", requirements=requirements,
                             duree_max_s=duree_max_s, empreinte=empreinte,
                             limite=limite_sortie + 1)
    proc = ouverture.proc
    sortie, erreurs = bytearray(), bytearray()
    try:
        proc.stdin.write(json.dumps(tache(ouverture.pyodide, ouverture.wheels)).encode())
        await proc.stdin.drain()
        proc.stdin.close()

        async def _sortie():
            while bloc := await proc.stdout.read(64 * 1024):
                sortie.extend(bloc)
                if len(sortie) > limite_sortie:
                    raise OverflowError

        async def _erreurs():
            while bloc := await proc.stderr.read(64 * 1024):
                erreurs.extend(bloc)
                del erreurs[:-queue_erreurs]

        await asyncio.wait_for(asyncio.gather(_sortie(), _erreurs()), duree_max_s)
        code = await proc.wait()
    except asyncio.TimeoutError:
        raise TimeoutError from None
    finally:
        proc.kill()
        await proc.wait()
    return code, bytes(sortie), bytes(erreurs)
