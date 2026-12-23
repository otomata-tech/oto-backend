"""Un outil appelé par le protocole, sous l'enveloppe d'erreur, avec le vrai client de la
bibliothèque et un transport qui n'ouvre aucune connexion."""
from __future__ import annotations

import asyncio
import importlib
import json
from types import SimpleNamespace

import pytest
import requests

from oto_mcp import access


#: Ce que répond le transport : un objet, et les enveloppes de liste des fournisseurs.
REPONSE = {"id": "R1", "name": "n", "mimeType": "text/plain", "value": [],
           "spreadsheetId": "abc", "properties": {"title": "t"}, "sheetId": 1, "title": "t",
           "sheets": [{"properties": {"title": "S", "sheetId": 7}}],
           "replies": [{"findReplace": {}}],
           "results": [{"tables": [{"rows": []}]}]}


@pytest.fixture
def envois(monkeypatch):
    """Les requêtes parties (méthode, adresse), chacune répondue d'un objet sans contenu."""
    import socket

    import httplib2
    from google.oauth2.credentials import Credentials

    partis: list = []

    def interdit(*a, **k):
        raise AssertionError("ce test n'ouvre aucune connexion")

    def send(self, req, **kw):
        partis.append((req.method, req.url))
        r = requests.Response()
        r.status_code, r.url, r.request = 200, req.url, req
        r._content = json.dumps(REPONSE).encode()
        r.headers["content-type"] = "application/json"
        return r

    monkeypatch.setattr(socket, "getaddrinfo", interdit)
    monkeypatch.setattr(socket.socket, "connect", interdit)

    def request(self, uri, method="GET", *a, **k):
        partis.append((method, uri))
        return (httplib2.Response({"status": "200", "content-type": "application/json",
                                   "location": "https://www.googleapis.com/upload/x"}),
                json.dumps(REPONSE).encode())

    monkeypatch.setattr(requests.Session, "send", send)
    monkeypatch.setattr(httplib2.Http, "request", request)
    cle = SimpleNamespace(key="k", fields={"token": "k", "api_key": "k", "key_id": "k",
                                          "key_secret": "k"}, is_platform=False,
                          config={}, meta={}, account=None, entity_type="member",
                          entity_id="1:sub-1", mode="user")
    monkeypatch.setattr(access, "current_user_sub_or_raise", lambda: "sub-1")
    monkeypatch.setattr(access, "resolve_credential", lambda *a, **k: cle)
    monkeypatch.setattr(access, "resolve_api_key", lambda *a, **k: ("k", False))
    monkeypatch.setattr(access, "resolve_credential_fields", lambda *a, **k: dict(cle.fields))
    from oto_mcp.auth import google, microsoft
    monkeypatch.setattr(google, "credentials_for", lambda *a, **k: Credentials("t"))
    monkeypatch.setattr(microsoft, "access_token_for", lambda *a, **k: "t")
    monkeypatch.setattr(microsoft, "graph_session", lambda service: requests.Session())
    return partis


def serveur(module: str):
    from fastmcp import FastMCP

    from oto_mcp.middleware.call_context import CallContextMiddleware
    from oto_mcp.middleware.error_envelope import ErrorEnvelopeMiddleware
    from oto_mcp.middleware.erreur_en_resultat import ErreurEnResultatMiddleware

    m = FastMCP("t")
    importlib.import_module(f"oto_mcp.tools.{module}").register(m)
    m.add_middleware(ErreurEnResultatMiddleware())
    m.add_middleware(CallContextMiddleware())
    m.add_middleware(ErrorEnvelopeMiddleware())
    return m


def appeler(module: str, outil: str, **arguments) -> tuple[bool, str, set]:
    """`(refusé, texte, arguments que l'outil connaît)`."""
    from fastmcp import Client

    async def jouer():
        m = serveur(module)
        connus = set((await m.get_tool(outil)).parameters["properties"])
        async with Client(m) as c:
            r = await c.call_tool(outil, arguments, raise_on_error=False)
        return r.is_error, "".join(getattr(b, "text", "") for b in r.content), connus

    return asyncio.run(jouer())
