"""Chiffrement par enveloppe des secrets au repos.

AES-256-GCM. Enveloppe (base64) = key_ref(1o) ‖ nonce(12o) ‖ ciphertext+tag. L'AAD =
identité de la ligne (table:entity_type:entity_id:connector) lie le ciphertext à SA
ligne : un blob ne peut pas être transplanté vers un autre connecteur/entité. `key_ref`
ne fait PAS partie de l'AAD : changer la clé d'une ligne ne change pas son identité.

**Le trousseau** (`trousseau`) : `{key_ref: clé}`, les clés que CETTE instance sait
ouvrir. `decrypt` lit `key_ref` (premier octet de l'enveloppe) et y prend sa clé
(`cle_du_trousseau`) ; `encrypt` écrit sous le `key_ref` d'écriture déclaré
(`key_ref_d_ecriture`, `OTO_MCP_CLE_ECRITURE`, `01` par défaut). `trousseau` est le SEUL
point qui sait où vivent les clés. Un `key_ref` absent du trousseau lève `CleInconnue`,
distincte d'une enveloppe qui ne s'ouvre pas (`EnveloppeIndechiffrable`, `InvalidTag`).

**Les modes, DÉCLARÉS, jamais devinés** (`declaration`, docs/connector-vault.md) :
- **plate** : `OTO_MCP_MASTER_KEY` seule (32 octets, base64 ou hex) = `key_ref 0x01`,
  sous laquelle toute enveloppe existante est écrite ;
- **Key Manager** : `OTO_MCP_TROUSSEAU` (`{"02": "<clé de données enveloppée>"}`, la
  sortie de `GenerateDataKey` de Scaleway Key Manager), `OTO_MCP_KMS_CLE` (l'id de la
  clé Key Manager qui l'enveloppe) et `OTO_MCP_KMS_REGION`. Chaque clé enveloppée est
  ouverte UNE fois par processus (`Decrypt`, `dechiffrer_par_key_manager`) et ne vit
  qu'en RAM : jamais sur disque, jamais dans l'environnement. La clé d'API qui appelle
  `Decrypt` arrive par `LoadCredential=scw-kms` (`$CREDENTIALS_DIRECTORY/scw-kms`).
  Pendant la transition, `OTO_MCP_MASTER_KEY` reste là pour lire `0x01` ; en **Key
  Manager seul** (après le rechiffrement de fond, `rechiffrement_coffre`), DÉCLARÉ par
  `OTO_MCP_COFFRE_MODE=key_manager`, elle est absente et l'écriture est sous un `key_ref`
  du trousseau.
Le mode Key Manager seul se DÉCLARE (`OTO_MCP_COFFRE_MODE=key_manager`, `_juger_le_mode`) :
seule cette déclaration rend légitime l'absence de la clé plate, et elle refuse sa
présence. Sans elle, la clé plate est exigée dès qu'un trousseau est déclaré, et en mode
plate (seule clé : sans elle, `charger_trousseau` refuse).
Une déclaration incohérente lève `TrousseauRefuse`, et le serveur ne démarre pas
(`charger_trousseau`, appelé par `server.main`). Les autres processus (maintenance,
scripts du lanceur, export) passent par le même `trousseau`, ouvert à leur premier usage.

Chiffrement **obligatoire** : il n'existe plus aucune colonne plaintext (purge
2026-06-11). `encryption_enabled()` reste exposé, mais `encrypt`/`decrypt`
LÈVENT si aucune clé n'est chargée → pas de stockage en clair silencieux.

« Dump Postgres = ciphertext only » : vrai. La liste des colonnes chiffrées est
`export_perimetre/rechiffrement.COLONNES_CHIFFREES`, gardée contre le schéma et contre
les appels à `encrypt`.

Une clé erronée → InvalidTag (échec bruyant), pas de mauvais déchiffrement silencieux.
Perte de la master key = perte totale des secrets chiffrés → la sauvegarder hors-DB
(Secret Manager versionné + escrow), sur un cycle de backup distinct de la DB.

`encrypt_with_key`/`decrypt_with_key`/`seal`/`unseal` prennent une clé DONNÉE, hors
trousseau : le rechiffrement d'un export vers la clé d'une AUTRE instance.
"""
from __future__ import annotations

