"""Le protocole MCP 2026-07-28 n'est servi que si l'instance l'ouvre (`OTO_MCP_PROTOCOLE_2026`).

FastMCP 4 sert les deux ères sur le même `/mcp` : le handshake (`initialize`, jusqu'à
2025-11-25) et l'ère sans état (`server/discover`, 2026-07-28). Sur la seconde, rien de ce
qui se compose au handshake n'existe — `on_initialize` n'est jamais appelé : ni les
instructions de l'org, ni la denylist d'outils de la session. Tant que cette surface n'est
pas portée, elle reste FERMÉE.

Fermée, l'instance répond comme un serveur d'avant FastMCP 4 : `server/discover` →
`-32601 Method not found`. Un client récent (sonde `server/discover`, puis repli sur
`initialize` à toute erreur JSON-RPC — la règle de négociation des SDK) se connecte alors
par le handshake, exactement comme aujourd'hui. Une requête qui porte déjà l'ère 2026
(client épinglé, sans sonde) reçoit le même refus.

Réglage d'instance, non posé = fermé ; `on` ouvre. Une valeur illisible refuse le
démarrage (`verifier_reglages`), jamais lue « fermé » ou « ouvert » en silence.
"""
from __future__ import annotations

import os

from fastmcp.server.middleware import Middleware
from mcp.types import METHOD_NOT_FOUND
from mcp_types.version import MODERN_PROTOCOL_VERSIONS

from ..mcp_errors import McpError

ENV = "OTO_MCP_PROTOCOLE_2026"
_VALEURS = {"": False, "off": False, "on": True}


class ReglageIllisible(RuntimeError):
    pass


def ouvert() -> bool:
    """Vrai si l'instance sert l'ère 2026-07-28. Lit l'environnement à chaque appel."""
    brut = os.environ.get(ENV, "").strip().lower()
    if brut not in _VALEURS:
        raise ReglageIllisible(
            f"{ENV}={brut!r} : valeurs admises « on » ou « off » (non posé = off).")
    return _VALEURS[brut]


def verifier_reglages() -> None:
    """Au démarrage : une valeur illisible refuse de démarrer."""
    ouvert()


def _ere_moderne(context) -> bool:
    if getattr(context, "method", None) == "server/discover":
        return True
    ctx = getattr(context, "fastmcp_context", None)
    rc = getattr(ctx, "request_context", None) if ctx is not None else None
    return getattr(rc, "protocol_version", None) in MODERN_PROTOCOL_VERSIONS


class ProtocoleModerneMiddleware(Middleware):
    """Le PLUS EXTERNE de la chaîne : refuse toute requête de l'ère 2026-07-28 tant que
    l'instance ne l'ouvre pas, avant qu'aucun autre middleware ne la voie."""

    async def on_request(self, context, call_next):
        if _ere_moderne(context) and not ouvert():
            raise McpError(METHOD_NOT_FOUND, "Method not found")
        return await call_next(context)
