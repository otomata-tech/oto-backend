"""Une adresse de carte n'est pas la place d'un secret que la carte sait garder.

Un champ d'adresse n'est pas déclaré secret : une lecture le rend tel quel. À la POSE d'une
adresse, ce module refuse ce qui a manifestement sa place dans un champ secret, ou qu'aucun
appel n'accepterait, et dit où le mettre :

- **un paramètre de secret** (nom connu, ou valeur à préfixe de clé reconnu, ou JWT) dans
  une adresse à laquelle le chemin de chaque appel est ajouté : il n'y sert pas ;
- le même, seul, dans une adresse appelée telle quelle (serveur MCP, route de
  documentation) que le mode `query` sait porter ;
- **des identifiants devant l'hôte** (`compte:mot de passe@hôte`) là où l'appel les refuse.

Ce qui reste admis, parce que l'adresse est alors la seule façon de joindre le service : un
jeton dans le CHEMIN, plusieurs secrets en paramètres d'une adresse appelée telle quelle, un
paramètre en plus d'une clé déjà portée par la carte, les identifiants là où ils servent.

Une adresse déjà enregistrée se repose sans ce refus tant qu'elle ne porte rien de nouveau.
Le refus ne cite ni l'adresse, ni un nom, ni une valeur.
"""
from __future__ import annotations

import re
from typing import Optional
from urllib.parse import parse_qsl, urlsplit

from .. import providers
from . import adresse_de_carte, api_session

#: Les noms de paramètre qui disent un secret, sans casse ni `-` `_` `.`.
_NOMS = frozenset({
    "apikey", "apisecret", "apitoken", "accesstoken", "authtoken", "privatetoken",
    "token", "secret", "secretkey", "clientsecret", "password", "passwd", "pwd",
})
#: Les clés à préfixe connu et les JWT : les mêmes formes qu'oto-core
#: (`packages/plateforme/cli/secret-shapes.mjs`).
_FORME = re.compile(
    r"(?:^|[^A-Za-z0-9])(?:(?:[sr]k_(?:live|test)_|sb_secret_|gh[pousr]_|github_pat_|glpat-"
    r"|npm_|xox[abposr]-|sk-)[A-Za-z0-9_\-]{20,}|A[KS]IA[0-9A-Z]{16}|AIza[0-9A-Za-z_\-]{35}"
    r"|SG\.[\w\-]{16,}\.[\w\-]{16,})"
    r"|(?:^|[^\w\-])eyJ[\w\-]{8,}\.[\w\-]{8,}\.[\w\-]*")
#: Des champs qui portent une adresse (ou un bout d'adresse) sans être une destination.
_AUTRES_CHAMPS = {"api": ("doc_path",)}


def _champs(connector: str) -> list[str]:
    c = providers.REGISTRY.get(connector)
    if c is None:
        return []
    return [f.name for f in c.secret_fields
            if not f.secret and (f.destination == "url"
                                 or f.name in _AUTRES_CHAMPS.get(connector, ()))]


def _parametres(adresse: str) -> list[tuple[str, str]]:
    """Les paramètres de l'adresse qui portent manifestement un secret."""
    try:
        requete = urlsplit(adresse_de_carte.retirer(adresse.strip())).query
    except ValueError:
        return []
    return [(nom, valeur) for nom, valeur in parse_qsl(requete)
            if not valeur.startswith(("{", "<"))
            and (re.sub(r"[-_.]", "", nom.lower()) in _NOMS or _FORME.search(valeur))]


def _secrets(adresse: str) -> set:
    """Ce qui, dans l'adresse, est secret : de quoi dire si une repose en apporte un neuf."""
    out = {("parametre", nom, valeur) for nom, valeur in _parametres(adresse)}
    coupe = adresse_de_carte._couper(adresse.strip())
    if coupe is not None:
        out.add(("identifiants", coupe[1]))
    return out


def a_examiner(connector: str, saisie: dict) -> bool:
    """`saisie` porte-t-elle un secret dans une adresse ? La carte en place doit alors être
    relue (`refus`)."""
    return any(_secrets(str(saisie.get(n) or "")) for n in _champs(connector))


def refus(connector: str, saisie: dict, avant: dict) -> str:
    """Le refus à opposer à `saisie` posée par-dessus `avant` (la carte en place, ou vide),
    ou une chaîne vide."""
    carte = {**avant, **saisie}
    for nom in _champs(connector):
        adresse = str(saisie.get(nom) or "")
        neufs = _secrets(adresse) - _secrets(str(avant.get(nom) or ""))
        if not neufs:
            continue
        champ = next(f for f in providers.REGISTRY[connector].secret_fields if f.name == nom)
        raison = None
        if any(s[0] == "identifiants" for s in neufs):
            raison = _refus_des_identifiants(connector, carte, nom)
        if raison is None and any(s[0] == "parametre" for s in neufs):
            raison = _refus_du_parametre(connector, carte, nom, _parametres(adresse))
        if raison is not None:
            return f"{champ.label or nom} : {raison} Rien n'a été enregistré."
    return ""


def _mode(carte: dict) -> str:
    return str(carte.get("auth_mode") or "").strip().lower()


def _refus_des_identifiants(connector: str, carte: dict, nom: str) -> Optional[str]:
    """Refus des identifiants devant l'hôte, là où aucun appel ne les accepte."""
    if connector == "n8n":
        return None
    if connector == "api":
        if not _mode(carte) or api_session._identifiers_allowed(carte, nom):
            return None
        return (f"le mode `{_mode(carte)}` n'accepte pas d'identifiants devant l'hôte. Les "
                "retirer de l'adresse, ou passer en mode `basic` et les saisir dans "
                "« Username » et « Password ».")
    return ("l'adresse porte des identifiants devant l'hôte (`…@`), que ce connecteur "
            "n'accepte pas. Les retirer : la clé ou le mot de passe se saisit dans son "
            "propre champ de la carte.")


def _refus_du_parametre(connector: str, carte: dict, nom: str,
                        parametres: list) -> Optional[str]:
    """Refus d'un paramètre de secret, là où la carte a un champ qui le porte."""
    if connector != "api":
        return ("l'adresse porte un secret en paramètre (`?…=`). Le retirer : la clé se "
                "saisit dans son champ secret de la carte, et le chemin de chaque appel "
                "s'ajoute à cette adresse.")
    mcp = str(carte.get("protocol") or "").strip().lower() == "mcp"
    if nom == "base_url" and not mcp:
        return ("l'adresse porte un secret en paramètre (`?…=`), qui ne serait pas transmis "
                "tel quel : le chemin de chaque appel s'ajoute à cette adresse. Le retirer, "
                "choisir le mode `query`, saisir la clé dans « Token / API key » et le nom "
                "du paramètre dans « Param name ».")
    mode = _mode(carte)
    deja_porte = mode == "query" and carte.get("query_param") == parametres[0][0]
    if len(parametres) != 1 or not (mode == "none" or deja_porte):
        return None
    return ("l'adresse porte un secret en paramètre (`?…=`). Le retirer, choisir le mode "
            "`query`, saisir la clé dans « Token / API key » et le nom du paramètre dans "
            "« Param name » : elle y est gardée chiffrée et jamais réaffichée.")