import base64
import hashlib
import http.client
import json
import logging
import os
import re
import string
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from .env_secrets import MODE_COFFRE, MODE_KEY_MANAGER

logger = logging.getLogger(__name__)

#: Le `key_ref` de la clé plate (`OTO_MCP_MASTER_KEY`) : toute enveloppe existante le porte.
CLE_PLATE = 0x01

#: Le `key_ref` d'écriture par défaut, quand l'instance ne déclare pas
#: `OTO_MCP_CLE_ECRITURE` (`key_ref_d_ecriture`).
KEY_REF_ECRITURE = CLE_PLATE

# --- Scaleway Key Manager, `Decrypt` -------------------------------------------------
# Forme vérifiée dans le SDK officiel, dépôt public `scaleway/scaleway-sdk-python`,
# `scaleway/scaleway/key_manager/v1alpha1/api.py` (`KeyManagerV1Alpha1API.decrypt` :
# `POST /key-manager/v1alpha1/regions/{region}/keys/{key_id}/decrypt`) et
# `marshalling.py` (`marshal_DecryptRequest` : corps `{"ciphertext": …}` ;
# `unmarshal_DecryptResponse` : `{"key_id", "plaintext", "ciphertext"?}`). Le jeton passe
# par `X-Auth-Token`, comme pour le Secret Manager (`deploy/lanceur_secrets.py`). Le
# `ciphertext` est la chaîne que rend `GenerateDataKey`, telle quelle ; le `plaintext`
# rendu est en base64 (dépôt `scaleway/docs-content`,
# `pages/key-manager/api-cli/encrypt-decrypt-data-with-km-dek.mdx` : `… | base64 -d`).
KMS_API = ("https://api.scaleway.com/key-manager/v1alpha1/regions/{region}"
           "/keys/{cle}/decrypt")
#: Délai d'un essai, comme `DELAI_S` du lanceur ; puis `KMS_ESSAIS` essais au plus. Il
#: borne chaque attente du réseau, et aussi la lecture ENTIÈRE du corps (`_lire_reponse`).
KMS_DELAI_S = 15
KMS_ESSAIS = 3
KMS_PAUSE_S = 2.0
#: Le nom du credential systemd qui porte la clé d'API de `Decrypt`
#: (`LoadCredential=scw-kms:<fichier>`, posée à la main, un fichier par rôle).
CREDENTIAL_KMS = "scw-kms"
#: Le fichier de cette clé d'API : un UUID (la forme qu'exige le SDK officiel,
#: `scaleway_core.validations.is_secret_key`), seul sur son unique ligne.
_FICHIER_CLE_API = re.compile(rb"([0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12})\n?")
#: Pourquoi une clé enveloppée ne s'ouvre pas, et quoi faire. Des textes FIXES : le journal
#: les écrit tels quels, là où il ne recopie jamais le message d'une exception.
REFUS_KEY_MANAGER = {
    "acces_non_fourni": (
        "accès non fourni à ce processus",
        f"l'unité ou la commande qui le lance doit passer LoadCredential={CREDENTIAL_KMS}:"
        "<fichier de la clé d'API>, puis être relancée"),
    "acces_illisible": (
        "fichier de la clé d'API invalide",
        f"reposer le fichier que nomme LoadCredential={CREDENTIAL_KMS}:"
        "<fichier de la clé d'API> : la clé secrète seule, "
        "sur une seule ligne, sans espace, puis relancer"),
    "droit_refuse": (
        "droit refusé",
        "vérifier que la clé d'API est active et non expirée, et que son application a la "
        "permission KeyManagerKeyDecrypt sur le projet de la clé"),
    "cle_indisponible": (
        "clé désactivée ou introuvable",
        "vérifier OTO_MCP_KMS_CLE et OTO_MCP_KMS_REGION, puis l'état de la clé dans Key "
        "Manager : la réactiver, ou la restaurer si sa suppression est programmée"),
    "demande_refusee": (
        "demande refusée",
        "vérifier que la valeur d'OTO_MCP_TROUSSEAU a été créée par cette clé, et que la "
        "clé est active dans Key Manager"),
    "injoignable": (
        "injoignable",
        "vérifier la sortie réseau de la machine et l'état du service, puis relancer"),
    "reponse_inattendue": (
        "réponse inattendue",
        "vérifier que la valeur d'OTO_MCP_TROUSSEAU est une clé de données de 32 octets "
        "créée par cette clé"),
}


