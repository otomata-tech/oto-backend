"""Attendre du travail sans sonder (`runner.jobs op=wait`).

Un worker dont la réservation revient vide dormait 15 s avant de redemander : un travail
déclenché par une personne (une réponse dans Slack, un webhook) attendait ce sommeil. Il
attend maintenant ICI, dans une requête tenue ouverte, rendue dès qu'un travail de sa
famille devient dû — puis il réserve comme avant.

⚠️ **Ce signal ne réserve rien et ne promet rien.** `op=claim` garde toutes ses gardes
(famille, forfait occupé, ferme, part équitable) : réveillé pour un travail qu'il ne peut
pas prendre, le worker revient les mains vides et attend de nouveau. C'est aussi pourquoi
l'attente est une opération À PART et pas une réservation longue : un worker qui réserve
une place de la box avant de réclamer n'en tient aucune pendant qu'il attend.

**La marque.** Pour chaque (org, famille), l'échéance la plus récente parmi les travaux en
attente et DUS. Un travail enfilé, ou dont l'échéance différée arrive, la fait avancer ; un
travail que personne ne peut prendre ne la fait plus bouger, donc ne réveille pas en
boucle. Le worker rend la marque qu'on lui a servie (`cursor`) : un travail arrivé entre sa
réservation vide et son attente est encore au-dessus d'elle, il n'est pas manqué.

Ce qu'elle ne voit pas : un forfait qui se libère, un bail qui expire, une campagne qui a
une ligne de plus à servir. Le worker réclame de toute façon à la fin de l'attente, bornée
à `ATTENTE_MAX_S`.

**Le coût.** L'attente vit sur la boucle : ni fil, ni connexion tenus. Une seule lecture
par `CADENCE_S` et par processus, partagée par tous les workers en attente, et aucune quand
personne n'attend. Lire la base plutôt qu'écouter l'enfilement dans ce processus : un
travail peut être enfilé par un autre processus sur la même base.
"""
from __future__ import annotations

import asyncio
import time
from typing import Iterable, Optional

from starlette.concurrency import run_in_threadpool

from . import db

#: Entre deux lectures de la file, tous workers confondus.
CADENCE_S = 0.5
#: L'attente la plus longue servie : au-delà, le worker réclame quoi qu'il arrive.
ATTENTE_MAX_S = 25

_releve: Optional[tuple[float, list[dict]]] = None
_lecture: Optional[asyncio.Task] = None


async def _lire() -> list[dict]:
    global _releve
    lignes = await run_in_threadpool(db.marques_des_travaux_dus)
    _releve = (time.monotonic(), lignes)
    return lignes


async def _marques() -> list[dict]:
    """Le dernier relevé s'il a moins de `CADENCE_S`, sinon UNE lecture, partagée."""
    global _lecture
    if _releve is not None and time.monotonic() - _releve[0] < CADENCE_S:
        return _releve[1]
    boucle = asyncio.get_running_loop()
    if _lecture is None or _lecture.done() or _lecture.get_loop() is not boucle:
        _lecture = boucle.create_task(_lire())
    # `shield` : un worker qui raccroche n'annule pas la lecture des autres.
    return await asyncio.shield(_lecture)


def _la_plus_recente(lignes: Iterable[dict], famille: Optional[str],
                     famille_seule: bool, orgs: Optional[frozenset]) -> int:
    """La marque des travaux que ce worker pourrait réclamer (0 = aucun). Mêmes règles de
    famille que `db.claim_next_job` : la sienne, et ceux qui n'en portent aucune sauf
    `famille_seule`."""
    return max((int(l["marque"]) for l in lignes
                if (orgs is None or l["org_id"] in orgs)
                and (l["famille"] == famille if l["famille"] is not None
                     else not famille_seule)), default=0)


async def attendre(famille: Optional[str], *, famille_seule: bool = False,
                   org_ids: Optional[list[int]] = None, depuis: int = 0,
                   duree_s: float = ATTENTE_MAX_S) -> tuple[bool, int]:
    """`(réveillé, marque)` : vrai dès qu'un travail dû dépasse `depuis`, faux au bout de
    `duree_s`. La marque rendue ne recule jamais."""
    orgs = frozenset(int(o) for o in org_ids) if org_ids else None
    fin = time.monotonic() + min(max(duree_s, 0), ATTENTE_MAX_S)
    while True:
        marque = _la_plus_recente(await _marques(), famille, famille_seule, orgs)
        if marque > depuis:
            return True, marque
        reste = fin - time.monotonic()
        if reste <= 0:
            return False, depuis
        await asyncio.sleep(min(CADENCE_S, reste))
