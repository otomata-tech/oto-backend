"""Un outil réservé à une interface d'app n'est pas listé au modèle.

Un outil `@app.tool()` d'une `FastMCPApp` (`meta.fastmcp.app` posé et
`meta.ui.visibility == ["app"]`) sert un écran : ses boutons l'appellent, le modèle ne doit
pas le voir. FastMCP 3 le retirait de `tools/list`, et l'écran l'appelait par un nom
HACHÉ ; FastMCP 4 le liste sous son nom et l'accepte par ce nom, en laissant le filtre à
l'hôte (spec MCP Apps). Ce module garde le comportement d'avant : absent de la liste
(`SansOutilsDInterface.list_tools`), refusé par son nom simple
(`OutilsDInterfaceMiddleware`), servi par le nom haché que l'écran porte (FastMCP 4 revient
à ce nom dès que l'outil n'est plus listé).
"""
from __future__ import annotations

from fastmcp import FastMCP
from fastmcp.exceptions import NotFoundError
from fastmcp.server.middleware import Middleware


def outil_d_interface(tool) -> bool:
    """Vrai pour un outil réservé à une interface d'app : appelable par l'écran, jamais
    proposé au modèle. Reprend la règle de `_is_backend_tool` (FastMCP 3)."""
    meta = getattr(tool, "meta", None) or {}
    fastmcp = meta.get("fastmcp")
    if not isinstance(fastmcp, dict) or fastmcp.get("app") is None:
        return False
    ui = meta.get("ui")
    visibilite = ui.get("visibility") if isinstance(ui, dict) else None
    return isinstance(visibilite, list) and visibilite == ["app"]


class SansOutilsDInterface(FastMCP):
    """Le serveur d'oto : `list_tools` n'énumère pas les outils d'écran, comme
    `FastMCP.list_tools` de FastMCP 3. Tous les lecteurs du registre s'y appuient (liste
    servie, contexte d'agent, outils de la personne, API publique, visibilité de session) ;
    la règle est posée ici, une fois, plutôt qu'à chacun."""

    async def list_tools(self, *, run_middleware: bool = True):
        outils = await super().list_tools(run_middleware=run_middleware)
        return [t for t in outils if not outil_d_interface(t)]


class OutilsDInterfaceMiddleware(Middleware):
    """Refuse l'appel d'un outil d'écran par son nom SIMPLE (FastMCP 3 ne le servait que
    par le nom haché que l'écran porte)."""

    async def on_call_tool(self, context, call_next):
        nom = getattr(context.message, "name", "") or ""
        serveur = getattr(getattr(context, "fastmcp_context", None), "fastmcp", None)
        if serveur is not None and not nom.startswith("__"):
            try:
                outil = await serveur.get_tool(nom)
            except NotFoundError:
                outil = None
            if outil is not None and outil_d_interface(outil):
                raise NotFoundError(f"Unknown tool: {nom!r}")
        return await call_next(context)

