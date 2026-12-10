"""Le refus HTTP d'un blocage de dépense, selon sa cause (`access/limite_du_jour`).

Une capacité qui oppose un blocage de dépense (tour d'agent hébergé, agent intégré) ou
qui le relaie depuis la résolution d'une clé (transcription) rend le refus de la CAUSE
— code et statut — jamais un refus générique : un client branche sur le code.

Les codes sont écrits ici en LITTÉRAL : c'est ainsi que la garde des refus déclarés
(`tests/_refus_atteignables.py`) les voit atteignables depuis chaque capacité qui les
déclare. Une garde les confronte à `limite_du_jour.REFUS` (`tests/test_limites_du_jour.py`).
"""
from __future__ import annotations

from typing import Optional

from ..access import limite_du_jour
from ..mcp_errors import McpError
from ._types import AuthzDenied


def refus(code: str, message: str) -> AuthzDenied:
    """Le refus d'un blocage dont le refus d'outil porte `code`."""
    if code == "spend_credits_exhausted":
        return AuthzDenied(402, "spend_credits_exhausted", message)
    if code == "daily_spend_limit":
        return AuthzDenied(429, "daily_spend_limit", message)
    if code == "spend_blocks_unavailable":
        # La liste se relit toutes les `RETRY_S` secondes : la face REST le dit en
        # `Retry-After`, la face MCP en `retry_after_seconds`.
        return AuthzDenied(503, "spend_blocks_unavailable", message,
                           retry_after=int(limite_du_jour.RETRY_S))
    raise ValueError(f"{code!r} n'est pas un refus de blocage de dépense")


def du_blocage(bloc: dict) -> AuthzDenied:
    """Le refus d'un blocage lu dans la liste (`limite_du_jour.refus|blocage`)."""
    return refus(limite_du_jour.code(bloc), limite_du_jour.message(bloc))


def relaye(e: McpError) -> Optional[AuthzDenied]:
    """Le refus HTTP d'une résolution de clé refusée par un blocage, tel quel — ou
    `None` si le refus est d'une autre nature (le relais d'origine s'applique)."""
    code = limite_du_jour.code_du_refus(e)
    return None if code is None else refus(code, e.error.message)
