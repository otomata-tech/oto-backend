"""Dropcontact : un refus de la relève dit le statut et un motif connu, jamais le corps reçu.

Aucun accès réseau : l'envoi de `requests` est remplacé.
"""
from __future__ import annotations

import asyncio
import json

import pytest
import requests
from fastmcp import FastMCP
from requests.adapters import HTTPAdapter

from oto_mcp import access
from oto_mcp.mcp_errors import McpError
from oto_mcp.tools import dropcontact

ID = "qzmxkpvlrtdnhwa"
TEXTE = f"texte du fournisseur {ID}"


@pytest.fixture
def repondre(monkeypatch):
    """Fixe ce que le fournisseur répond, et rend l'appel de la relève."""
    monkeypatch.setattr(access, "resolve_api_key", lambda *a, **k: ("k", False))

    def relever(statut, corps):
        def envoyer(self, demande, **kw):
            r = requests.Response()
            r.status_code, r.url, r.request = statut, demande.url, demande
            r._content = (corps if isinstance(corps, str) else json.dumps(corps)).encode()
            return r
        monkeypatch.setattr(HTTPAdapter, "send", envoyer)
        m = FastMCP("banc")
        dropcontact.register(m)
        return asyncio.run(m.get_tool("dropcontact_result")).fn(request_id=ID)
    return relever


@pytest.mark.parametrize("corps", [{"detail": TEXTE}, {"reason": TEXTE, "success": False}, TEXTE])
@pytest.mark.parametrize("statut, dit", [
    (400, "double-check `request_id`"), (401, "rejected the API key"), (403, "quota exceeded"),
    (404, "double-check `request_id`"), (409, "HTTP 409"), (422, "double-check `request_id`"),
    (429, "too many requests"), (500, "temporarily unavailable"), (502, "HTTP 502")])
def test_le_refus_dit_le_statut_et_un_motif_connu(repondre, statut, dit, corps):
    with pytest.raises(McpError) as e:
        repondre(statut, corps)
    message = e.value.error.message
    assert str(statut) in message and dit in message
    assert "texte" not in message and ID not in message


def test_un_lot_en_cours_se_dit_dans_les_mots_documentes(repondre):
    out = repondre(200, {"success": False, "reason": f"Request not ready yet {TEXTE}"})
    assert out["done"] is False and out["reason"] == "Request not ready yet, try again in 30 seconds"
    assert "call dropcontact_result again" in out["next_step"]


@pytest.mark.parametrize("corps", [{"success": False, "reason": TEXTE}, {"success": False}, {"credits": 3}])
def test_une_autre_raison_n_est_pas_recopiee(repondre, corps):
    out = repondre(200, corps)
    assert out["done"] is False and out["reason"] == "not an answer Dropcontact documents"
    assert "double-check request_id" in out["next_step"]
