"""Un nom de la zone des projets (`*.{mcp,share}.<D>`) ne sert que son projet publié.

Sans projet servi : 404 sur tous les chemins, à l'octet près le même quel que soit le
passé du nom. Base illisible : 503. Ni l'un ni l'autre n'atteint le service avec compte.
"""
from __future__ import annotations

import pytest
from starlette.applications import Starlette
from starlette.testclient import TestClient

from oto_mcp import db, org_store, subdomain_project as sp

PROPRIO = "u-nom-proprio"
_D = "oto.test"
_REQUETES = [
    ("POST", "/mcp"), ("GET", "/mcp"), ("DELETE", "/mcp"), ("OPTIONS", "/mcp"),
    ("POST", "/"), ("GET", "/"), ("GET", "/docs/1"),
    ("GET", "/.well-known/oauth-protected-resource"),
    ("GET", "/.well-known/oauth-protected-resource/mcp"),
    ("GET", "/.well-known/oauth-authorization-server"),
    ("GET", "/.well-known/openid-configuration"),
    ("POST", "/register"), ("GET", "/authorize"), ("POST", "/token"),
    ("GET", "/api/me"), ("GET", "/api/version"),
]


@pytest.fixture(scope="module")
def noms(live):
    """slug → projet, un par état qui ne se sert pas."""
    db.upsert_user(PROPRIO, email=f"{PROPRIO}@exemple.test", name=PROPRIO)
    org = org_store.create_org("Org", created_by=PROPRIO)

    def publier(slug, mode):
        pid = int(db.create_project("org", str(org), slug, created_by=PROPRIO))
        db.set_project_mcp_publication(pid, slug=slug, access=mode, tools=["fr_search"])
        return pid

    publier("en-pause", "secret")
    db.archive_project(publier("archive", "anonymous"))
    db.set_project_mcp_publication(publier("depublie", "anonymous"), slug=None,
                                   access="off", tools=[])
    publier("servi", "org")


@pytest.fixture
def banc(monkeypatch):
    """`(client, vus)` : `vus` = ce qui a atteint l'une des deux applications."""
    monkeypatch.setenv("OTO_PROJECT_DOMAIN", _D)
    vus: list = []

    def _app(nom):
        async def app(scope, receive, send):
            vus.append((nom, scope["path"]))
            await send({"type": "http.response.start", "status": 200, "headers": []})
            await send({"type": "http.response.body", "body": b"servi"})
        return app

    return TestClient(sp.HostDispatch(_app("avec_compte"), _app("sans_compte"))), vus


def _reponses(client, hote, **entetes) -> list:
    out = []
    for methode, chemin in _REQUETES:
        r = client.request(methode, chemin, headers={"host": hote, **entetes})
        out.append((r.status_code, dict(r.headers), r.content))
    return out


def _tls(hote):
    return TestClient(Starlette(routes=sp.make_routes())).get(
        "/api/mcp/tls-check", params={"domain": hote}).status_code


@pytest.mark.parametrize("domaine", ["mcp", "share"])
@pytest.mark.parametrize("nom", ["en-pause", "archive", "depublie", "a.b", "servi.x"])
def test_meme_404_partout(noms, banc, nom, domaine):
    client, vus = banc
    reference = _reponses(client, f"jamais-vu.{domaine}.{_D}")
    assert {r[0] for r in reference} == {404} and len({r[2] for r in reference}) == 1
    assert _reponses(client, f"{nom}.{domaine}.{_D}") == reference
    assert _tls(f"{nom}.{domaine}.{_D}") == 404
    assert vus == []


@pytest.mark.parametrize("ecriture", ["JAMAIS-VU.mcp.{d}", "jamais-vu.mcp.{d}:443",
                                      "jamais-vu.mcp.{d}."])
def test_l_ecriture_du_nom_n_y_change_rien(noms, banc, ecriture):
    client, vus = banc
    hote = ecriture.format(d=_D)
    assert _reponses(client, hote) == _reponses(client, f"jamais-vu.mcp.{_D}")
    assert vus == []


def test_un_identifiant_de_session_n_y_change_rien(noms, banc):
    client, vus = banc
    hote = f"jamais-vu.mcp.{_D}"
    assert _reponses(client, hote, **{"mcp-session-id": "f" * 32}) == _reponses(client, hote)
    assert vus == []


@pytest.mark.parametrize("domaine", ["mcp", "share"])
def test_base_illisible_503_et_aucun_certificat(banc, monkeypatch, domaine):
    def _panne(slug):
        raise RuntimeError("base illisible")
    monkeypatch.setattr(db, "get_project_by_mcp_slug", _panne)
    client, vus = banc
    hote = f"servi.{domaine}.{_D}"
    recues = _reponses(client, hote)
    assert {r[0] for r in recues} == {503}
    assert all(r[1]["retry-after"] and b"base" not in r[2] for r in recues)
    assert _tls(hote) == 503
    assert vus == []


@pytest.mark.parametrize("hote", [f"mcp.{_D}", f"share.{_D}", f"acme--mcp.{_D}",
                                  "127.0.0.1:8000", "ailleurs.test", ""])
def test_un_autre_nom_va_au_service_avec_compte_sans_lire_la_base(banc, monkeypatch, hote):
    monkeypatch.setattr(db, "get_project_by_mcp_slug",
                        lambda slug: pytest.fail("aucune lecture attendue"))
    client, vus = banc
    assert {r[0] for r in _reponses(client, hote)} == {200}
    assert {v[0] for v in vus} == {"avec_compte"}


def test_un_projet_org_va_au_service_avec_compte(noms, banc):
    client, vus = banc
    assert {r[0] for r in _reponses(client, f"servi.mcp.{_D}")} == {200}
    assert vus == [("avec_compte", c) for _, c in _REQUETES]
    assert _tls(f"servi.mcp.{_D}") == 200
