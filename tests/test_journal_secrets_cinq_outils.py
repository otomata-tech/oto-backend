"""Les arguments secrets de cinq outils n'entrent au journal des appels qu'en empreinte."""
from __future__ import annotations

import ast
import pathlib

import pytest

from oto_mcp import calllog, journal_secrets

VALEUR = "valeur-d-essai-0123456789"
RACINE = pathlib.Path(__file__).resolve().parent.parent / "oto_mcp"

CAS = [
    ("linear_webhook", "secret", VALEUR),
    ("tally_webhook", "signing_secret", VALEUR),
    ("tally_webhook", "http_headers", [{"name": "Authorization", "value": VALEUR}]),
    ("fireflies_live_meeting", "meeting_password", VALEUR),
    ("linkedin_unipile_act", "shared_secret", VALEUR),
    ("oto_org_settings", "salt", VALEUR),
]


@pytest.mark.parametrize("outil,argument,valeur", CAS)
def test_en_direct_et_par_oto_call(outil, argument, valeur):
    arguments = {"op": "set", argument: valeur}
    direct = calllog.truncated_args(arguments, tool=outil)
    assert direct == {"op": "set", argument: journal_secrets.mask(valeur)}
    relaye = calllog.truncated_args({"name": outil, "arguments": arguments}, tool="oto_call")
    assert VALEUR not in str(relaye)
    assert "'op': 'set'" in relaye["arguments"]


@pytest.mark.parametrize("outil,argument,valeur", CAS)
def test_l_argument_declare_existe(outil, argument, valeur):
    """Un argument renommé dans l'outil laisserait la déclaration sans effet."""
    if outil == "oto_org_settings":
        from oto_mcp.capabilities.org_console import OrgSettingsInput
        noms = set(OrgSettingsInput.model_fields)
    else:
        (fonction,) = [n for f in RACINE.glob("tools/*.py")
                       if f"def {outil}(" in (texte := f.read_text(encoding="utf-8"))
                       for n in ast.walk(ast.parse(texte))
                       if isinstance(n, ast.FunctionDef) and n.name == outil]
        noms = {a.arg for a in [*fonction.args.args, *fonction.args.kwonlyargs]}
    assert argument in noms
