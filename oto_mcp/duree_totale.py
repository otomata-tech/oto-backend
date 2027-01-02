"""La durée TOTALE d'un échange HTTP.

`timeout=` de `requests` borne chaque lecture, pas l'échange entier. Ici, au terme de la
durée, les sockets de l'échange sont coupées : la lecture en cours rend la main.

Le transport épinglé déclare les sockets qu'il ouvre ou réutilise (`tenir`). Ce qui est lu
après une coupure peut être tronqué : l'appelant regarde `echue` avant de s'en servir.
"""
from __future__ import annotations

import socket
import threading
from contextlib import contextmanager, suppress
from contextvars import ContextVar
from typing import Iterator, Optional


class Coupure:
    def __init__(self) -> None:
        self._verrou = threading.Lock()
        self._prises: list[socket.socket] = []
        self.echue = False

    def tenir(self, sock: socket.socket) -> None:
        # Un double : TLS détache la socket d'origine, et refuse `dup()` sur la sienne.
        prise = socket.fromfd(sock.fileno(), sock.family, sock.type)
        with self._verrou:
            self._prises.append(prise)
            if self.echue:
                _couper(prise)

    def couper(self) -> None:
        with self._verrou:
            self.echue = True
            for prise in self._prises:
                _couper(prise)

    def fermer(self) -> None:
        with self._verrou:
            for prise in self._prises:
                prise.close()
            self._prises.clear()


def _couper(prise: socket.socket) -> None:
    # noqa: SILENT — déjà fermée par l'autre bout : il n'y a plus rien à couper
    with suppress(OSError):
        prise.shutdown(socket.SHUT_RDWR)


_COURANTE: ContextVar[Optional[Coupure]] = ContextVar("duree_totale", default=None)


@contextmanager
def au_plus(secondes: float) -> Iterator[Coupure]:
    """L'échange mené dans ce bloc est coupé au bout de `secondes`."""
    coupure = Coupure()
    jeton = _COURANTE.set(coupure)
    alarme = threading.Timer(secondes, coupure.couper)
    alarme.daemon = True
    alarme.start()
    try:
        yield coupure
    finally:
        alarme.cancel()
        _COURANTE.reset(jeton)
        coupure.fermer()


def tenir(sock: socket.socket) -> None:
    """Déclare une socket de l'échange en cours, s'il est borné."""
    if (coupure := _COURANTE.get()) is not None:
        coupure.tenir(sock)


def echue() -> bool:
    coupure = _COURANTE.get()
    return coupure is not None and coupure.echue
