"""Les bornes d'une recette-code : les tableaux de `tables` et les lectures d'organisation
restent dans l'organisation du run, et les écritures et suppressions sous un plafond de
plateforme."""
from __future__ import annotations

import asyncio
import uuid

import pytest

SUB = "sub-recettes-bornes"
SCHEMA = {"key": "slug", "fields": [{"key": "slug", "type": "text"}]}
SOURCE = {"r.py": "async def run(oto, params):\n    return {}\n"}


def _corps(**kw):
    base = {"kind": "code", "sources": SOURCE, "entrypoint": "r:run",
            "limits": {"max_units": 1}}
    base.update(kw)
    return base


@pytest.fixture(scope="module")
def orgs(live):
    from oto_mcp import db, group_store, org_store
    db.upsert_user(SUB, email=f"{SUB}@acme.test", name=SUB)
    ici = org_store.create_org(f"Bornes {uuid.uuid4().hex[:6]}", created_by=SUB)
    ailleurs = org_store.create_org(f"Autres {uuid.uuid4().hex[:6]}", created_by=SUB)
    equipe = group_store.create_group(ici, "equipe", created_by=SUB)
    for org in (ailleurs, ici):
        org_store.add_org_member(org, SUB, "org_admin")
    group_store.add_group_member(equipe, SUB, "group_admin")
    return ici, ailleurs, equipe


@pytest.fixture
def m(orgs, monkeypatch):
    from fastmcp import FastMCP

    from oto_mcp import access, call_axes, session_org
    from oto_mcp.auth import hooks
    from oto_mcp.tools import datastore as outils_tableaux
    monkeypatch.setattr(access, "current_user_sub_or_raise", lambda: SUB)
    for module in (access, call_axes, hooks):
        monkeypatch.setattr(module, "current_user_sub_from_token", lambda: SUB)
    serveur = FastMCP("t-recettes-bornes")
    outils_tableaux.register(serveur)
    jeton = session_org.set_call_org(orgs[0])
    yield serveur
    session_org.reset_call_org(jeton)


def _table(owner_type, owner_id) -> str:
    from oto_mcp import db
    from oto_mcp.datastore.core import make_store
    ns = str(db.create_datastore(owner_type, str(owner_id),
                                 f"bornes-{uuid.uuid4().hex[:6]}"))
    from oto_mcp import session_org
    jeton = session_org.set_call_org(int(owner_id)) if owner_type == "org" else None
    try:
        make_store(SUB).set_schema(ns, SCHEMA)
    finally:
        if jeton is not None:
            session_org.reset_call_org(jeton)
    return ns


def _appeler(m, outil, arguments, *, datastore=None, org_id, **kw):
    from oto_mcp.recipes import pont
    kw.setdefault("ecritures", frozenset({"data_delete_row"}))
    kw.setdefault("max_ecritures", 5)
    return asyncio.run(pont.appeleur_de_recette(
        m, SUB, datastore=datastore, ecrire=True, org_id=org_id, **kw)(outil, arguments))


def _ecrire(m, ns, **kw):
    return _appeler(m, "data_write",
                    {"datastore": ns, "rows": [{"slug": "a"}], "key": "slug"}, **kw)


def test_un_tableau_declare_de_l_org_ou_d_une_equipe_s_ecrit(orgs, m):
    ici, _, equipe = orgs
    for ns in (_table("org", ici), _table("group", equipe)):
        r = _ecrire(m, ns, org_id=ici, tableaux=frozenset({ns}))
        assert r["ok"], r


def test_un_tableau_declare_hors_de_l_org_du_run_est_refuse_au_pont(orgs, m):
    ici, ailleurs, _ = orgs
    for ns in (_table("user", SUB), _table("org", ailleurs)):
        for outil, args in (("data_write", {"rows": [{"slug": "a"}], "key": "slug"}),
                            ("data_delete_row", {"id": "x"})):
            r = _appeler(m, outil, {"datastore": ns, **args}, org_id=ici,
                         tableaux=frozenset({ns}))
            assert r["ok"] is False and r["code"] == "table_outside_run_org", r
        # Sans organisation, aucun tableau déclaré.
        r = _ecrire(m, ns, org_id=None, tableaux=frozenset({ns}))
        assert r["code"] == "table_outside_run_org"
        # Le tableau que le LANCEUR nomme reste permis.
        # Le tableau que le LANCEUR nomme n'est pas jugé ici (l'outil garde ses règles).
        r = _ecrire(m, ns, org_id=ici, datastore=ns, tableaux=frozenset({ns}))
        assert r.get("code") != "table_outside_run_org", r


def test_la_recette_ne_part_pas_si_un_tableau_declare_sort_de_l_org(orgs, m, monkeypatch):
    from oto_mcp.functions import pont as pont_bac
    from oto_mcp.recipes import code, moteur
    ici, ailleurs, _ = orgs
    partis: list = []

    async def bac(**kw):
        partis.append(1)
        return {"ok": True, "calls": 0, "units": 0, "refused": 0, "stopped": None,
                "result": {}}
    monkeypatch.setattr(pont_bac, "executer_avec_pont", bac)
    dehors = int(_table("org", ailleurs))
    corps = code.valider(_corps(tables=[dehors]))

    def lancer(**kw):
        return asyncio.run(code.executer(corps, {}, fastmcp=m, sub=SUB, ecrire=True, **kw))
    for org_id in (ici, None):
        with pytest.raises(moteur.RecetteRefusee) as e:
            lancer(org_id=org_id)
        assert e.value.code == "table_outside_run_org" and str(dehors) in str(e.value)
    assert partis == []
    lancer(org_id=ici, datastore=dehors)          # nommé par le lanceur
    assert partis == [1]


@pytest.fixture
def lentilles(m):
    appels: list = []

    @m.tool()
    def oto_org_monitoring(op: str, org_id: int) -> dict:
        appels.append(org_id)
        return {}

    @m.tool()
    def oto_trigger(op: str) -> dict:
        appels.append("trigger")
        return {}
    return appels


def test_une_lecture_d_organisation_vise_l_org_du_run(orgs, m, lentilles):
    ici, ailleurs, _ = orgs
    for args in ({"op": "summary"}, {"op": "summary", "org_id": ici}):
        assert _appeler(m, "oto_org_monitoring", args, org_id=ici)["ok"]
    assert _appeler(m, "oto_trigger", {"op": "list"}, org_id=ici)["ok"]
    assert lentilles == [ici, ici, "trigger"]
    for outil, args, org_id in (
            ("oto_org_monitoring", {"op": "summary", "org_id": ailleurs}, ici),
            ("oto_trigger", {"op": "list", "org_id": ailleurs}, ici),
            ("oto_trigger", {"op": "list", "_org": ailleurs}, ici),
            ("oto_org_monitoring", {"op": "summary", "org_id": ici}, None),
            ("oto_trigger", {"op": "list"}, None)):
        r = _appeler(m, outil, args, org_id=org_id)
        assert r["ok"] is False and r["code"] == "org_outside_run_org", (outil, args, r)
    assert len(lentilles) == 3
