"""Les invitations SANS org restées sans réponse à leur échéance : retirées au passage
quotidien (`oto-mcp maintenance invitations-echues`).

Une invitation plateforme, ou un partage en attente d'un objet (`partage_en_attente`) : aucune
org ne l'emporte, et aucun compte ne la rattache à l'adresse invitée (docs/effacement-d-org.md).
Étage 0 du package : aucun frère importé.
"""
from __future__ import annotations

from ..db import _connect

_ECHUE_SANS_ORG = ("org_id IS NULL AND accepted_at IS NULL AND declined_at IS NULL "
                   "AND expires_at <= NOW()")


def retirer_echues_sans_org() -> int:
    """Les retire ; rend combien. Plus aucun geste ne les lit : le lien d'une échue et celui
    d'une inconnue rendent le même 410."""
    with _connect() as conn:
        return conn.execute(
            f"DELETE FROM org_invitations WHERE {_ECHUE_SANS_ORG}").rowcount


def compter_echues_sans_org() -> int:
    """Ce que `retirer_echues_sans_org` retirerait."""
    with _connect() as conn:
        return int(conn.execute("SELECT count(*) AS n FROM org_invitations "
                                f"WHERE {_ECHUE_SANS_ORG}").fetchone()["n"])
