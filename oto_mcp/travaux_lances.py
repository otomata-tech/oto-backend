"""Qui a lancé un travail différé (run, lot, parcours) : chaque lancement se note.

La trace (table `travaux_lances`) porte l'org et la personne qui ont lancé, et
l'identifiant rendu par le fournisseur. Rien ne la lit ici : lancer et relire se font comme
avant.
"""
from __future__ import annotations

import logging
from typing import Optional

from . import access

logger = logging.getLogger(__name__)


def _appelant() -> tuple[Optional[int], Optional[str]]:
    from .auth.hooks import current_user_sub_from_token
    sub = current_user_sub_from_token()
    return access.current_org(sub), sub


def _texte(travail_id: object) -> str:
    """L'identifiant tel qu'il est noté, que le fournisseur l'écrive en nombre ou en
    texte."""
    return str(travail_id).strip()


def noter(genre: str, travail_id: object) -> None:
    """Note qui lance ce travail. Ne fait jamais échouer le lancement, déjà parti : un
    échec est une ERREUR au journal."""
    if not travail_id:
        return
    from .db import travaux_lances
    try:
        org_id, sub = _appelant()
        travaux_lances.noter(genre, _texte(travail_id), org_id=org_id, sub=sub)
    except Exception:
        logger.error("%s %s : lancement non noté", genre, travail_id, exc_info=True)
