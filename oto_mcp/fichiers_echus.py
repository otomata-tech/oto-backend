"""Retire les fichiers de projet dont l'échéance est passée — boucle de fond dédiée.

Un gros fichier déposé par parties (`large_uploads`) est rangé avec une échéance
(`project_files.expires_at`, 14 jours par défaut, `large_uploads.keep_days`). Cette
boucle la fait tenir : le fichier quitte son projet et sa clé entre dans la file des objets à
retirer, puis l'objet part, toutes versions comprises (`large_uploads.supprimer_fichier_projet`)
— jamais un objet de plusieurs Go que plus rien ne désigne. Le journal du projet le dit
(`project.file_expired`).

Le même tour vide la file des objets à retirer (`objets_a_retirer.reprendre`), celle de toutes
les suppressions : ce que le stockage a refusé se réessaie ici.

Le même tour abandonne les dépôts par parties que plus aucun lien ne peut clore
(`large_uploads.abandonner_depots_echus`) : aucune partie orpheline ne dépend d'une règle
posée à la main sur le seau.

N'écrit qu'en base et au stockage de l'instance : deux processus sur la même base
retirent au pire deux fois le même objet (`tiers=False`). Les versions sont retirées
une à une (`media_store.supprimer_toutes_versions`) : le versionnement du seau ne garde
pas un fichier dit « supprimé automatiquement ».

Hors de la boucle d'événements : le tour est SYNC, passé par `run_in_threadpool`.
"""
from __future__ import annotations

import asyncio
import logging

from starlette.concurrency import run_in_threadpool
from .journal_erreurs import type_de

logger = logging.getLogger(__name__)

_POLL_S = 3600
_LOT = 50


def purger(lot: int = _LOT) -> int:
    """Retire un lot de fichiers échus de leur projet ; rend combien. L'objet part avec
    TOUTES ses versions (un seau versionné garderait sinon le contenu) ; si le stockage
    refuse, sa clé attend dans la file des objets à retirer
    (`large_uploads.supprimer_fichier_projet`). Un fichier échu bien avant que la base ait
    cette file reste en place (`db/objets_a_retirer.pas_avant`)."""
    from . import db, large_uploads
    echus = db.project_files_expired(
        lot, db.objets_a_retirer.pas_avant(large_uploads.MARGE_DES_ECHUS))
    for f in echus:
        large_uploads.supprimer_fichier_projet(f)
        db.log_project_activity(int(f["project_id"]), None, "project.file_expired",
                                f.get("title") or f.get("filename"))
    return len(echus)


def reprendre() -> None:
    """Un passage sur la file des objets à retirer ; dit ce qui y reste, et ce qui attend
    `OTO_EFFACEMENTS_ANCIENS`."""
    from . import db, large_uploads, objets_a_retirer
    anciens = {**large_uploads.anciens(),
               "copies_d_images": db.images_connues.sans_org()["anciennes"]}
    if any(anciens.values()):
        logger.warning("fichiers_echus: objets échus avant la file des objets à retirer, "
                       "laissés en place (OTO_EFFACEMENTS_ANCIENS) : %s", anciens)
    objets_a_retirer.reprendre()
    reste = db.objets_a_retirer.compter()
    if reste["deja_refuses"]:
        logger.error("fichiers_echus: le stockage refuse d'effacer des objets retirés de "
                     "l'application : %s", reste)


async def run_fichiers_echus_loop(interval: int = _POLL_S) -> None:
    logger.info("fichiers_echus: démarré (poll %ss).", interval)
    while True:
        try:
            if await run_in_threadpool(purger, _LOT) >= _LOT:
                continue
            from . import large_uploads
            await run_in_threadpool(reprendre)
            await run_in_threadpool(large_uploads.abandonner_depots_echus)
        except Exception as e:  # noqa: BLE001 — un tour raté ne tue pas la boucle
            logger.warning("fichiers_echus: tour en échec : %s", type_de(e))
        await asyncio.sleep(interval)
