"""Une recette-code crée des tableaux et les range dans un projet (17/12/2026) : le SEUL
outil de plateforme que son pont lui ouvre, `data_create_datastore`, par une branche
nommée (`pont.appeleur_de_recette`).

Sur un vrai store (`live`) et le VRAI outil monté, appelé par `meta.executer_cible`
comme `data_write` : ce qui se lit ici est ce que la base porte (propriétaire, liens du
projet, journal d'appels), sous l'identité de qui EXÉCUTE.

Le run est épinglé sur l'org A (`_epingler_org`) alors que l'org ACTIVE de la personne
est B : c'est ce qui sépare « l'org du run » de « l'org de la session ». Je suis membre
de A et de B, et d'une équipe dans chacune — les refus du pont ne tiennent donc pas à
l'appartenance (que l'outil juge lui-même, ensuite), mais à l'org du run."""
from __future__ import annotations

import asyncio
import types
import uuid

import pytest

OUTIL = "data_create_datastore"


@pytest.fixture(scope="module")
def monde(live):
    from oto_mcp import db, group_store, org_store

    u = uuid.uuid4().hex[:8]
    moi, tiers = f"moi_{u}", f"tiers_{u}"
    for s in (moi, tiers):
        db.upsert_user(s, email=f"{s}@example.test")
    org_a = org_store.create_org(f"a_{u}", created_by=tiers)
    org_b = org_store.create_org(f"b_{u}", created_by=tiers)
    for o in (org_a, org_b):
        org_store.add_org_member(o, moi)
    org_store.set_active_org(moi, org_b)
    eq_a = group_store.create_group(org_a, f"eq_a_{u}", created_by=tiers)
    eq_b = group_store.create_group(org_b, f"eq_b_{u}", created_by=tiers)
    for g in (eq_a, eq_b):
        group_store.add_group_member(g, moi)
    # Une équipe de A dont je ne suis PAS : le pont la laisse passer (elle est de l'org
    # du run), la garde de l'outil la refuse.
    eq_a_sans_moi = group_store.create_group(org_a, f"eq_a2_{u}", created_by=tiers)
    m = {"moi": moi, "org_a": org_a, "org_b": org_b, "eq_a": eq_a, "eq_b": eq_b,
         "eq_a_sans_moi": eq_a_sans_moi}
    m["projet_a"] = db.create_project("org", str(org_a), f"pa_{u}", created_by=moi)
    m["projet_b"] = db.create_project("org", str(org_b), f"pb_{u}", created_by=moi)
    return m


@pytest.fixture
def serveur(monde, monkeypatch):
    """Les VRAIS outils `data_*`, l'acteur (`moi`) lu là où ils le lisent."""
    from fastmcp import FastMCP

    from oto_mcp import access, call_axes
    from oto_mcp.auth import hooks
    from oto_mcp.tools import datastore as outils_tableaux
    for cible in (access, hooks, call_axes):
        if hasattr(cible, "current_user_sub_from_token"):
            monkeypatch.setattr(cible, "current_user_sub_from_token", lambda: monde["moi"])
    monkeypatch.setattr(access, "current_user_sub_or_raise", lambda: monde["moi"])
    m = FastMCP("t-recettes-creation")
    outils_tableaux.register(m)
    return m


_PAR_DEFAUT = object()


def _creer(serveur, monde, arguments, *, ecrire=True, declarees=(OUTIL,),
           max_ecritures=50, compteur=None, org=_PAR_DEFAUT, outil=OUTIL):
    """Un appel du pont d'une recette jouée dans l'org A, comme `oto_recipe op=run`
    l'épingle (`_epingler_org`) et la passe au pont (`code.executer`)."""
    from oto_mcp import session_org
    from oto_mcp.recipes import pont
    org = monde["org_a"] if org is _PAR_DEFAUT else org

    async def jouer():
        jeton = session_org.set_call_org(org) if org is not None else None
        try:
            return await pont.appeleur_de_recette(
                serveur, monde["moi"], datastore=None, ecrire=ecrire,
                ecritures=frozenset(declarees), max_ecritures=max_ecritures,
                compteur=compteur, org_id=org)(outil, arguments)
        finally:
            if jeton is not None:
                session_org.reset_call_org(jeton)
    return asyncio.run(jouer())


