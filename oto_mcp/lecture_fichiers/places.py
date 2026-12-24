"""Combien de fichiers se lisent EN MÊME TEMPS, pour qui, et combien de temps on attend.

`SIMULTANEES` lectures pour tout le serveur, une seule par COMPTE (la personne pour qui on
lit, `compte`). Les autres demandes d'un compte attendent, dans deux limites : leur nombre,
et le poids de leurs fichiers, déjà en mémoire. Les comptes sont servis À TOUR DE RÔLE : un
compte qui vient d'être servi repasse derrière ceux qui attendent.

L'attente se fait dans le fil de l'appelant : elle est bornée en durée et en nombre, et le
pool des rendus (`pool.py`) est assez grand pour la contenir toute."""
from __future__ import annotations

import contextlib
import threading
from collections import deque
from dataclasses import dataclass

SIMULTANEES = 2
ATTENTE_S = 10
FILE_MAX = 12
#: Par compte, la lecture en cours non comprise.
ATTENTES_PAR_COMPTE = 4
OCTETS_EN_ATTENTE_PAR_COMPTE = 50 * 1024 * 1024


class LectureOccupee(RuntimeError):
    """Pas de place à temps : rien n'a été lu, le même appel passera plus tard."""

    def __init__(self, raison: str = "d'autres fichiers sont en cours de lecture") -> None:
        super().__init__(f"{raison} : relance le même appel dans quelques secondes")


@dataclass(eq=False)
class _Demande:
    octets: int
    servie: bool = False


_etat = threading.Condition()
_servis: set[str] = set()                       # les comptes qui tiennent une place
_attentes: dict[str, deque[_Demande]] = {}      # par compte, dans l'ordre du tour de rôle


def _refuser_si_plein(compte: str, octets: int) -> None:
    siennes = _attentes.get(compte, ())
    if len(siennes) >= ATTENTES_PAR_COMPTE:
        raise LectureOccupee(f"un de tes fichiers est en cours de lecture et "
                             f"{ATTENTES_PAR_COMPTE} autres attendent, le maximum")
    if octets + sum(d.octets for d in siennes) > OCTETS_EN_ATTENTE_PAR_COMPTE:
        raise LectureOccupee(
            "il faudrait attendre, et tes fichiers en attente dépasseraient "
            f"{OCTETS_EN_ATTENTE_PAR_COMPTE // 1048576} Mo ensemble")
    if sum(map(len, _attentes.values())) >= FILE_MAX:
        raise LectureOccupee()


def _attendre(compte: str, octets: int) -> None:
    _refuser_si_plein(compte, octets)
    demande = _Demande(octets)
    _attentes.setdefault(compte, deque()).append(demande)
    try:
        if not _etat.wait_for(lambda: demande.servie, timeout=ATTENTE_S):
            raise LectureOccupee()
    finally:
        if not demande.servie:
            _retirer(compte, demande)


def _retirer(compte: str, demande: _Demande) -> None:
    _attentes[compte].remove(demande)
    if not _attentes[compte]:
        del _attentes[compte]


def _distribuer() -> None:
    """Donne les places libres : au premier compte du tour qui n'en tient pas, sa demande
    la plus ancienne."""
    while len(_servis) < SIMULTANEES:
        compte = next((c for c in _attentes if c not in _servis), None)
        if compte is None:
            return
        demande = _attentes[compte][0]
        _retirer(compte, demande)
        demande.servie = True
        _servis.add(compte)
        _etat.notify_all()


def _rendre(compte: str) -> None:
    _servis.discard(compte)
    if compte in _attentes:
        _attentes[compte] = _attentes.pop(compte)       # au bout du tour
    _distribuer()


@contextlib.contextmanager
def place(compte: str, octets: int):
    """Tient la place de `compte` le temps du bloc, ou lève `LectureOccupee`. `octets` : le
    poids du fichier, compté seulement s'il doit attendre."""
    with _etat:
        if len(_servis) < SIMULTANEES and compte not in _servis:
            _servis.add(compte)
        else:
            _attendre(compte, octets)
    try:
        yield
    finally:
        with _etat:
            _rendre(compte)