class EnveloppeIndechiffrable(RuntimeError):
    """Une enveloppe qui ne se déchiffre pas sous cette AAD et cette clé (clé maître
    périmée, enveloppe corrompue, ou chiffrée pour une AUTRE ligne). `RuntimeError` par
    héritage — les appelants qui l'attrapaient ainsi n'ont rien à changer —, typée pour
    qu'un appelant qui sait que son état perdu n'est qu'un cache l'attrape SEUL, sans
    avaler une master key absente."""


class CleInconnue(RuntimeError):
    """Une enveloppe dont le `key_ref` n'est pas dans le trousseau de cette instance : la
    clé qui l'ouvre n'est pas chargée. Ce n'est PAS une enveloppe périmée
    (`EnveloppeIndechiffrable`) : un appelant qui jette un cache illisible ne doit pas
    l'avaler, la valeur se relira quand la clé sera là."""


class TrousseauRefuse(RuntimeError):
    """La déclaration des clés de cette instance est incohérente, ou une clé déclarée
    ne s'ouvre pas : le serveur refuse de démarrer, le message nomme pourquoi. Il ne
    porte jamais une clé, ni le jeton de Key Manager. Quand c'est une clé enveloppée qui ne
    s'ouvre pas, `raison` est un mot de `REFUS_KEY_MANAGER`, et `code` le statut HTTP."""

    def __init__(self, message: str, *, raison: str = "", code: Optional[int] = None):
        super().__init__(message)
        self.raison = raison
        self.code = code


class KeyManagerInjoignable(TrousseauRefuse):
    """Key Manager n'a pas répondu après `KMS_ESSAIS` essais."""


@dataclass(frozen=True)
class Declaration:
    """Ce que l'instance déclare de ses clés, lu dans l'environnement et validé."""
    plate: Optional[bytes]            # OTO_MCP_MASTER_KEY, key_ref 0x01
    enveloppees: tuple[tuple[int, str], ...]   # OTO_MCP_TROUSSEAU, (key_ref, chiffré)
    kms_cle: str                      # OTO_MCP_KMS_CLE
    kms_region: str                   # OTO_MCP_KMS_REGION
    ecriture: int                     # OTO_MCP_CLE_ECRITURE
    key_manager_seul: bool = False    # OTO_MCP_COFFRE_MODE=key_manager

    @property
    def refs(self) -> set[int]:
        return ({CLE_PLATE} if self.plate is not None else set()) | {
            k for k, _ in self.enveloppees}


def _load_master_key() -> Optional[bytes]:
    """La clé plate depuis l'env (32 octets), None si absente — à lire par le
    trousseau (`trousseau`), jamais directement.

    Accepte hex (64 chars) OU base64 — détection EXPLICITE du format (sinon une
    clé hex décode aussi en base64 → 48 octets → refus de boot).
    """
    raw = os.environ.get("OTO_MCP_MASTER_KEY")
    if not raw:
        return None
    return parse_key(raw, "OTO_MCP_MASTER_KEY")


def _nom_ref(key_ref: int) -> str:
    return f"0x{key_ref:02x}"


def _lire_key_ref(texte: str, nom: str) -> int:
    """Un `key_ref` écrit en deux chiffres hexadécimaux (`01`, `02`…), de 0x01 à 0xff."""
    t = texte.strip()
    if len(t) != 2 or not all(c in string.hexdigits for c in t) or int(t, 16) == 0:
        raise TrousseauRefuse(f"{nom} : {t!r} n'est pas un key_ref (deux chiffres "
                              "hexadécimaux, de 01 à ff) — démarrage refusé")
    return int(t, 16)


