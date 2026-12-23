"""La FIN d'un appel d'outil — son règlement et sa ligne de journal — hors de sa portée.

Un appel s'annule en vol : `notifications/cancelled`, session fermée, délai dépassé, arrêt
du serveur. Sous anyio, l'annulation revient à CHAQUE `await` de la portée annulée : un
`finally` qui attend n'écrit donc rien. Ce qui clôt l'appel part ici dans une tâche à
part, née hors de cette portée :

- son contexte est la COPIE de celui de l'appel (org, équipe, run, relevé, jeton), que
  l'appelant peut remettre à zéro aussitôt ;
- ses écritures passent par des fils RÉSERVÉS (`FILS`), jamais par ceux que se partagent
  les outils synchrones : tous pris, un appel se règle quand même ;
- chaque écriture est bornée (`DUREE_MAX_S`), l'attente d'un fil réservé ne l'est pas ;
- un règlement perdu se dit en erreur et se compte (`regler`), comme une ligne perdue ;
- `vider`, au lifespan (`server.main`), attend ce qui reste à l'arrêt normal, au plus
  `ARRET_MAX_S`.

Rien ici n'absorbe l'annulation : l'appelant la relève telle quelle.

**L'issue d'un appel annulé.** Coupé en vol, elle est inconnue : sa ligne dit `cancelled`.
Un outil synchrone, lui, va au bout dans son fil : son issue est connue, sa ligne et son
règlement sont ceux de ce qu'il a rendu ou levé, et la ligne garde la trace de
l'annulation (`annule`, `args._cancelled`).
"""
from __future__ import annotations

import asyncio
import logging
import math
import time
from typing import Any, Callable, Coroutine, Optional

import anyio

from . import limite_refus_top, session_org

logger = logging.getLogger(__name__)

#: Une écriture en base ou deux : au-delà, la base ne répond plus.
DUREE_MAX_S = 10.0
#: À l'arrêt, l'attente de toutes les fins d'appel ensemble.
ARRET_MAX_S = 30.0
#: Les fils réservés aux fins d'appel, par processus.
FILS = 8
_PLACES = anyio.CapacityLimiter(FILS)

#: La clé du relevé d'un appel qui garde l'issue de l'outil (jamais versée au journal).
_ISSUE = "issue"

#: Les fins d'appel parties et pas encore achevées, par processus (références fortes :
#: asyncio ne retient pas une tâche).
EN_COURS: set[asyncio.Task] = set()


async def ecrire(f: Callable, *args: Any) -> Any:
    """`f(*args)` dans un fil réservé, sous une copie du contexte courant. La borne court
    dès que le fil est pris ; au-delà, `TimeoutError`, et le fil finit de son côté."""
    async with _PLACES:
        return await asyncio.wait_for(
            anyio.to_thread.run_sync(f, *args, limiter=anyio.CapacityLimiter(1)),
            DUREE_MAX_S)


async def regler(outil: str, regle: Callable, *args: Any) -> None:
    """Le règlement d'un appel de `outil` (`access.regler_appel`, `access.regler_echec`).
    Ne lève pas : l'appel a eu lieu, son règlement ne change plus ce qu'il a fait."""
    try:
        await ecrire(regle, *args)
    except Exception:  # noqa: BLE001 — dit en erreur et compté : c'est le règlement qui est perdu
        logger.exception("règlement non écrit (%s)", outil)
        limite_refus_top.noter_reglement_perdu(outil, time.time())


def annule() -> bool:
    """L'appel en cours est-il annulé ? Se lit sans attendre, donc sans lever ni absorber
    l'annulation."""
    return anyio.current_effective_deadline() == -math.inf


def noter_issue(echec: Optional[Exception]) -> None:
    """Au relevé de l'appel : l'outil est allé au bout (`None`), ou il a levé `echec`."""
    releve = session_org.current_call_trace()
    if releve is not None:
        releve[_ISSUE] = (echec,)


def issue_reelle(releve: Optional[dict], levee: BaseException) -> Optional[BaseException]:
    """Ce qui se règle quand `levee` remonte : elle-même, ou l'issue notée par `noter_issue`
    quand l'annulation est arrivée après elle (`None` : une réussite)."""
    if isinstance(levee, asyncio.CancelledError) and releve and _ISSUE in releve:
        return releve[_ISSUE][0]
    return levee


def lancer(travail: Coroutine) -> asyncio.Task:
    """Fait partir `travail` sans l'attendre, sous une copie du contexte courant."""
    tache = asyncio.create_task(travail)
    EN_COURS.add(tache)
    tache.add_done_callback(EN_COURS.discard)
    return tache


async def clore(travail: Coroutine, issue: Optional[BaseException] = None) -> None:
    """Fait partir `travail` et l'attend — sauf si l'appel est lui-même annulé (`issue`) :
    l'annulation repart alors sans attendre. Annulée pendant l'attente, elle repart aussi,
    et `travail` va à son terme."""
    tache = lancer(travail)
    if not isinstance(issue, asyncio.CancelledError):
        await asyncio.shield(tache)


async def vider() -> None:
    """À l'arrêt : attend les fins d'appel en cours, au plus `ARRET_MAX_S` en tout."""
    fin = time.monotonic() + ARRET_MAX_S
    while EN_COURS and (reste := fin - time.monotonic()) > 0:
        await asyncio.wait(set(EN_COURS), timeout=reste)
    if EN_COURS:
        logger.error("arrêt : %d fins d'appel abandonnées après %.0f s", len(EN_COURS),
                     ARRET_MAX_S)
