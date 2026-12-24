"""Combien de fichiers se lisent EN MÊME TEMPS, et combien de temps on attend son tour.

Le plafond vaut pour tout le processus serveur, quel que soit l'appelant. L'attente se
fait dans le fil de l'appelant : elle est donc bornée deux fois, en durée et en nombre,
pour que des attentes ne prennent pas tout le pool dont dépend le code synchrone."""
from __future__ import annotations

import contextlib
import threading

SIMULTANEES = 2
ATTENTE_S = 10
FILE_MAX = 12

_places = threading.BoundedSemaphore(SIMULTANEES)
_verrou = threading.Lock()
_en_attente = 0


class LectureOccupee(RuntimeError):
    """Pas de place à temps : rien n'a été lu, le même appel passera plus tard."""

    def __init__(self) -> None:
        super().__init__("d'autres fichiers sont en cours de lecture : relance le même "
                         "appel dans quelques secondes")


def _attendre() -> bool:
    global _en_attente
    with _verrou:
        if _en_attente >= FILE_MAX:
            return False
        _en_attente += 1
    try:
        return _places.acquire(timeout=ATTENTE_S)
    finally:
        with _verrou:
            _en_attente -= 1


@contextlib.contextmanager
def place():
    """Tient une place le temps du bloc, ou lève `LectureOccupee`."""
    if not (_places.acquire(blocking=False) or _attendre()):
        raise LectureOccupee()
    try:
        yield
    finally:
        _places.release()