def _lire_enveloppees(brut: str) -> tuple[tuple[int, str], ...]:
    """`OTO_MCP_TROUSSEAU` : `{"02": "<clé de données enveloppée>"}`. Les messages ne
    citent jamais une valeur."""
    try:
        objet = json.loads(brut)
    except ValueError:
        objet = None
    if not isinstance(objet, dict) or not objet:
        raise TrousseauRefuse('OTO_MCP_TROUSSEAU doit être un objet JSON non vide '
                              '{"02": "<clé de données enveloppée>"} — démarrage refusé')
    enveloppees = {}
    for cle, chiffre in objet.items():
        key_ref = _lire_key_ref(cle, "OTO_MCP_TROUSSEAU")
        if key_ref == CLE_PLATE:
            raise TrousseauRefuse("OTO_MCP_TROUSSEAU : 0x01 est la clé plate "
                                  "(OTO_MCP_MASTER_KEY), jamais une clé enveloppée — "
                                  "démarrage refusé")
        if key_ref in enveloppees:
            raise TrousseauRefuse(f"OTO_MCP_TROUSSEAU nomme deux fois {_nom_ref(key_ref)} "
                                  "— démarrage refusé")
        if not isinstance(chiffre, str) or not chiffre.strip():
            raise TrousseauRefuse(f"OTO_MCP_TROUSSEAU : la clé {_nom_ref(key_ref)} n'a pas "
                                  "de valeur enveloppée — démarrage refusé")
        enveloppees[key_ref] = chiffre.strip()
    return tuple(sorted(enveloppees.items()))


def declaration() -> Declaration:
    """Les clés que l'instance DÉCLARE, validées. Lève `TrousseauRefuse` sur toute
    incohérence ; une instance qui ne déclare rien rend une déclaration vide (le refus
    de démarrer sans clé est celui de `charger_trousseau`)."""
    plate = _load_master_key()
    brut = os.environ.get("OTO_MCP_TROUSSEAU", "").strip()
    kms_cle = os.environ.get("OTO_MCP_KMS_CLE", "").strip()
    kms_region = os.environ.get("OTO_MCP_KMS_REGION", "").strip()
    ecriture = _lire_key_ref(os.environ.get("OTO_MCP_CLE_ECRITURE", "01"),
                             "OTO_MCP_CLE_ECRITURE")
    mode = os.environ.get("OTO_MCP_COFFRE_MODE", "").strip()   # = MODE_COFFRE
    enveloppees = _lire_enveloppees(brut) if brut else ()
    _juger_le_mode(mode, plate is not None, bool(enveloppees))
    if enveloppees:
        manque = [n for n, v in (("OTO_MCP_KMS_CLE", kms_cle),
                                 ("OTO_MCP_KMS_REGION", kms_region)) if not v]
        if manque:
            raise TrousseauRefuse(
                "OTO_MCP_TROUSSEAU porte des clés enveloppées ("
                + ", ".join(_nom_ref(k) for k, _ in enveloppees) + ") mais "
                + " et ".join(manque) + " n'est pas déclarée : rien ne dit quelle clé "
                "Key Manager les ouvre — démarrage refusé")
    elif kms_cle or kms_region:
        raise TrousseauRefuse(
            "OTO_MCP_KMS_CLE ou OTO_MCP_KMS_REGION déclarée sans OTO_MCP_TROUSSEAU : "
            "aucune clé enveloppée à ouvrir — déclarer le trousseau, ou retirer ces "
            "variables — démarrage refusé")
    d = Declaration(plate, enveloppees, kms_cle, kms_region, ecriture,
                    key_manager_seul=mode == MODE_KEY_MANAGER)
    if ecriture not in d.refs and (d.refs or ecriture != KEY_REF_ECRITURE):
        chargees = ", ".join(_nom_ref(k) for k in sorted(d.refs)) or "aucune"
        raise TrousseauRefuse(
            f"OTO_MCP_CLE_ECRITURE={ecriture:02x} : la clé {_nom_ref(ecriture)} n'est pas "
            f"dans le trousseau (clés déclarées : {chargees}) — démarrage refusé")
    return d


