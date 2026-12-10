"""L'AUTEUR d'une app est prévenu quand une autre personne la modifie.

Un éditeur qui n'atteint pas tous les tableaux d'une app la modifie sans en devenir
l'auteur (`apps.py::_auteur_garde`) : l'app reste bornée par les droits de l'auteur, et
c'est donc à lui qu'on dit qu'un autre a changé ce qu'elle sert. Un email, à la
première écriture d'une série : quand l'état vivant passe d'un écrivain à un autre qui
n'est pas l'auteur (une suite de retouches de la même personne ne part qu'une fois).
Best-effort, tracé : un envoi refusé ne casse jamais l'écriture.
"""
from __future__ import annotations

import logging
from typing import Optional

from .. import config, db, email

log = logging.getLogger("oto_mcp.apps")


def _ecrivain(row: dict) -> Optional[str]:
    return row.get("edited_by") or row.get("updated_by")


def a_prevenir(avant: dict, apres: Optional[dict]) -> Optional[str]:
    """L'auteur à prévenir après l'écriture `avant` → `apres` de l'état vivant, ou
    `None` : l'auteur a écrit lui-même, ou la même personne continue sa série."""
    if not apres:
        return None
    auteur, ecrivain = apres.get("updated_by"), _ecrivain(apres)
    if not auteur or not ecrivain or ecrivain == auteur:
        return None
    if _ecrivain(avant) == ecrivain:
        return None
    return auteur


def prevenir(avant: dict, apres: Optional[dict]) -> bool:
    """Prévient l'auteur de l'app que quelqu'un d'autre l'a modifiée (`a_prevenir`)."""
    auteur = a_prevenir(avant, apres)
    if auteur is None:
        return False
    try:
        from .resources import _lien_d_app
        ecrivain = _ecrivain(apres)
        adresses = db.emails_by_subs([auteur, ecrivain])
        to = adresses.get(auteur)
        if not to:
            return False
        locale = (db.get_user(auteur) or {}).get("locale")
        base, marque = config.front_for(auteur)
        lien = _lien_d_app(auteur, str(apres["id"])) or base or config.dashboard_url()
        return email.send_app_edited_email(
            to, name=apres.get("title"), editor=adresses.get(ecrivain), app_url=lien,
            brand=marque, locale=locale)
    except Exception as e:  # best-effort
        log.warning("prévenir l'auteur de l'app %s a échoué : %s", apres.get("id"), e)
        return False
