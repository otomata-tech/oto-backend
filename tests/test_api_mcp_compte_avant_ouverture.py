"""Serveur MCP d'une API personnalisée : la connexion est contrôlée avant l'ouverture."""
from __future__ import annotations

import types

import pytest

from oto_mcp.auth import api_oauth
from oto_mcp.connectors import api_mcp


def test_la_connexion_avant_l_ouverture(monkeypatch):
    pose, jeton, partis = {"api_app": 7, "connected_at": "1"}, {"v": "A"}, []

    def oublier(row):
        pose.update(connected_at="2")
        jeton["v"] = "B"
    monkeypatch.setattr(api_oauth, "access_token_for", lambda row, f: jeton["v"])
    monkeypatch.setattr(api_oauth, "oublier", oublier)
    monkeypatch.setattr(api_oauth, "_lire", lambda row: {"meta": dict(pose)})
    monkeypatch.setattr(api_mcp.egress, "check_url", lambda *a, **k: None)

    def post(self, payload):
        partis.append((self.s.headers["Authorization"], payload["method"]))
        if payload["method"] == "tools/call":
            raise api_mcp.McpRefused("mcp_unauthorized", "401")
        corps = b'{"id":%d,"result":{}}' % payload.get("id", 0)
        return types.SimpleNamespace(status_code=200, headers={},
                                     iter_content=lambda n: [corps])
    monkeypatch.setattr(api_mcp._Client, "_post", post)
    with pytest.raises(api_mcp.McpRefused):
        api_mcp._une_fois({"base_url": "https://x.example/mcp", "auth_mode": "oauth2_user",
                           "protocol": "mcp"}, ("member", "1:u", "a"),
                          lambda c: c.request("tools/call"))
    assert partis and {t for t, _ in partis} == {"Bearer A"}


@pytest.mark.parametrize("avant,apres,passe", [(7, 7, True), (7, 8, False), (7, None, True),
                                               (None, 7, True), (None, None, True)])
@pytest.mark.parametrize("suivie", [False, True])
def test_le_meme_secret_d_une_autre_application(avant, apres, passe, suivie):
    """Deux applications nommées et différentes : le même secret ne suffit plus."""
    lignes = [{"secret": "s1", "meta": {"api_app": a} if a else {}} for a in (avant, apres)]
    if passe:
        return api_oauth._meme_connexion(*lignes, suivie=suivie)
    with pytest.raises(api_oauth.ApiOAuthRefused):
        api_oauth._meme_connexion(*lignes, suivie=suivie)


@pytest.mark.parametrize("secret,date,passe", [
    ("s1", None, True),      # posée à la main, pas remplacée : aucune date, le même secret
    ("s2", None, False),     # remplacée, et rien ne dit par qui
    ("s2", "1", True),       # renouvelée : la date reste
    ("s2", "2", False),      # reconnectée
])
def test_la_meme_connexion(secret, date, passe):
    avant = {"secret": "s1", "meta": {"api_app": 7} | ({"connected_at": "1"} if date else {})}
    apres = {"secret": secret, "meta": {"api_app": 7} | ({"connected_at": date} if date else {})}
    if passe:
        return api_oauth._meme_connexion(avant, apres)
    with pytest.raises(api_oauth.ApiOAuthRefused):
        api_oauth._meme_connexion(avant, apres)
