#!/usr/bin/env python3
"""Lanceur générique du backend : tire les secrets de l'instance, puis exécute le serveur.

oto-backend#967. Ce fichier est VERSIONNÉ et part avec le tag : l'unité systemd d'une
instance l'exécute depuis l'arbre de sa couleur (`<arbre>/.venv/bin/python
<arbre>/deploy/lanceur_secrets.py [args oto-mcp…]`), il n'est ni propagé ni édité sur
la machine. Il ne connaît AUCUN identifiant : ce qu'il tire se dérive de l'inventaire
(`oto_mcp/env_secrets.py`), où il le tire se déclare dans l'environnement de l'unité.

CE QU'IL TIRE
- toujours, les secrets REQUIS de l'inventaire (`env_secrets.secrets_requis()`), sauf
  celui dont l'environnement déclare la dispense (`env_secrets.REQUIS_SAUF_SI` : la clé
  plate `OTO_MCP_MASTER_KEY` n'est plus tirée sous `OTO_MCP_COFFRE_MODE=key_manager`,
  qui exige alors `OTO_MCP_TROUSSEAU` parmi les facultatifs) ;
- les secrets CONDITIONNELS dont la variable déclencheuse est posée dans l'environnement
  de l'unité (`env_secrets.REQUIS_SI` : `OTO_FERME_TOKEN` dès que `OTO_FERME_URL` l'est) ;
- en plus, les secrets facultatifs que l'instance DÉCLARE porter
  (`OTO_SECRETS_OPTIONNELS`, noms séparés par des espaces — la variable est exigée,
  vide si l'instance n'en porte aucun).
Un secret introuvable refuse le démarrage, qu'il soit requis ou déclaré : une absence
muette ferait tourner une instance sans ce qu'on croit lui avoir donné.

OÙ IL LE TIRE — le Secret Manager Scaleway du projet DE L'INSTANCE, par nom :
  OTO_SECRETS_REGION    région (ex. fr-par)
  OTO_SECRETS_PROJET    identifiant du projet Scaleway de l'instance
  OTO_SECRETS_CHEMIN    chemin des secrets du rôle (ex. /prod, /preprod) : chaque rôle
                        a les siens, dont sa propre `DATABASE_URL`
  $CREDENTIALS_DIRECTORY/scw   la clé secrète d'API qui lit ces secrets, passée par
                        `LoadCredential=scw:…` — jamais dans l'environnement, jamais
                        dans le `.env`, et lisible du seul service.
Le secret porte le NOM de la variable (`OTO_MCP_MASTER_KEY`…), la dernière version
activée fait foi.

CE QU'IL REFUSE
- une variable secrète déjà présente dans l'environnement : le `.env` ne porte que le
  non-secret, et un secret qui y traîne serait une seconde source qui divergerait ;
- un facultatif déclaré qui n'est pas un secret de l'inventaire, ou qui ne doit jamais
  entrer dans le serveur (`env_secrets.HORS_SERVEUR`) ;
- un mode du coffre incohérent (`env_secrets.refus_du_mode_coffre`).

UN REFUS PASSAGER NE SUFFIT PAS : chaque lecture est tentée jusqu'à 4 fois (pauses de 2, 4 et 8 s),
quel que soit le code reçu, réseau compris ; chaque échec est journalisé (code HTTP ou erreur
réseau, numéro de l'essai), le refus final vient après le 4e.

Il n'écrit jamais une valeur : le journal nomme les secrets tirés, pas leur contenu.

CE QU'IL DÉMARRE — une seule chose par appel, choisie par son PREMIER argument :
  (rien d'autre)       le serveur, `<arbre>/.venv/bin/oto-mcp [args…]` (`maintenance all`,
                       `migrer upgrade head`…) ;
  --script CHEMIN [args…]  un script de l'arbre, sous son Python : `<arbre>/.venv/bin/python
                       <arbre>/CHEMIN [args…]` (ex. `deploy/archive_tool_calls.py`, l'archive
                       du journal). Il reçoit le MÊME environnement, secrets compris : une
                       seule source de secrets, pas un `.env` de plus. Le chemin est relatif à
                       l'arbre, un fichier .py qui s'y trouve — rien n'en sort ;
  --noms               ne démarre rien : lit les secrets comme pour un démarrage puis
                       imprime, un par ligne et triés, les NOMS de l'environnement final —
                       jamais une valeur. C'est le contrôle d'un passage au lanceur : à
                       comparer, par noms, aux `/proc/<pid>/environ` du service qu'il remplace.
Ces trois formes ne se combinent pas : `--script` et `--noms` doivent venir en premier.

Notre production démarre par ce lanceur depuis la v1.398.0 : le `.env` de la box ne
porte plus aucun secret. Le passage est décrit dans docs/instance-cible.md (§Passer
notre box au lanceur). Toute commande qui a besoin des secrets (migration, maintenance,
script de reprise) passe donc par lui : docs/commands.md (§lanceur) et
docs/migrations-versionnees.md §5. Notre wrapper de production (secrets par nom sous
/prod) déclare `BG_LANCEUR=versionne` (#967, lot 5) ; l'ancien `deploy/start-encrypted.sh`
(`BG_LANCEUR=propage`) ne sert plus qu'au retour arrière et part au lot 5b.
"""
from __future__ import annotations

