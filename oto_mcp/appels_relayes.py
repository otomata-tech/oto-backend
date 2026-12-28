"""Les outils qui en appellent un autre, et la lecture de ce qu'ils portent."""
from __future__ import annotations

import json
from typing import Any, NamedTuple


class Relais(NamedTuple):
    #: L'argument qui nomme la cible.
    cible: str
    #: Les arguments qui portent un appel, ou les arguments de la cible.
    portes: tuple


RELAIS = {
    "oto_call": Relais("name", ("arguments",)),
    # `op=sample` appelle `tool` avec `arguments` ; `recipe` porte `{tool, arguments}`.
    "oto_recipe": Relais("tool", ("arguments", "recipe")),
}

#: Au-delà, un texte JSON n'est pas lu.
_TEXTE_MAX = 100_000


def taille_seule(valeur: Any) -> str:
    """Ce qui reste d'une valeur que le journal ne sait pas lire."""
    return f"[not kept: {len(str(valeur))} characters]"


def lire_json(texte: str) -> Any:
    """L'objet ou la liste que porte `texte` ; None s'il est illisible, trop long, ou s'il
    porte autre chose."""
    if len(texte) > _TEXTE_MAX:
        return None
    try:
        lu = json.loads(texte)
    except (ValueError, RecursionError):
        return None
    return lu if isinstance(lu, (dict, list)) else None
