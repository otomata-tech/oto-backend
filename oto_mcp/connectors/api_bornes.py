"""What one call to a Custom API may take from the server: a place, and a time.

Every call holds a worker thread until the target answers, and every synchronous tool shares
the server's. Calls in progress are counted three times:
`EN_COURS` per card (its vault row), `PAR_ORG` for all the cards of an organization, its
teams' and members' included, `EN_TOUT` for the server. A call with no place waits
`ATTENTE_S` for one. A wait holds a thread too: past `ATTENTES_PAR_CARTE`, or
`ATTENTES_EN_TOUT`, the call is refused at once. A refused call sent nothing.

A call that got its place ends within `DUREE_S`, sign-in and download included: past it, its
connections are cut (`duree_totale`), whatever the server is still sending. Wait and call
together end before the tool's own time limit (`bornes_processus.OUTIL_S`), so the caller
reads this refusal, which says what to do.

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
PAR_ORG = 12
EN_TOUT = 16
ATTENTES_PAR_CARTE = 4
ATTENTES_EN_TOUT = 8
ATTENTE_S = 3
DUREE_S = 110

_etat = threading.Condition()
_en_cours: Counter = Counter()      # by card, by organization, and in all
_en_attente: Counter = Counter()    # by card, and in all


class BorneAtteinte(ValueError):
    """A named refusal, safe to show: the caller of each face translates it."""

    def __init__(self, code: str, message: str, *, retryable: bool) -> None:
        super().__init__(message)
        self.code, self.retryable = code, retryable


def _occupee(pleine: str) -> BorneAtteinte:
    return BorneAtteinte(
        "api_busy", f"{pleine}, and no place came free: nothing was sent. Retry in a few "
        "seconds, or make fewer calls at once", retryable=True)


def _trop_lente() -> BorneAtteinte:
    return BorneAtteinte(
        "api_too_slow", f"the API had not finished answering after {DUREE_S} s: the "
        "connection was cut. A write may have gone through, check it before sending it "
        "again; for a read, ask for less (a filter, a smaller page)", retryable=False)


def _org(row: Optional[tuple]) -> Optional[int]:
    from .api_apps import org_de
    return org_de(str(row[0]), str(row[1])) if row is not None else None


def _comptes(row: Optional[tuple], org: Optional[int]) -> dict:
    """What a call counts in: `{key: (bound, the sentence that says it is full)}`."""
    comptes = {"tout": (EN_TOUT, f"the server already has {EN_TOUT} Custom API calls in "
                                 "progress")}
    if org is not None:
        comptes["org", org] = (PAR_ORG, f"this organization already has {PAR_ORG} Custom "
                                        "API calls in progress, all its cards together")
    if row is not None:
        comptes["carte", row] = (EN_COURS, f"this Custom API already has {EN_COURS} calls "
                                           "in progress")
    return comptes


def _pleine(comptes: dict) -> Optional[str]:
    """The narrowest bound that is full, as a sentence, or None."""
    return next((dite for cle, (borne, dite) in reversed(comptes.items())
                 if _en_cours[cle] >= borne), None)


def _rendre(compteur: Counter, cles) -> None:
    compteur.subtract(cles)
    for cle in cles:
        if not compteur[cle]:
            del compteur[cle]


def _attendre(row: Optional[tuple], comptes: dict) -> None:
    """Under `_etat`: returns once every bound of `comptes` has room, or refuses."""
    pleine = _pleine(comptes)
    if pleine is None:
        return
    if _en_attente["carte", row] >= ATTENTES_PAR_CARTE \
            or _en_attente["tout"] >= ATTENTES_EN_TOUT:
        raise _occupee(pleine)
    attente = [("carte", row), "tout"]
    _en_attente.update(attente)
    try:
        if not _etat.wait_for(lambda: _pleine(comptes) is None, timeout=ATTENTE_S):
            raise _occupee(_pleine(comptes))
    finally:
        _rendre(_en_attente, attente)


@contextmanager
def _place(row: Optional[tuple]) -> Iterator[None]:
    comptes = _comptes(row, _org(row))
    with _etat:
        _attendre(row, comptes)
        _en_cours.update(list(comptes))
    try:
        yield
    finally:
        with _etat:
            _rendre(_en_cours, list(comptes))
            _etat.notify_all()


@contextmanager
def appel(row: Optional[tuple]) -> Iterator[None]:
    """One call to the API of the card `row`; None for a card being tried before it is
    saved, counted in the server's total alone. Raises `BorneAtteinte`."""
    with _place(row), _duree():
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