def _nom() -> str:
    return f"rc-{uuid.uuid4().hex[:8]}"


def _nb_tableaux() -> int:
    from oto_mcp.db._conn import _connect
    with _connect() as c:
        return c.execute("SELECT count(*) AS n FROM user_datastores").fetchone()["n"]


def _tableau(ns_id) -> dict:
    from oto_mcp import db
    return db.get_datastore_by_id(int(ns_id))


def _lies(project_id: int) -> set[int]:
    from oto_mcp import db
    return {int(l["datastore_id"]) for l in db.list_project_links(project_id)
            if l["target_type"] == "tableau" and l.get("datastore_id") is not None}


def _journal(sub: str, nom: str) -> list:
    """Les lignes `tool_calls` de l'outil pour un nom de tableau (seul ou dans un lot)."""
    from oto_mcp.db._conn import _connect
    with _connect() as conn:
        return conn.execute(
            "SELECT ok FROM tool_calls WHERE sub = %s AND tool = %s AND args::text LIKE %s",
            (sub, OUTIL, f"%{nom}%")).fetchall()


# ── les gardes du pont : rien n'est créé ─────────────────────────────────────────────

def test_non_declaree_rien_n_est_cree(serveur, monde):
    avant = _nb_tableaux()
    reponse = _creer(serveur, monde, {"datastore": _nom()}, declarees=())
    assert reponse["code"] == "write_not_declared"
    assert _nb_tableaux() == avant


def test_en_epreuve_rien_n_est_cree(serveur, monde):
    avant = _nb_tableaux()
    assert _creer(serveur, monde, {"datastore": _nom()}, ecrire=False)["code"] == \
        "write_in_test"
    assert _nb_tableaux() == avant


@pytest.mark.parametrize("axe", ["_org", "_group", "_project"])
def test_un_jeton_d_axe_est_refuse(serveur, monde, axe):
    avant = _nb_tableaux()
    assert _creer(serveur, monde, {"datastore": _nom(), axe: monde["org_b"]})["code"] == \
        "write_outside_run_org"
    assert _nb_tableaux() == avant


@pytest.mark.parametrize("arguments", [
    {"datastore": "x", "_account": "a"},
    {"datastore": "x", "rows": []},
    {},
    {"datastore": "x", "datastores": [{"datastore": "y"}]},
    {"datastores": []},
    {"datastores": "x"},
    {"datastores": ["x"]},
    {"datastores": [{"datastore": f"t{i}"} for i in range(201)]},
    {"datastore": "x", "owner": {"type": "org"}},
    {"datastore": "x", "owner": {"type": "platform", "id": 1}},
    {"datastore": "x", "owner": {"type": "user", "id": 3}},
    {"datastore": "x", "owner": "org"},
    {"datastore": "x", "project_id": True},
    # `"²".isdigit()` est vrai et `int("²")` lève : un refus, jamais une panne du pont.
    {"datastore": "x", "project_id": "\u00b2"},
    {"datastore": "x", "owner": {"type": "org", "id": "\u00b2"}},
])
def test_des_arguments_hors_contrat_sont_refuses(serveur, monde, arguments):
    avant = _nb_tableaux()
    reponse = _creer(serveur, monde, arguments)
    assert reponse["code"] == "invalid_call", reponse
    assert _nb_tableaux() == avant


def test_l_org_d_une_autre_org_que_le_run_est_refusee(serveur, monde):
    """Membre de B, j'y créerais d'un appel direct : sous un run de A, non."""
    avant = _nb_tableaux()
    reponse = _creer(serveur, monde, {"datastore": _nom(),
                                      "owner": {"type": "org", "id": monde["org_b"]}})
    assert reponse["code"] == "owner_outside_run_org"
    assert _nb_tableaux() == avant


