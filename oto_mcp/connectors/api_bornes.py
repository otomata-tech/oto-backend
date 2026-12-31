"""What one call to a Custom API may take from the server: a place, and a time.

Every call holds a worker thread until the target answers. `EN_COURS` calls at most run at
once per card (its vault row); the next ones wait `ATTENTE_S` for a place, then are
refused, nothing sent. A call that got its place ends within `DUREE_S`, sign-in and
download included: past it, its connections are cut (`duree_totale`), a server that keeps
sending a byte now and then included.

`appel(row)` holds both. `borner(client, row)` puts every exchange of an oto-core client
under it: `tools/api.client_for` does it once, for all its callers."""
from __future__ import annotations

import functools
import threading
from collections import Counter
from contextlib import contextmanager
from typing import Iterator, Optional

from .. import duree_totale

EN_COURS = 8
ATTENTE_S = 3
DUREE_S = 180

_etat = threading.Condition()
_en_cours: Counter = Counter()


class BorneAtteinte(ValueError):
    """A named refusal, safe to show: the caller of each face translates it."""

    def __init__(self, code: str, message: str, *, retryable: bool) -> None:
        super().__init__(message)
        self.code, self.retryable = code, retryable


def _occupee() -> BorneAtteinte:
    return BorneAtteinte(
        "api_busy", f"this Custom API already has {EN_COURS} calls in progress and none "
        "ended in time: nothing was sent. Retry in a few seconds, or make fewer calls at "
        "once", retryable=True)


def _trop_lente() -> BorneAtteinte:
    return BorneAtteinte(
        "api_too_slow", f"the API had not finished answering after {DUREE_S} s: the "
        "connection was cut. A write may have gone through, check it before sending it "
        "again; for a read, ask for less (a filter, a smaller page)", retryable=False)


@contextmanager
def _place(row: tuple) -> Iterator[None]:
    with _etat:
        if not _etat.wait_for(lambda: _en_cours[row] < EN_COURS, timeout=ATTENTE_S):
            raise _occupee()
        _en_cours[row] += 1
    try:
        yield
    finally:
        with _etat:
            _en_cours[row] -= 1
            if not _en_cours[row]:
                del _en_cours[row]
            _etat.notify_all()


@contextmanager
def appel(row: Optional[tuple]) -> Iterator[None]:
    """One call to the API of the card `row`. Without a row (a card being tried before it
    is saved), only the time is bounded. Raises `BorneAtteinte`."""
    if row is not None:
        with _place(row), _duree():
            yield
    else:
        with _duree():
            yield


@contextmanager
def _duree() -> Iterator[None]:
    with duree_totale.au_plus(DUREE_S) as coupure:
        try:
            yield
        except Exception:
            if coupure.echue:
                raise _trop_lente() from None
            raise
        if coupure.echue:       # what was read may be cut short
            raise _trop_lente()


def borner(client, row: Optional[tuple]):
    """`client` (oto-core's `HttpConnectorClient`), each of its exchanges under
    `appel(row)`. `get` and `post` go through `request`."""
    for nom in ("request", "request_raw", "get_raw"):
        setattr(client, nom, _sous_borne(getattr(client, nom), row))
    return client


def _sous_borne(faire, row):
    @functools.wraps(faire)
    def borne(*a, **kw):
        with appel(row):
            return faire(*a, **kw)
    return borne
