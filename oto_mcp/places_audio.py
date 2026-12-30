"""Audio generations: how many run AT THE SAME TIME.

At most `PAR_ORG` for one organization and `PAR_PROCESSUS` in the process. Beyond: refused
AT ONCE (`Occupe`), never a wait: a generation that waited would hold its thread.

A place is held by the THREAD that generates, and given back when that thread is done,
whatever the outcome. A call abandoned before its end (the deadline of a tool call) does not
stop its thread, so its place comes back only when the generation really ends.

A `threading.Lock`: the tools run in worker threads; it is held only to count.

⚠️ Per process: during a blue/green switch two of them run."""
from __future__ import annotations

import contextlib
import threading
from typing import Hashable, Iterator, Optional

PAR_ORG = 2
PAR_PROCESSUS = 4

_verrou = threading.Lock()
_prises: dict[Hashable, int] = {}


class Occupe(RuntimeError):
    """No place: nothing was started."""


def compte(sub: str, org_id: Optional[int]) -> Hashable:
    """Whose places a call takes: its organization's, else the account's own. The kind is
    part of the key: an account never shares the places of an organization."""
    return ("org", org_id) if org_id is not None else ("compte", sub)


def en_cours() -> int:
    """The generations holding a place."""
    with _verrou:
        return sum(_prises.values())


@contextlib.contextmanager
def place(cle: Hashable) -> Iterator[None]:
    """A place for ONE generation of `cle`, given back on the way out. None left:
    `Occupe`, at once, and nothing is taken."""
    with _verrou:
        if _prises.get(cle, 0) >= PAR_ORG or sum(_prises.values()) >= PAR_PROCESSUS:
            raise Occupe
        _prises[cle] = _prises.get(cle, 0) + 1
    try:
        yield
    finally:
        with _verrou:
            _prises[cle] -= 1
            if not _prises[cle]:
                del _prises[cle]