import base64
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ARBRE = Path(__file__).resolve().parent.parent
if str(ARBRE) not in sys.path:
    sys.path.insert(0, str(ARBRE))

from oto_mcp import env_secrets  # noqa: E402 — l'arbre d'abord, pour lire SON inventaire

API = ("https://api.scaleway.com/secret-manager/v1beta1/regions/{region}"
       "/secrets-by-path/versions/latest_enabled/access")
CONFIGURATION = ("OTO_SECRETS_REGION", "OTO_SECRETS_PROJET", "OTO_SECRETS_CHEMIN")
OPTIONNELS = "OTO_SECRETS_OPTIONNELS"
DELAI_S = 15
ESSAIS = 4
PAUSES_S = (2, 4, 8)  # entre deux essais : au pire 14 s de pauses par secret


class Refus(Exception):
    """Le lanceur refuse de démarrer le serveur ; le message nomme pourquoi."""


def a_tirer(env: dict) -> list[str]:
    """Les secrets à tirer pour cet environnement : requis, puis conditionnels dont la
    variable déclencheuse est posée (`env_secrets.REQUIS_SI`), puis facultatifs déclarés."""
    if OPTIONNELS not in env:
        raise Refus(f"{OPTIONNELS} n'est pas déclarée (vide si l'instance n'en porte aucun)")
    requis = list(env_secrets.secrets_requis(env))
    conditionnels = list(env_secrets.secrets_conditionnels(env))
    optionnels = env[OPTIONNELS].split()
    for nom in optionnels:
        if not env_secrets.est_secret(nom):
            raise Refus(f"{nom} (dans {OPTIONNELS}) n'est pas un secret de l'inventaire")
        if nom in env_secrets.HORS_SERVEUR:
            raise Refus(f"{nom} n'entre jamais dans l'environnement du serveur")
        if nom in env_secrets.secrets_requis() and not env_secrets.dispense(nom, env):
            raise Refus(f"{nom} est requis : il est toujours tiré, ne pas le déclarer")
        if nom in env_secrets.REQUIS_SI:
            raise Refus(f"{nom} est tiré dès que {env_secrets.REQUIS_SI[nom]} est posée : "
                        "ne pas le déclarer")
    if len(set(optionnels)) != len(optionnels):
        raise Refus(f"{OPTIONNELS} nomme deux fois le même secret")
    mode = env_secrets.refus_du_mode_coffre(env, optionnels)
    if mode:
        raise Refus(mode)
    return requis + conditionnels + optionnels


def verifier_sans_secret(env: dict, noms: list[str], serveur: bool = True) -> None:
    """Aucun secret ne doit arriver par l'environnement (le `.env`) — sauf, pour une
    commande et jamais pour le serveur, ceux du fichier des migrations
    (`env_secrets.DU_FICHIER_DES_MIGRATIONS`)."""
    admis = set() if serveur else env_secrets.DU_FICHIER_DES_MIGRATIONS
    deja = sorted(n for n in env
                  if (env_secrets.est_secret(n) or n in noms) and n not in admis)
    if deja:
        raise Refus("secret(s) déjà dans l'environnement — le .env ne porte que le "
                    "non-secret : " + ", ".join(deja))


def configuration(env: dict) -> tuple[str, str, str]:
    manque = [n for n in CONFIGURATION if not env.get(n, "").strip()]
    if manque:
        raise Refus("configuration du lanceur absente : " + ", ".join(manque))
    region, projet, chemin = (env[n].strip() for n in CONFIGURATION)
    if not chemin.startswith("/"):
        raise Refus(f"OTO_SECRETS_CHEMIN doit être absolu (reçu {chemin!r})")
    return region, projet, chemin


def jeton(env: dict) -> str:
    dossier = env.get("CREDENTIALS_DIRECTORY", "")
    if not dossier:
        raise Refus("aucune clé d'API : l'unité doit passer LoadCredential=scw:<fichier>")
    try:
        valeur = (Path(dossier) / "scw").read_text(encoding="utf-8").strip()
    except OSError as erreur:
        raise Refus(f"clé d'API illisible ({erreur})") from erreur
    if not valeur:
        raise Refus("clé d'API vide")
    return valeur


