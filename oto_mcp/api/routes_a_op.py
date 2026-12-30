"""Quelles routes REST lisent un champ `op` : la réponse vient du registre des capacités.

Une consultation est en lecture seule (`ViewAsMiddleware`), et le tableau de bord lit aussi
en `{op: "list"}`. La garde ne peut donc pas juger sur le verbe seul : elle demande ici si
la route DÉCLARE `op` dans son entrée, et ne regarde l'op que dans ce cas. Toute autre
route est jugée sans lui — une route neuve est une écriture tant qu'elle ne le déclare pas.

Dérivé, jamais recopié : `registry.CAPABILITIES` est la source que monte l'adaptateur REST,
et le chemin se compare par l'expression que Starlette compile pour la servir. Les routes
écrites à la main, montées avant celles du registre, ne doivent pas en recouvrir une d'ici :
`tests/api/test_consultation_par_route.py` le vérifie sur la table servie.
"""
from __future__ import annotations

import re
import typing
from functools import lru_cache
from typing import Optional

from starlette.routing import compile_path


def _valeurs(annotation) -> frozenset[str]:
    """Les valeurs du `Literal` d'une annotation, à travers `Optional` et `Annotated`."""
    if typing.get_origin(annotation) is typing.Literal:
        return frozenset(typing.get_args(annotation))
    return frozenset().union(*(_valeurs(a) for a in typing.get_args(annotation)))


def _ops(cap, binding) -> Optional[frozenset[str]]:
    """Les ops que le corps de cette route peut porter : None si elle n'en déclare pas,
    vide si son `op` est un texte libre."""
    champ = cap.Input.model_fields.get("op")
    if champ is None or binding.verb != "POST" or binding.body_field is not None:
        return None
    _, _, convertisseurs = compile_path(binding.path)
    if "op" in {(binding.path_map or {}).get(p, p) for p in convertisseurs}:
        return None    # l'op viendrait du chemin, qui prime sur le corps
    return _valeurs(champ.annotation)


@lru_cache(maxsize=1)
def _table() -> tuple[tuple[str, re.Pattern, Optional[frozenset[str]]], ...]:
    """`(verbe, chemin, ops)` de chaque route du registre, dans l'ordre servi."""
    from ..capabilities import registry
    return tuple((b.verb, compile_path(b.path)[0], _ops(cap, b))
                 for cap in registry.CAPABILITIES for b in cap.rest_bindings())


def ops_de(methode: str, chemin: str) -> Optional[frozenset[str]]:
    """Les ops que déclare la route servie à `methode chemin` (cf. `_ops`). Hors du
    registre : None."""
    for verbe, gabarit, ops in _table():
        if verbe == methode and gabarit.match(chemin):
            return ops
    return None
