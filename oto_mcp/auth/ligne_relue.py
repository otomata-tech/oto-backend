"""Ce que les renouvellements partagent quand la ligne du coffre a changé pendant l'appel.

Le résultat d'un renouvellement ne s'écrit que sur la ligne lue (`credentials_store.
remplacer_secret`), un refus ne marque qu'elle (`connectors.health.
mark_rejected_if_unchanged`). Remplacée entre-temps, l'appel reprend UNE fois sur la nouvelle
ligne si elle est du même compte ; sinon il est refusé.

Un seul appel à la fois et par ligne attend la base (`un_a_la_fois`) : le verrou de base tient
entre processus, mais qui l'attend garde sa connexion. Qui attend en mémoire garde son fil :
au-delà de `ATTENTES_MAX` attentes sur une ligne, les suivantes sont courtes, et comptées aussi.
Toutes lignes et tous services confondus, le processus ne porte pas plus de `ATTENTES_EN_TOUT`
attentes : au-delà, refus immédiat.

Le compte d'un appel se relève avant toute attente (`meta_au_depart`) et se compare à la
ligne relue (`est_le_compte`).
"""
from __future__ import annotations

import threading
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Iterator, Optional

from mcp.types import INVALID_PARAMS, ErrorData

from ..mcp_errors import McpError

#: Ce qu'un appel attend au plus qu'un autre ait fini avec la même ligne.
ATTENTE_MAX_S = 20.0

#: Les attentes d'une ligne qui durent jusqu'à `ATTENTE_MAX_S`.
ATTENTES_MAX = 3
#: Au-delà, `ATTENTES_COURTES_MAX` autres attendent `ATTENTE_COURTE_S` ; ensuite, refus immédiat.
ATTENTE_COURTE_S = 3.0
ATTENTES_COURTES_MAX = 20
#: Les attentes de tout le processus : chacune garde un des 40 fils des outils synchrones (le
#: pool d'anyio). 12 laissent passer dix appels de front sur une même ligne, et 28 fils à qui
#: n'attend pas un renouvellement.
ATTENTES_EN_TOUT = 12


@dataclass
class _File:
    verrou: threading.Lock = field(default_factory=threading.Lock)
    longues: int = 0
    courtes: int = 0


_GARDE = threading.Lock()
_EN_COURS: dict[tuple, _File] = {}
_en_attente = 0  # sous `_GARDE`


def changee(service: str) -> str:
    """Le refus servi quand la ligne a été retirée ou remplacée pendant l'appel."""
    return (f"This {service} connection changed during the call (removed, or connected "
            "again): nothing was done. Retry the call; if it is no longer connected, connect "
            "it again from your connectors page.")


def meme_compte(avant: Optional[dict], apres: Optional[dict], *cles: str,
                inconnu: bool) -> bool:
    """Les deux `meta` désignent-ils le même compte ? Tranché par la première de `cles` que
    les deux portent ; `inconnu` quand aucune ne permet de le dire."""
    for cle in cles:
        a, b = (avant or {}).get(cle), (apres or {}).get(cle)
        if a and b:
            return str(a) == str(b)
    return inconnu


def meta_au_depart(row: Optional[dict], secret: str) -> Optional[dict]:
    """La `meta` de la ligne, si elle porte encore le secret sur lequel l'appel est résolu."""
    return (row.get("meta") or {}) if row and row.get("secret") == secret else None


def est_le_compte(depart: Optional[dict], secret: str, row: dict, *cles: str) -> bool:
    """La ligne relue est-elle du compte de l'appel ? Le même secret le prouve ; sinon il faut
    avoir relevé le compte au départ (`depart` non None) et qu'aucune clé ne le démente."""
    return row["secret"] == secret or (
        depart is not None and meme_compte(depart, row.get("meta"), *cles, inconnu=True))


def suivre_la_rotation(cache: dict, verrou, resolu: str, neuf: str) -> None:
    """Après une rotation écrite par NOUS : le jeton d'accès vaut aussi pour les appels résolus
    sur l'ancien secret (même compte, par construction). `resolu`, `neuf` : clés du cache."""
    with verrou:
        cache[resolu] = cache[neuf]


def _place(file: _File) -> tuple[Optional[str], float]:
    """La place d'une attente de plus et sa durée ; (None, 0) quand il n'y en a plus. Appelé
    sous `_GARDE`."""
    if _en_attente >= ATTENTES_EN_TOUT:
        return None, 0.0
    if file.longues < ATTENTES_MAX:
        file.longues += 1
        return "longues", ATTENTE_MAX_S
    if file.courtes < ATTENTES_COURTES_MAX:
        file.courtes += 1
        return "courtes", min(ATTENTE_COURTE_S, ATTENTE_MAX_S)
    return None, 0.0


@contextmanager
def un_a_la_fois(service: str, ligne: tuple) -> Iterator[None]:
    """Le verrou en mémoire d'UNE ligne du coffre, à prendre AVANT la connexion à la base.
    Qui ne l'obtient pas dans son attente (`_place`) est refusé sans avoir rien tenu ni
    envoyé."""
    global _en_attente
    with _GARDE:
        file = _EN_COURS.setdefault((service, *map(str, ligne)), _File())
        pris = file.verrou.acquire(blocking=False)
        place, attente = (None, 0.0) if pris else _place(file)
        if place:
            _en_attente += 1
        partout = not pris and not place and _en_attente >= ATTENTES_EN_TOUT
    if place:
        try:
            pris = file.verrou.acquire(timeout=attente)
        finally:
            with _GARDE:
                setattr(file, place, getattr(file, place) - 1)
                _en_attente -= 1
    if not pris:
        pourquoi = ("The server already has too many calls waiting for a connection to be "
                    "renewed" if partout else
                    f"This {service} connection is busy being renewed by other calls")
        raise McpError(ErrorData(
            code=INVALID_PARAMS,
            message=f"{pourquoi}: nothing was done. Retry in a moment.",
            data={"code": "connection_renewal_busy", "retryable": True}))
    try:
        yield
    finally:
        file.verrou.release()
