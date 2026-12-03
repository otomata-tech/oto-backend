"""L'ère MCP 2026-07-28 est fermée par défaut (`OTO_MCP_PROTOCOLE_2026`), ouverte sur `on`."""
from __future__ import annotations

import asyncio

import pytest
from fastmcp import Client, FastMCP

from oto_mcp.middleware import protocole_moderne
from oto_mcp.middleware.protocole_moderne import ProtocoleModerneMiddleware


def _serveur() -> FastMCP:
    m = FastMCP("banc", instructions="STATIQUE")
    m.add_middleware(ProtocoleModerneMiddleware())

    @m.tool
    def ping() -> str:
        return "pong"
    return m


def _appel(mode: str) -> str:
    async def go():
        async with Client(_serveur(), mode=mode) as c:
            return (await c.call_tool("ping", {})).content[0].text
    return asyncio.run(go())


def test_fermee_par_defaut_l_ere_2026_est_refusee(monkeypatch):
    monkeypatch.delenv(protocole_moderne.ENV, raising=False)
    with pytest.raises(Exception, match="Method not found"):
        _appel("2026-07-28")


def test_fermee_le_handshake_passe(monkeypatch):
    monkeypatch.setenv(protocole_moderne.ENV, "off")
    assert _appel("legacy") == "pong"


def test_ouverte_l_ere_2026_est_servie(monkeypatch):
    monkeypatch.setenv(protocole_moderne.ENV, "on")
    assert _appel("2026-07-28") == "pong"


def test_une_valeur_illisible_refuse_le_demarrage(monkeypatch):
    monkeypatch.setenv(protocole_moderne.ENV, "oui")
    with pytest.raises(protocole_moderne.ReglageIllisible):
        protocole_moderne.verifier_reglages()
