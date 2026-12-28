"""Firecrawl : ce qui part vers l'API sort par la session gardée, vers son seul hôte.

La suite d'un crawl (`next_url`) est jugée telle que `requests` l'enverra, avant la clé et
avant toute requête ; une redirection n'est pas suivie. Aucun accès réseau : l'envoi est
remplacé sous l'adaptateur gardé, ou la connexion s'arrête à la garde.
"""
from __future__ import annotations

import asyncio
import json

import pytest
import requests
from fastmcp import FastMCP
from requests.adapters import HTTPAdapter
from urllib3.util import connection as urllib3_connexion

from oto_mcp import access, egress, egress_transport, url_perimeter
from oto_mcp.mcp_errors import McpError
from oto_mcp.tools import firecrawl

API = "https://api.firecrawl.dev/v2"
JOB = "0f8fad5b-d9cb-469f-a165-70867728950e"
SUITE = f"{API}/crawl/{JOB}?skip=10"

#: Chaque outil : ses arguments, puis la méthode, l'adresse et le corps qui partent.
APPELS = {
    "firecrawl_map": ({"url": "https://acme.test", "limit": 5}, "POST", f"{API}/map",
                      {"url": "https://acme.test", "limit": 5}),
    "firecrawl_scrape": ({"url": "https://acme.test/a"}, "POST", f"{API}/scrape",
                         {"url": "https://acme.test/a"}),
    "firecrawl_search": ({"query": "acme"}, "POST", f"{API}/search", {"query": "acme"}),
    "firecrawl_crawl": ({"url": "https://acme.test", "limit": 2}, "POST", f"{API}/crawl",
                        {"url": "https://acme.test", "limit": 2}),
    "firecrawl_crawl_status": ({"job_id": JOB}, "GET",
                               f"{API}/crawl/{JOB}", None),
    "firecrawl_cancel_crawl": ({"job_id": JOB}, "DELETE",
                               f"{API}/crawl/{JOB}", None),
    "firecrawl_extract": ({"urls": ["https://acme.test/*"], "prompt": "prix"}, "POST",
                          f"{API}/extract", {"urls": ["https://acme.test/*"], "prompt": "prix"}),
    "firecrawl_extract_status": ({"job_id": JOB}, "GET", f"{API}/extract/{JOB}", None),
}


@pytest.fixture(autouse=True)
def cle(monkeypatch):
    monkeypatch.setattr(access, "resolve_api_key", lambda *a, **k: ("fc-banc", False))
    monkeypatch.setattr(url_perimeter, "perimeter_of_call", lambda: None)


@pytest.fixture
def envois(monkeypatch):
    """Les requêtes parties, avec leur adaptateur ; `envois.reponse` = `(statut, en-têtes)`."""
    class _Envois(list):
        reponse = (200, {})
    partis = _Envois()

    def envoyer(self, demande, **kw):
        partis.append((self, demande))
        r = requests.Response()
        r.status_code, entetes = partis.reponse
        r.headers.update(entetes)
        r.url, r.request, r._content = demande.url, demande, b'{"success": true}'
        return r
    monkeypatch.setattr(HTTPAdapter, "send", envoyer)
    return partis


def _appeler(nom, **arguments):
    m = FastMCP("banc")
    firecrawl.register(m)
    return asyncio.run(m.get_tool(nom)).fn(**arguments)


@pytest.mark.parametrize("nom", APPELS)
def test_l_appel_part_garde_et_inchange(envois, nom):
    arguments, methode, adresse, corps = APPELS[nom]
    assert _appeler(nom, **arguments) == {"success": True}
    (adaptateur, demande), = envois
    assert isinstance(adaptateur, egress_transport.AdaptateurEpingle)
    assert (demande.method, demande.url) == (methode, adresse)
    assert (json.loads(demande.body) if demande.body else None) == corps
    assert demande.headers["Authorization"] == "Bearer fc-banc"


@pytest.mark.parametrize("nom", APPELS)
def test_une_redirection_n_est_pas_suivie(envois, nom):
    envois.reponse = (307, {"Location": f"{API}/autre"})
    with pytest.raises(McpError, match="redirect, not followed"):
        _appeler(nom, **APPELS[nom][0])
    assert len(envois) == 1


@pytest.fixture
def adresse_interne(monkeypatch):
    monkeypatch.setenv(egress.ALLOW_VAR, "pont=10.0.0.7:443")
    monkeypatch.setattr(egress, "resolved_addresses", lambda hote, port: {"10.0.0.7"})
    monkeypatch.setattr(urllib3_connexion, "create_connection",
                        lambda *a, **k: pytest.fail(f"une socket a été ouverte : {a!r}"))


def test_une_adresse_interne_est_refusee_a_la_connexion(adresse_interne):
    with pytest.raises(McpError, match="firecrawl"):
        _appeler("firecrawl_map", url="https://acme.test")


def test_la_sonde_sort_gardee(adresse_interne):
    with pytest.raises(egress.EgressRefused):
        firecrawl._verify({"key": "fc-banc"})


# ── la suite d'un crawl ──────────────────────────────────────────────────────

@pytest.mark.parametrize("suite, partie", [
    (SUITE, SUITE),
    (f"{API}/crawl/{JOB.upper()}?skip=26&limit=5",) * 2,
    (f"HTTPS://API.firecrawl.dev/v2/crawl/{JOB}?skip=10", SUITE),
    (f"  {SUITE}", SUITE),
])
def test_la_suite_rendue_par_firecrawl_est_lue(envois, suite, partie):
    _appeler("firecrawl_crawl_status", next_url=suite)
    (_, demande), = envois
    assert (demande.method, demande.url) == ("GET", partie)


