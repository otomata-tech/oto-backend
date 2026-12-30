"""L'application Logto tierce d'un assistant, créée par l'exploitant
(`oto-mcp maintenance assistant-logto`) : création, droits, relecture.

Deux sortes :
- un assistant de l'inscription dynamique (`inscription_dynamique.ASSISTANTS`) : une
  application publique par instance, dont l'identifiant se pose dans la variable de
  l'assistant ;
- **Gemini**, qui ne s'inscrit pas lui-même : il affiche une adresse de retour propre à la
  personne et lui demande un identifiant et un secret. Une application confidentielle par
  personne, créée ici ; jamais par la route.

Une application tierce demande l'accord de la personne, pour les seuls droits déclarés
(`DROITS`). `isThirdParty` et `type` ne se changent plus après la création : une
application qui ne convient pas se remplace. **Rien ici ne modifie ni ne supprime une
application existante** ; toute réponse en erreur de Logto lève.
"""
from __future__ import annotations

import os
import pathlib
import re
from dataclasses import dataclass

from . import annuaire, inscription_dynamique

_TIMEOUT = 15

#: Les types d'une application publique ; le premier est le défaut de la commande.
TYPES_PUBLICS = ("Native", "SPA")
_CONFIDENTIEL = "Traditional"

#: Les droits d'identité que la personne accorde ; `openid` et `offline_access` sont
#: toujours admis par Logto.
DROITS = ("email", "profile")

#: Le préfixe des applications qu'une version antérieure créait à l'inscription.
_PREFIXE_ANTERIEUR = "DCR · "

#: Le rappel de Gemini : ce préfixe, puis UN segment borné, rien d'autre.
_RAPPEL_GEMINI = re.compile(
    r"https://oauth-redirect\.googleusercontent\.com/r/user_bound_custom-mcp-[A-Za-z0-9_-]{1,200}")


class ApplicationIncomplete(RuntimeError):
    """Une application créée ou trouvée qui ne porte pas ce qu'elle doit : son identifiant
    ne se pose pas."""


@dataclass(frozen=True)
class Attendue:
    """L'application qu'il faut à l'assistant."""
    nom: str
    retour: str
    type: str

    @property
    def confidentielle(self) -> bool:
        return self.type == _CONFIDENTIEL

    @property
    def renouvellement_systematique(self) -> bool:
        return self.type == "SPA"

    def corps(self) -> dict:
        """Le corps de `POST /api/applications`."""
        corps = {
            "name": self.nom, "type": self.type, "isThirdParty": True,
            "description": "Assistant MCP (oto-mcp maintenance assistant-logto)",
            "oidcClientMetadata": {"redirectUris": [self.retour],
                                   "postLogoutRedirectUris": []},
        }
        if self.renouvellement_systematique:
            corps["customClientMetadata"] = {"alwaysIssueRefreshToken": True}
        return corps


def attendue_pour(assistant: inscription_dynamique.Assistant, type_: str) -> Attendue:
    if type_ not in TYPES_PUBLICS:
        raise ValueError(f"type {type_!r} : {' ou '.join(TYPES_PUBLICS)} attendu")
    return Attendue(assistant.nom, assistant.retour, type_)


def attendue_pour_gemini(retour: str) -> Attendue:
    if not _RAPPEL_GEMINI.fullmatch(retour):
        raise ValueError("l'adresse de retour n'est pas celle qu'affiche Gemini")
    return Attendue("Gemini", retour, _CONFIDENTIEL)


# ── L'API de gestion ─────────────────────────────────────────────────────────

def _url(chemin: str) -> str:
    return f"{annuaire._logto_base()}/api/applications{chemin}"


def _entetes() -> dict:
    return {"Authorization": f"Bearer {annuaire._mgmt_token()}",
            "User-Agent": annuaire._UA, "Content-Type": "application/json"}


def _lire(chemin: str, **params):
    import requests
    r = requests.get(_url(chemin), params=params, headers=_entetes(), timeout=_TIMEOUT)
    r.raise_for_status()
    return r.json()


def _ecrire(chemin: str, corps: dict):
    import requests
    r = requests.post(_url(chemin), json=corps, headers=_entetes(), timeout=_TIMEOUT)
    r.raise_for_status()
    return r


def applications() -> list[dict]:
    """Toutes les applications de l'annuaire, tierces ou non. Ne fait que lire."""
    tout: list[dict] = []
    page = 1
    while True:
        lot = _lire("", page=page, page_size=100)
        tout.extend(lot)
        if len(lot) < 100:
            return tout
        page += 1


