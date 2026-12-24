"""Les fils des rendus de fichiers appelés depuis du code asynchrone.

Un fichier attend parfois que la mémoire le permette (`memoire.py`), puis une place pour
être lu (`places.py`). `asyncio.to_thread` prend le pool commun de Python, dont dépendent
beaucoup d'outils : des attentes l'occuperaient. Un fichier passe donc en entier, du
téléchargement au rendu, par `dans_un_fil`, dont le pool contient tous les fichiers tenus et
toutes les attentes à la fois. Un appel annulé finit dans son fil, et ne rend sa mémoire
qu'à ce moment-là.

Un outil synchrone ou une route n'en a pas besoin : le cadre l'exécute dans le pool d'anyio
(40 fils), que les attentes ne peuvent pas remplir (`memoire.FILE_MAX`,
`places.FILE_MAX`)."""
from __future__ import annotations

import asyncio
import contextvars
import functools
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable, Optional

from . import memoire

FILS = memoire.FICHIERS_MAX + memoire.FILE_MAX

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
