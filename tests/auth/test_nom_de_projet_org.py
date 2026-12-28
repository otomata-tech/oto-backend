"""Un projet publié en `org` répond sur son nom comme le service avec compte seul.

L'app est celle de `main` (`test_mcp_401_accueil._app`) ; chaque réponse passée par
`HostDispatch` est comparée à celle de la même app sans lui : 401, `WWW-Authenticate`,
documents de découverte. L'org épinglée : `test_subdomain_project.py`.
"""
from __future__ import annotations

import pytest
from starlette.testclient import TestClient

from oto_mcp import db, subdomain_project as sp

from test_mcp_401_accueil import _ENTETES_MCP, _INITIALIZE, _app

HOTE = "equipe.mcp.oto.cx"
_DECOUVERTE = ["/.well-known/oauth-protected-resource",
               "/.well-known/oauth-protected-resource/mcp",
               "/.well-known/oauth-authorization-server",
               "/.well-known/openid-configuration"]


async def _sans_compte(scope, receive, send):
    raise AssertionError("un projet `org` ne passe jamais par la face sans compte")


@pytest.fixture(scope="module")
def clients():
    """`(par HostDispatch, app seule)`, sur la même app."""
    with pytest.MonkeyPatch.context() as mp:
        mp.setenv("OTO_MCP_PUBLIC_URL", "https://mcp.oto.cx")
        mp.setenv("LOGTO_ENDPOINT", "https://auth.oto.cx")
        mp.setenv("OTO_PROJECT_DOMAIN", "oto.cx")
        mp.setattr(db, "get_project_by_mcp_slug",
                   lambda s: {"id": 8, "mcp_access": "org", "owner_type": "org",
                              "owner_id": "35", "mcp_tools": []} if s == "equipe" else None)
        app = _app(accueil=True)
        yield TestClient(sp.HostDispatch(app, _sans_compte)), TestClient(app)


def _brut(r) -> tuple:
    return r.status_code, dict(r.headers), r.content


@pytest.mark.parametrize("jeton", [None, "faux"])
@pytest.mark.parametrize("methode", ["POST", "GET", "DELETE"])
def test_le_401_est_celui_du_service_avec_compte(clients, methode, jeton):
    entetes = {**_ENTETES_MCP, "host": HOTE}
    if jeton:
        entetes["authorization"] = f"Bearer {jeton}"
    corps = {"json": _INITIALIZE} if methode == "POST" else {}
    ici, seule = (_brut(c.request(methode, "/mcp", headers=entetes, **corps))
                  for c in clients)
    assert ici == seule and ici[0] == 401
    assert "resource_metadata=" in ici[1]["www-authenticate"]


@pytest.mark.parametrize("chemin", _DECOUVERTE)
def test_la_decouverte_repond_a_l_identique(clients, chemin):
    ici, seule = (_brut(c.get(chemin, headers={"host": HOTE})) for c in clients)
    assert ici == seule
    assert ici[0] == (200 if "protected-resource" in chemin else 404)


def test_la_decouverte_nomme_l_adresse_du_projet(clients):
    r = clients[0].get(_DECOUVERTE[1], headers={"host": HOTE})
    assert r.json()["resource"] == f"https://{HOTE}/mcp"


@pytest.mark.parametrize("chemin", ["/mcp", *_DECOUVERTE])
def test_le_nom_voisin_sans_projet_n_a_ni_401_ni_decouverte(clients, chemin):
    r = clients[0].get(chemin, headers={"host": "voisin.mcp.oto.cx"})
    assert r.status_code == 404 and "www-authenticate" not in r.headers
