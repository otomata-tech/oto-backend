"""Chaque lancement d'un travail différé se note, et la relecture ne change pas.

Les VRAIS outils, sur une vraie base ; seuls le client du fournisseur et la résolution de
la clé sont doublés — la seconde pose au relevé ce que pose le résolveur unique
(`key_mode`, `credential_row`).
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from fastmcp import FastMCP

from oto_mcp import access, session_org

A, B, PRETEUSE = 701, 702, 703
UUID = "aaaaaaaa-bbbb-4ccc-8ddd-{:012d}"
_N = iter(range(1, 10_000))

PLATEFORME = ("platform", ("platform", "x", "c", ""))
TENANT = ("tenant", ("tenant", "9", "c", ""))
PRETEE = ("org", ("org", str(PRETEUSE), "c", ""))
PARTAGEES = [pytest.param(k, id=n) for k, n in
             ((PLATEFORME, "plateforme"), (TENANT, "tenant"), (PRETEE, "pretee"))]


def _apify(client, ident):
    client.run.return_value = {"data": {"id": ident, "status": "RUNNING",
                                        "defaultDatasetId": "d" + ident[1:]}}
    client.run_status.return_value = client.run.return_value
    client.abort_run.return_value = client.run.return_value
    client.dataset_items.return_value = [{"n": 1}]


def _pipecorn(client, ident):
    client.submit_enrichment.return_value = {"enrichment_id": ident}
    client.get_enrichment.return_value = {"status": "ongoing"}
    client.search_people_at_company.return_value = {"message": {"id": ident}}
    client.get_search.return_value = {"search": {"status": "ongoing"}}
    client.search_companies.return_value = {"id": ident, "total": 0, "preview": []}
    client.get_list.return_value = {"status": "ONGOING"}


def _firecrawl(client, ident):
    client.crawl.return_value = client.extract.return_value = {"success": True, "id": ident}
    client.crawl_status.return_value = {"status": "scraping", "data": []}
    client.cancel_crawl.return_value = client.extract_status.return_value = {"success": True}


def _monid(client, ident):
    run = {"runId": ident, "status": "RUNNING"}
    client.run.return_value = client.get_run.return_value = run
    client.wait_for_run.return_value = client.stop_run.return_value = run


def _fullenrich(client, ident):
    client.submit.return_value = ident
    client.fetch.return_value = {"status": "IN_PROGRESS"}


def _dropcontact(client, ident):
    client.submit.return_value = {"request_id": ident}
    client.fetch.return_value = {"done": False, "pending": True}


def _ident():
    return "Ab{:015d}".format(next(_N))


def _uuid():
    return UUID.format(next(_N))


#: famille : (module, réponses du client, identifiant, lancement, relectures)
FAMILLES = {
    "apify": ("apify", _apify, _ident, ("apify_run", {"actor_id": "abc/def"}), [
        ("apify_run_status", lambda i: {"run_id": i}, "run_status"),
        ("apify_abort_run", lambda i: {"run_id": i}, "abort_run"),
        ("apify_dataset_items", lambda i: {"dataset_id": "d" + i[1:]}, "dataset_items")]),
    "monid": ("monid", _monid, _ident,
              ("monid_run", {"provider": "p", "endpoint": "/e", "wait_seconds": 0}), [
        ("monid_runs", lambda i: {"op": "get", "run_id": i}, "get_run"),
        ("monid_runs", lambda i: {"op": "get", "run_id": i, "wait_seconds": 1}, "wait_for_run"),
        ("monid_runs", lambda i: {"op": "stop", "run_id": i}, "stop_run")]),
    "fullenrich": ("fullenrich", _fullenrich, _uuid,
                   ("fullenrich_enrich_linkedin", {"contacts": [{"domain": "a.fr"}]}), [
        ("fullenrich_result", lambda i: {"enrichment_id": i}, "fetch")]),
    "dropcontact": ("dropcontact", _dropcontact, _ident,
                    ("dropcontact_enrich", {"contacts": [{"email": "a@b.fr"}]}), [
        ("dropcontact_result", lambda i: {"request_id": i}, "fetch")]),
    "firecrawl_crawl": ("firecrawl", _firecrawl, _uuid,
                        ("firecrawl_crawl", {"url": "https://exemple.fr"}), [
        ("firecrawl_crawl_status", lambda i: {"job_id": i}, "crawl_status"),
        ("firecrawl_crawl_status", lambda i: {
            "next_url": f"https://api.firecrawl.dev/v2/crawl/{i}?skip=10"}, "crawl_status"),
        ("firecrawl_cancel_crawl", lambda i: {"job_id": i}, "cancel_crawl")]),
    "firecrawl_extract": ("firecrawl", _firecrawl, _uuid,
                          ("firecrawl_extract", {"urls": ["https://exemple.fr"]}), [
        ("firecrawl_extract_status", lambda i: {"job_id": i}, "extract_status")]),
    "pipecorn_enrich": ("pipecorn", _pipecorn, _ident,
                        ("pipecorn", {"op": "enrich",
                                      "linkedin_url": "https://www.linkedin.com/in/x/"}), [
        ("pipecorn", lambda i: {"op": "result", "enrichment_id": i}, "get_enrichment")]),
    "pipecorn_people": ("pipecorn", _pipecorn, _ident,
                        ("pipecorn", {"op": "people", "company_linkedin_id": "1",
                                      "job_titles": ["CEO"]}), [
        ("pipecorn", lambda i: {"op": "people_result", "search_id": i}, "get_search")]),
    "pipecorn_companies": ("pipecorn", _pipecorn, _ident,
                           ("pipecorn", {"op": "companies", "keyword": "x"}), [
        ("pipecorn", lambda i: {"op": "companies_result", "list_id": i}, "get_list")]),
}

_CLIENTS = {
    "apify": "oto_mcp.tools.apify._client",
    "monid": "oto_mcp.tools.monid.MonidClient",
    "fullenrich": "oto.tools.fullenrich.client.FullenrichClient",
    "dropcontact": "oto.tools.dropcontact.client.DropcontactClient",
    "firecrawl": "oto.tools.firecrawl.client.FirecrawlClient",
    "pipecorn": "oto.tools.pipecorn.PipecornClient",
}


class Banc:
    """Une famille : son client doublé, et l'appel d'un outil au nom d'une org."""

    def __init__(self, monkeypatch, famille):
        import importlib
        module, repondre, nouveau, self.lancement, self.relectures = FAMILLES[famille]
        self.client, self.ident = MagicMock(), nouveau()
        repondre(self.client, self.ident)
        self.org, self.sub, self.cle = A, "lanceur", PLATEFORME
        mod = importlib.import_module(f"oto_mcp.tools.{module}")
        if module == "apify":
            def client():
                self._resolue()
                return self.client
            monkeypatch.setattr(mod, "_client", client)
            monkeypatch.setattr(mod, "_plafond_du_lancement", lambda *a: 1.0)
        else:
            monkeypatch.setattr(_CLIENTS[module], lambda **k: self.client)
        if module == "fullenrich":
            monkeypatch.setattr(mod, "_solde", lambda h: 10)
        if module == "firecrawl":
            monkeypatch.setattr(mod, "_guarded", lambda c: c)
        if module == "pipecorn":
            monkeypatch.setattr("oto_mcp.tools.pipecorn_shared.served", lambda *a, **k: True)
        monkeypatch.setattr(access, "resolve_api_key",
                            lambda *a, **k: (self._resolue().key, False))
        monkeypatch.setattr(access, "resolve_credential", lambda *a, **k: self._resolue())
        monkeypatch.setattr(access, "current_org", lambda sub: self.org)
        monkeypatch.setattr("oto_mcp.auth.hooks.current_user_sub_from_token",
                            lambda: self.sub)
        self.mcp = FastMCP("banc")
        mod.register(self.mcp)

    def _resolue(self):
        mode, ligne = self.cle
        session_org.note_call_trace(key_mode=mode, credential_row=ligne)
        return SimpleNamespace(key="k", mode=mode, entity_type=ligne[0], entity_id=ligne[1],
                               is_platform=mode == "platform")

    def appeler(self, outil, args, *, org=A, sub="lanceur"):
        self.org, self.sub = org, sub
        jeton = session_org.set_call_trace({})
        try:
            return asyncio.run(self.mcp.get_tool(outil)).fn(**args)
        finally:
            session_org.reset_call_trace(jeton)

    def lancer(self, **qui):
        return self.appeler(*self.lancement, **qui)


