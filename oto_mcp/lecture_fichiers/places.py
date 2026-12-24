"""Combien de fichiers se lisent EN MÊME TEMPS, pour qui, et combien de temps on attend.

Deux règles : `SIMULTANEES` lectures pour tout le serveur, et une seule par COMPTE (la
personne pour qui on lit, `compte`), qui peut en faire attendre une autre. La place
suivante reste donc libre pour quelqu'un d'autre.

L'attente se fait dans le fil de l'appelant : elle est bornée en durée et en nombre, pour
que des attentes ne prennent pas tout le pool dont dépend le code synchrone. Elle suit
l'ordre d'arrivée, un compte déjà servi laissant passer le suivant."""
from __future__ import annotations

import contextlib
import threading

SIMULTANEES = 2
ATTENTE_S = 10
FILE_MAX = 12

_etat = threading.Condition()
_servis: set[str] = set()          # les comptes qui tiennent une place
_file: list[str] = []              # ceux qui attendent, un rang par compte


class LectureOccupee(RuntimeError):
    """Pas de place à temps : rien n'a été lu, le même appel passera plus tard."""

    def __init__(self, raison: str = "d'autres fichiers sont en cours de lecture") -> None:
        super().__init__(f"{raison} : relance le même appel dans quelques secondes")


class CompteOccupe(LectureOccupee):
    """Ce compte a déjà une lecture en cours et une autre en attente."""

    def __init__(self) -> None:
        super().__init__("deux de tes fichiers sont déjà en cours de lecture ou en attente, "
                         "et ils se lisent un par un")


def _son_tour(compte: str) -> bool:
    """Une place est libre, et `compte` est le premier de la file à pouvoir la prendre
    (personne avant lui, s'il n'y est pas)."""
    if len(_servis) >= SIMULTANEES or compte in _servis:
        return False
    return next((c for c in _file if c not in _servis), compte) == compte


def _attendre(compte: str) -> None:
    if compte in _file:
        raise CompteOccupe()
    if len(_file) >= FILE_MAX:
        raise LectureOccupee()
    _file.append(compte)
    try:
        if not _etat.wait_for(lambda: _son_tour(compte), timeout=ATTENTE_S):
            raise LectureOccupee()
    finally:
        _file.remove(compte)
        _etat.notify_all()         # le suivant de la file a peut-être son tour


@contextlib.contextmanager
def place(compte: str):
    """Tient la place de `compte` le temps du bloc, ou lève `LectureOccupee`."""
    with _etat:
        if not _son_tour(compte):
            _attendre(compte)
        _servis.add(compte)
    try:
        yield
    finally:
        with _etat:
            _servis.discard(compte)
            _etat.notify_all()