@pytest.mark.parametrize("suite", [
    f"http://api.firecrawl.dev/v2/crawl/{JOB}",
    f"httpx://api.firecrawl.dev/v2/crawl/{JOB}",
    f"https://exemple.test/v2/crawl/{JOB}",
    f"https://api.firecrawl.dev.exemple.test/v2/crawl/{JOB}",
    f"https://autre.api.firecrawl.dev/v2/crawl/{JOB}",
    f"https://firecrawl.dev/v2/crawl/{JOB}",
    f"https://api.firecrawl.dev./v2/crawl/{JOB}",
    f"https://api.firecrawl.dev:443/v2/crawl/{JOB}",
    f"https://api.firecrawl.dev:8443/v2/crawl/{JOB}",
    f"https://u:p@api.firecrawl.dev/v2/crawl/{JOB}",
    f"https://api.firecrawl.dev@exemple.test/v2/crawl/{JOB}",
    f"https://api.firecrawl.dev\\@exemple.test/v2/crawl/{JOB}",
    f"https://exemple.test\\@api.firecrawl.dev/v2/crawl/{JOB}",
    f"https://exemple.test#@api.firecrawl.dev/v2/crawl/{JOB}",
    f"https://exemple.test?@api.firecrawl.dev/v2/crawl/{JOB}",
    f"https:/\\exemple.test/v2/crawl/{JOB}",
    "https://api.firecrawl.dev/v2/map",
    "https://api.firecrawl.dev/v2/crawl",
    "https://api.firecrawl.dev/v2/crawl/",
    f"https://api.firecrawl.dev/V2/CRAWL/{JOB}",
    f"https://api.firecrawl.dev/v1/crawl/{JOB}",
    "https://api.firecrawl.dev/v2/crawl/../map",
    "https://api.firecrawl.dev/v2/crawl/..",
    "https://api.firecrawl.dev/v2/crawl/%2e%2e/map",
    "https://api.firecrawl.dev/v2/crawl/%2e%2e",
    "https://api.firecrawl.dev/v2/crawl/%252e%252e",
    "https://api.firecrawl.dev/v2/crawl/..%2fmap",
    "https://api.firecrawl.dev/v2/crawl/..\\map",
    "https://api.firecrawl.dev/v2/crawl//exemple.test",
    f"https://api.firecrawl.dev//v2/crawl/{JOB}",
    f"https://api.firecrawl.dev/v2/crawl/{JOB} k",
    f"https://api.firecrawl.dev/v2/crawl/{JOB}\n",
    f"https://api.firecrawl.dev/v2/crawl/{JOB}#f",
    f"https://[api.firecrawl.dev/v2/crawl/{JOB}",
    f"//api.firecrawl.dev/v2/crawl/{JOB}",
    f"/v2/crawl/{JOB}",
    "https://api.firecrawl.dev/v2/crawl/active",
    f"https://api.firecrawl.dev/v2/crawl/{JOB}/errors",
    JOB,
    " ",
])
def test_une_autre_adresse_est_refusee_avant_la_cle(envois, monkeypatch, suite):
    monkeypatch.setattr(access, "resolve_api_key", lambda *a, **k: pytest.fail("clé lue"))
    with pytest.raises(McpError, match="`next_url`"):
        _appeler("firecrawl_crawl_status", next_url=suite, job_id=JOB)
    assert not envois


def test_une_suite_vide_lit_le_job(envois):
    _appeler("firecrawl_crawl_status", next_url="", job_id=JOB)
    assert envois[0][1].url == f"{API}/crawl/{JOB}"


@pytest.mark.parametrize("nom", ["firecrawl_crawl_status", "firecrawl_cancel_crawl",
                                 "firecrawl_extract_status"])
@pytest.mark.parametrize("job_id", ["active", "j-1", "../map", JOB + "/errors", JOB + "?x=1",
                                    JOB + " x", JOB[:-1], JOB.replace("-", ""),
                                    f"{API}/crawl/{JOB}/errors", f"{API}/crawl/active", f"{API}/extract/{JOB}",
                                    f"https://api.firecrawl.dev/v1/crawl/{JOB}", f"https://exemple.test/v2/crawl/{JOB}",
                                    f"https://u@api.firecrawl.dev/v2/crawl/{JOB}"])
def test_un_identifiant_d_une_autre_forme_est_refuse_avant_la_cle(envois, monkeypatch, nom,
                                                                 job_id):
    monkeypatch.setattr(access, "resolve_api_key", lambda *a, **k: pytest.fail("clé lue"))
    with pytest.raises(McpError, match="`job_id`"):
        _appeler(nom, job_id=job_id)
    assert not envois


@pytest.mark.parametrize("nom,methode", [("firecrawl_crawl_status", "GET"), ("firecrawl_cancel_crawl", "DELETE")])
@pytest.mark.parametrize("job_id", [f" {JOB}\n", f"{API}/crawl/{JOB}", f"{API}/crawl/{JOB}/?skip=10",
                                    f"api.firecrawl.dev/v2/crawl/{JOB}"])
def test_un_crawl_se_lit_aussi_dans_son_adresse(envois, nom, methode, job_id):
    _appeler(nom, job_id=job_id)
    assert [(envoi[1].method, envoi[1].url) for envoi in envois] == [(methode, f"{API}/crawl/{JOB}")]


def test_une_extraction_n_est_pas_un_crawl(envois):
    _appeler("firecrawl_extract_status", job_id=f" {JOB} ")
    assert envois.pop()[1].url == f"{API}/extract/{JOB}"
    with pytest.raises(McpError, match="`job_id`"):
        _appeler("firecrawl_extract_status", job_id=f"{API}/crawl/{JOB}")
    assert not envois
