"""`ip` (marques de l'INPI) passe par le service FOD sans rien calculer : la route et la
chaîne de requête appelées, un numéro inconnu nommé, un paramètre refusé par FOD rendu
en paramètre invalide, et un quota épuisé qui se nomme avec son délai — sans reprise, car
chaque reprise demanderait le même quota rare et partagé."""
import asyncio
import json

import httpx
import pytest

import oto_mcp.fod.marques  # noqa: F401 — cible du monkeypatch (import à l'appel)
from oto_mcp import error_taxonomy
from oto_mcp.fod import http as fod_http
from oto_mcp.fod import marques as fod_marques
from oto_mcp.mcp_errors import McpError
from mcp.types import INVALID_PARAMS

_MARQUE = {"office": "FR", "numero": "5316524", "nom": "LUMEN", "classes": [9, 42],
           "statut": "Marque enregistrée", "en_vigueur": True, "date_depot": "2024-01-02",
           "date_expiration": "2034-01-02", "titulaires": ["Une société"]}


def _ip():
    from fastmcp import FastMCP
    from oto_mcp.tools import ip as I

    m = FastMCP("t")
    I.register(m)
    return asyncio.run(m.get_tool("ip")).fn


def _reponse(code, corps, entetes=None):
    # `null` écrit tel que FOD le rend (`json=None` donnerait un corps vide).
    return httpx.Response(code, content=json.dumps(corps).encode(), headers=entetes or {},
                          request=httpx.Request("GET", "http://fod/api/marques"))


def test_recherche_par_la_route_fod_et_vue_resserree(monkeypatch):
    vus = []

    def etat(method, path, codes, body=None, params=None):
        vus.append((method, path, params))
        return _reponse(200, {"total": 1, "page": 1, "size": 20, "mots": ["lumen"],
                              "resultats": [_MARQUE], "source": {"mise_a_jour": "2026-12-01"}})

    monkeypatch.setattr("oto_mcp.fod.marques._etat", etat)
    t = _ip()
    res = t(op="search_trademarks", q="lumen", offices=["FR", "EU"], classes=[9, 42])
    assert vus == [("GET", "/api/marques", {"q": "lumen", "match": "exact",
                                            "statut": "en_vigueur", "page": 1, "size": 20,
                                            "offices": "FR,EU", "classes": "9,42"})]
    assert "statut" not in res["resultats"][0]
    assert res["resultats"][0]["en_vigueur"] is True
    assert res["source"] == {"mise_a_jour": "2026-12-01"}
    assert t(q="lumen", full=True)["resultats"][0]["statut"] == "Marque enregistrée"


def test_fiche_par_office_et_numero_et_numero_inconnu_nomme(monkeypatch):
    vus = []

    def etat(method, path, codes, body=None, params=None):
        vus.append(path)
        return _reponse(200, None if path.endswith("/999") else _MARQUE)

    monkeypatch.setattr("oto_mcp.fod.marques._etat", etat)
    t = _ip()
    assert t(op="get_trademark", office="FR", numero="5316524")["nom"] == "LUMEN"
    with pytest.raises(McpError, match="No trademark") as e:
        t(op="get_trademark", office="EU", numero="999")
    assert e.value.error.code == INVALID_PARAMS
    assert vus == ["/api/marques/FR/5316524", "/api/marques/EU/999"]


@pytest.mark.parametrize("args,attendu", [
    ({"op": "search_trademarks"}, "requires q"),
    ({"op": "search_trademarks", "q": "lumen", "classes": [46]}, "Nice class"),
    ({"op": "get_trademark", "numero": "123"}, "requires office"),
    ({"op": "get_trademark", "office": "FR", "numero": "12/../x"}, "digits only"),
])
def test_un_appel_mal_forme_est_refuse_sans_rien_demander(monkeypatch, args, attendu):
    monkeypatch.setattr("oto_mcp.fod.marques._etat",
                        lambda *a, **k: pytest.fail("aucun appel ne doit partir"))
    with pytest.raises(McpError, match=attendu) as e:
        _ip()(**args)
    assert e.value.error.code == INVALID_PARAMS


def test_un_refus_de_fod_nomme_le_parametre(monkeypatch):
    monkeypatch.setattr("oto_mcp.fod.marques._etat", lambda *a, **k: _reponse(
        422, {"detail": {"parametre": "q", "message": "10 mots au plus."}}))
    with pytest.raises(McpError, match="q: 10 mots au plus") as e:
        _ip()(q="un deux trois")
    assert e.value.error.code == INVALID_PARAMS


class _Client:
    """Le client httpx de `fod.http`, réduit à ce que `etat` appelle."""

    def __init__(self, reponse):
        self.reponse, self.appels = reponse, 0

    def request(self, method, path, json=None, params=None):
        self.appels += 1
        return self.reponse


def test_quota_epuise_nomme_son_delai_et_ne_se_reprend_pas(monkeypatch):
    client = _Client(_reponse(429, {"detail": "quota"}, {"Retry-After": "1932"}))
    monkeypatch.setattr(fod_http, "_c", lambda: client)
    with pytest.raises(fod_marques.QuotaEpuise) as e:
        _ip()(q="lumen")
    assert client.appels == 1
    assert e.value.retry_after_s == 1932
    info = error_taxonomy.classify(e.value)
    assert info.code == "rate_limited"
    assert "32 minute" in info.message and "Retrying sooner fails" in info.message
