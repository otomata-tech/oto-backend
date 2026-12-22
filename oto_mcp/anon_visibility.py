"""La FACE ANONYME du registre MCP — et sa visibilité, allowlist FIGÉE (ADR 0032, amende #44).

Le registre MCP se construit UNE fois (`server._build_mcp`, oto-backend#534). Le mode non
authentifié n'est pas un second serveur : c'est une **face** du même registre, montée
SANS auth (`face_anonyme`), servie par `subdomain_project.HostDispatch` pour un projet
publié `anonymous` ou `secret` (`<slug>.mcp.<D>`, `<slug>.share.<D>`).

Ce qu'elle laisse voir est déclaré ICI et nulle part ailleurs : sur la face anonyme, la
visibilité n'est PAS la denylist per-(sub, org) habituelle (il n'y a pas de sub) — c'est
l'**allowlist** du projet résolu (`subdomain_project.current_allowlist`, preset + opt-ins).
Tout le reste est masqué **fail-CLOSED** : une face anonyme atteinte sans projet résolu
ne voit RIEN. La règle est relue à CHAQUE requête (`VisibiliteAnonyme`), jamais retenue par
la session. Hors de la face anonyme elle ne masque rien : elle est posée sur le registre
commun, elle ne restreint que la face qui le demande. Banc :
`tests/test_face_anonyme_un_registre.py`.
"""
from __future__ import annotations

import contextvars

import fastmcp
from fastmcp.server.http import create_streamable_http_app
from fastmcp.server.transforms.visibility import Visibility
from fastmcp.tools.base import Tool

from . import subdomain_project

# Posée par la face anonyme pour la durée de chaque requête HTTP qu'elle reçoit ; le SDK
# MCP traite chaque message dans le contexte de la requête qui l'apporte.
_FACE_ANONYME: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "oto_face_anonyme", default=False)


def sur_la_face_anonyme() -> bool:
    """La requête courante est-elle entrée par la face anonyme ?"""
    return _FACE_ANONYME.get()


class _MarqueFaceAnonyme:
    """ASGI pur : marque toute requête entrée par la face anonyme."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        tok = _FACE_ANONYME.set(True)
        try:
            return await self.app(scope, receive, send)
        finally:
            _FACE_ANONYME.reset(tok)


def face_anonyme(mcp: fastmcp.FastMCP):
    """L'app HTTP SANS auth du registre `mcp` — la face qu'un projet publié sert à qui
    n'a pas de compte. Même serveur que la face authentifiée (`mcp.http_app()`) : aucun
    second `register_all`. Les réglages de transport sont ceux que `http_app` lit, seul
    `auth` diffère (fastmcp n'offre pas de face sans auth d'un serveur qui en porte une).

    Le shim OAuth anonyme (ADR 0032) y est monté : claude.ai/Mistral exigent un flux
    OAuth pour un connecteur custom, même sans auth — sans ces routes, DCR 404 =
    « impossible de s'inscrire ». Inséré avant le catch /mcp de FastMCP."""
    from .auth import anon as anon_oauth
    s = fastmcp.settings
    app = create_streamable_http_app(
        server=mcp, streamable_http_path=s.streamable_http_path, auth=None,
        json_response=s.json_response, stateless_http=s.stateless_http, debug=s.debug,
        host_origin_protection=s.http_host_origin_protection,
        allowed_hosts=s.http_allowed_hosts, allowed_origins=s.http_allowed_origins)
    for route in reversed(anon_oauth.make_routes()):
        app.router.routes.insert(0, route)
    app.add_middleware(_MarqueFaceAnonyme)
    return app


class VisibiliteAnonyme(Visibility):
    """L'allowlist du projet de la requête COURANTE, posée une fois sur le registre
    (`server._build_mcp`). FastMCP la consulte à chaque résolution d'un composant :
    listage, appel par le nom ou par le nom haché d'un écran, lecture. Un outil hors liste
    y est donc un outil inconnu, sans qu'aucun état de session n'entre en jeu.

    Une RESSOURCE ou un PROMPT ne se sert jamais sur la face anonyme : les seules
    ressources du registre sont les pages de `data_app` et d'`oto_procedure_app`, deux
    outils qui exigent un compte."""

    def __init__(self) -> None:
        super().__init__(False)

    def _matches(self, component) -> bool:
        allow = subdomain_project.current_allowlist()
        if allow is None:
            # Face authentifiée : la visibilité est celle du sub. Face anonyme sans
            # projet résolu : rien n'est servi.
            return sur_la_face_anonyme()
        return not (isinstance(component, Tool) and component.name in allow)
