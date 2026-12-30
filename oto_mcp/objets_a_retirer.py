"""Retirer un objet du stockage sans jamais le perdre de vue.

Toute suppression suit le même chemin : la dernière référence part de la base et la clé entre
dans la file (`db/objets_a_retirer.py`), d'une seule transaction ; puis l'objet est retiré du
stockage, et la ligne de la file ne part qu'à ce moment-là. Un refus la laisse : la boucle
`fichiers_echus` (chaque heure) et la maintenance (`app-files`, chaque nuit) réessaient.

Le geste, dans l'ordre :
1. un objet qui a pu être public (`_A_REFERMER`) est REMIS EN PRIVÉ, toutes versions, et
   l'accès est relu (`media_store.refermer`) ;
2. il est effacé : un marqueur (les anciennes versions, privées, suivent la durée de vie du
   seau), ou toutes les versions pour un gros fichier.
« Retiré » ne se dit que si les deux ont abouti. L'effacement est tenté même si la remise en
privé est refusée : ce sont deux droits distincts, et l'adresse publique s'éteint au moins.

Un objet encore désigné par une autre ligne n'est pas effacé ; il est seulement remis en privé
si aucune ne le dit public.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Iterable, Optional

from . import media_store

logger = logging.getLogger(__name__)

_A_REFERMER = frozenset({"project-files", *media_store.PREFIXES_PUBLICS})
#: Au-delà de ces refus d'affilée, le stockage est injoignable ou refuse tout, et chaque essai
#: peut attendre une minute : le passage s'arrête, le reste attend le suivant.
REFUS_DE_SUITE = 10
PAR_PASSAGE = 5000


@dataclass
class Bilan:
    retires: int = 0
    refuses: int = 0
    non_essayes: int = 0

    @property
    def tout(self) -> bool:
        return not (self.refuses or self.non_essayes)

    def comptes(self) -> dict[str, int]:
        return {"refuses": self.refuses, "non_essayes": self.non_essayes}


def reprendre(cles: Optional[Iterable[str]] = None, *, limite: int = PAR_PASSAGE) -> Bilan:
    """Retire les objets `cles` de la file, ou sans elles ceux dont l'essai est dû."""
    from . import db
    cles = db.objets_a_retirer.dues(limite) if cles is None else list(cles)
    bilan, de_suite, motif = Bilan(), 0, ""
    for i, cle in enumerate(cles):
        prise = db.objets_a_retirer.prendre(cle)
        if prise is None:
            # Traitée entre-temps, ou tenue par un autre essai : pas encore retirée.
            bilan.non_essayes += db.objets_a_retirer.etat(cle) is not None
            continue
        try:
            retirer(cle, prise["toutes_versions"], db.objets_a_retirer.references(cle))
        except media_store.MediaError as e:
            motif = str(e)
            db.objets_a_retirer.refuser(prise, motif, getattr(e, "encore_public", False))
            bilan.refuses += 1
            de_suite += 1
            if de_suite >= REFUS_DE_SUITE:
                bilan.non_essayes += len(cles) - i - 1
                break
            continue
        db.objets_a_retirer.conclure(prise)
        bilan.retires += 1
        de_suite = 0
    if bilan.refuses:
        logger.warning("stockage : %d objet(s) non retiré(s) sur %d essayé(s) (%s), gardés dans "
                       "la file pour un prochain essai ; %d non essayé(s)", bilan.refuses,
                       bilan.refuses + bilan.retires, motif, bilan.non_essayes)
    return bilan


def retirer(cle: str, toutes_versions: bool, references: list[bool]) -> None:
    """Le geste sur le stockage, seul. `references` : ce qui désigne encore l'objet
    (`db.objets_a_retirer.references`). Lève si un des deux gestes a été refusé."""
    if any(references):
        return
    refus = None
    if cle.split("/", 1)[0] in _A_REFERMER:
        try:
            media_store.refermer(cle)
        except media_store.MediaError as e:
            refus = e
    if not references:
        try:
            if toutes_versions:
                media_store.supprimer_toutes_versions(cle)
                return                  # plus aucune version : rien ne peut rester public
            media_store.delete_by_key(cle)
        except media_store.MediaError:
            if refus is None:
                raise                   # sinon, « encore public » est ce qu'il faut dire
    if refus is not None:
        raise refus


def retirer_ou_noter(cle: str, **a_qui) -> None:
    """Efface un objet qu'aucune ligne n'a jamais désigné, ou que la sienne garde par
    ailleurs ; refusé, il entre dans la file. `a_qui` : `sub`, `org_id`, `project_id`."""
    from . import db
    try:
        media_store.delete_by_key(cle)
    except media_store.MediaError as e:
        db.objets_a_retirer.noter([cle], **a_qui)
        logger.warning("stockage : un objet non effacé (%s) entre dans la file", e.code)


def poser_avatar(sub: str, url: Optional[str]) -> list[str]:
    """Remplace (ou retire, `url=None`) l'image d'un compte ; l'ancienne entre dans la file.
    Rend ses clés, à passer à `reprendre`."""
    from . import db
    from .db._conn import transaction_d_ecriture
    with transaction_d_ecriture():
        ancienne = db.objets_a_retirer.image_en_place("avatar", sub)
        db.set_avatar_url(sub, url)
        return _deposer_l_ancienne(ancienne, url, sub=sub)


def poser_logo(org_id: int, url: Optional[str], *, par: str) -> list[str]:
    """`poser_avatar`, pour le logo d'une org."""
    from . import db, org_store
    from .db._conn import transaction_d_ecriture
    with transaction_d_ecriture():
        ancienne = db.objets_a_retirer.image_en_place("logo", org_id)
        org_store.set_org_logo(org_id, url)
        return _deposer_l_ancienne(ancienne, url, sub=par, org_id=org_id)


def _deposer_l_ancienne(ancienne: Optional[str], url: Optional[str], **a_qui) -> list[str]:
    from . import db
    cles = media_store.cles_de_l_url(ancienne) if ancienne != url else []
    if cles:
        db.objets_a_retirer.noter(cles, **a_qui)
    return cles