def _juger_le_mode(mode: str, plate: bool, trousseau: bool) -> None:
    """Le mode déclaré (`OTO_MCP_COFFRE_MODE`) contre les clés présentes. Seule la
    déclaration `key_manager` rend légitime l'absence de la clé plate ; elle exige alors
    le trousseau et refuse la clé plate. Sans elle, un trousseau sans clé plate est refusé :
    une clé plate oubliée en transition ne fait jamais basculer, sans le dire, en Key
    Manager seul. (Une instance qui ne déclare AUCUNE clé n'est pas refusée ici, mais par
    `charger_trousseau` au démarrage du serveur : un processus sans coffre peut vivre.)"""
    if mode not in ("", MODE_KEY_MANAGER):
        raise TrousseauRefuse(
            f"{MODE_COFFRE}={mode!r} : seule valeur admise « {MODE_KEY_MANAGER} » (absente : "
            "la clé plate OTO_MCP_MASTER_KEY est requise) — démarrage refusé")
    if mode == MODE_KEY_MANAGER:
        if plate:
            raise TrousseauRefuse(
                f"OTO_MCP_MASTER_KEY présente alors que {MODE_COFFRE}={MODE_KEY_MANAGER} : "
                "sous Key Manager seul, la clé plate est retirée — démarrage refusé")
        if not trousseau:
            raise TrousseauRefuse(
                f"{MODE_COFFRE}={MODE_KEY_MANAGER} sans OTO_MCP_TROUSSEAU : sous Key Manager "
                "seul, le trousseau est la seule clé du coffre — démarrage refusé")
    elif trousseau and not plate:
        raise TrousseauRefuse(
            "OTO_MCP_TROUSSEAU déclaré sans OTO_MCP_MASTER_KEY : la clé plate n'est "
            f"absente légitimement que sous {MODE_COFFRE}={MODE_KEY_MANAGER} (après le "
            "rechiffrement de fond) — démarrage refusé")


# --- les clés enveloppées, ouvertes une fois par processus -------------------------

_VERROU = threading.Lock()
#: (signature de la déclaration Key Manager, clés ouvertes). En RAM seulement.
_OUVERTES: Optional[tuple[tuple, dict[int, bytes]]] = None
_ouvrir = urllib.request.urlopen


def _jeton_key_manager() -> str:
    """La clé d'API de `Decrypt`, depuis `$CREDENTIALS_DIRECTORY/scw-kms` (systemd,
    `LoadCredential=scw-kms`) — jamais de l'environnement."""
    dossier = os.environ.get("CREDENTIALS_DIRECTORY", "")
    if not dossier:
        raise _acces_non_fourni("aucune clé d'API")
    try:
        contenu = (Path(dossier) / CREDENTIAL_KMS).read_bytes()
    except OSError as erreur:
        raise _acces_non_fourni(f"clé d'API illisible, {type(erreur).__name__}") from None
    forme = _FICHIER_CLE_API.fullmatch(contenu)
    if forme is None:
        raise TrousseauRefuse(_texte_du_refus("acces_illisible", _defaut_du_fichier(contenu)),
                              raison="acces_illisible")
    return forme[1].decode("ascii")


def _defaut_du_fichier(contenu: bytes) -> str:
    """Ce qui ne va pas dans le fichier de la clé d'API, sans rien en citer."""
    if not contenu.strip():
        return "vide"
    if b"\n" in contenu.removesuffix(b"\n"):
        return "plusieurs lignes"
    if re.search(rb"\s", contenu.removesuffix(b"\n")):
        return "un espace ou un retour chariot"
    return "pas la forme d'une clé secrète Scaleway"


def _acces_non_fourni(constat: str) -> TrousseauRefuse:
    return TrousseauRefuse(_texte_du_refus("acces_non_fourni", constat),
                           raison="acces_non_fourni")


def _constat_et_geste(raison: str) -> tuple[str, str]:
    """Le texte fixe d'un refus, où le fichier attendu porte son chemin quand le rôle le
    donne (`OTO_MCP_KMS_FICHIER`, dérivé de la déclaration d'une instance cible)."""
    constat, geste = REFUS_KEY_MANAGER[raison]
    fichier = os.environ.get("OTO_MCP_KMS_FICHIER", "").strip()
    return constat, geste.replace("<fichier de la clé d'API>", fichier) if fichier else geste


def _texte_du_refus(raison: str, precision: str) -> str:
    constat, geste = _constat_et_geste(raison)
    return f"Key Manager : {constat} ({precision}) — {geste} — démarrage refusé"


def _cle_abregee(cle: str) -> str:
    """De quoi reconnaître une clé Key Manager au journal, jamais son identifiant entier."""
    return cle[:8] + "…"


def _refus_de_key_manager(code: int, cle: str, region: str) -> TrousseauRefuse:
    """Le refus d'un 4xx, classé par son code. Le corps de la réponse n'est ni lu ni cité.
    Observés sur le service : 403, droit absent ; 412, clé désactivée ou en attente de
    suppression."""
    raison = ("droit_refuse" if code in (401, 403) else
              "cle_indisponible" if code in (404, 409, 410, 412) else "demande_refusee")
    precision = f"HTTP {code}, clé {_cle_abregee(cle)}, région {region}"
    return TrousseauRefuse(_texte_du_refus(raison, precision), raison=raison, code=code)