# ── Création et relecture ────────────────────────────────────────────────────

def ecarts(attendue: Attendue, application: dict, droits: dict) -> list[str]:
    """Ce qui manque ou dépasse, en clair ; vide pour une application complète."""
    trouves = []
    if application["isThirdParty"] is not True:
        trouves.append("pas tierce")
    if application["type"] != attendue.type:
        trouves.append(f"type {application['type']} au lieu de {attendue.type}")
    if application["name"] != attendue.nom:
        trouves.append(f"nom autre que « {attendue.nom} »")
    if application["oidcClientMetadata"]["redirectUris"] != [attendue.retour]:
        trouves.append("adresses de retour autres que celle de l'assistant")
    if (attendue.renouvellement_systematique
            and application["customClientMetadata"].get("alwaysIssueRefreshToken") is not True):
        trouves.append("sans alwaysIssueRefreshToken")
    if sorted(droits["userScopes"]) != list(DROITS):
        trouves.append(f"droits {sorted(droits['userScopes'])} au lieu de {list(DROITS)}")
    if (droits["organizationScopes"] or droits["resourceScopes"]
            or droits["organizationResourceScopes"]):
        trouves.append("droits d'organisation ou de ressource en trop")
    return trouves


def _incomplete(id_: str, cause) -> ApplicationIncomplete:
    return ApplicationIncomplete(
        f"application {id_} INCOMPLÈTE ({cause}) : ne pas poser cet identifiant ; la retirer "
        "à la main dans la console Logto, puis rejouer")


def _relire(attendue: Attendue, id_: str) -> None:
    trouves = ecarts(attendue, _lire(f"/{id_}"), _lire(f"/{id_}/user-consent-scopes"))
    if trouves:
        raise _incomplete(id_, " ; ".join(trouves))


def a_signaler(attendue: Attendue, existantes: list[dict]) -> list[dict]:
    """Les applications non tierces à l'adresse de l'assistant, ou créées par une version
    antérieure (`_PREFIXE_ANTERIEUR`) : à signaler, jamais modifiées."""
    return [a for a in existantes if not a["isThirdParty"]
            and (attendue.retour in a["oidcClientMetadata"]["redirectUris"]
                 or a["name"].startswith(_PREFIXE_ANTERIEUR))]


def en_place(attendue: Attendue, existantes: list[dict]) -> str | None:
    """L'identifiant de l'application tierce de ce type qui porte déjà l'adresse de
    l'assistant, relue complète ; None sans aucune. Ne fait que lire."""
    ids = [a["id"] for a in existantes
           if a["isThirdParty"] and a["type"] == attendue.type
           and attendue.retour in a["oidcClientMetadata"]["redirectUris"]]
    if len(ids) > 1:
        raise ApplicationIncomplete(
            f"{len(ids)} applications tierces {attendue.type} pour {attendue.nom} : "
            f"{', '.join(ids)}")
    if not ids:
        return None
    _relire(attendue, ids[0])
    return ids[0]


def creer(attendue: Attendue) -> str:
    """Crée l'application, déclare ses droits, relit l'ensemble. Une étape en échec nomme
    l'application laissée incomplète."""
    id_ = _ecrire("", attendue.corps()).json()["id"]
    try:
        _ecrire(f"/{id_}/user-consent-scopes", {"userScopes": list(DROITS)})
        _relire(attendue, id_)
    except ApplicationIncomplete:
        raise
    except Exception as e:
        raise _incomplete(id_, f"{type(e).__name__}: {e}") from e
    return id_


# ── Le secret d'une application confidentielle ───────────────────────────────

def verifier_destination(chemin: pathlib.Path) -> None:
    """Contrôlée AVANT la création : un fichier neuf, dans un dossier qui existe."""
    if not chemin.parent.is_dir():
        raise ValueError(f"{chemin.parent} n'est pas un dossier")
    if chemin.exists() or chemin.is_symlink():
        raise ValueError(f"{chemin} existe déjà : donner un fichier neuf")


def ecrire_le_secret(id_: str, chemin: pathlib.Path) -> None:
    """Lit le secret chez Logto (qui ne le rend pas à la création) et l'écrit dans un
    fichier NEUF, en 600 dès son ouverture. Jamais rendu, affiché ni journalisé."""
    secrets = _lire(f"/{id_}/secrets")
    if not secrets or not secrets[0].get("value"):
        raise ApplicationIncomplete(f"application {id_} : Logto n'a aucun secret pour elle")
    fd = os.open(chemin, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(secrets[0]["value"] + "\n")
