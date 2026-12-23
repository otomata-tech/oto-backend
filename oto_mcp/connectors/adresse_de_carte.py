"""Les identifiants placés dans l'adresse d'une carte (`compte:mot de passe@hôte`).

Un champ d'adresse n'est pas déclaré secret (`CredentialField.secret`) : une lecture le
rend tel quel. Les identifiants qu'il porte, eux, le sont. Trois règles, une seule
définition :

- **`masquer` / `masquer_champs`** : aucune lecture ne les rend, à personne. Le reste de
  l'adresse reste lisible, `***@` dit qu'il y en a ;
- **`retirer_champs` / `ligne_exportee`** : ce qui SORT de l'org (définition exportée,
  export d'un périmètre) ne les porte pas du tout, masque compris ;
- **`reprendre`** : reposer l'adresse masquée garde ceux du même champ, tant que schéma,
  hôte et port sont inchangés. Le masque ne s'enregistre jamais : `***@` sans rien à
  reprendre est refusé ;
- **`pose_par_une_personne`** : seule une personne en session au tableau de bord en pose de
  nouveaux ; un jeton d'API, un agent ou une machine n'en ajoute ni n'en change.
"""
from __future__ import annotations

import json
import re
from typing import Any, Callable, Optional
from urllib.parse import unquote

from .. import egress, egress_transport, garde_admin, geste, providers

MASQUE = egress_transport.MASQUE
#: Les colonnes en clair d'une table qui portent des champs de carte.
_COLONNES_EN_CLAIR = {"api_apps": "connection", "connector_credentials": "meta"}
_SCHEMA = re.compile(r"\s*(?:[A-Za-z][A-Za-z0-9+.\-]*:/{2,}|//)?")
_AVEC_SCHEMA = re.compile(r"\s*[A-Za-z][A-Za-z0-9+.\-]*:/{2,}")


def _couper(adresse: str) -> Optional[tuple[str, str, str]]:
    """`(schéma, identifiants, reste)`, ou None sans identifiants. Un mot de passe qui
    contient `/`, `?` ou `#` coupe l'adresse avant son `@` : reconnu à ce qui se lirait
    alors comme un port."""
    debut = _SCHEMA.match(adresse).end()
    reste = adresse[debut:]
    autorite = re.split(r"[/?#]", reste, maxsplit=1)[0]
    if "@" in autorite:
        fin = autorite.rindex("@")
    else:
        port = autorite.rpartition(":")[2] if ":" in autorite else ""
        if "@" not in reste or not port or port.isdigit() or port.endswith("]"):
            return None
        fin = reste.rindex("@")
    return adresse[:debut], reste[:fin], reste[fin + 1:]


def porte_des_identifiants(adresse: Any) -> bool:
    return isinstance(adresse, str) and _couper(adresse) is not None


def masquer(adresse: str) -> str:
    """L'adresse, ses identifiants remplacés par `***` ; inchangée sans identifiants."""
    coupe = _couper(adresse)
    return adresse if coupe is None else f"{coupe[0]}{MASQUE}@{coupe[2]}"


def retirer(adresse: str) -> str:
    """L'adresse sans ses identifiants, ni leur masque."""
    coupe = _couper(adresse)
    return adresse if coupe is None else coupe[0] + coupe[2]


def _adresses(connector: str, fields: dict) -> list[str]:
    """Les champs de `fields` qui portent une adresse, par leur nom ou par leur valeur
    (`schéma://…`), sauf ceux déclarés secrets : aucune lecture ne rend ceux-là."""
    c = providers.REGISTRY.get(connector)
    secrets = {f.name for f in (c.secret_fields if c is not None else ()) if f.secret}
    return [n for n, v in fields.items() if n not in secrets and isinstance(v, str)
            and ("url" in n or "host" in n or _AVEC_SCHEMA.match(v))]


def masquer_champs(connector: str, fields: dict) -> dict:
    """`fields` pour une lecture : les identifiants de chaque adresse masqués."""
    return {**fields, **{n: masquer(fields[n]) for n in _adresses(connector, fields)}}


def retirer_champs(connector: str, fields: dict) -> dict:
    """`fields` pour ce qui sort de l'org, ou se copie d'une carte à une autre."""
    return {**fields, **{n: retirer(fields[n]) for n in _adresses(connector, fields)}}


