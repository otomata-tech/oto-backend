"""Les champs libres de Pipecorn ne sont pas gardés en clair au journal des appels."""
from __future__ import annotations

import pytest

from oto_mcp import journal_valeurs

_VALEUR = "Valeur-d-essai-Dupont"


@pytest.mark.parametrize("outil,champs", [
    ("pipecorn", ("firstname", "lastname", "keyword")),
    ("pipecorn_act", ("firstname", "lastname", "keyword", "reason", "companies")),
])
def test_les_champs_libres_se_reduisent(outil, champs):
    args = {c: [{"name": _VALEUR}] if c == "companies" else _VALEUR for c in champs}
    reduits = journal_valeurs.reduire(outil, {**args, "op": "x"})
    assert _VALEUR not in str(reduits) and reduits["op"] == "x"


def test_par_l_appel_relaye_aussi():
    appel = {"name": "pipecorn_act", "arguments": {"op": "x", "reason": _VALEUR}}
    assert _VALEUR in list(journal_valeurs.valeurs("oto_call", appel))