@pytest.mark.parametrize("equipe", ["eq_b", None])
def test_une_equipe_hors_de_l_org_du_run_est_refusee(serveur, monde, equipe):
    ident = monde[equipe] if equipe else 999_999_999
    avant = _nb_tableaux()
    reponse = _creer(serveur, monde, {"datastore": _nom(),
                                      "owner": {"type": "group", "id": ident}})
    assert reponse["code"] == "owner_outside_run_org"
    assert _nb_tableaux() == avant


@pytest.mark.parametrize("projet", ["projet_b", None])
def test_un_projet_d_une_autre_org_est_refuse(serveur, monde, projet):
    ident = monde[projet] if projet else 999_999_999
    avant = _nb_tableaux()
    reponse = _creer(serveur, monde, {"datastores": [{"datastore": _nom()}],
                                      "project_id": ident})
    assert reponse["code"] == "project_outside_run_org"
    assert _nb_tableaux() == avant


def test_un_run_sans_org_ne_nomme_ni_org_ni_projet(serveur, monde):
    avant = _nb_tableaux()
    assert _creer(serveur, monde, {"datastore": _nom(), "owner": {
        "type": "org", "id": monde["org_a"]}}, org=None)["code"] == "owner_outside_run_org"
    assert _creer(serveur, monde, {"datastore": _nom(), "project_id": monde["projet_a"]},
                  org=None)["code"] == "project_outside_run_org"
    assert _nb_tableaux() == avant


# ── le plafond : un tableau = une écriture ───────────────────────────────────────────

def test_un_lot_compte_tableau_par_tableau_et_ne_se_joue_pas_en_partie(serveur, monde):
    from oto_mcp.recipes import pont
    compteur = pont.compteur_neuf()
    avant = _nb_tableaux()
    trop = _creer(serveur, monde, {"datastores": [{"datastore": _nom()} for _ in range(4)]},
                  max_ecritures=3, compteur=compteur)
    assert trop["code"] == "budget_exhausted" and "3 write(s) left" in trop["message"]
    assert compteur == {"writes": {}, "total": 0, "envois": 0, "stopped": "max_writes"}
    assert _nb_tableaux() == avant
    juste = _creer(serveur, monde, {"datastores": [{"datastore": _nom()} for _ in range(3)]},
                   max_ecritures=3, compteur=compteur)
    assert juste["ok"] and juste["result"]["created"] == 3
    assert compteur["writes"] == {OUTIL: 3} and compteur["total"] == 3
    assert _creer(serveur, monde, {"datastore": _nom()}, max_ecritures=3,
                  compteur=compteur)["code"] == "budget_exhausted"
    assert _nb_tableaux() == avant + 3


def test_des_appels_en_parallele_ne_passent_pas_le_plafond(serveur, monde):
    """Le pont sert des appels en parallèle : le reste se réserve sans `await` entre le
    jugement et la réservation, deux lots de 2 sur un plafond de 3 → un seul passe."""
    from oto_mcp import session_org
    from oto_mcp.recipes import pont
    compteur = pont.compteur_neuf()
    avant = _nb_tableaux()

    async def jouer():
        jeton = session_org.set_call_org(monde["org_a"])
        try:
            appeler = pont.appeleur_de_recette(
                serveur, monde["moi"], datastore=None, ecrire=True,
                ecritures=frozenset({OUTIL}), max_ecritures=3, compteur=compteur,
                org_id=monde["org_a"])
            return await asyncio.gather(*(
                appeler(OUTIL, {"datastores": [{"datastore": _nom()} for _ in range(2)]})
                for _ in range(2)))
        finally:
            session_org.reset_call_org(jeton)
    reponses = asyncio.run(jouer())
    assert sorted(bool(r.get("ok")) for r in reponses) == [False, True], reponses
    assert [r["code"] for r in reponses if not r.get("ok")] == ["budget_exhausted"]
    assert compteur["total"] == 2
    assert _nb_tableaux() == avant + 2