def _lire(nom: str, region: str, projet: str, chemin: str, cle: str, ouvrir) -> bytes:
    """Une tentative de lecture : le corps de la réponse, ou l'échec (HTTP, réseau) levé tel quel."""
    requete = urllib.request.Request(
        API.format(region=urllib.parse.quote(region, safe="")) + "?"
        + urllib.parse.urlencode({"project_id": projet, "secret_name": nom,
                                  "secret_path": chemin}),
        headers={"X-Auth-Token": cle})
    with ouvrir(requete, timeout=DELAI_S) as reponse:
        return reponse.read()


def tirer(nom: str, region: str, projet: str, chemin: str, cle: str,
          ouvrir=urllib.request.urlopen, pause=None) -> str:
    """Lit un secret, jusqu'à `ESSAIS` fois (pauses `PAUSES_S`), quel que soit le code reçu,
    réseau compris : un refus passager de l'API ne doit pas empêcher un démarrage. Chaque échec
    est journalisé (code HTTP ou erreur réseau, numéro de l'essai), jamais une valeur."""
    dormir = pause or time.sleep
    for essai in range(1, ESSAIS + 1):
        try:
            brut = _lire(nom, region, projet, chemin, cle, ouvrir)
            break
        except urllib.error.HTTPError as erreur:
            cause = f"HTTP {erreur.code}"
            final = Refus(f"{nom} introuvable dans {chemin} ({cause}) après {ESSAIS} essais")
        except (urllib.error.URLError, OSError) as erreur:
            cause = f"erreur réseau {type(erreur).__name__}: {erreur}"
            final = Refus(f"{nom} : lecture impossible ({cause}) après {ESSAIS} essais")
        print(f"lanceur : {nom} : {cause} — essai {essai} sur {ESSAIS}", file=sys.stderr)
        if essai == ESSAIS:
            raise final
        dormir(PAUSES_S[essai - 1])
    try:
        donnee = json.loads(brut.decode("utf-8"))["data"]
        valeur = base64.b64decode(donnee).decode("utf-8").rstrip("\r\n")
    except (ValueError, KeyError, TypeError) as erreur:
        raise Refus(f"{nom} : lecture impossible ({type(erreur).__name__}: {erreur})") from erreur
    if not valeur:
        raise Refus(f"{nom} est vide dans {chemin}")
    return valeur


def preparer(env: dict, ouvrir=urllib.request.urlopen, pause=None,
             serveur: bool = True) -> tuple[dict, list[str]]:
    """L'environnement du serveur (ou d'une commande, `serveur=False`), secrets compris, et
    la liste de ce qui a été tiré."""
    noms = a_tirer(env)
    verifier_sans_secret(env, noms, serveur)
    region, projet, chemin = configuration(env)
    cle = jeton(env)
    complet = dict(env)
    for nom in noms:
        complet[nom] = tirer(nom, region, projet, chemin, cle, ouvrir, pause)
    return complet, noms


def cible(arguments: list[str]) -> list[str] | None:
    """La commande que le lanceur exécute : le serveur, ou un script de l'arbre.

    Rend None pour `--noms` (rien à exécuter). Lève `Refus` sur une forme invalide.
    """
    if arguments[:1] == ["--noms"]:
        if arguments[1:]:
            raise Refus("--noms ne prend aucun autre argument")
        return None
    if arguments[:1] == ["--script"]:
        if len(arguments) < 2:
            raise Refus("--script attend le chemin du script, relatif à l'arbre")
        relatif = Path(arguments[1])
        chemin = (ARBRE / relatif).resolve()
        if relatif.is_absolute() or ARBRE not in chemin.parents or chemin.suffix != ".py":
            raise Refus(f"--script : {arguments[1]!r} n'est pas un fichier .py de l'arbre")
        if not chemin.is_file():
            raise Refus(f"--script : {arguments[1]} n'existe pas dans l'arbre")
        return [str(ARBRE / ".venv" / "bin" / "python"), str(chemin), *arguments[2:]]
    return [str(ARBRE / ".venv" / "bin" / "oto-mcp"), *arguments]


def main(argv: list[str]) -> int:
    try:
        commande = cible(argv[1:])
        # Sans argument, le lanceur démarre le serveur (`oto-mcp`).
        env, noms = preparer(dict(os.environ), serveur=not argv[1:])
    except Refus as refus:
        print(f"lanceur : REFUS — {refus}", file=sys.stderr)
        return 1
    if commande is None:
        print("\n".join(sorted(env)))
        return 0
    print(f"lanceur : {len(noms)} secret(s) tiré(s) de {env['OTO_SECRETS_CHEMIN']} : "
          + " ".join(noms), file=sys.stderr)
    os.execve(commande[0], commande, env)
    return 1  # execve ne rend pas la main


if __name__ == "__main__":
    sys.exit(main(sys.argv))
