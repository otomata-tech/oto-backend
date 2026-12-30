"""L'inscription dynamique des clients MCP (RFC 7591) devant Logto, qui n'en a pas.

Pour les assistants qui ne portent pas CIMD : le client lit la description d'autorisation
de Logto, augmentée d'un `registration_endpoint`, et s'y inscrit. Les clients qui portent
CIMD l'utilisent toujours (la description de Logto l'annonce, rien ici ne la retire).

**L'inscription n'écrit rien et n'appelle pas Logto.** Chaque assistant admis
(`ASSISTANTS`) a UNE application Logto tierce, créée d'avance par l'exploitant
(`oto-mcp maintenance assistant-logto`, `auth/assistants_logto.py`) ; son identifiant se
lit en configuration, et l'inscription le rend, sous un nom fixé ici. À la connexion,
Logto demande l'accord de la personne. Client public seulement (`none`, PKCE) : aucun
secret ne sort d'ici.

**L'émetteur ne change pas** (RFC 9207 : `iss` reste celui de Logto). Les trois chemins
sont servis SOUS le domaine de l'émetteur : le proxy de ce domaine les mène au backend,
tout le reste va à Logto. Le PRM (`auth/decouverte.py`) annonce toujours Logto lui-même :

    GET  /.well-known/oauth-authorization-server/oidc  — description de Logto + registration_endpoint (RFC 8414)
    GET  /.well-known/openid-configuration/oidc         — idem, forme OIDC avec insertion de chemin
    POST /oauth/register                                — l'inscription

La description est relue chez Logto à sa forme d'origine
(`<LOGTO_ENDPOINT>/oidc/.well-known/openid-configuration`, que le proxy laisse à Logto) et
rendue TELLE QUELLE ; sans aucun assistant configuré, `registration_endpoint` n'y est pas
ajouté. Une panne de Logto lève : jamais de description de repli.
"""
from __future__ import annotations

import logging
import os
import re
from dataclasses import dataclass
from typing import Mapping
from urllib.parse import urlsplit

from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from ..journal_erreurs import type_de
from ..json_body import InvalidJsonBody, read_json_body
from . import annuaire

_log = logging.getLogger("oto_mcp.inscription_dynamique")
_TIMEOUT = 15
_GRANTS = frozenset({"authorization_code", "refresh_token"})
_SANS_CACHE = {"Cache-Control": "no-store"}

VARIABLE_LE_CHAT = "OTO_MCP_DCR_LE_CHAT_CLIENT_ID"
VARIABLE_GROK = "OTO_MCP_DCR_GROK_CLIENT_ID"


@dataclass(frozen=True)
class Assistant:
    """Un assistant admis : le nom montré à la personne, son unique adresse de retour
    (égalité exacte), et la variable d'environnement de son `client_id`."""
    cle: str
    nom: str
    retour: str
    variable: str


#: La liste fermée des assistants qui s'inscrivent ici.
ASSISTANTS: tuple[Assistant, ...] = (
    Assistant("le-chat", "Le Chat",
              "https://callback.mistral.ai/v1/integrations_auth/oauth2_callback",
              VARIABLE_LE_CHAT),
    # Rappel fixe, slash final compris.
    Assistant("grok", "Grok", "https://grok.com/connectors-oauth-exchange-code/",
              VARIABLE_GROK),
)

#: Un identifiant d'application de Logto : 21 minuscules et chiffres.
_IDENTIFIANT = re.compile(r"[a-z0-9]{21}")


class IdentifiantAssistantInvalide(RuntimeError):
    """Un `client_id` d'assistant mal formé : levé à la construction des routes, donc au
    démarrage. La valeur n'est pas citée."""


def identifiants_configures() -> dict[str, str]:
    """Le `client_id` de chaque assistant configuré, par `Assistant.cle`. Absente ou vide :
    l'assistant n'y est pas. Mal formée : LÈVE."""
    lues = {VARIABLE_LE_CHAT: os.environ.get(VARIABLE_LE_CHAT),
            VARIABLE_GROK: os.environ.get(VARIABLE_GROK)}
    identifiants = {}
    for assistant in ASSISTANTS:
        valeur = lues[assistant.variable]
        if not valeur:
            continue
        if not _IDENTIFIANT.fullmatch(valeur):
            raise IdentifiantAssistantInvalide(
                f"{assistant.variable} mal formée : l'identifiant de l'application Logto de "
                f"{assistant.nom}, 21 minuscules et chiffres, est attendu.")
        identifiants[assistant.cle] = valeur
    return identifiants


