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


def test_les_plafonds_de_plateforme_a_la_validation():
    from oto_mcp.recipes import code, contrat
    ecrit = {"writes": ["data_delete_row"]}
    ok = code.valider(_corps(**ecrit, limits={"max_units": 1,
                                              "max_writes": code.PLAFOND_ECRITURES,
                                              "max_deletes": code.PLAFOND_SUPPRESSIONS}))
    assert ok["limits"]["max_deletes"] == code.PLAFOND_SUPPRESSIONS
    for cle, trop in (("max_writes", code.PLAFOND_ECRITURES + 1),
                      ("max_deletes", code.PLAFOND_SUPPRESSIONS + 1),
                      ("max_deletes", -1)):
        with pytest.raises(contrat.RecetteInvalide) as e:
            code.valider(_corps(**ecrit, limits={"max_units": 1, cle: trop}))
        assert cle in str(e.value.problemes)


def test_publier_une_version_rangee_au_dessus_du_plafond_est_refuse(monkeypatch):
    from oto_mcp.capabilities import recipes as REC
    from oto_mcp.capabilities._types import AuthzDenied, ResolvedCtx
    from oto_mcp.recipes import code
    corps = _corps(limits={"max_units": 1, "max_writes": code.PLAFOND_ECRITURES + 1})
    monkeypatch.setattr(REC, "_fiche", lambda ctx, inp: {"id": 1, "slug": "x"})
    monkeypatch.setattr(REC, "_version", lambda fiche, n: {"version": 1, "body": corps,
                                                           "status": "proposee"})

    async def joue(*a, **kw):
        raise AssertionError("rien ne se joue")
    monkeypatch.setattr(REC, "_executer", joue)
    with pytest.raises(AuthzDenied) as e:
        asyncio.run(REC._recipe(ResolvedCtx(sub=SUB, org_id=1),
                                REC.RecipeInput(op="publish", slug="x")))
    assert e.value.code == "invalid_recipe" and "max_writes" in e.value.message


def test_les_suppressions_d_un_run_sont_plafonnees(orgs, m):
    from oto_mcp.recipes import code
    ici, _, _ = orgs
    ns = _table("org", ici)
    compteur = {"writes": {}, "total": 0, "envois": 0, "stopped": None}
    kw = dict(org_id=ici, datastore=ns, compteur=compteur, max_ecritures=1000)

    def supprimer(n, **plus):
        return _appeler(m, "data_delete_row", {"ids": [f"x{i}" for i in range(n)]},
                        **{**kw, **plus})
    assert supprimer(2, max_suppressions=3)["ok"]
    r = supprimer(2, max_suppressions=3)
    assert r["code"] == "budget_exhausted" and compteur["stopped"] == "max_deletes"
    # Sans borne posée, celle de la plateforme.
    compteur.update(writes={"data_delete_row": code.PLAFOND_SUPPRESSIONS}, stopped=None)
    assert supprimer(1)["code"] == "budget_exhausted"


def test_une_version_rangee_au_dessus_du_plafond_s_arrete_a_la_borne(orgs, m):
    from oto_mcp.recipes import code
    ici, _, _ = orgs
    compteur = {"writes": {}, "total": code.PLAFOND_ECRITURES, "envois": 0,
                "stopped": None}
    r = _appeler(m, "data_delete_row", {"id": "x"}, org_id=ici,
                 datastore=_table("org", ici), compteur=compteur, max_ecritures=10**6)
    assert r["code"] == "budget_exhausted" and compteur["stopped"] == "max_writes"


def _lire(m, ns, *, org_id, datastore=None):
    return _appeler(m, "data_rows", {"datastore": ns}, org_id=org_id, datastore=datastore)


def test_data_rows_refuse_deja_le_tableau_d_une_autre_org(orgs, m):
    ici, ailleurs, _ = orgs
    assert _lire(m, _table("org", ailleurs), org_id=ici)["ok"] is False


def test_data_rows_et_les_connecteurs_suivent_la_regle_de_tables(orgs, m):
    ici, _, equipe = orgs
    recus: list = []

    @m.tool()
    def waterfall_email_act(datastore: str = "") -> dict:
        recus.append(datastore)
        return {}
    perso, org = _table("user", SUB), _table("group", equipe)
    ecrire = dict(ecritures=frozenset({"waterfall_email_act"}), org_id=ici)
    assert _lire(m, org, org_id=ici)["ok"]
    assert _lire(m, perso, org_id=ici)["code"] == "table_outside_run_org"
    assert _lire(m, perso, org_id=ici, datastore=perso)["ok"]
    r = _appeler(m, "waterfall_email_act", {"datastore": perso}, **ecrire)
    assert r["code"] == "table_outside_run_org" and recus == []
    _appeler(m, "waterfall_email_act", {"datastore": org}, **ecrire)
    assert recus == [org]