class ReponseCoupee(http.client.HTTPException):
    """Un corps qui n'est pas du JSON entier : la connexion s'est fermée avant la fin."""


def _lire_reponse(reponse):
    """L'objet JSON de la réponse. Le délai du socket repart à chaque morceau reçu : la
    lecture est bornée à `KMS_DELAI_S` s dans son ensemble."""
    limite = time.monotonic() + KMS_DELAI_S
    morceaux = []
    while morceau := reponse.read1(65536):
        morceaux.append(morceau)
        if time.monotonic() > limite:
            raise TimeoutError
    try:
        return json.loads(b"".join(morceaux).decode("utf-8"))
    except ValueError:
        raise ReponseCoupee from None


def dechiffrer_par_key_manager(chiffre: str, cle: str, region: str, jeton: str) -> bytes:
    """`Decrypt` de Scaleway Key Manager : la clé de données en clair, en octets.

    `KMS_ESSAIS` essais de `KMS_DELAI_S` s sur une panne de réseau, une réponse coupée,
    un 429 ou un 5xx, puis `KeyManagerInjoignable`. Un autre refus (4xx : droits, clé
    inconnue, chiffré refusé) ne se rejoue pas. Aucun message ne porte le jeton."""
    url = KMS_API.format(region=urllib.parse.quote(region, safe=""),
                         cle=urllib.parse.quote(cle, safe=""))
    corps = json.dumps({"ciphertext": chiffre}).encode("utf-8")
    dernier = ""
    for essai in range(1, KMS_ESSAIS + 1):
        requete = urllib.request.Request(
            url, data=corps, method="POST",
            headers={"X-Auth-Token": jeton, "Content-Type": "application/json"})
        try:
            with _ouvrir(requete, timeout=KMS_DELAI_S) as reponse:
                objet = _lire_reponse(reponse)
        except urllib.error.HTTPError as erreur:
            if erreur.code != 429 and erreur.code < 500:
                raise _refus_de_key_manager(erreur.code, cle, region) from None
            dernier = f"HTTP {erreur.code}"
        # URLError, délai dépassé, connexion refusée ou fermée ; réponse coupée
        except (OSError, http.client.HTTPException) as erreur:
            dernier = type(erreur).__name__
        else:
            return _clair_de_la_reponse(objet, cle, region)
        logger.warning("Key Manager : essai %d/%d en échec (clé %s, région %s : %s)",
                       essai, KMS_ESSAIS, _cle_abregee(cle), region, dernier)
        if essai < KMS_ESSAIS:
            time.sleep(KMS_PAUSE_S)
    raise KeyManagerInjoignable(
        f"Key Manager injoignable : clé {_cle_abregee(cle)}, région {region} — démarrage refusé "
        f"({KMS_ESSAIS} essais de {KMS_DELAI_S} s, dernier : {dernier})",
        raison="injoignable")


def _clair_de_la_reponse(objet, cle: str, region: str) -> bytes:
    try:
        clair = base64.b64decode(objet["plaintext"], validate=True)
    except (ValueError, KeyError, TypeError):
        raise TrousseauRefuse(f"Key Manager : réponse illisible pour la clé {_cle_abregee(cle)}, "
                              f"région {region} — démarrage refusé",
                              raison="reponse_inattendue") from None
    return clair


def _cles_enveloppees(d: Declaration) -> dict[int, bytes]:
    """Les clés enveloppées de `d`, ouvertes par Key Manager UNE fois par processus (et
    de nouveau seulement si la déclaration change). Elles ne quittent pas la RAM.

    Un refus se dit ICI au journal : la trace d'un processus qui s'arrête s'écrit sans
    message (`journal_erreurs`)."""
    global _OUVERTES
    signature = (d.kms_cle, d.kms_region, d.enveloppees)
    with _VERROU:
        if _OUVERTES is not None and _OUVERTES[0] == signature:
            return _OUVERTES[1]
        try:
            cles = _ouvrir_les_enveloppees(d)
        except TrousseauRefuse as refus:
            constat, geste = _constat_et_geste(refus.raison)
            logger.error("coffre : REFUS — Key Manager : %s%s — %s — démarrage refusé",
                         constat, f" (HTTP {refus.code})" if refus.code else "", geste)
            raise
        _OUVERTES = (signature, cles)
        return cles