def masquer_meta(meta: dict, rendre: Callable[[str], str] = masquer) -> dict:
    """La `base_url` rangée dans `meta`, rendue comme un champ."""
    url = meta.get("base_url")
    return {**meta, "base_url": rendre(url)} if isinstance(url, str) else meta


def ligne_exportee(table: str, ligne: str) -> str:
    """Une ligne de table en JSON, telle qu'un export l'écrit : les adresses que ses
    colonnes en clair portent y sont sans identifiants."""
    colonne = _COLONNES_EN_CLAIR.get(table)
    if colonne is None or "@" not in ligne:
        return ligne
    lue = json.loads(ligne)
    avant = lue.get(colonne) or {}
    apres = (retirer_champs("api", avant) if table == "api_apps"
             else masquer_meta(avant, retirer))
    if apres == avant:
        return ligne
    return json.dumps({**lue, colonne: apres}, ensure_ascii=False)


def pose_par_une_personne() -> bool:
    """La requête en cours est celle d'une personne en session au tableau de bord. Faux
    pour un jeton d'API, un travail hébergé, une machine, un appel d'outil MCP (même sous
    la connexion de la personne : c'est l'agent qui remplit les champs), et hors requête."""
    porteur, courant = garde_admin.courant(), geste.courant()
    return (porteur is not None and porteur.nature == garde_admin.SESSION
            and courant is not None and courant.source == geste.CONSOLE)


def a_reprendre(connector: str, fields: dict) -> bool:
    """`fields` porte-t-il des identifiants dans une adresse ? Le coffre doit alors être
    relu (`reprendre`)."""
    return any(porte_des_identifiants(fields[n]) for n in _adresses(connector, fields))


def reprendre(connector: str, donnes: dict, avant: dict) -> dict:
    """`donnes` (une saisie), les identifiants masqués remplacés par ceux d'`avant` (la
    carte en place). Lève `CredentialFieldsInvalid` : `***` sans rien à reprendre, ou des
    identifiants nouveaux que ne pose pas une personne. Le refus ne cite pas l'adresse."""
    out = dict(donnes)
    for nom in _adresses(connector, donnes):
        coupe = _couper(donnes[nom])
        ancienne = str((avant or {}).get(nom) or "")
        if coupe is None or donnes[nom] == ancienne:
            continue
        if coupe[1] == MASQUE:
            out[nom] = _reposer(nom, coupe, _couper(ancienne))
        elif MASQUE in re.split("[:@]", unquote(coupe[1])):
            raise _a_saisir(nom)
        elif not pose_par_une_personne():
            raise _refus(f"`{nom}` porte des identifiants devant l'hôte : seule une "
                         "personne connectée au tableau de bord peut en poser. Les "
                         "retirer de l'adresse, ou lui demander de remplir la carte.")
    return out


def _reposer(nom: str, coupe: tuple, ancienne: Optional[tuple]) -> str:
    if ancienne is not None:
        try:
            if egress_transport.origine(coupe[0] + coupe[2]) == \
                    egress_transport.origine(ancienne[0] + ancienne[2]):
                return f"{coupe[0]}{ancienne[1]}@{coupe[2]}"
        except egress.EgressRefused:
            raise _refus(f"`{nom}` est une adresse illisible.") from None
    raise _a_saisir(nom)


def _a_saisir(nom: str) -> Exception:
    return _refus(f"`{nom}` porte `{MASQUE}` à la place de ses identifiants, et la carte "
                  "n'en garde pas pour cette origine (schéma, hôte et port) : les saisir à "
                  "nouveau, ou les retirer. Rien n'a été enregistré.")


def _refus(message: str) -> Exception:
    from ..credentials_store import CredentialFieldsInvalid
    return CredentialFieldsInvalid("invalid_field_value", message)


def avis_de_pose(connector: str, fields: dict) -> dict[str, str]:
    """`{"notice": …}` à joindre à la réponse d'une pose, quand une partie de l'adresse
    enregistrée ne servira pas ; `{}` sinon."""
    if connector == "api" and (fields.get("auth_mode") or "").strip().lower() == "basic" \
            and porte_des_identifiants(fields.get("base_url")):
        return {"notice": (
            "The identifiers in `base_url` are not used in `basic` mode: `username` and "
            "`password` are the ones sent.")}
    return {}
