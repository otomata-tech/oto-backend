"""Une erreur MCP d'outil part en RÉSULTAT d'erreur (`isError`), jamais en erreur JSON-RPC.

C'est le contrat que servait l'SDK `mcp` 1.x : son gestionnaire de `tools/call` attrapait
toute exception de l'outil et rendait `CallToolResult(isError=True)`, son message en texte.
Le modèle LIT ce texte : c'est par lui qu'un refus nommé (`McpError` curée par
`ErrorEnvelopeMiddleware`) lui dit quoi corriger.

Sous FastMCP 4 / mcp 2.x, le gestionnaire de `tools/call` ne rend en résultat d'erreur que
les `FastMCPError` (`ToolError`…) ; une `MCPError` levée par la chaîne part en erreur
JSON-RPC -32603, que plusieurs hôtes ne montrent pas au modèle. Ce middleware, LE PLUS
EXTERNE de la chaîne, relève l'erreur MCP en `ToolError` portant le même message et
chaînée sur elle (`from`) : sur le fil, le client reçoit le résultat d'erreur d'avant ;
un appelant en processus (`FastMCP.call_tool`) reçoit toujours une exception, dont la
cause est l'erreur d'origine. Tout ce qui est au-dessous (journal, Sentry, enveloppe)
voit l'exception d'origine.

Restent des erreurs JSON-RPC, comme le veut le protocole : `UrlElicitationRequiredError`
(-32042, le client ouvre l'URL) et une capacité de client manquante (-32021).
"""
from __future__ import annotations

from fastmcp.exceptions import ToolError
from fastmcp.server.middleware import Middleware
from ..mcp_errors import ErreurAmont, UrlElicitationRequiredError
from .sans_surrogate import nettoyer

_RESTENT_SUR_LE_FIL = frozenset({-32042, -32021})


class ErreurEnResultatMiddleware(Middleware):
    async def on_call_tool(self, context, call_next):
        try:
            return await call_next(context)
        except UrlElicitationRequiredError:
            raise
        except ErreurAmont as erreur:
            if erreur.code in _RESTENT_SUR_LE_FIL:
                raise
            raise ToolError(nettoyer(erreur.message)) from erreur
