"""Cette instance a-t-elle été relevée par une autre ?

Pendant une mise en ligne, deux instances tournent : la nouvelle sert, l'ancienne finit ses
requêtes, plusieurs minutes parfois. Le déploiement le dit à l'ancienne par un fichier témoin
dans son arbre (`deploy/oto-mcp-bluegreen.sh`, `bg_schedule_drain`). Elle ne commence plus,
dès lors, ni téléchargement ni lecture de fichier : le même appel, relancé, va à la nouvelle,
et la mémoire des deux ne s'additionne pas.

Un témoin absent, illisible, ou plus ancien que ce processus ne bloque rien : une instance
redémarrée est en service jusqu'à preuve du contraire."""
from __future__ import annotations

import time

from ..version import racine_de_l_arbre

#: Le nom qu'écrit `deploy/oto-mcp-bluegreen.sh` (`BG_TEMOIN`).
TEMOIN = ".oto-relevee"

_DEMARRE_A = time.time()


def relevee() -> bool:
    try:
        return (racine_de_l_arbre() / TEMOIN).stat().st_mtime >= _DEMARRE_A
    # noqa: SILENT — l'absence de témoin est le cas normal
    except OSError:
        return False