@pytest.fixture
def banc(live, monkeypatch):
    return lambda famille: Banc(monkeypatch, famille)


def _notes(ident):
    from oto_mcp.db import _connect
    with _connect() as c:
        return c.execute("SELECT org_id, sub FROM travaux_lances WHERE travail_id LIKE %s",
                         (f"%{ident[1:]}",)).fetchall()


@pytest.mark.parametrize("cle", PARTAGEES + [pytest.param(("org", ("org", str(A), "c", "")),
                                                          id="propre")])
@pytest.mark.parametrize("famille", FAMILLES)
def test_le_lancement_se_note_et_la_relecture_ne_change_pas(banc, famille, cle):
    b = banc(famille)
    b.cle = cle
    b.lancer()
    notes = _notes(b.ident)
    assert notes and {(n["org_id"], n["sub"]) for n in notes} == {(A, "lanceur")}
    for outil, args, methode in b.relectures:
        envoi = getattr(b.client, methode)
        envoi.reset_mock()
        b.appeler(outil, args(b.ident), org=B, sub="autre")
        envoi.assert_called_once()
    assert _notes(b.ident) == notes          # une relecture n'écrit rien


def test_un_travail_garde_son_premier_lanceur(live):
    from oto_mcp.db import travaux_lances as t
    t.noter("g", "double", org_id=A, sub="s")
    t.noter("g", "double", org_id=B, sub="x")
    assert t.lire("g", "double") == {"org_id": A, "sub": "s"}
    assert t.lire("autre-genre", "double") is None


def test_un_lancement_non_note_part_quand_meme_sans_rien_changer(banc, monkeypatch, caplog):
    b = banc("fullenrich")
    avis = []
    monkeypatch.setattr(session_org, "noter_avis", avis.append)

    def panne(*a, **k):
        raise OSError("base absente")
    monkeypatch.setattr("oto_mcp.db.travaux_lances.noter", panne)
    assert b.lancer()["enrichment_id"] == b.ident
    assert any(r.levelname == "ERROR" for r in caplog.records)
    assert avis == []
