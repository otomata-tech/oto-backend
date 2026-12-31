"""Prévenir l'équipe qu'un effacement est ARRÊTÉ : cinq échecs, plus aucun passage ne le reprend.

Le canal est celui des autres alertes du minuteur de maintenance (`alertes_equipe.
destinataires` : les admins de plateforme de l'instance) : un courriel chacun, au passage même
qui l'arrête, donc le matin. Le code de sortie n'en est pas un : le minuteur est « fail-open »
(`maintenance.run`), et rien ne lit l'état de son unité.

Le courriel nomme l'effacement, l'org par son numéro, l'erreur par son TYPE et ce qui est déjà
fait ; jamais le texte de l'erreur, qui peut citer une ligne de la base.

Une fois par arrêt : la marque (`alerte_echec` au reçu) vient APRÈS l'envoi, donc un courriel
refusé repart au passage suivant ; un nouvel arrêt l'efface (`demandes.echec`).
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone

from . import demandes

_log = logging.getLogger("oto_mcp.effacement")

MARQUE = demandes.MARQUE_ALERTE


def signaler_arretes() -> None:
    """Écrit à l'équipe pour chaque effacement `failed` pas encore signalé. Ne lève pas : les
    demandes du passage sont déjà traitées, et ce qui n'est pas parti est dit au journal."""
    try:
        for d in demandes.arretees_a_signaler():
            _log.error("effacement %s (org %s) ARRÊTÉ après %s échecs : à reprendre par un "
                       "opérateur", d["id"], d["org_id"], d["attempts"])
            if _ecrire(d):
                demandes.noter(d["id"], {MARQUE: {"le": datetime.now(timezone.utc).isoformat()}})
    except Exception as e:  # noqa: BLE001 — dit au journal, repris au passage suivant
        _log.error("effacement : alerte d'arrêt NON envoyée (%s)", type(e).__name__)


def _ecrire(d: dict) -> bool:
    """Vrai si au moins une personne de l'équipe a reçu le courriel."""
    from .. import alertes_equipe, email_templates
    equipe = alertes_equipe.destinataires()
    if not equipe:
        _log.error("effacement %s : aucun admin de plateforme actif sur l'instance — alerte "
                   "NON envoyée", d["id"])
    partis = 0
    for adresse in equipe:
        if email_templates.send_effacement_arrete_email(
                adresse, id_effacement=d["id"], org_id=d["org_id"], essais=d["attempts"],
                erreur=(d["last_error"] or "?").split(":", 1)[0],
                base_purgee="base" in (d["receipt"] or {})):
            partis += 1
        else:
            _log.error("effacement %s : alerte refusée pour une adresse de l'équipe", d["id"])
    return partis > 0
