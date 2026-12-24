"""Ce que les fichiers en cours de traitement occupent EN MÉMOIRE dans le serveur.

`TOTAL` octets pour toute l'instance, `PART_D_UN_COMPTE` au plus pour une personne : un
fichier de 100 Mo passe donc toujours à côté d'un compte qui a pris toute sa part. Le poids
d'un fichier se retient AVANT de le télécharger, et se rend quand l'appel a fini de s'en
servir : téléchargement, attente d'une place (`places.py`), lecture, dépôt de l'original.

- `fichier(compte)` ouvre le bloc pendant lequel l'appel tient UN fichier ;
- `annoncer(octets)`, avant le téléchargement, attend que ce poids tienne ;
- `ajuster(octets)`, une fois le fichier là, remplace l'annonce par le poids réel ;
- `fichier_present(compte, octets)`, pour un fichier reçu sans annonce (un dépôt) : il est
  déjà en mémoire, l'attendre l'y garderait. Il est compté, ou refusé tout de suite.

Hors d'un bloc `fichier`, `annoncer` et `ajuster` sont sans effet. Un bloc ouvert dans un
autre est le même fichier. L'attente se fait dans le fil de l'appelant : elle est bornée en
durée et en nombre, et n'a lieu que les mains vides, donc jamais en cercle."""
from __future__ import annotations

import contextlib
import threading
from collections import deque
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Callable, Optional

from .places import LectureOccupee, refuser_si_relevee

_MO = 1024 * 1024
TOTAL = 256 * _MO
PART_D_UN_COMPTE = 150 * _MO
#: Un petit fichier compte au moins cela : ses copies de passage, et un nombre borné de
#: fichiers à la fois (`FICHIERS_MAX`).
PLANCHER = 16 * _MO
FICHIERS_MAX = TOTAL // PLANCHER
ATTENTE_S = 10
FILE_MAX = 12
ATTENTES_PAR_COMPTE = 8


@dataclass(eq=False)
class _Fichier:
    compte: str
    octets: int = 0
    demande: int = 0
    ouvert: bool = True


_etat = threading.Condition()
_tenus: set[_Fichier] = set()
_attentes: deque[_Fichier] = deque()
_courant: ContextVar[Optional[_Fichier]] = ContextVar("fichier_en_memoire", default=None)


def _part(compte: str) -> int:
    return sum(f.octets for f in _tenus if f.compte == compte)


def _distribuer() -> None:
    """Sert les demandes dans l'ordre. Celle dont le COMPTE est à sa part laisse passer les
    suivantes ; celle qui attend le total les retient, sans quoi les petits fichiers
    feraient attendre un gros sans fin."""
    for f in list(_attentes):
        if _part(f.compte) + f.demande > PART_D_UN_COMPTE:
            continue
        if sum(t.octets for t in _tenus) + f.demande > TOTAL:
            return
        _attentes.remove(f)
        f.octets = f.demande
        _tenus.add(f)
        _etat.notify_all()


def _retenir(f: _Fichier, octets: int) -> None:
    refuser_si_relevee()
    f.demande = min(max(octets, PLANCHER), PART_D_UN_COMPTE)
    with _etat:
        _attentes.append(f)
        _distribuer()
        if f in _tenus:
            return
        try:
            if sum(a.compte == f.compte for a in _attentes) > ATTENTES_PAR_COMPTE:
                raise LectureOccupee(f"{ATTENTES_PAR_COMPTE} de tes fichiers attendent déjà "
                                     "leur tour, le maximum")
            if len(_attentes) > FILE_MAX or not _etat.wait_for(lambda: f in _tenus,
                                                               timeout=ATTENTE_S):
                raise LectureOccupee("d'autres fichiers sont en cours de traitement")
        finally:
            if f not in _tenus:
                _attentes.remove(f)
                _distribuer()


def _en_cours() -> Optional[_Fichier]:
    f = _courant.get()
    return f if f is not None and f.ouvert else None


def annoncer(octets: int) -> None:
    """Retient `octets` pour le fichier du bloc, avant de le télécharger, ou lève
    `LectureOccupee`. Une seconde annonce ajuste la première sans attendre."""
    f = _en_cours()
    if f is None:
        return
    if f in _tenus:
        ajuster(octets)
    else:
        _retenir(f, octets)


def _compter(f: _Fichier, octets: int) -> None:
    with _etat:
        f.octets = max(octets, PLANCHER)
        if (_part(f.compte) + f.octets > PART_D_UN_COMPTE
                or sum(t.octets for t in _tenus) + f.octets > TOTAL):
            raise LectureOccupee("d'autres fichiers sont en cours de traitement")
        _tenus.add(f)


def ajuster(octets: int) -> None:
    """Le poids réel du fichier, en mémoire désormais : ne refuse et n'attend jamais."""
    f = _en_cours()
    if f is None:
        return
    with _etat:
        f.octets = max(octets, PLANCHER)
        _tenus.add(f)
        _distribuer()


def fichier(compte: str, octets: int = 0):
    """Tient un fichier de `compte` en mémoire le temps du bloc ; avec `octets`, l'annonce
    est faite en entrant. Lève `LectureOccupee`."""
    return _bloc(compte, octets, _retenir)


def fichier_present(compte: str, octets: int):
    """`fichier`, pour un fichier déjà en mémoire : compté sans attendre, ou
    `LectureOccupee` aussitôt."""
    return _bloc(compte, octets, _compter)


@contextlib.contextmanager
def _bloc(compte: str, octets: int, entrer: Callable[[_Fichier, int], None]):
    if _en_cours() is not None:
        if octets:
            ajuster(octets)
        yield
        return
    f = _Fichier(compte)
    jeton = _courant.set(f)
    try:
        if octets:
            entrer(f, octets)
        yield
    finally:
        _courant.reset(jeton)
        with _etat:
            f.ouvert = False
            _tenus.discard(f)
            _distribuer()