def _ouvrir_les_enveloppees(d: Declaration) -> dict[int, bytes]:
    jeton = _jeton_key_manager()
    cles = {}
    for key_ref, chiffre in d.enveloppees:
        cle = dechiffrer_par_key_manager(chiffre, d.kms_cle, d.kms_region, jeton)
        if len(cle) != 32:
            raise TrousseauRefuse(
                f"OTO_MCP_TROUSSEAU : la clé {_nom_ref(key_ref)} ouverte par Key "
                f"Manager ne fait pas 32 octets (AES-256) — démarrage refusé",
                raison="reponse_inattendue")
        cles[key_ref] = cle
    return cles


def trousseau() -> dict[int, bytes]:
    """`{key_ref: clé}` : les clés que cette instance sait ouvrir, vide sans clé. La
    déclaration est relue à chaque appel ; une clé enveloppée n'est ouverte qu'une fois."""
    d = declaration()
    cles = {} if d.plate is None else {CLE_PLATE: d.plate}
    if d.enveloppees:
        cles.update(_cles_enveloppees(d))
    return cles


def cle_du_trousseau(key_ref: int, cles: Optional[dict[int, bytes]] = None) -> bytes:
    """La clé de `key_ref` dans le trousseau (`cles`, déjà lu, ou relu). Lève
    `RuntimeError` si le trousseau est vide, `CleInconnue` si ce `key_ref` n'y est pas."""
    if cles is None:
        cles = trousseau()
    if not cles:
        raise RuntimeError("OTO_MCP_MASTER_KEY absente — déchiffrement impossible")
    try:
        return cles[key_ref]
    except KeyError:
        raise CleInconnue(
            f"enveloppe sous la clé key_ref=0x{key_ref:02x}, absente du trousseau de "
            f"cette instance (clés chargées : "
            f"{', '.join(f'0x{k:02x}' for k in sorted(cles))})") from None


def key_ref_d_ecriture() -> int:
    """Le `key_ref` sous lequel `encrypt` écrit : `OTO_MCP_CLE_ECRITURE`, `01` par défaut."""
    return declaration().ecriture


def cle_d_ecriture() -> Optional[bytes]:
    """La clé sous laquelle `encrypt` écrit (`key_ref_d_ecriture`), None sans clé."""
    return trousseau().get(key_ref_d_ecriture())


def empreinte_cle(cle: bytes) -> str:
    """Ce qui désigne une clé sans la révéler : un haché à séparation de domaine (la clé
    est 256 bits d'aléa : rien à deviner à partir de son haché). Le manifeste d'un export
    et le journal de démarrage la citent."""
    return hashlib.sha256(b"oto-export-perimetre/cle:" + cle).hexdigest()


def charger_trousseau() -> None:
    """Au démarrage du serveur (`server.main`), avant tout le reste : valide la
    déclaration, ouvre les clés enveloppées, et journalise pour chaque clé son
    `key_ref`, son origine et une empreinte courte — jamais la clé. Une instance sans
    aucune clé, ou une déclaration incohérente, ou Key Manager injoignable : refus de
    démarrer (`TrousseauRefuse`)."""
    d = declaration()
    cles = trousseau()
    if not cles:
        raise TrousseauRefuse(
            "aucune clé de coffre déclarée : ni OTO_MCP_MASTER_KEY (mode plate) ni "
            "OTO_MCP_TROUSSEAU (mode Key Manager) — démarrage refusé")
    for key_ref, cle in sorted(cles.items()):
        origine = ("plate, OTO_MCP_MASTER_KEY" if key_ref == CLE_PLATE else
                   f"Key Manager, clé {_cle_abregee(d.kms_cle)}, région {d.kms_region}")
        logger.info("coffre : clé key_ref=%s chargée (%s), empreinte %s",
                    _nom_ref(key_ref), origine, empreinte_cle(cle)[:12])
    logger.info("coffre : mode %s, écriture sous key_ref=%s", mode(d), _nom_ref(d.ecriture))


