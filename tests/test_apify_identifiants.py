"""Apify : un identifiant mis dans un chemin est jugé avant la clé, et part inchangé.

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
from oto_mcp.tools import apify, apify_actors

API = "https://api.apify.com/v2"
ID = "3KH8gEpp4d8uQSe8T"
DATASET = "WkzbQMuFYuamGv3YF"

#: L'outil, l'argument jugé, la méthode et le chemin qui partent, `{}` étant l'identifiant.
APPELS = [
    ("apify_run_status", "run_id", "GET", "actor-runs/{}"),
    ("apify_abort_run", "run_id", "POST", "actor-runs/{}/abort"),
    ("apify_dataset_items", "dataset_id", "GET", "datasets/{}/items"),
    ("apify_actor", "actor_id", "GET", "actors/{}"),
    ("apify_run", "actor_id", "POST", "actors/{}/runs"),
    ("apify_run_sync", "actor_id", "POST", "actors/{}/runs"),
]
NOMS = [a[0] for a in APPELS]
ACTEURS = {"compass/crawler-google-places": "compass~crawler-google-places",
           "compass~crawler-google-places": "compass~crawler-google-places",
           "curious_coder/linkedin-jobs-scraper": "curious_coder~linkedin-jobs-scraper",
           "jane.doe-1/a": "jane.doe-1~a", " apify/web-scraper\n": "apify~web-scraper",
           "https://apify.com/apify/web-scraper": "apify~web-scraper",
           "apify.com/apify/web-scraper/api/python?fpr=x": "apify~web-scraper",
           # un auteur peut porter ce nom : sans acteur derrière, ce n'est pas une adresse du Store
           "apify.com/web-scraper": "apify.com~web-scraper",
           f"https://console.apify.com/actors/{ID}": ID, f"https://console.apify.com/actors/{ID}/runs/{DATASET}#log": ID,
           f"https://console.apify.com/organization/{DATASET}/actors/{ID}/input": ID,
           f"https://api.apify.com/v2/acts/{ID}/runs?token=x": ID,
           "https://api.apify.com/v2/actors/apify~web-scraper": "apify~web-scraper"}
DATASETS = {"janedoe~ecommerce-scraping-results": "janedoe~ecommerce-scraping-results",
            "jane.doe~my_data.2026": "jane.doe~my_data.2026", "jane.doe/my_data.2026": "jane.doe~my_data.2026",
            f" {DATASET} ": DATASET, f"https://console.apify.com/storage/datasets/{DATASET}": DATASET,
            f"https://console.apify.com/organization/{ID}/storage/datasets/{DATASET}?x=1": DATASET,
            f"https://api.apify.com/v2/datasets/{DATASET}/items?format=json&token=x": DATASET,
            "https://api.apify.com/v2/datasets/jane.doe~my_data/items": "jane.doe~my_data"}
RUNS = [f" {ID}\n", f"https://console.apify.com/view/runs/{ID}", f"https://console.apify.com/actors/runs/{ID}#output",
        f"https://console.apify.com/actors/{DATASET}/runs/{ID}", f"https://console.apify.com/actors/tasks/{DATASET}/runs/{ID}",
        f"https://console.apify.com/organization/{DATASET}/actors/{DATASET}/runs/{ID}",
        f"https://api.apify.com/v2/actor-runs/{ID}?waitForFinish=5", f"https://api.apify.com/v2/acts/apify~x/runs/{ID}"]
#: Les adresses refusées, par argument : un autre hôte, une autre page, un autre objet.
ADRESSES_REFUSEES = {
    "actor_id": ["https://apify.com/apify", "https://apify.com/store/categories", "https://apify.com/apify/../x",
                 "https://www.apify.com/apify/web-scraper", "https://exemple.test/apify/web-scraper",
                 "https://apify.com@exemple.test/apify/web-scraper", "https://apify.com/apify/web%2fscraper",
                 f"https://console.apify.com/actors/runs/{ID}", f"https://console.apify.com/actors/tasks/{ID}",
                 f"https://console.apify.com/storage/datasets/{ID}", f"https://api.apify.com/v2/actor-runs/{ID}"],
    "run_id": [f"https://console.apify.com/actors/{ID}", f"https://console.apify.com/storage/datasets/{ID}",
               f"https://api.apify.com/v2/datasets/{ID}", f"https://apify.com/view/runs/{ID}", "https://apify.com/a/b",
               f"https://console.apify.com/actors/{ID}/runs/last", f"https://exemple.test/view/runs/{ID}"],
    "dataset_id": [f"https://console.apify.com/view/runs/{ID}", f"https://api.apify.com/v2/actor-runs/{ID}",
                   f"https://console.apify.com/storage/key-value-stores/{ID}", "https://apify.com/apify/web-scraper", "apify/x/y",
                   f"https://exemple.test/storage/datasets/{ID}", f"https://u@api.apify.com/v2/datasets/{ID}"]}
REFUSES = ["", "../x?", "../x#", "x%2f..", "../x", "..", ".", "x", "?a=1", f"{ID}/", f"{ID}?a=1", f"{ID}#", f"{ID} x",
           f"{ID}/../x", f"{ID}%2f..", f"/{ID}", f"{ID};a", ID[:16], f"{ID}a", "~x", "apify~",
           "apify~x?a=1", "apify~x#", "apify~x%2f..", "apify~x y", "apify~x/../..", "apify/x/y", "../apify~x"]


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
        run = {"id": ID, "status": "SUCCEEDED", "defaultDatasetId": DATASET, "usageTotalUsd": 0}
        corps = [{"a": 1}] if demande.url.split("?")[0].endswith("/items") else {"data": run}
        r.status_code, r.url, r.request, r._content = 200, demande.url, demande, json.dumps(corps).encode()
        return r
    monkeypatch.setattr(access, "resolve_api_key", cle)
    monkeypatch.setattr(apify, "_plafond_du_lancement", lambda *a, **k: 1.0)
    monkeypatch.setattr(apify, "_noter_lancement", lambda *a, **k: None)
    monkeypatch.setattr(HTTPAdapter, "send", envoyer)
    return banc


def _appeler(nom, **arguments):
    m = FastMCP("banc")
    apify.register(m)
    return asyncio.run(m.get_tool(nom)).fn(**arguments)


def _premier(banc):
    methode, adresse = banc[0]
    return methode, adresse.split("?")[0].removeprefix(f"{API}/")


@pytest.mark.parametrize("nom,argument,methode,chemin", APPELS, ids=NOMS)
def test_un_identifiant_part_inchange(banc, nom, argument, methode, chemin):
    _appeler(nom, **{argument: ID})
    assert _premier(banc) == (methode, chemin.format(ID))


@pytest.mark.parametrize("nom,argument,methode,chemin", APPELS, ids=NOMS)
def test_toute_autre_valeur_est_refusee_avant_la_cle(banc, nom, argument, methode, chemin):
    for valeur in REFUSES + ADRESSES_REFUSEES[argument]:
        with pytest.raises(McpError, match=f"`{argument}`.*not sent"):
            _appeler(nom, **{argument: valeur})
        assert banc == [] and banc.cles == 0, valeur


@pytest.mark.parametrize("donne,parti", ACTEURS.items())
@pytest.mark.parametrize("nom,argument,methode,chemin", APPELS[3:], ids=NOMS[3:])
def test_un_acteur_s_ecrit_aussi_par_son_nom(banc, nom, argument, methode, chemin, donne, parti):
    _appeler(nom, actor_id=donne)
    assert _premier(banc) == (methode, chemin.format(parti))


@pytest.mark.parametrize("donne,dataset", DATASETS.items())
def test_un_dataset_s_ecrit_aussi_par_son_nom(banc, donne, dataset):
    assert _appeler("apify_dataset_items", dataset_id=donne) == [{"a": 1}]
    assert _premier(banc) == ("GET", f"datasets/{dataset}/items")


@pytest.mark.parametrize("nom", ["apify_run_status", "apify_abort_run"])
def test_un_run_n_a_que_son_identifiant(banc, nom):
    with pytest.raises(McpError, match="`run_id`"):
        _appeler(nom, run_id="apify~web-scraper")
    assert banc == []


def test_les_acteurs_des_outils_dedies_ont_cette_forme():
    acteurs = [v for k, v in vars(apify_actors).items() if k.isupper() and isinstance(v, str) and "/" in v]
    assert len(acteurs) >= 10
    for acteur in acteurs:
        apify._actor_in_path(acteur)


@pytest.mark.parametrize("run_id", RUNS)
@pytest.mark.parametrize("nom,argument,methode,chemin", APPELS[:2], ids=NOMS[:2])
def test_un_run_se_lit_dans_son_adresse(banc, nom, argument, methode, chemin, run_id):
    _appeler(nom, run_id=run_id)
    assert _premier(banc) == (methode, chemin.format(ID))
