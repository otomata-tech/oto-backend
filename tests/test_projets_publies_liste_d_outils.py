"""Projets publiés : la liste d'outils suit la requête.

Sur le vrai chemin HTTP (`HostDispatch` → une face → session MCP), avec deux projets de
deux organisations : ce qui se liste et s'appelle est la liste du projet de la requête, et
une session ne sert que l'endpoint qui l'a ouverte.
"""
from __future__ import annotations

import logging

import pytest
from fastmcp import FastMCP
from starlette.testclient import TestClient

from oto_mcp import access, subdomain_project as sp
from oto_mcp.anon_visibility import VisibiliteAnonyme, face_anonyme

from _mcp_app import static_mcp
from test_face_anonyme_un_registre import _INIT, _Session

_D = "oto.test"
_APPEL = {"jsonrpc": "2.0", "id": 9, "method": "tools/call",
          "params": {"name": "serper_search", "arguments": {"query": "x"}}}
_INCONNUE = {"jsonrpc": "2.0", "id": None,
             "error": {"code": -32600, "message": "Session not found"}}


def _projet(pid: int, org: int, acces: str, outils: list[str]) -> dict:
    return {"id": pid, "owner_type": "org", "owner_id": org, "mcp_access": acces,
            "mcp_tools": outils}


@pytest.fixture
def banc(monkeypatch):
    """`(client, projets, orgs)` : `projets` = slug → projet publié, modifiable en cours de
    session ; `orgs` = les organisations dont une clé a été demandée."""
    monkeypatch.setenv("OTO_PROJECT_DOMAIN", _D)
    projets = {"un": _projet(1, 71, "secret", ["serper_search"]),
               "deux": _projet(2, 72, "anonymous", ["fr_search"]),
               "membres": _projet(3, 71, "org", []),
               "autres": _projet(4, 72, "org", [])}
    orgs: list = []

    async def _resoudre(host):
        return projets.get(sp._slug_from_host(host))

    def _cle(provider, want, org_id, check_usage):
        orgs.append(org_id)
        raise RuntimeError("pas de clé sur ce banc")

    monkeypatch.setattr(sp, "resolve_project_async", _resoudre)
    monkeypatch.setattr(access, "_resolve_credential_anon", _cle)
    mcp = static_mcp()
    with TestClient(sp.HostDispatch(mcp.http_app(), face_anonyme(mcp))) as client:
        yield client, projets, orgs


HOTES = {"un": f"un.share.{_D}", "deux": f"deux.mcp.{_D}", "membres": f"membres.mcp.{_D}",
         "autres": f"autres.mcp.{_D}", "principal": f"mcp.{_D}"}


def _texte(rep: dict) -> str:
    return rep["result"]["content"][0]["text"]


# ── La liste du projet de la requête ─────────────────────────────────────────

def test_chaque_projet_sert_sa_liste_sous_son_organisation(banc):
    client, _, orgs = banc
    un, deux = _Session(client, HOTES["un"]), _Session(client, HOTES["deux"])
    assert (un.outils(), deux.outils()) == (["serper_search"], ["fr_search"])
    un.requete("tools/call", _APPEL["params"])
    assert set(orgs) == {71}
    assert _texte(deux.requete("tools/call", _APPEL["params"])) == "Unknown tool `serper_search`."
    assert set(orgs) == {71}


def test_la_liste_change_pendant_la_session(banc):
    client, projets, orgs = banc
    s = _Session(client, HOTES["un"])
    assert s.outils() == ["serper_search"]
    projets["un"] = {**projets["un"], "mcp_tools": ["fr_search"]}
    assert s.outils() == ["fr_search"]
    assert _texte(s.requete("tools/call", _APPEL["params"])) == "Unknown tool `serper_search`."
    assert orgs == []


def test_hors_liste_repond_comme_un_outil_inconnu(banc):
    s = _Session(banc[0], HOTES["un"])
    for arguments in ({}, {"op": "list"}):
        for nom in ("oto_project", "fr_search", "fr_inconnu", "aucun_outil"):
            rep = s.requete("tools/call", {"name": nom, "arguments": arguments})
            assert rep["result"] == {"isError": True, "content": [
                {"type": "text", "text": f"Unknown tool `{nom}`."}]}


@pytest.mark.parametrize("nom,arguments", [
    ("oto_call", {"name": "serper_search", "arguments": {"query": "x"}}),
    ("oto_tool_schema", {"name": "serper_search"})])
@pytest.mark.parametrize("liste", [[], ["oto_call", "oto_tool_schema", "serper_search"]])
def test_un_outil_qui_en_appelle_un_autre_exige_un_compte(banc, nom, arguments, liste):
    client, projets, orgs = banc
    projets["un"] = {**projets["un"], "mcp_tools": liste}
    s = _Session(client, HOTES["un"])
    assert nom not in s.outils()
    rep = s.requete("tools/call", {"name": nom, "arguments": arguments})
    assert _texte(rep) == f"Unknown tool `{nom}`."
    assert orgs == []


