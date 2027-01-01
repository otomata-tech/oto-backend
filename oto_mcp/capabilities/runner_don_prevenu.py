"""Qui REÇOIT un agent est prévenu par e-mail (`oto_trigger op=give`, 22/12/2026).

L'agent agit désormais avec ses comptes, et il arrive éteint : sans ce message, il ne
tournerait plus pour personne, et le nouveau propriétaire ne saurait pas qu'il l'attend.
Le gabarit est celui de tout transfert de propriété
(`email.send_resource_transferred_email`), avec la phrase qui dit qu'il reste à allumer.
Best-effort, tracé : un envoi refusé ne défait jamais le don, et la réponse le dit
(`notified: false`).
"""
from __future__ import annotations

import logging

from .. import config, db, email, links, runner_hook
from ..journal_erreurs import type_de

logger = logging.getLogger(__name__)


def prevenir(donneur: str, agent: dict, *, retenus: int, garde: bool) -> bool:
    """Prévient le propriétaire d'`agent` (relu APRÈS le don) que `donneur` le lui a
    donné. `retenus` = les événements en attente qui partiront quand il l'allumera, avec
    la charge composée à leur réception. `garde` = le donneur en reste éditeur."""
    try:
        destinataire = agent["sub"]
        adresses = db.emails_by_subs([destinataire, donneur])
        to = adresses.get(destinataire)
        if not to:
            return False
        # L'adresse, la marque et la langue sont celles du DESTINATAIRE. Le lien mène à
        # la page de l'agent quand son produit la déclare, sinon à la racine du produit.
        base, marque = config.front_for(destinataire)
        lien = links.link_for("agent", sub=destinataire, org=agent["org_id"],
                              id=int(agent["id"]))
        return email.send_resource_transferred_email(
            to, type_label="agent",
            name=agent.get("label") or agent.get("procedure") or f"#{agent['id']}",
            app_url=lien or base or config.dashboard_url(),
            sharer=adresses.get(donneur), brand=marque,
            locale=(db.get_user(destinataire) or {}).get("locale"),
            a_allumer=True, retenus=retenus, garde=garde,
            secret=(agent.get("kind") == "webhook"
                    # Deux portes n'ont aucun secret à renouveler.
                    and agent.get("hook_auth") not in (runner_hook.NONE,
                                                       runner_hook.SLACK)))
    except Exception as e:  # noqa: BLE001 — best-effort : le don est écrit
        logger.warning("prévenir le nouveau propriétaire de l'agent %s a échoué : %s",
                       agent.get("id"), type_de(e), exc_info=True)
        return False
