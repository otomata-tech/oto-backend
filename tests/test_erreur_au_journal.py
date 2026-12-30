"""L'erreur d'une ligne du journal ne garde d'une adresse que son hôte."""
from __future__ import annotations

import time

import pytest

from oto_mcp import journal_secrets as js
from oto_mcp.db import usage

V = "valeur-d-essai-0123"


def _ecrite(erreur, args=None):
    """`(error, args)` tels que l'insertion les pose."""
    valeurs = usage._valeurs_tool_call({"tool": "essai", "error": erreur, "args": args})
    return valeurs[7], valeurs[5]


@pytest.mark.parametrize("texte,attendu", [
    (f"503 for url: https://a.test/clients/{V}?q={V}#{V}", "503 for url: https://a.test"),
    (f"GET https://a.test/d'{V}?nom=l'{V} refusé", "GET https://a.test refusé"),
    (f"GET https://a.test/\"{V}/<{V}>?q=\"{V} refusé", "GET https://a.test refusé"),
    (f"GET https://u:p'{V}@a.test:8443/x refusé", "GET https://a.test:8443 refusé"),
    (f"Max retries exceeded with url: /clients/{V}?q={V} (Caused by X)",
     "Max retries exceeded with url: [redacted] (Caused by X)"),
    (f"Invalid URL '/clients/{V}': No scheme supplied",
     "Invalid URL [redacted]: No scheme supplied"),
    (f"https://{V}.share.actuel.test/mcp a répondu 500",
     "https://[redacted].share.actuel.test a répondu 500"),
    ("not_found: aucune ligne", "not_found: aucune ligne"),
])
def test_une_erreur(monkeypatch, texte, attendu):
    monkeypatch.setenv("OTO_PROJECT_DOMAIN", "actuel.test")
    assert _ecrite(texte)[0] == attendu


@pytest.mark.parametrize("signe", ["'", '"', "<", ">"])
def test_un_secret_masque_l_est_jusqu_au_bout(signe):
    for texte in (f"https://a.test/x?api_key=ab{signe}{V}", f"/x?api_key=ab{signe}{V}",
                  f"https://u:p{signe}{V}@a.test/x", f"https://u:p@{V}@a.test/x"):
        assert V not in js.masquer_urls(texte)
        assert V not in _ecrite(None, {"note": texte})[1] or "://" not in texte


def test_un_argument_garde_son_adresse():
    assert "https://a.test/page?nom=x" in _ecrite(None, {"note": "https://a.test/page?nom=x"})[1]


@pytest.mark.parametrize("motif", ["a-", "a://", "a://b@", "?", "a://b/", "with url: "])
def test_le_cout_reste_lineaire(motif):
    debut = time.monotonic()
    js.erreur_au_journal(motif * (200_000 // len(motif)))
    assert time.monotonic() - debut < 2
