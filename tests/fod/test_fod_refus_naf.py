"""Le refus d'un code NAF par le service de données arrive ENTIER à l'agent (#2351).

L'Insee passe Sirene de la NAF rév. 2 à la NAF 2025 début 2027 : le service refusera alors
un ancien code par un 400 qui nomme ses successeurs. Avant, le nettoyage des messages amont
remplaçait `naf_ancienne_nomenclature` par `[id]` (25 caractères d'un seul tenant) et le
détail était coupé à 400 caractères, au milieu des successeurs.

Banc : les VRAIS outils et le vrai client FOD, sous les deux middlewares qui écrivent le
refus ; seul le transport HTTP est joué.
"""
import asyncio
import json

import httpx
import pytest
from fastmcp import Client, FastMCP

from oto_mcp.fod import http as fod_http
from oto_mcp.middleware.error_envelope import ErrorEnvelopeMiddleware
from oto_mcp.middleware.erreur_en_resultat import ErreurEnResultatMiddleware

_OUTILS = ["fr_search", "fr_stock_search"]
# Plus long que les 400 caractères où un détail en texte est coupé.
_SUCCESSEURS = [f"{division}.{classe}Y" for division in range(46, 48) for classe in range(10, 40)]
_ANCIEN = {"code": "naf_ancienne_nomenclature", "successeurs": _SUCCESSEURS}


def _refus_servi(monkeypatch, outil: str, corps: dict, status: int = 400) -> str:
    """Le texte que l'agent lit quand le service répond `corps`."""
    from oto_mcp.tools import fr, fr_stock
    monkeypatch.setattr(fod_http, "_client", httpx.Client(
        base_url="http://10.42.0.7:8000",
        transport=httpx.MockTransport(lambda _req: httpx.Response(status, json=corps))))
    monkeypatch.setattr(fod_http, "_BASE", "http://10.42.0.7:8000")
    monkeypatch.setattr(fod_http, "_TOKEN", "jeton")
    mcp = FastMCP("banc", middleware=[ErreurEnResultatMiddleware(), ErrorEnvelopeMiddleware()])
    fr.register(mcp)
    fr_stock.register(mcp)

    async def _appel():
        async with Client(mcp) as client:
            return await client.call_tool(outil, {"naf": "47.11F"}, raise_on_error=False)

    res = asyncio.run(_appel())
    assert res.is_error
    return res.content[0].text


@pytest.mark.parametrize("outil", _OUTILS)
@pytest.mark.parametrize("enrobe", [True, False], ids=["sous_detail", "a_la_racine"])
def test_un_ancien_code_arrive_avec_tous_ses_successeurs(monkeypatch, outil, enrobe):
    texte = _refus_servi(monkeypatch, outil, {"detail": _ANCIEN} if enrobe else _ANCIEN)
    assert len(texte) > 400
    assert json.loads(texte) == _ANCIEN


@pytest.mark.parametrize("outil", _OUTILS)
def test_un_code_inconnu_arrive_nomme(monkeypatch, outil):
    texte = _refus_servi(monkeypatch, outil, {"detail": {"code": "naf_inconnu"}})
    assert json.loads(texte) == {"code": "naf_inconnu"}


@pytest.mark.parametrize("outil", _OUTILS)
def test_un_400_en_texte_garde_les_mots_du_service(monkeypatch, outil):
    """L'API Recherche d'entreprises refuse aujourd'hui un code de l'autre liste en texte."""
    texte = _refus_servi(monkeypatch, outil, {"detail": "Au moins un paramètre est non valide."})
    assert texte == "Au moins un paramètre est non valide."


@pytest.mark.parametrize("outil", _OUTILS)
def test_une_panne_du_service_ne_devient_pas_un_mauvais_parametre(monkeypatch, outil):
    texte = _refus_servi(monkeypatch, outil, {"detail": "panne"}, status=500)
    assert texte.startswith("The upstream service hit an error (500)")
