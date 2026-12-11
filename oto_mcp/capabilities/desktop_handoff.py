"""`POST /api/desktop/handoff` — la personne, connectée dans son navigateur, approuve la
connexion d'un client de bureau et reçoit un CODE à rendre à l'écouteur local de ce
client. Le noyau (forme, code signé, débit, annuaire) vit dans `oto_mcp/desktop_handoff.py`,
l'échange du code dans `api/desktop.py`.

REST SEULE (`mcp=None`) : le code ouvre une session, il n'a rien à faire dans le contexte
d'un modèle. Et SESSION INTERACTIVE SEULE : un jeton `oto_` (personnel, de délégation,
émetteur), un secret de worker ou une identité de service sont refusés à
l'authentification (`allow_api_token=False`, `api_token_forbidden`) ; une consultation
« en tant que » est refusée ici (`view_as_forbidden`) — sans quoi un opérateur obtiendrait
une session au nom du compte qu'il consulte.

Et SESSION DU TABLEAU DE BORD SEULE : la session doit être celle d'une application
OAuth de la liste positive `OTO_DESKTOP_HANDOFF_CLIENT_IDS` (le SPA du tableau de bord,
claim `azp` / `client_id` du JWT vérifié) — `403 client_forbidden` sinon, jugé en
PREMIER (avant le débit et l'annuaire). Sans cette liste, un client MCP inscrit par DCR
(`auth/inscription_dynamique.py`), ou un jeton volé par XSS à n'importe quelle
application, fournirait sa propre paire PKCE, lirait le code dans la réponse JSON,
l'échangerait, et repartirait avec une session complète de l'annuaire qui survit à la
révocation de son grant. Liste vide (le défaut) : tout est refusé.

Les refus de FORME rendent `400 invalid_request` : les champs de l'`Input` sont
volontairement non typés, la forme est jugée par le handler — un `invalid_input` de
l'adaptateur ne dirait pas au front qu'il s'agit du contrat du client de bureau. Restent
ceux de l'adaptateur, communs à toutes les routes (`unknown_fields`, `invalid_json`,
`invalid_body`).
"""
from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field

from .. import client_trace, desktop_handoff as noyau, session_org
from ..auth import hooks as auth_hooks
from ._authz import SUB_ONLY
from ._session_exigee import exiger_session
from ._types import AuthzDenied, Capability, DeclaredError, ResolvedCtx, RestBinding
from .registry import CAPABILITIES


class HandoffInput(BaseModel):
    state: Any = Field(None, description="Le `state` du client de bureau, "
                       "`^[A-Za-z0-9_-]{32,128}$`.")
    code_challenge: Any = Field(None, description="b64url(SHA-256(code_verifier)), "
                                "43 caractères `[A-Za-z0-9_-]`.")
    code_challenge_method: Any = Field(None, description="Exactement `S256`.")
    redirect_uri: Any = Field(None, description="Exactement "
                              "`http://127.0.0.1:<port>/callback`, port 1024–65535.")


class HandoffOutput(BaseModel):
    """Le code à rendre au client de bureau (`redirect_uri?code=…&state=…`)."""
    code: str = Field(description="Opaque, usage unique, lié au compte, au `state`, "
                      "au `code_challenge` et au `redirect_uri`.")
    expires_in: int = Field(description="Durée de vie du code, en secondes.")


