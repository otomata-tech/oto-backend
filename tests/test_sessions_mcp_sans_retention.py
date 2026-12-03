"""Une session MCP ouverte ne retient pas sa dernière réponse — contre le VRAI SDK `mcp`.

Sous `mcp` 1.28–1.30, la tâche `message_router` du transport Streamable HTTP gardait le
dernier message acheminé dans ses variables locales : une session ouverte retenait sa
dernière réponse jusqu'à sa fermeture, et l'enveloppe `sessions_mcp` la libérait. Sous
`mcp` 2.x, la session est pilotée par `serve_loop` et ne retient plus rien : l'enveloppe
est retirée. Ce témoin rougit le jour où l'SDK recommence à retenir (`docs/monitoring.md`).
"""
from __future__ import annotations

import gc

import anyio
import httpx

_GROS = 3_000_000
_ENTETES = {"accept": "application/json, text/event-stream",
            "content-type": "application/json"}


def _vivants() -> int:
    gc.collect()
    return sum(1 for o in gc.get_objects()
               if isinstance(o, (str, bytes)) and len(o) >= _GROS)


def test_une_session_ouverte_ne_retient_pas_sa_derniere_reponse():
    from fastmcp import FastMCP

    serveur = FastMCP("banc")

    @serveur.tool
    def gros() -> str:
        return "x" * _GROS

    face = serveur.http_app(path="/mcp")

    async def scene() -> tuple[int, int, int]:
        async with face.router.lifespan_context(face):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=face),
                                         base_url="http://localhost") as client:
                r = await client.post("/mcp", headers=_ENTETES, json={
                    "jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
                        "protocolVersion": "2025-06-18", "capabilities": {},
                        "clientInfo": {"name": "banc", "version": "0"}}})
                entetes = dict(_ENTETES, **{"mcp-session-id": r.headers["mcp-session-id"]})
                await client.post("/mcp", headers=entetes, json={
                    "jsonrpc": "2.0", "method": "notifications/initialized"})
                avant = _vivants()
                r = await client.post("/mcp", headers=entetes, json={
                    "jsonrpc": "2.0", "id": 2, "method": "tools/call",
                    "params": {"name": "gros", "arguments": {}}})
                taille = len(r.text)
                del r
                for _ in range(20):
                    await anyio.sleep(0.01)
                # La session est toujours ouverte ici : c'est ce cas qui retenait.
                return avant, taille, _vivants()

    avant, taille, apres = anyio.run(scene)
    assert taille > _GROS
    assert apres == avant, (
        "l'SDK retient de nouveau la dernière réponse d'une session ouverte : "
        "rétablir une libération (historique : `sessions_mcp`, retiré sous mcp 2.x)")
