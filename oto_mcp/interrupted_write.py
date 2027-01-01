"""An error raised partway through a call that writes several times at a provider.

What was written stays written. Raising then would lose it: the caller, told of the error
alone, calls again and writes twice. The tool answers its receipt instead — what was done,
what failed, what was not attempted — and this module says the error in it, in the words
and under the code the error envelope would have served (`error_taxonomy.classify`).

As long as nothing was written, a tool lets the error through: nothing is lost, and the
envelope says it better.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Optional

from . import error_taxonomy, lost_answer, session_org
from .connectors import health as connector_health

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Interruption:
    code: str
    message: str
    #: The request in flight may have been carried out: no answer said otherwise.
    unconfirmed: bool

    def receipt(self) -> dict:
        """The keys every receipt cut short carries."""
        return {"stopped": self.code, "stopped_because": self.message}

    def failure(self, **what) -> dict:
        """The entry of what failed (`what` names it), saying when it may have been done."""
        return {**what, "error": self.message,
                **({"unconfirmed": True} if self.unconfirmed else {})}


def _unconfirmed(e: Exception, code: str, expected: bool) -> bool:
    """Whether the request `e` interrupted may have been carried out: what the library says
    of a write in several steps, else the rule of every write (`lost_answer`), and the doubt
    for a fault that says nothing of a request."""
    partial = error_taxonomy.partial_write_in_chain(e)
    if partial is not None:
        return partial.unconfirmed
    lost = error_taxonomy.answer_lost(e)
    if lost is not None:
        return lost
    return code == "upstream_timeout" or not expected


def read(e: Exception, *, said: Optional[str] = None) -> Interruption:
    """What `e` says of a call it interrupts. `said`: the connector's own words for it,
    when it has some, in place of the envelope's.

    The receipt replaces the exception, so what the exception would have set off is done
    here: a fault that is not an expected refusal is logged with its trace, and a key the
    provider refused is marked, then taken off the call's trace, or the answer would lift
    the mark at once."""
    import requests

    if isinstance(e, requests.Timeout):
        lu = Interruption("upstream_timeout", "The provider did not answer in time.",
                          lost_answer.outcome_unknown(e) is not False)
    elif (isinstance(e, requests.RequestException)
          and error_taxonomy.upstream_status_in_chain(e) is None):
        lu = Interruption("upstream_unreachable",
                          "The connection failed before the provider's answer was read.",
                          lost_answer.outcome_unknown(e) is not False)
        logger.warning("a call that writes several times lost its provider (%s)",
                       type(e).__name__)
    else:
        info = error_taxonomy.classify(e)
        attendu = error_taxonomy._is_expected_error(e)
        lu = Interruption(info.code, said or info.message, _unconfirmed(e, info.code, attendu))
        if not attendu:
            logger.error("a call that writes several times was interrupted (%s)", info.code,
                         exc_info=e)
    epuise = lu.code == "quota_exhausted"
    if epuise or error_taxonomy.credential_rejected_in_chain(e):
        ligne = (session_org.current_call_trace() or {}).pop("credential_row", None)
        if ligne is not None:
            marquer = (connector_health.marquer_quota_epuise if epuise
                       else connector_health.marquer_rejet_a_l_appel)
            marquer(ligne, lu.message)
    return lu
