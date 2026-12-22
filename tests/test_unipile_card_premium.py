"""La carte LinkedIn d'un front tiers connecte Recruiter / Sales Navigator par le flux GÉNÉRIQUE.

Le front tiers (carte « Connecter mon LinkedIn ») n'appelle ni `unipile_connect_start` ni
`me.unipile.connect` : il passe par `POST /api/me/connectors/linkedin_unipile/connect`
avec `params = {app, premium?, force?, add_account?}` → `connector_flow.start` →
le flux déclaré PAR CANAL dans `tools/unipile.py` → `unipile_connect._start_flow`.

Ce chemin portait déjà `premium` (depuis le 12/08), sans test qui le tienne : c'est
désormais un contrat sur lequel le front s'appuie (choix Classique / Sales Navigator /
Recruiter), d'où ce verrou. Trois choses :

1. le flux de la carte `linkedin_unipile` transmet `premium` normalisé à `hosted_auth_url`,
   et le canal reste celui de la CARTE (un `channel` glissé dans les params ne l'emporte pas) ;
2. « classique » = PAS de `premium` (clé absente) — jamais une valeur `classic`,
   refusée `invalid_premium` par la liste fermée ;
3. `premium` hors LinkedIn est refusé (`premium_linkedin_only`) avant toute lecture en base.
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from oto_mcp import unipile_connect
from oto_mcp.connectors import flow as connector_flow
from oto_mcp.tools import unipile as _tools_unipile  # noqa: F401 — déclare les flux
from oto_mcp.unipile_connect import LINKEDIN_PREMIUM, ConnectRefused, hosted_auth_url


def _run(coro):
    return asyncio.get_event_loop_policy().new_event_loop().run_until_complete(coro)


@pytest.fixture()
def vus(monkeypatch):
    appels: list = []

    async def _hosted(sub, channel, force=False, premium=None, app=None,
                      add_account=False):
        appels.append({"sub": sub, "channel": channel, "force": force,
                       "premium": premium, "app": app, "add_account": add_account})
        return {"url": "https://account.example/auth?token=xyz", "channel": channel}

    monkeypatch.setattr(unipile_connect, "hosted_auth_url", _hosted)
    return appels


def _carte(connecteur, values):
    ctx = SimpleNamespace(sub="u-1")
    return _run(connector_flow._FLOWS[connecteur].start(ctx, values))


def test_la_liste_fermee_est_celle_que_le_front_propose():
    # Le front n'offre QUE ces deux valeurs (+ classique = rien envoyé). Ajouter un
    # produit ici sans l'ajouter au front (ou l'inverse) doit se voir.
    assert LINKEDIN_PREMIUM == ("recruiter", "sales_navigator")


@pytest.mark.parametrize("brut, attendu", [("recruiter", "recruiter"),
                                           (" Sales_Navigator ", "sales_navigator")])
def test_la_carte_linkedin_transmet_premium(vus, brut, attendu):
    out = _carte("linkedin_unipile", {"app": "acme", "premium": brut})
    assert out.auth_url.startswith("https://")
    assert vus == [{"sub": "u-1", "channel": "linkedin", "force": False,
                    "premium": attendu, "app": "acme", "add_account": False}]


def test_classique_n_envoie_pas_de_premium(vus):
    _carte("linkedin_unipile", {"app": "acme"})
    assert vus[0]["premium"] is None


def test_force_et_premium_voyagent_ensemble(vus):
    # Le « Connecter ici quand même » du front rejoue le choix : force + premium =
    # reconnexion du siège existant avec le produit (#237), pas un 2e compte.
    _carte("linkedin_unipile", {"premium": "recruiter", "force": True})
    assert (vus[0]["force"], vus[0]["premium"]) == (True, "recruiter")


def test_le_canal_est_celui_de_la_carte(vus):
    _carte("linkedin_unipile", {"channel": "whatsapp", "premium": "recruiter"})
    assert vus[0]["channel"] == "linkedin"


def test_classic_n_est_pas_une_valeur_premium():
    with pytest.raises(ConnectRefused) as e:
        _run(hosted_auth_url("u-1", "linkedin", premium="classic"))
    assert (e.value.status, e.value.code) == (400, "invalid_premium")


def test_premium_hors_linkedin_refuse():
    with pytest.raises(ConnectRefused) as e:
        _run(hosted_auth_url("u-1", "whatsapp", premium="recruiter"))
    assert (e.value.status, e.value.code) == (400, "premium_linkedin_only")