def test_l_outil_recoit_les_identifiants_juges_en_entiers(serveur, monde, monkeypatch):
    """`"12"` jugé 12 par le pont arrive 12 à l'outil : une seule lecture de l'id."""
    from oto_mcp.recipes import pont
    vus = []
    vrai = pont._executer

    async def espion(tool, sub, outil, arguments, **kw):
        vus.append(arguments)
        return await vrai(tool, sub, outil, arguments, **kw)
    monkeypatch.setattr(pont, "_executer", espion)
    reponse = _creer(serveur, monde, {
        "datastore": _nom(), "owner": {"type": "org", "id": f" {monde['org_a']} "},
        "project_id": str(monde["projet_a"])})
    assert reponse["ok"], reponse
    assert vus[0]["owner"] == {"type": "org", "id": monde["org_a"]}
    assert vus[0]["project_id"] == monde["projet_a"]


def test_cent_dix_tableaux_d_org_ranges_en_un_appel(serveur, monde):
    """Le cas qui a motivé le geste : 110 tableaux d'org rangés dans un projet, UN appel,
    avec `max_writes` déclaré à la hauteur du lot."""
    from oto_mcp.recipes import pont
    compteur = pont.compteur_neuf()
    noms = [_nom() for _ in range(110)]
    reponse = _creer(serveur, monde, {
        "datastores": [{"datastore": n} for n in noms],
        "owner": {"type": "org", "id": monde["org_a"]},
        "project_id": monde["projet_a"]}, max_ecritures=110, compteur=compteur)
    assert reponse["ok"], reponse
    recu = reponse["result"]
    assert (recu["created"], recu["linked"], recu["failed"]) == (110, 110, 0)
    ns = {int(r["ns_id"]) for r in recu["results"]}
    assert ns <= _lies(monde["projet_a"])
    assert compteur["total"] == 110 and compteur["stopped"] is None


# ── ce qui passe : le vrai outil, sous l'identité de qui exécute ─────────────────────

def test_un_tableau_d_org_est_cree_et_range_sous_l_identite_de_qui_execute(serveur, monde):
    noms = [_nom(), _nom()]
    reponse = _creer(serveur, monde, {
        "datastores": [{"datastore": n} for n in noms],
        "owner": {"type": "org", "id": str(monde["org_a"])},
        "project_id": monde["projet_a"]})
    assert reponse["ok"], reponse
    recu = reponse["result"]
    assert (recu["created"], recu["linked"], recu["failed"]) == (2, 2, 0)
    assert recu["project_id"] == monde["projet_a"]
    for r in recu["results"]:
        t = _tableau(r["ns_id"])
        assert (t["owner_type"], str(t["owner_id"])) == ("org", str(monde["org_a"]))
        assert r["link_status"] == "linked"
    assert {int(r["ns_id"]) for r in recu["results"]} <= _lies(monde["projet_a"])
    # Un appel ORDINAIRE de l'outil : sa ligne au journal, sous `moi`.
    assert [r["ok"] for r in _journal(monde["moi"], noms[0])] == [True]


def test_sans_owner_le_tableau_est_a_qui_execute_cree_dans_l_org_du_run(serveur, monde):
    """Org active B, run épinglé sur A : le tableau personnel naît DANS A (l'org du
    run), et se range dans un projet de A."""
    reponse = _creer(serveur, monde, {"datastore": _nom(), "project_id": monde["projet_a"]})
    assert reponse["ok"], reponse
    out = reponse["result"]
    assert out["link_status"] == "linked"
    t = _tableau(out["ns_id"])
    assert (t["owner_type"], t["owner_id"]) == ("user", monde["moi"])
    assert int(t["context_org_id"]) == monde["org_a"]
    assert int(out["ns_id"]) in _lies(monde["projet_a"])


