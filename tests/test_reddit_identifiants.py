"""Reddit : l'identifiant d'un post est lu dans ce qui est donné, jugé avant la clé.

Aucun accès réseau : l'envoi de `requests` est remplacé.
"""
from __future__ import annotations

import asyncio
import json

import pytest
import requests
from fastmcp import FastMCP
from requests.adapters import HTTPAdapter

from oto_mcp import access
from oto_mcp.mcp_errors import McpError
from oto_mcp.tools import reddit

ID = "1abc2de"
DONNES = [
    ID, f" {ID} ", f"t3_{ID}", f"/r/sub/comments/{ID}/un_titre/", f"/r/sub/comments/{ID}",
    f"https://www.reddit.com/r/sub/comments/{ID}/un_titre/", f"https://old.reddit.com/comments/{ID}",
    f"https://www.reddit.com/r/sub/comments/{ID}/un_titre/?utm_source=share&sort=top",
    f"https://www.reddit.com/r/sub/comments/{ID}?utm_source=share", f"https://www.reddit.com/comments/{ID}#x",
    f"https://www.reddit.com/r/sub/comments/{ID}/un_titre/k1x2y3z/",
]
REFUSES = ["", "../x?", "../x#", "x%2f..", "../x", "..", ".", "t3_", "t3_..", f"{ID}/", f"{ID}?a=1", f"{ID}#",
           f"{ID}/../x", f"{ID}%2f..", f"/{ID}", f"{ID};a", "a" * 14, "é", "/r/sub/comments/", "/r/sub/comments/../x",
           "/r/sub/comments/..", "/r/sub/comments/x%2f..",
           "https://www.reddit.com/r/sub/", "https://www.reddit.com/r/sub/s/AbC"]


@pytest.fixture
def banc(monkeypatch):
    """Les requêtes parties et le nombre de clés résolues."""
    class _Envois(list):
        cles = 0
    banc = _Envois()

    def cle(*a, **k):
        banc.cles += 1
        return ("k", False)

    def envoyer(self, demande, **kw):
        banc.append((demande.method, demande.url))
        r = requests.Response()
        r.status_code, r.url, r.request = 200, demande.url, demande
        r._content = json.dumps({"post": {"id": ID}, "comments": []}).encode()
        return r
    monkeypatch.setattr(access, "resolve_api_key", cle)
    monkeypatch.setattr(HTTPAdapter, "send", envoyer)
    return banc


def _post(url_or_id):
    m = FastMCP("banc")
    reddit.register(m)
    return asyncio.run(m.get_tool("reddit_post")).fn(url_or_id=url_or_id)


@pytest.mark.parametrize("donne", DONNES)
def test_l_identifiant_part_seul(banc, donne):
    assert _post(donne)["comments"] == []
    (methode, adresse), = banc
    assert (methode, adresse.partition("/api/reddit/")[2]) == ("GET", f"comments/{ID}?limit=100")


@pytest.mark.parametrize("donne", REFUSES)
def test_toute_autre_valeur_est_refusee_avant_la_cle(banc, donne):
    with pytest.raises(McpError, match="`url_or_id`.*not sent"):
        _post(donne)
    assert banc == [] and banc.cles == 0
