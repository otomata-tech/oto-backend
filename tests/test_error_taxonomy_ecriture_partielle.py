"""Un appel qui écrit plusieurs fois, arrêté en route : la phrase de la bibliothèque est servie
seule, jamais l'erreur du fournisseur qui l'a arrêté."""
from __future__ import annotations

import pytest
import requests
from fastmcp.exceptions import ToolError
from mcp.types import INVALID_PARAMS
from oto.tools.common.errors import UpstreamHTTPError
from oto.tools.common.partial_write import PartialWriteError

from oto_mcp import calllog, error_taxonomy, interrupted_write
from oto_mcp.access import credits
from oto_mcp.mcp_errors import McpError

PRIVE = "bulletin-prive.pdf"
CAUSES = [UpstreamHTTPError(s, {"message": f"{PRIVE} refused"}, service="x")
          for s in (400, 401, 402, 403, 429, 500, 504)] + [requests.ReadTimeout(PRIVE)]


def _partielle(cause, *, enveloppe=None, unconfirmed=False):
    try:
        try:
            try:
                raise cause
            except Exception as e:
                raise PartialWriteError("Slack: {sent} of {total} files are sent. Do not send them again.",
                                        done={"sent": 1}, unconfirmed=unconfirmed,
                                        also={"total": 3}) from e
        except PartialWriteError as e:
            if enveloppe is None:
                raise
            raise enveloppe(e) from e
    except Exception as e:
        return e


@pytest.mark.parametrize("enveloppe", [None, lambda e: ToolError(f"Error calling tool 'x': {e}")],
                         ids=["nue", "enveloppee"])
@pytest.mark.parametrize("cause", CAUSES, ids=lambda c: str(getattr(c, "status_code", "delai")))
def test_la_phrase_de_la_bibliotheque_est_servie_seule(cause, enveloppe):
    e = _partielle(cause, enveloppe=enveloppe)
    info = error_taxonomy.classify(e)
    assert (info.code, info.retryable, info.hint) == ("partially_applied", False, None)
    assert info.message == "Slack: 1 of 3 files are sent. Do not send them again."
    assert error_taxonomy._is_expected_error(e)
    assert calllog.error_kind(e) == "partially_applied"
    assert PRIVE not in calllog.erreur_journalisable("x", e)


def test_les_mots_de_l_outil_passent_devant_ceux_de_la_bibliotheque():
    e = _partielle(CAUSES[4], enveloppe=lambda p: McpError(INVALID_PARAMS, f"{p} Look in Drafts."))
    info = error_taxonomy.classify(e)
    assert info.code == "partially_applied"
    assert info.message.endswith("Do not send them again. Look in Drafts.")


@pytest.mark.parametrize("unconfirmed", [True, False])
@pytest.mark.parametrize("cause", CAUSES, ids=lambda c: str(getattr(c, "status_code", "delai")))
def test_un_recu_dit_si_la_derniere_ecriture_a_pu_aboutir(cause, unconfirmed):
    lu = interrupted_write.read(_partielle(cause, unconfirmed=unconfirmed))
    assert (lu.code, lu.unconfirmed) == ("partially_applied", unconfirmed)
    assert PRIVE not in lu.message


@pytest.mark.parametrize("cause", CAUSES, ids=lambda c: str(getattr(c, "status_code", "delai")))
def test_un_appel_qui_a_ecrit_n_est_pas_rembourse(cause):
    assert credits.refus_net({"envoye": True}, _partielle(cause)) is False