def test_une_equipe_de_l_org_du_run(serveur, monde):
    reponse = _creer(serveur, monde, {"datastore": _nom(),
                                      "owner": {"type": "group", "id": monde["eq_a"]},
                                      "project_id": monde["projet_a"]})
    assert reponse["ok"], reponse
    t = _tableau(reponse["result"]["ns_id"])
    assert (t["owner_type"], str(t["owner_id"])) == ("group", str(monde["eq_a"]))


def test_la_garde_de_l_outil_joue_encore_apres_celle_du_pont(serveur, monde):
    """Une équipe de l'org du run dont je ne suis pas : le pont la laisse passer, l'outil
    la refuse (`not_group_member`, PR A) — rien n'est créé. Le pont rétrécit, il
    n'accorde rien. Le code NOMMÉ de l'outil arrive tel quel au code de la recette
    (`IssueCible.refus_nomme`), pas sa classe `invalid_input`."""
    avant = _nb_tableaux()
    reponse = _creer(serveur, monde, {"datastore": _nom(), "owner": {
        "type": "group", "id": monde["eq_a_sans_moi"]}})
    assert reponse["ok"] is False and reponse["code"] == "not_group_member", reponse
    assert _nb_tableaux() == avant


def test_la_reponse_est_celle_de_l_outil(serveur, monde):
    """La recette reçoit ce que l'outil rend à un appel MCP : mêmes clés, tableau seul
    comme lot."""
    from oto_mcp import session_org
    fn = asyncio.run(serveur.get_tool(OUTIL)).fn
    jeton = session_org.set_call_org(monde["org_a"])
    try:
        direct_seul = fn(datastore=_nom(), project_id=monde["projet_a"])
        direct_lot = fn(datastores=[{"datastore": _nom()}], project_id=monde["projet_a"],
                        owner={"type": "org", "id": monde["org_a"]})
    finally:
        session_org.reset_call_org(jeton)
    seul = _creer(serveur, monde, {"datastore": _nom(), "project_id": monde["projet_a"]})
    lot = _creer(serveur, monde, {"datastores": [{"datastore": _nom()}],
                                  "project_id": monde["projet_a"],
                                  "owner": {"type": "org", "id": monde["org_a"]}})
    assert seul["ok"] and lot["ok"]
    assert set(seul["result"]) == set(direct_seul)
    assert set(lot["result"]) == set(direct_lot)
    assert set(lot["result"]["results"][0]) == set(direct_lot["results"][0])


# ── l'exception est étroite ──────────────────────────────────────────────────────────

@pytest.mark.parametrize("outil,arguments", [
    ("oto_project", {"op": "link", "project_id": 1, "target_type": "tableau",
                     "target_ref": "1"}),
    ("oto_resource", {"op": "transfer"}),
    ("data_delete_datastore", {"datastore": "1"}),
    ("data_set_schema", {"datastore": "1", "schema": {}}),
    ("data_rename_datastore", {"datastore": "1", "new_name": "x"}),
])
def test_tout_autre_outil_de_plateforme_reste_refuse(serveur, monde, outil, arguments):
    """Même déclaré (`writes` ne se valide pas ainsi, mais le pont ne s'y fie pas)."""
    reponse = _creer(serveur, monde, arguments, outil=outil,
                     declarees=(OUTIL, outil, f"{outil}:{arguments.get('op')}"))
    assert reponse["code"] == "tool_not_allowed", reponse


def test_le_pont_en_lecture_ne_l_ouvre_pas(serveur, monde):
    from oto_mcp.recipes import pont
    reponse = asyncio.run(pont.appeleur_en_lecture(serveur, monde["moi"])(
        OUTIL, {"datastore": _nom()}))
    assert reponse["code"] == "tool_not_allowed"


# ── un agent hébergé : la liste d'outils de son travail ──────────────────────────────

