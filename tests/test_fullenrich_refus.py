"""FullEnrich : un refus de la relève dit le statut et un motif connu, jamais le corps reçu.

Aucun accès réseau : l'envoi de `requests` est remplacé.
"""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest
import requests
from fastmcp import FastMCP
from requests.adapters import HTTPAdapter

from oto_mcp import access, error_taxonomy
from oto_mcp.mcp_errors import McpError
from oto_mcp.tools import fullenrich

ID = "2db5ea61-1752-42cf-8ea1-ab1da060cd0a"
TEXTE = f"texte du fournisseur {ID}"


@pytest.fixture
def repondre(monkeypatch):
    """Fixe ce que le fournisseur répond, et rend l'appel de la relève."""
    monkeypatch.setattr(access, "resolve_credential", lambda *a, **k: SimpleNamespace(
        key="k", is_platform=False, mode="org", entity_id="7"))

    def relever(statut, corps):
        def envoyer(self, demande, **kw):
            r = requests.Response()
            r.status_code, r.url, r.request = statut, demande.url, demande
            r._content = (corps if isinstance(corps, str) else json.dumps(corps)).encode()
            return r
        monkeypatch.setattr(HTTPAdapter, "send", envoyer)
        m = FastMCP("banc")
        fullenrich.register(m)
        return asyncio.run(m.get_tool("fullenrich_result")).fn(enrichment_id=ID)
    return relever


@pytest.mark.parametrize("corps", [{"code": "error.x", "message": TEXTE}, [TEXTE], TEXTE])
@pytest.mark.parametrize("statut, dit", [
    (400, "request refused"), (401, "API key was rejected"), (402, "insufficient credits"),
    (403, "may not read"), (404, "request refused"), (429, "too many requests"),
    (500, "temporarily unavailable"), (502, "temporarily unavailable")])
def test_le_refus_dit_le_statut_et_un_motif_connu(repondre, statut, dit, corps):
    with pytest.raises(McpError) as e:
        repondre(statut, corps)
    message = e.value.error.message
    assert e.value.error.data == {"code": "fullenrich_upstream_error", "retryable": True}
    assert f"HTTP {statut}" in message and dit in message
    assert "texte" not in message and "error.x" not in message and ID not in message


def test_un_solde_a_sec_reste_nomme(repondre):
    with pytest.raises(McpError, match="insufficient credits"):
        repondre(200, {"status": "CREDITS_INSUFFICIENT"})


@pytest.mark.parametrize("statut, corps, dit", [
    (400, {"code": "error.enrichment.in_progress"}, "IN_PROGRESS"),
    (429, {"code": "error.rate.limit"}, "RATE_LIMIT")])
def test_un_travail_en_cours_reste_un_statut(repondre, statut, corps, dit):
    out = repondre(statut, corps)
    assert out["done"] is False and out["status"] == dit


def test_un_travail_inconnu_reste_un_refus_nomme(repondre):
    with pytest.raises(McpError) as e:
        repondre(404, {"code": "error.enrichment.not_found", "message": TEXTE})
    assert e.value.error.data["code"] == "fullenrich_job_not_found"


@pytest.mark.parametrize("statut", [401, 402, 429, 502])
def test_le_classement_de_l_erreur_lit_encore_le_statut(repondre, statut):
    with pytest.raises(McpError) as e:
        repondre(statut, TEXTE)
    assert error_taxonomy.upstream_status_in_chain(e.value) == statut
