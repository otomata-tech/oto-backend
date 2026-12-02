"""Le refus de recevoir par courriel les alertes de ses agents
(`agent_alert_email_optouts`, fragment `db/schema/users.py::AGENT_ALERT_EMAIL_OPTOUTS`).

Deux courriels le respectent : l'agent bloqué (`alerte_agents_bloques.balayer`) et la clé
en panne sous des agents (`maintenance.alertes_credential`). Ni Slack, ni le courriel
d'équipe de la plateforme : ce refus est celui d'une personne, pour sa boîte.
"""
from __future__ import annotations

from typing import Iterable

from ._conn import _connect


def refuser(sub: str, *, source: str = "settings") -> None:
    """Pose le refus de `sub`. Idempotent : un second refus garde la date du premier."""
    with _connect() as conn:
        conn.execute(
            "INSERT INTO agent_alert_email_optouts (sub, source) VALUES (%s, %s) "
            "ON CONFLICT (sub) DO NOTHING", (sub, source))


def accepter(sub: str) -> None:
    """Lève le refus de `sub` (les alertes reprennent). Idempotent."""
    with _connect() as conn:
        conn.execute("DELETE FROM agent_alert_email_optouts WHERE sub = %s", (sub,))


def refuse(sub: str) -> bool:
    """`sub` a-t-il refusé ?"""
    with _connect() as conn:
        r = conn.execute("SELECT 1 FROM agent_alert_email_optouts WHERE sub = %s",
                         (sub,)).fetchone()
    return r is not None


def refusants(subs: Iterable[str]) -> set[str]:
    """Ceux des `subs` qui ont refusé — une requête pour toute une org."""
    liste = [s for s in dict.fromkeys(subs) if s]
    if not liste:
        return set()
    with _connect() as conn:
        rows = conn.execute("SELECT sub FROM agent_alert_email_optouts WHERE sub = ANY(%s)",
                            (liste,)).fetchall()
    return {r["sub"] for r in rows}
