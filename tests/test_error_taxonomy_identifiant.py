"""Un identifiant refusé par la bibliothèque avant l'envoi : une entrée invalide, nommée."""
from __future__ import annotations

import pytest
from fastmcp.exceptions import ToolError
from mcp.types import INVALID_PARAMS

from oto_mcp import calllog, error_taxonomy
from tests._refus_de_segment import refus


def _enveloppe(cause: Exception) -> ToolError:
    try:
        raise ToolError(f"Error calling tool 'x': {cause}") from cause
    except ToolError as e:
        return e


@pytest.mark.parametrize("e", [refus(), _enveloppe(refus())])
def test_le_refus_nomme_l_argument_et_dit_quoi_donner(e):
    info = error_taxonomy.classify(e)
    assert (info.code, info.retryable) == ("invalid_input", False)
    assert info.message == f"{refus()} This request was not sent."
    assert info.message.startswith("object_id must not hold a slash")
    assert "as the tool that lists or reads" in info.hint
    assert error_taxonomy.jsonrpc_code(info) == INVALID_PARAMS


@pytest.mark.parametrize("e", [refus(), _enveloppe(refus())])
def test_il_est_attendu_et_le_journal_le_range_en_entree_invalide(e):
    assert error_taxonomy._is_expected_error(e)
    assert calllog.error_kind(e) == "invalid_input"
    assert str(refus()) in calllog.erreur_journalisable("x", e)


@pytest.mark.parametrize("autre", [
    ValueError("object_id must not hold a slash."),
    type("PathSegmentRefused", (ValueError,), {})("object_id must not hold a slash."),
    type("Autre", (ValueError,), {"__module__": "oto.tools.common.path_segment"})("x"),
])
def test_toute_autre_valueerror_reste_une_panne(autre):
    assert error_taxonomy.classify(autre).code == "internal"
    assert not error_taxonomy._is_expected_error(autre)