def mode(d: Declaration) -> str:
    """Le mode que `d` déclare : « plate » (clé plate seule), « Key Manager en
    transition » (trousseau et clé plate), « Key Manager seul » (trousseau sans clé
    plate : le rechiffrement de fond est fait, docs/connector-vault.md)."""
    if d.key_manager_seul:
        return "Key Manager seul"
    return "Key Manager en transition" if d.enveloppees else "plate"


def parse_key(raw: str, nom: str) -> bytes:
    """Une clé maîtresse écrite en hex (64 chars) ou base64, décodée en 32 octets —
    `nom` dit d'où elle vient dans le refus."""
    raw = raw.strip()
    if len(raw) == 64 and all(c in string.hexdigits for c in raw):
        key = bytes.fromhex(raw)
    else:
        key = base64.b64decode(raw, validate=True)
    if len(key) != 32:
        raise ValueError(f"{nom} doit décoder en 32 octets (AES-256 ; hex 64 chars ou base64)")
    return key


def encryption_enabled() -> bool:
    return cle_d_ecriture() is not None


def encrypt(plaintext: str, aad: str) -> str:
    key_ref = key_ref_d_ecriture()
    key = trousseau().get(key_ref)
    if key is None:
        raise RuntimeError("OTO_MCP_MASTER_KEY absente — chiffrement indisponible")
    return base64.b64encode(seal(key, plaintext.encode(), aad, key_ref)).decode()


def decrypt(envelope: str, aad: str) -> str:
    cles = trousseau()
    if not cles:
        raise RuntimeError("OTO_MCP_MASTER_KEY absente — déchiffrement impossible")
    blob = base64.b64decode(envelope)
    if not blob:
        raise ValueError("enveloppe vide")
    return unseal(cle_du_trousseau(blob[0], cles), blob, aad).decode()


def encrypt_with_key(key: bytes, plaintext: str, aad: str) -> str:
    """L'enveloppe, sous une clé DONNÉE plutôt que celle de l'instance : le
    rechiffrement d'un export vers une autre instance (#1088) tient deux clés à la
    fois, en mémoire. Même format que `encrypt` ; `key_ref` = `CLE_PLATE`, la clé
    plate de la cible : seule une clé plate existe en clair hors de son instance (une
    clé de données Key Manager ne s'ouvre que chez elle), et l'import vérifie la clé
    0x01 de la cible (`export_perimetre.importation.cle_de_l_instance`)."""
    return base64.b64encode(seal(key, plaintext.encode(), aad)).decode()


def decrypt_with_key(key: bytes, envelope: str, aad: str) -> str:
    return unseal(key, base64.b64decode(envelope), aad).decode()


def seal(key: bytes, data: bytes, aad: str, key_ref: int = CLE_PLATE) -> bytes:
    """L'enveloppe BRUTE (key_ref ‖ nonce ‖ ciphertext+tag), pour des octets : un objet
    d'archive (#1088) n'a pas à passer par du texte base64 pour être chiffré. `key_ref`
    dit sous quelle clé du trousseau `key` est rangée."""
    nonce = os.urandom(12)
    return bytes([key_ref]) + nonce + AESGCM(key).encrypt(nonce, data, aad.encode())


def unseal(key: bytes, blob: bytes, aad: str) -> bytes:
    """Ouvre `blob` sous `key`, DONNÉE : le choix de la clé selon `blob[0]` (key_ref)
    est fait avant, par `decrypt` ; [1:13] = nonce."""
    nonce, ct = blob[1:13], blob[13:]
    try:
        return AESGCM(key).decrypt(nonce, ct, aad.encode())
    except InvalidTag as e:
        # InvalidTag a un str() VIDE : sans cette traduction, l'erreur remonte
        # illisible jusqu'à l'agent (« Error calling tool X: » sans message) et
        # jusqu'à Sentry (issue « InvalidTag » nue). Cause = enveloppe chiffrée
        # avec une master key ≠ courante (clé périmée) ou AAD ≠ identité de ligne.
        # Message actionnable : reconnecter le connecteur le re-chiffre avec la clé courante.
        raise EnveloppeIndechiffrable(
            "credential indéchiffrable (chiffré avec une clé périmée ou enveloppe "
            "corrompue) — reconnecte ce connecteur depuis le dashboard"
        ) from e