def test_ni_ressource_ni_prompt_sur_la_face_anonyme(monkeypatch):
    mcp = FastMCP("banc")
    mcp.tool(lambda: "ok", name="outil")
    mcp.resource("ui://page", name="page")(lambda: "page")
    mcp.resource("ui://page/{n}", name="modele")(lambda n: n)
    mcp.prompt(lambda: "consigne", name="consigne")
    mcp.add_transform(VisibiliteAnonyme())
    monkeypatch.setenv("OTO_PROJECT_DOMAIN", _D)

    async def _resoudre(host):
        return _projet(1, 71, "secret", ["outil"]) if host == HOTES["un"] else None

    monkeypatch.setattr(sp, "resolve_project_async", _resoudre)
    lectures = [("resources/list", {}, "resources"), ("prompts/list", {}, "prompts"),
                ("resources/templates/list", {}, "resourceTemplates")]
    cibles = [("resources/read", {"uri": "ui://page"}), ("resources/read", {"uri": "ui://page/1"}),
              ("prompts/get", {"name": "consigne"})]
    with TestClient(sp.HostDispatch(mcp.http_app(), face_anonyme(mcp))) as client:
        publie, principal = _Session(client, HOTES["un"]), _Session(client, HOTES["principal"])
        assert publie.outils() == principal.outils() == ["outil"]
        for methode, params, cle in lectures:
            assert publie.requete(methode, params)["result"][cle] == []
            assert len(principal.requete(methode, params)["result"][cle]) == 1
        for methode, params in cibles:
            assert "result" not in publie.requete(methode, params)
            assert "result" in principal.requete(methode, params)


# ── Une session, un endpoint ─────────────────────────────────────────────────

@pytest.mark.parametrize("ouverte,presentee", [
    ("un", "deux"), ("deux", "un"), ("un", "membres"), ("membres", "un"),
    ("membres", "autres"), ("autres", "membres"),
    ("un", "principal"), ("principal", "un"),
    ("membres", "principal"), ("principal", "membres")])
def test_une_session_ne_sert_que_son_endpoint(banc, ouverte, presentee):
    client, _, orgs = banc
    s = _Session(client, HOTES[ouverte])
    avant = s.outils()
    ailleurs = {**s._entetes(), "host": HOTES[presentee]}
    for methode, corps in (("POST", _APPEL), ("POST", _INIT), ("DELETE", None), ("GET", None)):
        r = client.request(methode, "/mcp", headers=ailleurs, json=corps)
        assert (r.status_code, r.json()) == (404, _INCONNUE)
    assert orgs == []
    assert s.outils() == avant


def test_la_reponse_est_celle_d_une_session_inconnue(banc):
    """Octet pour octet celle du SDK, relevée sur la face elle-même."""
    client = banc[0]
    entetes = {**_Session(client, HOTES["un"])._entetes(), "mcp-session-id": "f" * 32}
    ici = client.post("/mcp", headers=entetes, json=_APPEL)
    with TestClient(face_anonyme(static_mcp())) as face:
        sdk = face.post("/mcp", headers=entetes, json=_APPEL)
    assert (ici.status_code, ici.content, ici.headers["content-type"]) == (
        sdk.status_code, sdk.content, sdk.headers["content-type"])


def test_l_en_tete_repete_se_lit_comme_le_transport_le_lit(banc):
    client, _, orgs = banc
    un, deux = _Session(client, HOTES["un"]), _Session(client, HOTES["deux"])
    entetes = [(k, v) for k, v in deux._entetes().items() if k != "mcp-session-id"]
    r = client.post("/mcp", json=_APPEL, headers=[
        *entetes, ("mcp-session-id", un.sid), ("mcp-session-id", deux.sid)])
    assert (r.status_code, r.json()) == (404, _INCONNUE)
    assert orgs == []


def test_depublie_pendant_la_session(banc):
    client, projets, orgs = banc
    s = _Session(client, HOTES["un"])
    del projets["un"]
    r = client.post("/mcp", headers=s._entetes(), json=_APPEL)
    assert (r.status_code, r.json()["error"]) == (404, "not_found")
    assert orgs == []


def test_un_slug_repris_par_un_autre_projet_n_herite_pas_de_la_session(banc):
    client, projets, _ = banc
    s = _Session(client, HOTES["un"])
    projets["un"] = {**projets["un"], "id": 5}
    r = client.post("/mcp", headers=s._entetes(), json=_APPEL)
    assert (r.status_code, r.json()) == (404, _INCONNUE)


def test_le_refus_se_journalise_sans_l_identifiant_de_session(banc, caplog):
    client = banc[0]
    s = _Session(client, HOTES["un"])
    with caplog.at_level(logging.WARNING, logger=sp.logger.name):
        client.post("/mcp", headers={**s._entetes(), "host": HOTES["deux"]}, json=_APPEL)
    lignes = [r.getMessage() for r in caplog.records if r.name == sp.logger.name]
    assert len(lignes) == 1 and "projet 1" in lignes[0] and "projet 2" in lignes[0]
    assert s.sid not in caplog.text


def test_le_registre_des_sessions_est_borne(monkeypatch):
    monkeypatch.setattr(sp, "_PROJET_DE_SESSION", {})
    monkeypatch.setattr(sp, "_CAP", 2)
    sp._lier_session("a", 1)
    sp._lier_session("b", 1)
    assert sp._session_admise("a", 1)          # servie : évincée en dernier
    sp._lier_session("c", 1)
    assert list(sp._PROJET_DE_SESSION) == ["a", "c"]
