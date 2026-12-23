"""Phantombuster : les espaces autour de l'identifiant d'une exécution tombent avant l'appel."""
from __future__ import annotations

import asyncio

import pytest
from fastmcp import FastMCP
from oto.tools.phantombuster.client import PhantombusterClient

from oto_mcp import access
from oto_mcp.tools import phantombuster


@pytest.mark.parametrize("nom", ["phantombuster_get_container", "phantombuster_container_results",
                                 "phantombuster_container_output"])
def test_les_espaces_autour_de_l_identifiant_tombent(monkeypatch, nom):
    demandes = []
    monkeypatch.setattr(access, "resolve_api_key", lambda *a, **k: ("k", False))
    monkeypatch.setattr(PhantombusterClient, "get_container", lambda self, i: demandes.append(i) or {})
    m = FastMCP("banc")
    phantombuster.register(m)
    asyncio.run(m.get_tool(nom)).fn(container_id=" 1234567890\n")
    assert demandes == ["1234567890"]
