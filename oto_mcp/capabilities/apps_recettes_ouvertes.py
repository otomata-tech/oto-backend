"""Pour quelles organisations une app lance-t-elle une recette sur CETTE instance ?

`OTO_APPS_RECIPES`, FERMÉ par défaut (`docs/apps.md` § Lancer une recette) : l'hôte doit
savoir afficher ce que l'accord montre (outils, publieur, envois) avant l'ouverture.

- absente, vide ou un non (`0`, `off`…) : fermé ;
- `all` : ouvert à toute l'instance ;
- `42,57` : ouvert à ces organisations, celles où vivent les apps (`org_de_l_app`).

`1` seul ne se devine pas (un oui, ou l'organisation n° 1 ?) : illisible. **Une valeur
illisible, même en partie, ferme pour TOUS**, avec une erreur au journal du serveur — elle
ne lève pas : une app ne doit pas empêcher l'instance de servir."""
from __future__ import annotations

import logging
import os
import re
from functools import lru_cache
from typing import Optional

from .. import interrupteurs
from ._types import DeclaredError

logger = logging.getLogger(__name__)

ENV = "OTO_APPS_RECIPES"
TOUTES = "all"
_ORG = re.compile(r"[1-9][0-9]*", re.ASCII)

REFUS = DeclaredError(
    403, "app_recipes_closed",
    "start_recipe : l'instance n'a pas ouvert les recettes aux apps de cette organisation "
    "(`OTO_APPS_RECIPES`). Rien ne part, le jeton n'est pas brûlé ; la recette se lance par "
    "`oto_recipe op=run`, ou l'exploitant de l'instance l'ouvre")


@lru_cache(maxsize=8)
def _lire(brut: str) -> Optional[frozenset[int]]:
    """Les organisations ouvertes ; `None` : toutes. Une valeur illisible se journalise une
    fois par processus, pas à chaque appel."""
    valeur = brut.strip().lower()
    if valeur in interrupteurs.NON:
        return frozenset()
    if valeur == TOUTES:
        return None
    morceaux = [m.strip() for m in valeur.split(",")]
    if valeur == "1" or not all(_ORG.fullmatch(m) for m in morceaux):
        logger.error("%s=%r illisible : aucune app ne lance de recette. Attendu : %r (toute "
                     "l'instance), une liste de numéros d'organisations séparés par des "
                     "virgules, ou `0`.", ENV, brut, TOUTES)
        return frozenset()
    return frozenset(int(m) for m in morceaux)


def ouvertes(org: Optional[int]) -> bool:
    """Les apps de cette organisation lancent-elles leurs recettes ? Lu à chaque appel."""
    orgs = _lire(os.environ.get(ENV) or "")
    return org is not None and (orgs is None or int(org) in orgs)


def quelque_part() -> bool:
    """Ouvert à au moins une organisation : la description d'`oto_apps` les nomme alors."""
    return _lire(os.environ.get(ENV) or "") != frozenset()
