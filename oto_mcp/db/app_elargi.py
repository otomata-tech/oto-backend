"""Une écriture du manifeste ÉLARGIT-elle ce que l'app ouvre ? (`apps.ecrire_sous_verrou`,
`docs/apps.md` § Partager prête les données)

Jugé sur les manifestes normalisés (`capabilities/apps_manifeste.forme`), tableau par
tableau, par son NUMÉRO : renommer un alias n'ouvre rien. Dans le doute, oui — le prêt
attend alors que sa personne l'approuve ; l'inverse montrerait ce qu'elle n'a pas vu."""
from __future__ import annotations

from typing import Any, Optional

# Ce qui ne dit rien des tableaux : l'affichage, et ce qui s'exécute avec les droits du
# lecteur. Toute autre clé qui change (les rôles, une clé à venir) compte.
_SANS_EFFET = frozenset({"title", "height", "agents", "recipes", "files", "me"})


def _ajoute(avant: Any, apres: Any) -> bool:
    """`apres` ouvre-t-il quelque chose qu'`avant` n'ouvrait pas ? (`set`, `add`, `remove`…)"""
    if not apres or apres == avant:
        return False
    if isinstance(apres, dict) and isinstance(avant, dict):
        return any(k not in avant or _ajoute(avant[k], v) for k, v in apres.items())
    if isinstance(apres, list) and isinstance(avant, list):
        return any(v not in avant for v in apres)
    return True


def _couvre(avant: dict, apres: dict) -> bool:
    """La déclaration `avant` d'un tableau ouvrait-elle déjà tout ce que dit `apres` ?
    Sans liste de champs, un tableau ne se prête pas : en recevoir une l'ouvre."""
    a, b = avant.get("fields"), apres.get("fields")
    if (a is None) != (b is None) or (b is not None and any(c not in a for c in b)):
        return False
    return not any(_ajoute(avant.get(k), v) for k, v in apres.items()
                   if k not in ("table", "fields"))


def _des_roles(roles: Any, ouverts: set[str]) -> dict:
    """Les rôles, sans ce qu'ils disent d'un tableau que l'app n'ouvre plus."""
    return {nom: {**r, "tables": {a: t for a, t in (r.get("tables") or {}).items()
                                  if a in ouverts}}
            for nom, r in (roles or {}).items()}


def elargit(avant: Optional[dict], apres: Optional[dict]) -> bool:
    avant, apres = avant or {}, apres or {}
    anciens = [t for t in (avant.get("tables") or {}).values() if isinstance(t, dict)]
    for t in (apres.get("tables") or {}).values():
        if isinstance(t, dict) and not any(
                str(o.get("table")) == str(t.get("table")) and _couvre(o, t) for o in anciens):
            return True
    ouverts = set(apres.get("tables") or {})
    return any(_des_roles(avant.get(k), ouverts) != _des_roles(apres.get(k), ouverts)
               if k == "roles" else avant.get(k) != apres.get(k)
               for k in (set(avant) | set(apres)) - _SANS_EFFET - {"tables"})