def test_qui_lance_sa_recette_en_code_y_nomme_ses_tableaux(orgs, m):
    """La règle de `for_each`, pour le code : mes tableaux dans ma recette, avec ou sans
    org ; ni ceux d'un autre, ni ceux d'une autre org."""
    ici, ailleurs, _ = orgs
    perso, dehors = _table("user", SUB), _table("org", ailleurs)
    lire = {"datastore": perso}
    for org_id in (ici, None):
        assert _appeler(m, "data_rows", lire, org_id=org_id, lanceur=SUB)["ok"]
        assert _appeler(m, "data_rows", lire, org_id=org_id)["code"] == "table_outside_run_org"
        assert _appeler(m, "data_rows", lire, org_id=org_id,
                        lanceur="sub-d-un-autre")["code"] == "table_outside_run_org"
        assert _appeler(m, "data_rows", {"datastore": dehors}, org_id=org_id,
                        lanceur=SUB)["code"] == "table_outside_run_org"


@pytest.mark.parametrize("a_lui", [True, False])
def test_oto_recipe_dit_au_code_qui_lance_sa_recette(monkeypatch, orgs, m, a_lui):
    from oto_mcp.capabilities import recipes as REC
    from oto_mcp.capabilities._types import ResolvedCtx
    from oto_mcp.recipes import code
    vus: list = []

    async def jouer(*a, **kw):
        vus.append(kw["lanceur"])
        return {"ok": True}
    monkeypatch.setattr(code, "executer", jouer)
    monkeypatch.setattr(REC, "_instance", lambda: m)
    monkeypatch.setattr(REC, "_fiche", lambda ctx, inp: {
        "id": 1, "slug": "x", "owner_type": "user" if a_lui else "org",
        "owner_id": SUB if a_lui else str(orgs[0])})
    monkeypatch.setattr(REC, "_version", lambda fiche, n: {
        "version": 1, "status": "publiee", "body": {
            "kind": "code", "sources": {"r.py": ""}, "entrypoint": "r:run", "params": {},
            "limits": {"max_units": 1, "max_seconds": 5}}})
    asyncio.run(REC._recipe(ResolvedCtx(sub=SUB, org_id=orgs[0]),
                            REC.RecipeInput(op="test", slug="x")))
    assert vus == [SUB if a_lui else None]


@pytest.fixture
def declaratif(m, monkeypatch):
    """`op=test` d'une recette déclarative, jusqu'au départ du moteur : `jouer(corps,
    owner_type)` dit le code du refus, ou None quand le moteur part."""
    from oto_mcp.capabilities import recipes as REC
    from oto_mcp.capabilities._types import AuthzDenied, ResolvedCtx
    from oto_mcp.recipes import moteur

    async def partir(*a, **kw):
        return {}
    monkeypatch.setattr(moteur, "executer", partir)
    monkeypatch.setattr(REC, "_instance", lambda: m)

    def jouer(corps, owner_type, *, org_id, datastore=None):
        proprietaire = SUB if owner_type == "user" else str(org_id)
        monkeypatch.setattr(REC, "_fiche", lambda ctx, inp: {
            "id": 1, "slug": "x", "owner_type": owner_type, "owner_id": proprietaire})
        monkeypatch.setattr(REC, "_version", lambda fiche, n: {
            "version": 1, "body": corps, "status": "publiee"})
        try:
            asyncio.run(REC._recipe(ResolvedCtx(sub=SUB, org_id=org_id), REC.RecipeInput(
                op="test", slug="x", datastore=datastore)))
        except AuthzDenied as e:
            return e.code
    return jouer


def test_le_tableau_parcouru_est_de_l_org_ou_de_qui_lance_sa_recette(orgs, declaratif):
    ici, ailleurs, equipe = orgs
    perso = _table("user", SUB)

    def parcours(ns):
        return {"for_each": {"datastore": int(ns), "status_column": "st"}}
    for ns in (_table("org", ici), _table("group", equipe)):
        assert declaratif(parcours(ns), "org", org_id=ici) is None
    assert declaratif(parcours(perso), "user", org_id=ici) is None
    assert declaratif(parcours(perso), "org", org_id=ici) == "table_outside_run_org"
    dehors = _table("org", ailleurs)
    for sorte in ("org", "user"):
        assert declaratif(parcours(dehors), sorte, org_id=ici) == "table_outside_run_org"


def test_les_listes_de_correspondance_suivent_la_meme_regle(orgs, declaratif):
    ici, ailleurs, _ = orgs
    perso, dehors = _table("user", SUB), _table("org", ailleurs)

    def liste(ns, op="not_in_table"):
        return {"where": [{"path": "d", "op": op, "table": int(ns), "column": "slug"}]}
    assert declaratif(liste(_table("org", ici)), "org", org_id=ici) is None
    assert declaratif(liste(perso), "user", org_id=ici) is None
    # Le tableau que le lanceur désigne sert de liste (ne pas réécrire ses lignes).
    assert declaratif(liste(perso), "org", org_id=ici, datastore=perso) is None
    for ns, sorte, op in ((perso, "org", "in_table"), (dehors, "user", "not_in_table")):
        assert declaratif(liste(ns, op), sorte, org_id=ici) == "table_outside_run_org"
