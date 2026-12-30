"""Un rapport technique ne garde pas le nom d'un outil inconnu, un texte reçu."""
from __future__ import annotations

import asyncio

from oto_mcp import sentry_setup

VALEUR = "valeurdessai0123456789"


def test_le_nom_d_un_outil_inconnu(monkeypatch):
    from fastmcp import Client, FastMCP
    poses = []
    monkeypatch.setattr(sentry_setup, "_is_expected_error", lambda e: False)
    monkeypatch.setattr(sentry_setup.sentry_sdk.Scope, "set_tag",
                        lambda self, k, v: poses.append((k, v)))
    m = FastMCP("essai")
    m.add_middleware(sentry_setup.SentryToolErrorMiddleware())

    async def _go():
        async with Client(m) as c:
            await c.call_tool(VALEUR, {}, raise_on_error=False)
    asyncio.run(_go())
    assert ("mcp.tool", "unknown_tool") in poses and VALEUR not in str(poses)
