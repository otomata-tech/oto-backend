"""La destination d'une carte : où partent les secrets qu'elle garde.

Un secret rangé au coffre vaut pour la destination de la carte au moment où il a été saisi.
Les champs qui la choisissent le disent à leur déclaration (`CredentialField.destination`) :
une adresse, comparée par son origine (schéma, hôte, port), un sous-domaine, ou un réglage
(région, mode de connexion, étapes de session). Même règle que celle d'une application de
Custom API envers ses clés (`connectors/api_apps.destination`).

La reprise d'un secret par une saisie partielle (#448) ne vaut donc qu'à destination
inchangée (`credentials_store.merge_with_existing`) : `sans_reprise` écarte de l'existant ce
qui ne suit pas, et dit quoi saisir à nouveau.
"""
from __future__ import annotations

import json

from .. import egress, egress_transport, providers
from . import adresse_de_carte

#: Les secrets que personne ne saisit : la connexion au service les pose.
_POSES_PAR_LA_CONNEXION = {("api", "refresh_token")}


def _identite(field, valeur) -> object:
    """Ce qui, dans `valeur`, désigne la destination ; deux valeurs d'une même destination
    rendent la même chose. Une adresse illisible se compare telle quelle."""
    from ..credentials_store import clean_field_value
    texte = str(clean_field_value(field, valeur) or "").strip()
    if not texte:
        return ""
    if field.destination == "url":
        try:
            return egress_transport.origine(adresse_de_carte.retirer(texte))
        except egress.EgressRefused:
            return texte
    if field.destination == "host" or field.choices:
        return texte.lower()
    if texte.startswith("{"):
        try:
            return json.dumps(json.loads(texte), sort_keys=True)
        except ValueError:
            return texte
    return texte


def champs_changes(connector: str, avant: dict, apres: dict) -> list:
    """Les champs de destination dont la valeur ne désigne plus la même, parmi ceux que le
    mode d'`apres` rend pertinents."""
    c = providers.REGISTRY.get(connector)
    if c is None:
        return []
    return [f for f in c.fields_for(apres) if f.destination
            and _identite(f, avant.get(f.name)) != _identite(f, apres.get(f.name))]


def sans_reprise(connector: str, saisie: dict, avant: dict) -> tuple[dict, str]:
    """`(avant, refus)` pour compléter `saisie` : l'existant inchangé et un refus vide à
    destination inchangée. Sinon l'existant SANS ses secrets, et le refus à opposer quand
    un secret requis, que la saisie n'apporte pas, y était gardé. Un secret facultatif (le
    jeton qu'une connexion au service a posé) n'est pas repris non plus, sans refus : l'état
    de la carte dit alors de se reconnecter."""
    c = providers.REGISTRY.get(connector)
    apres = {**avant, **saisie}
    changes = champs_changes(connector, avant, apres)
    if not changes:
        return avant, ""
    secrets = {f.name for f in c.secret_fields if f.secret}
    a_ressaisir = [f for f in c.fields_for(apres)
                   if f.secret and f.required and f.name not in saisie and avant.get(f.name)]
    reste = {k: v for k, v in avant.items() if k not in secrets}
    return reste, _refus(connector, changes, a_ressaisir) if a_ressaisir else ""


def _refus(connector: str, changes: list, a_ressaisir: list) -> str:
    def noms(champs):
        return ", ".join(f"« {f.label or f.name} »" for f in champs)
    a_saisir = [f for f in a_ressaisir if (connector, f.name) not in _POSES_PAR_LA_CONNEXION]
    geste = (f"Saisir aussi {noms(a_saisir)}, puis enregistrer." if a_saisir
             else "Se connecter à nouveau au service depuis la carte (« Connecter »).")
    return (f"Nouvelle destination ({noms(changes)}) : ce qui est déjà enregistré vaut pour "
            f"la précédente et n'est pas repris. {geste} Rien n'a été enregistré.")