@pytest.mark.parametrize("liste,attendu", [
    (["oto_recipe"], "tool_not_in_job"),
    (["oto_recipe", OUTIL], None),
])
def test_un_travail_heberge_doit_lister_l_outil(serveur, monde, monkeypatch, liste,
                                                attendu):
    """Sous le jeton d'un travail, `executer_cible` exige l'outil dans sa liste
    (`outils_du_travail`) — rien d'élargi pour la recette."""
    from oto_mcp import outils_du_travail, verrou_org
    monkeypatch.setattr(verrou_org, "travail_de_la_requete",
                        lambda: types.SimpleNamespace(job_id=41))
    monkeypatch.setattr(outils_du_travail.db, "charge_du_travail",
                        lambda job: {"tools": list(liste), "trigger_id": 7})
    avant = _nb_tableaux()
    reponse = _creer(serveur, monde, {"datastore": _nom()})
    if attendu is None:
        assert reponse["ok"], reponse
        assert _nb_tableaux() == avant + 1
    else:
        assert reponse["code"] == attendu
        assert _nb_tableaux() == avant


def test_un_run_sans_org_cree_encore_un_tableau_personnel(serveur, monde):
    reponse = _creer(serveur, monde, {"datastore": _nom()}, org=None)
    assert reponse["ok"], reponse
    t = _tableau(reponse["result"]["ns_id"])
    assert (t["owner_type"], t["owner_id"]) == ("user", monde["moi"])


# ── par `oto_recipe` : l'org épinglée du run arrive au pont ──────────────────────────
#
# Le vrai bac à sable n'est pas posé sur ce poste (`OTO_FUNCTIONS_SANDBOX_DIR`, Linux) :
# un faux `executer_avec_pont` joue ce que ferait le code — UN `oto.call` — par
# l'`appeler` que `code.executer` lui remet. Tout le reste est vrai : `_recipe`,
# `_epingler_org`, `code.executer`, le pont, l'outil, la base.

@pytest.fixture
def recette(serveur, monde, monkeypatch):
    from oto_mcp import access, tool_registry
    from oto_mcp.capabilities import recipes
    from oto_mcp.capabilities._types import ResolvedCtx
    from oto_mcp.functions import pont as pont_bac
    plateforme = {"oui": False}
    monkeypatch.setattr(access, "is_platform_operator", lambda sub: plateforme["oui"])
    monkeypatch.setattr(tool_registry, "bound_instance", lambda: serveur)

    async def bac(*, sources, entrypoint, appeler, sub, budget=None, requirements=(),
                  entree=None, org_id=None):
        r = await appeler(OUTIL, dict(entree["appel"]))
        resultat = ({"code": r["code"]} if r.get("ok") is False else
                    {k: r["result"][k] for k in ("created", "linked", "failed")})
        return {"ok": True, "calls": 1, "units": 0, "refused": 0, "stopped": None,
                "result": resultat}
    monkeypatch.setattr(pont_bac, "executer_avec_pont", bac)
    # Le run est épinglé sur A ; l'org ACTIVE de la personne reste B.
    ctx = ResolvedCtx(sub=monde["moi"], org_id=monde["org_a"])

    def appeler(**kw):
        kw.setdefault("scope", "user")
        return asyncio.run(recipes._recipe(ctx, recipes.RecipeInput(**kw)))
    return appeler, plateforme


def _corps_creation(**limites) -> dict:
    return {"kind": "code",
            "sources": {"r.py": "async def run(oto, params):\n    return {}\n"},
            "entrypoint": "r:run", "params": {"appel": {"required": True}},
            "writes": [OUTIL], "limits": {"max_units": 1, **limites}}


