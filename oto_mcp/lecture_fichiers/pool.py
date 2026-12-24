"""Les fils des rendus de fichiers appelés depuis du code asynchrone.

Lire un document peut attendre une place (`places.py`). `asyncio.to_thread` prend le pool
commun de Python, dont dépendent beaucoup d'outils : des attentes l'occuperaient. Un rendu
passe donc par `dans_un_fil`, qui a son propre pool, assez grand pour toutes les attentes et
les lectures à la fois, plus quelques dépôts d'originaux.

Un outil synchrone ou une route n'en a pas besoin : le cadre l'exécute dans le pool d'anyio
(40 fils), que les attentes ne peuvent pas remplir (`places.FILE_MAX`)."""
from __future__ import annotations

import asyncio
import contextvars
import functools
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable, Optional

from . import places

FILS = places.FILE_MAX + places.SIMULTANEES + 6

_pool: Optional[ThreadPoolExecutor] = None


async def dans_un_fil(fonction: Callable, /, *args: Any, **kwargs: Any) -> Any:
    """`asyncio.to_thread`, dans le pool des fichiers : même copie du contexte (compte,
    organisation, projet de l'appel)."""
    global _pool
    if _pool is None:           # sans verrou : seule la boucle d'événements passe ici
        _pool = ThreadPoolExecutor(max_workers=FILS, thread_name_prefix="fichiers")
    contexte = contextvars.copy_context()
    return await asyncio.get_running_loop().run_in_executor(
        _pool, functools.partial(contexte.run, fonction, *args, **kwargs))


def fermer() -> None:
    """À l'arrêt du serveur, ses requêtes finies : plus rien ne part, les fils s'arrêtent."""
    global _pool
    if _pool is not None:
        _pool.shutdown(wait=False, cancel_futures=True)
        _pool = None
