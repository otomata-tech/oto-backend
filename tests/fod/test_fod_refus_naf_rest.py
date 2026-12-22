"""Un 400 du service de données sort en 400 de `GET /api/sirene/search`, corps entier (#2351).

La route laissait passer le refus du client FOD : l'appelant lisait `500 internal_error`, sans
le code NAF à employer. Pendant REST de `test_fod_refus_naf.py`.

Banc : la VRAIE route et le vrai client FOD ; seul le transport HTTP est joué.
"""
import httpx
import pytest
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.testclient import TestClient

from oto_mcp.api import base, sirene
from oto_mcp.api.erreur_interne import ErreurInterneAvecCors
from oto_mcp.fod import http as fod_http

_ANCIEN = {"code": "naf_ancienne_nomenclature", "successeurs": ["62.10Y", "62.20Y"]}


def _reponse(monkeypatch, corps: dict, status: int = 400) -> httpx.Response:
    monkeypatch.setattr(fod_http, "_client", httpx.Client(
        base_url="http://10.42.0.7:8000",
        transport=httpx.MockTransport(lambda _req: httpx.Response(status, json=corps))))
    monkeypatch.setattr(fod_http, "_BASE", "http://10.42.0.7:8000")
    monkeypatch.setattr(fod_http, "_TOKEN", "jeton")

    async def _authentifie(_request, _verifier):
        return "sub-test", None

    app = Starlette(
        routes=sirene.make_routes(None, _authentifie, base._json, base._json_error, None),
        middleware=[Middleware(ErreurInterneAvecCors)])
    return TestClient(app, raise_server_exceptions=False).get("/api/sirene/search?naf=62.01Z")


@pytest.mark.parametrize("enrobe", [True, False], ids=["sous_detail", "a_la_racine"])
def test_un_ancien_code_sort_en_400_avec_ses_successeurs(monkeypatch, enrobe):
    r = _reponse(monkeypatch, {"detail": _ANCIEN} if enrobe else _ANCIEN)
    assert r.status_code == 400
    assert r.json() == {"error": "naf_ancienne_nomenclature", "details": _ANCIEN}


def test_un_400_en_texte_garde_les_mots_du_service(monkeypatch):
    r = _reponse(monkeypatch, {"detail": "paramètre non valide"})
    assert r.status_code == 400
    assert r.json() == {"error": "invalid_input", "detail": "paramètre non valide"}


def test_une_adresse_interne_ne_sort_pas_du_refus(monkeypatch):
    r = _reponse(monkeypatch, {"detail": {"code": "x", "aide": "voir http://10.42.0.7:8000/y"}})
    assert "10.42.0.7" not in r.text


def test_une_panne_du_service_reste_une_panne(monkeypatch):
    r = _reponse(monkeypatch, {"detail": "boum"}, status=500)
    assert r.status_code == 500
    assert r.json() == {"error": "internal_error"}
