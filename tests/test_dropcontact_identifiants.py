"""Dropcontact : l'identifiant d'un lot est jugé avant la clé.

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
ADMIS = [ID, "2db5ea61-1752-42cf-8ea1-ab1da060cd0a", "Ab3_" * 2, "a" * 128]
REFUSES = ["", "../x?", "../x#", "x%2f..", "../x", "..", ".", "x", f"{ID}/", f"{ID}?a=1", f"{ID}#", f"{ID}\n",
           f" {ID}", f"{ID}/../x", f"{ID}%2f..", f"/{ID}", f"{ID};a", f"{ID}.", f"{ID}\\x", f"{ID}\x00",
           f"{ID}é", "a" * 7, "a" * 129]


@pytest.fixture
def banc(monkeypatch):
    """Les requêtes parties et le nombre de clés résolues."""
    class _Envois(list):
        cles = 0
    banc = _Envois()

    def cle(*a, **k):
        banc.cles += 1
        return ("k", False)

    def envoyer(self, demande, **kw):
        banc.append((demande.method, demande.url))
        r = requests.Response()
        r.status_code, r.url, r.request = 200, demande.url, demande
        r._content = json.dumps({"success": True, "data": [], "credits_left": 3}).encode()
        return r
    monkeypatch.setattr(access, "resolve_api_key", cle)
    monkeypatch.setattr(HTTPAdapter, "send", envoyer)
    return banc


def _resultat(request_id, **k):
    m = FastMCP("banc")
    dropcontact.register(m)
    return asyncio.run(m.get_tool("dropcontact_result")).fn(request_id=request_id, **k)


@pytest.mark.parametrize("force, suite", [(False, ""), (True, "?forceResults=true")])
@pytest.mark.parametrize("donne", ADMIS)
def test_l_identifiant_part_tel_quel(banc, donne, force, suite):
    assert _resultat(donne, force_results=force) == {"done": True, "credits_left": 3, "profiles": []}
    assert banc == [("GET", f"https://api.dropcontact.com/v1/enrich/all/{donne}{suite}")]


@pytest.mark.parametrize("force", [False, True])
@pytest.mark.parametrize("donne", REFUSES)
def test_toute_autre_valeur_est_refusee_avant_la_cle(banc, donne, force):
    with pytest.raises(McpError, match="`request_id`.*not sent.*dropcontact_enrich"):
        _resultat(donne, force_results=force)
    assert banc == [] and banc.cles == 0