def test_par_oto_recipe_l_epreuve_ne_cree_rien_et_le_run_cree_dans_l_org_epinglee(
        recette, monde):
    appeler, plateforme = recette
    noms = [_nom() for _ in range(3)]
    appel = {"datastores": [{"datastore": n} for n in noms],
             "owner": {"type": "org", "id": monde["org_a"]},
             "project_id": monde["projet_a"]}
    avant = _nb_tableaux()
    essai = appeler(op="test", recipe=_corps_creation(), params={"appel": appel})["receipt"]
    assert essai["ok"] and essai["result"] == {"code": "write_in_test"}
    assert essai["writes"] == {} and _nb_tableaux() == avant
    slug = f"creer-{uuid.uuid4().hex[:6]}"
    appeler(op="create", slug=slug, title="t", recipe=_corps_creation(max_writes=3))
    plateforme["oui"] = True
    appeler(op="publish", slug=slug, version=1, params={"appel": appel})
    plateforme["oui"] = False
    run = appeler(op="run", slug=slug, params={"appel": appel})["receipt"]
    assert run["ok"] and run["done"], run
    assert run["result"] == {"created": 3, "linked": 3, "failed": 0}
    assert run["writes"] == {OUTIL: 3}
    assert _nb_tableaux() == avant + 3
    # L'org de la SESSION (B) ne vaut pas celle du run : refusée, rien de créé.
    hors = {**appel, "datastores": [{"datastore": _nom()}],
            "owner": {"type": "org", "id": monde["org_b"]}}
    refus = appeler(op="run", slug=slug, params={"appel": hors})["receipt"]
    assert refus["result"] == {"code": "owner_outside_run_org"}
    assert _nb_tableaux() == avant + 3


def _travail_d_agent_recette(monkeypatch, monde, *, declaree=True, famille=None):
    """La VRAIE charge d'un agent-recette (`_declencheur_recette.charge`) pour une version
    épinglée qui appelle `data_create_datastore` (déclarée ou non dans `writes`), posée
    comme travail porté par le jeton. Rend la charge."""
    from oto_mcp import outils_du_travail, verrou_org
    from oto_mcp.capabilities import _declencheur_recette as dr
    source = ("async def run(oto, params):\n"
              "    return await oto.call(\"data_create_datastore\", params['appel'])\n")
    corps = {"kind": "code", "sources": {"r.py": source},
             "writes": [OUTIL] if declaree else []}
    monkeypatch.setattr(dr.db_recipes, "get_recipe", lambda *a: {"id": 1})
    monkeypatch.setattr(dr.db_recipes, "get_version", lambda rid, v: {"body": corps})
    charge = dr.charge({"id": 7, "org_id": monde["org_a"], "label": "t",
                        "recipe": {"slug": "x", "version": 1}}, "schedule", project_id=None)
    if famille is not None:
        charge["model_family"] = famille
    monkeypatch.setattr(verrou_org, "travail_de_la_requete",
                        lambda: types.SimpleNamespace(job_id=41))
    monkeypatch.setattr(outils_du_travail.db, "charge_du_travail", lambda job: charge)
    return charge


def test_un_agent_recette_qui_declare_la_creation_cree_et_range(serveur, monde,
                                                               monkeypatch):
    """Décision du 18/12/2026 : la recette déclare et cite `data_create_datastore` → son
    travail porte la marque `link_on_create`, qui ouvre le SEUL lien de
    `data_create_datastore(project_id=…)`. `oto_project` n'entre pas dans la liste."""
    from oto_mcp import outils_du_travail
    charge = _travail_d_agent_recette(monkeypatch, monde)
    assert charge["tools"] == ["oto_recipe", OUTIL]
    assert charge[outils_du_travail.LIEN_A_LA_CREATION] is True
    reponse = _creer(serveur, monde, {"datastores": [{"datastore": _nom()}],
                                      "project_id": monde["projet_a"]})
    assert reponse["ok"], reponse
    assert reponse["result"]["linked"] == 1
    assert int(reponse["result"]["results"][0]["ns_id"]) in _lies(monde["projet_a"])
    # La marque n'ouvre rien d'autre : `oto_project` reste hors de la liste du travail…
    assert outils_du_travail.refus("oto_project") is not None
    # … et le pont refuse toujours de l'appeler directement.
    direct = _creer(serveur, monde, {"op": "link", "project_id": monde["projet_a"],
                                     "target_type": "tableau", "target_ref": "1"},
                    outil="oto_project", declarees=(OUTIL, "oto_project:link"))
    assert direct["code"] == "tool_not_allowed"