def _handoff(ctx: ResolvedCtx, inp: HandoffInput) -> dict:
    empreinte = client_trace.current()
    ip, ua = empreinte.get("ip"), empreinte.get("user_agent")
    exiger_session("La connexion d'un client de bureau")
    client = (auth_hooks.porteur_rest() or {}).get("client_id")
    if not noyau.client_autorise(client):
        noyau.journaliser("handoff", f"client_forbidden:{client or '-'}", sub=ctx.sub,
                          ip=ip, user_agent=ua)
        raise AuthzDenied(403, "client_forbidden",
                          "La connexion d'un client de bureau s'approuve depuis le "
                          "tableau de bord, pas depuis une autre application.")
    if session_org.current_view_user() is not None:
        noyau.journaliser("handoff", "view_as_forbidden", sub=ctx.sub, ip=ip, user_agent=ua)
        raise AuthzDenied(403, "view_as_forbidden",
                          "La connexion d'un client de bureau se fait sous son propre "
                          "compte, jamais « en tant que » un autre.")
    if not noyau.demande_valide(inp.state, inp.code_challenge, inp.code_challenge_method,
                                inp.redirect_uri):
        noyau.journaliser("handoff", "invalid_request", sub=ctx.sub, ip=ip, user_agent=ua)
        raise AuthzDenied(400, "invalid_request",
                          "state, code_challenge, code_challenge_method (S256) et "
                          "redirect_uri (http://127.0.0.1:<port>/callback) sont requis, "
                          "dans leur forme exacte.")
    attente = (noyau.prendre_jeton("handoff:compte", ctx.sub, noyau.DEBIT_CODE_COMPTE)
               or noyau.prendre_jeton("handoff:adresse", ip or "unknown",
                                      noyau.DEBIT_CODE_ADRESSE))
    if attente is not None:
        noyau.journaliser("handoff", "rate_limited", sub=ctx.sub, ip=ip, user_agent=ua)
        raise AuthzDenied(429, "rate_limited", "Trop de demandes, réessayez plus tard.",
                          retry_after=attente)
    # Refusé D'AVANCE si aucun one-time token ne pourra être minté pour ce compte :
    # mieux vaut le dire dans le navigateur que renvoyer un code qui échouera à l'échange.
    try:
        noyau.email_du_compte(ctx.sub)
    except noyau.OttIndisponible as e:
        noyau.journaliser("handoff", f"ott_unavailable:{e}", sub=ctx.sub, ip=ip,
                          user_agent=ua)
        raise AuthzDenied(409, "ott_unavailable",
                          "Ce compte ne peut pas connecter un client de bureau par le "
                          "navigateur (pas d'email primaire, ou compte d'un autre "
                          "émetteur).")
    except noyau.AnnuaireInjoignable:
        noyau.journaliser("handoff", "directory_unavailable", sub=ctx.sub, ip=ip,
                          user_agent=ua)
        raise AuthzDenied(503, "directory_unavailable",
                          "L'annuaire ne répond pas, réessayez dans un instant.")
    code, ttl = noyau.emettre_code(ctx.sub, state=inp.state,
                                   code_challenge=inp.code_challenge,
                                   redirect_uri=inp.redirect_uri)
    noyau.journaliser("handoff", "issued", sub=ctx.sub, ip=ip, user_agent=ua)
    return {"code": code, "expires_in": ttl}


CAPABILITIES += [
    Capability(
        key="desktop.handoff", handler=_handoff, Input=HandoffInput,
        authz=SUB_ONLY, Output=HandoffOutput,
        errors=(
            DeclaredError(400, "invalid_request",
                          "un champ manque ou n'a pas sa forme exacte"),
            DeclaredError(403, "client_forbidden",
                          "la session n'est pas celle du tableau de bord "
                          "(OTO_DESKTOP_HANDOFF_CLIENT_IDS)"),
            DeclaredError(403, "view_as_forbidden",
                          "la requête consulte « en tant que » un autre compte"),
            DeclaredError(409, "ott_unavailable",
                          "aucun one-time token ne peut être minté pour ce compte"),
            DeclaredError(429, "rate_limited",
                          "trop de codes demandés pour ce compte ou depuis cette adresse"),
            DeclaredError(503, "directory_unavailable", "l'annuaire ne répond pas"),
        ),
        description="Approve signing a desktop client in through the web browser: returns "
                    "a single-use code (60 s) bound to the account, the client's state, "
                    "PKCE challenge and loopback redirect_uri. Interactive session only.",
        rest=RestBinding("POST", "/api/desktop/handoff", allow_api_token=False),
    ),
]