class RefusDcr(Exception):
    """Un refus au sens de la RFC 7591 §3.2.2 : 400, `error` et `error_description`. Le
    texte est fixe, il ne recopie rien de la demande."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def _assistant_de(adresses) -> Assistant:
    """L'assistant que désignent les adresses de retour : une seule, égale à la sienne."""
    if (not isinstance(adresses, list) or not adresses
            or not all(isinstance(a, str) for a in adresses)):
        raise RefusDcr("invalid_redirect_uri", "redirect_uris : liste d'adresses requise")
    par_retour = {a.retour: a for a in ASSISTANTS}
    if any(a not in par_retour for a in adresses):
        raise RefusDcr("invalid_redirect_uri", "adresse de retour non admise")
    if len(set(adresses)) > 1:
        raise RefusDcr("invalid_redirect_uri",
                       "redirect_uris : une seule adresse de retour par inscription")
    return par_retour[adresses[0]]


def inscrire(corps, identifiants: Mapping[str, str]) -> dict:
    """Contrôle la demande et rend l'inscription de son assistant (RFC 7591 §3.2.1) ; lève
    `RefusDcr` sur toute valeur hors contrat."""
    if not isinstance(corps, dict):
        raise RefusDcr("invalid_client_metadata", "corps JSON attendu")
    assistant = _assistant_de(corps.get("redirect_uris"))
    # Absente, la méthode vaut `client_secret_basic` (RFC 7591 §2) : refusée comme toute
    # méthode avec secret.
    if corps.get("token_endpoint_auth_method") != "none":
        raise RefusDcr("invalid_client_metadata",
                       "token_endpoint_auth_method : none seulement (client public, PKCE)")
    grants = corps.get("grant_types", ["authorization_code"])
    if (not isinstance(grants, list)
            or any(not isinstance(g, str) or g not in _GRANTS for g in grants)):
        raise RefusDcr("invalid_client_metadata",
                       "grant_types : authorization_code et refresh_token seulement")
    reponses = corps.get("response_types", ["code"])
    if not isinstance(reponses, list) or any(r != "code" for r in reponses):
        raise RefusDcr("invalid_client_metadata", "response_types : code seulement")
    identifiant = identifiants.get(assistant.cle)
    if identifiant is None:
        raise RefusDcr("invalid_redirect_uri",
                       f"{assistant.nom} n'est pas configuré sur ce serveur")
    return {
        "client_id": identifiant,
        "client_name": assistant.nom,
        "redirect_uris": [assistant.retour],
        "grant_types": ["authorization_code", "refresh_token"],
        "response_types": ["code"],
        "token_endpoint_auth_method": "none",
    }


def registration_endpoint() -> str:
    """`<origine de l'émetteur>/oauth/register` : servi sous le domaine de Logto, que
    son proxy mène ici."""
    p = urlsplit(annuaire._logto_base())
    return f"{p.scheme}://{p.netloc}/oauth/register"


def lire_description() -> dict:
    """La description d'autorisation de Logto, telle quelle.
    Logto injoignable, non-200 ou illisible : lève — jamais de description de repli."""
    import requests
    r = requests.get(f"{annuaire._logto_base()}/oidc/.well-known/openid-configuration",
                     headers={"User-Agent": annuaire._UA}, timeout=_TIMEOUT)
    if r.status_code != 200:
        raise RuntimeError(f"Logto : description d'autorisation illisible ({r.status_code})")
    description = r.json()
    if not isinstance(description, dict):
        raise RuntimeError("Logto : description d'autorisation qui n'est pas un objet")
    return description


def make_routes() -> list[Route]:
    """Les trois routes. La configuration est lue ici, une fois, au démarrage."""
    identifiants = identifiants_configures()

    async def description(request: Request):
        rendue = await run_in_threadpool(lire_description)
        if identifiants:
            rendue = {**rendue, "registration_endpoint": registration_endpoint()}
        return JSONResponse(rendue)

    async def register(request: Request):
        try:
            try:
                corps = await read_json_body(request)
            except InvalidJsonBody:
                raise RefusDcr("invalid_client_metadata", "corps JSON attendu") from None
            client = inscrire(corps, identifiants)
        except RefusDcr as e:
            _log.warning("DCR : inscription refusée (%s, %s)", type_de(e), e.code)
            return JSONResponse({"error": e.code, "error_description": e.message},
                                status_code=400, headers=_SANS_CACHE)
        _log.info("DCR : %s inscrit, client %s", client["client_name"], client["client_id"])
        return JSONResponse(client, status_code=201, headers=_SANS_CACHE)

    return [
        Route("/.well-known/oauth-authorization-server/oidc", description, methods=["GET"]),
        Route("/.well-known/openid-configuration/oidc", description, methods=["GET"]),
        Route("/oauth/register", register, methods=["POST"]),
    ]