def test_une_recette_qui_ne_declare_pas_la_creation_n_a_pas_la_marque(serveur, monde,
                                                                     monkeypatch):
    from oto_mcp import outils_du_travail
    charge = _travail_d_agent_recette(monkeypatch, monde, declaree=False)
    assert outils_du_travail.LIEN_A_LA_CREATION not in charge
    avant = _nb_tableaux()
    refus = _creer(serveur, monde, {"datastores": [{"datastore": _nom()}],
                                    "project_id": monde["projet_a"]})
    assert refus["code"] == "tool_not_in_job" and "oto_project" in refus["message"]
    assert _nb_tableaux() == avant


def test_la_marque_ne_vaut_que_pour_un_travail_de_recette(serveur, monde, monkeypatch):
    """Une marque sur un travail À MODÈLE (forgée) ne lie rien : il liste `oto_project`
    lui-même. Et une charge enfilée à la main perd la marque (`charge_et_modele`)."""
    _travail_d_agent_recette(monkeypatch, monde, famille="anthropic")
    avant = _nb_tableaux()
    assert _creer(serveur, monde, {"datastores": [{"datastore": _nom()}],
                                   "project_id": monde["projet_a"]})["code"] == \
        "tool_not_in_job"
    assert _nb_tableaux() == avant


def test_une_charge_enfilee_a_la_main_perd_la_marque(monkeypatch):
    """La marque est posée par le serveur seul : `charge_et_modele` (un travail enfilé à
    la main) la retire, comme `model_family`."""
    from oto_mcp import outils_du_travail
    from oto_mcp.capabilities import runner_jobs
    from oto_mcp.capabilities._types import ResolvedCtx
    monkeypatch.setattr(runner_jobs._modele, "famille_declaree", lambda m: None)
    monkeypatch.setattr(runner_jobs._modele, "exige_modele_permis", lambda o, m: None)
    monkeypatch.setattr(runner_jobs._abonnement, "exiger_a_la_pose", lambda *a, **k: None)
    monkeypatch.setattr(runner_jobs.runner_models, "charge",
                        lambda m, *a: {"model": m, "model_family": "anthropic"})
    charge = runner_jobs.charge_et_modele(
        ResolvedCtx(sub="sub-x", org_id=1),
        runner_jobs.JobsInput(op="enqueue", kind="start", payload={
            "model": "m", "model_family": "recette",
            outils_du_travail.LIEN_A_LA_CREATION: True}))
    assert outils_du_travail.LIEN_A_LA_CREATION not in charge
    assert charge["model_family"] == "anthropic"


def test_un_continue_enfile_a_la_main_perd_la_marque_meme_en_famille_recette(monkeypatch):
    """Un `continue` reprend la famille de son run (`modele_du_run`, qui peut être
    `recette`) : la marque, elle, ne passe que par la charge du serveur — retirée ici."""
    from oto_mcp import outils_du_travail
    from oto_mcp.capabilities import runner_jobs
    from oto_mcp.capabilities._types import ResolvedCtx
    monkeypatch.setattr(runner_jobs.db, "modele_du_run",
                        lambda run_id, org_id: {"model": None, "model_family": "recette"})
    charge = runner_jobs.charge_et_modele(
        ResolvedCtx(sub="sub-x", org_id=1),
        runner_jobs.JobsInput(op="enqueue", kind="continue", run_id="r-1", payload={
            "tools": [OUTIL], outils_du_travail.LIEN_A_LA_CREATION: True}))
    assert charge["model_family"] == "recette"
    assert outils_du_travail.LIEN_A_LA_CREATION not in charge
