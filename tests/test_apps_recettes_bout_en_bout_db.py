"""Une app LANCE une recette (`start_recipe`), de bout en bout contre un PostgreSQL réel :
la recette, l'app, le tableau, les partages et le travail sont vrais — rien n'est doublé.

Ce que des doubles ne prouvent pas (`test_apps_recettes.py`) : l'accès ouvert ou prêté PAR
L'APP ne suit pas le run (il écrit hors de l'appel), la version épinglée survit à une
publication, un brouillon juge son propre manifeste, un rôle retire la recette de son
tableau."""
from __future__ import annotations

import uuid
from contextlib import contextmanager

import pytest

from _apps_standard import membre

HOTE = "https://manage.oto.cx"
SCHEMA = {"fields": [{"key": "name", "type": "text"}, {"key": "status", "type": "text"}]}
SLUG = "brouillons-test"
LANCER = dict(action="start_recipe", recipe="brouillons", params={"mois": "2026-12"})


def _corps(n: int) -> dict:
    return {"kind": "code",
            "sources": {"recipe.py": f"async def run(oto, params):\n    return {{'n': {n}}}\n"},
            "entrypoint": "recipe:run", "params": {"mois": {"required": True}},
            "limits": {"max_units": 1}, "writes": ["folk_record:create"]}


def _ctx(m, sub, channel="rest"):
    from oto_mcp.capabilities._types import ResolvedCtx
    return ResolvedCtx(sub=sub, org_id=m["org"], channel=channel)


def _app(m, sub, **kw):
    from oto_mcp.capabilities import apps as A
    return A._app(_ctx(m, sub), A.AppInput(app_id=m.get("app"), **kw))


def _partager(m, rtype, rid, sub, role):
    from oto_mcp.capabilities import resources as R
    from oto_mcp.capabilities.resources_v2 import ResourceInputV2
    R._resources(_ctx(m, m["auteur"]), ResourceInputV2(
        op="share", resource_type=rtype, resource_id=str(rid), audience="person",
        email=f"{sub}@example.test", role=role))


@contextmanager
def _ecran(sub):
    from oto_mcp import client_trace, geste
    jeton = client_trace.set_current(ip=None, user_agent=None, origin=HOTE, fetch_dest="empty")
    try:
        with geste.portee(geste.CONSOLE, sub, f"g-{uuid.uuid4().hex[:6]}"):
            yield
    finally:
        client_trace.reset(jeton)


def _consent(m, sub, **kw):
    from oto_mcp.capabilities import apps_appel as C
    with _ecran(sub):
        return C._consent(_ctx(m, sub), C.AppCallInput(app_id=m["app"], **{**LANCER, **kw}))


def _call(m, sub, **kw):
    from oto_mcp.capabilities import apps_appel as C
    with _ecran(sub):
        return C._call(_ctx(m, sub), C.AppCallInput(app_id=m["app"], **kw))


def _lancer(m, sub, **kw):
    accord = _consent(m, sub, **kw)
    # Le lecteur a vu l'écran hôte : `confirmed` vaut pour une version d'un autre.
    return _call(m, sub, consent=accord["consent"], confirmed=True, **{**LANCER, **kw})["job_id"]


def _refus(fn, *a, **kw):
    from oto_mcp.capabilities._types import AuthzDenied
    with pytest.raises(AuthzDenied) as e:
        fn(*a, **kw)
    return e.value


def _charge(job_id):
    from oto_mcp import db
    with db._connect() as conn:
        return dict(conn.execute("SELECT org_id, sub, payload, max_attempts FROM runner_jobs "
                                 "WHERE id = %s", (job_id,)).fetchone())


def _publier(m, n, par=None):
    from oto_mcp.db import recipes as R
    f = R.get_recipe("org", str(m["org"]), SLUG)
    v = R.propose_version(f["id"], expected_version=f["latest_version"], body=_corps(n),
                          note=None, proposed_by=par or m["auteur"])
    R.decide_version(f["id"], v, status="publiee", decided_by=par or m["auteur"], test_report=None)
    return v


@pytest.fixture
def monde(live, monkeypatch):
    """Org O : `auteur` (admin) possède l'app et le tableau ; `lecteur`, simple membre,
    clique dans l'app et n'a AUCUN partage du tableau."""
    from oto_mcp import db, org_store
    from oto_mcp.capabilities import resources as RS
    from oto_mcp.datastore.core import make_store
    from oto_mcp.db import recipes as R
    monkeypatch.setattr(RS.email, "send_resource_shared_email", lambda to, **kw: True)
    monkeypatch.delenv("OTO_APPS_ACT_AS_DEFAULT", raising=False)
    monkeypatch.setenv("OTO_APPS_RECIPES", "all")
    u = uuid.uuid4().hex[:8]
    auteur, lecteur = f"auteur_{u}", f"lecteur_{u}"
    for s in (auteur, lecteur):
        db.upsert_user(s, email=f"{s}@example.test")
    org = org_store.create_org(f"o_{u}", created_by=auteur)
    org_store.add_org_member(org, auteur, "org_admin")
    org_store.add_org_member(org, lecteur, "org_member")
    ns = db.create_datastore("user", auteur, f"factures_{u}", context_org_id=org)
    make_store(auteur).set_schema(str(ns), SCHEMA)
    f = R.create_recipe(owner_type="org", owner_id=str(org), slug=SLUG, title="Brouillons",
                        description="", created_by=auteur, body=_corps(1), note=None)
    R.decide_version(f["id"], 1, status="publiee", decided_by=auteur, test_report=None)
    # Un worker `recette` sonde la file : la famille est servie.
    db.claim_next_job(None, "w-recette", lease_seconds=60, depot="recette", famille_seule=True)
    m = {"auteur": auteur, "lecteur": lecteur, "org": org, "ns": ns}
    m["manifest"] = {
        "tables": {"factures": {"table": str(ns), "fields": ["name", "status"],
                                "set": {"status": ["won"]}, "add": ["name"]}},
        "recipes": {"brouillons": {"slug": SLUG, "params": ["mois"], "table": "factures"}},
        # Au standard (`_apps_standard`) : le défaut lit, `member` garde tout et nomme la
        # recette, qui écrit chez un tiers.
        "roles": {"member": {"recipes": ["brouillons"]},
                  "viewer": {"tables": {"factures": {"set": {}, "add": []}}, "recipes": []},
                  "externe": {"tables": {}}},
        "default_role": "viewer"}
    cree = _app(m, auteur, op="create", title=f"ERP {u}", manifest=m["manifest"], html="<p>v1</p>")
    m["app"] = int(cree["app"]["id"])
    _partager(m, "app", m["app"], lecteur, "contributor")
    membre(lambda **k: _app(m, auteur, **k), "user", lecteur)
    return m


def test_lance_au_nom_du_lecteur_puis_sert_son_recu(monde):
    import json

    from oto_mcp import db
    m = monde
    _partager(m, "datastore_namespace", m["ns"], m["lecteur"], "editor")
    accord = _consent(m, m["lecteur"])
    assert accord["summary"]["target"]["version"] == 1
    assert accord["summary"]["content"]["writes"] == ["folk_record:create"]
    assert accord["confirm"] is True
    assert m["auteur"] in accord["summary"]["target"]["published_by"]
    assert _refus(_call, m, m["lecteur"], consent=accord["consent"], **LANCER).code \
        == "confirmation_required"
    job = _lancer(m, m["lecteur"])
    j = _charge(job)
    assert (j["org_id"], j["sub"], j["max_attempts"]) == (m["org"], m["lecteur"], 1)
    assert j["payload"]["recipe"] == {"slug": SLUG, "version": 1, "scope": "org",
                                      "params": {"mois": "2026-12"}, "datastore": m["ns"]}
    # Un seul lancement en vol, refusé avant tout jeton.
    assert _refus(_consent, m, m["lecteur"]).code == "run_already_queued"
    assert _call(m, m["lecteur"], action="run_result", job_id=job)["run"]["result"] is None
    with db._connect() as conn:
        conn.execute("UPDATE runner_jobs SET status = 'done', result = %s::jsonb WHERE id = %s",
                     (json.dumps({"outcome": "done", "recipe_receipt": {
                         "ok": True, "result": {"n": 1}, "writes": {"folk_record:create": 2}}}), job))
    run = _call(m, m["lecteur"], action="run_result", job_id=job)["run"]
    assert run["result"] == {"outcome": "done", "ok": True, "result": {"n": 1}, "writes": 2}
    assert _refus(_call, m, m["auteur"], action="run_result", job_id=job).code == "unknown_run"


def test_deux_accords_donnes_d_avance_ne_lancent_qu_un_run(monde, monkeypatch):
    m = monde
    _partager(m, "datastore_namespace", m["ns"], m["lecteur"], "editor")
    a, b = (_consent(m, m["lecteur"])["consent"] for _ in range(2))
    from oto_mcp import db
    # Les deux appels jugés avant l'enfilage de l'un.
    monkeypatch.setattr(db.apps, "recipe_jobs_in_flight", lambda *k: 0)
    job = _call(m, m["lecteur"], consent=a, confirmed=True, **LANCER)["job_id"]
    assert _refus(_call, m, m["lecteur"], consent=b, confirmed=True,
                  **LANCER).code == "run_already_queued"
    with db._connect() as conn:
        lies = conn.execute("SELECT job_id FROM app_consents WHERE app_id = %s AND "
                            "job_id IS NOT NULL", (m["app"],)).fetchall()
    assert [r["job_id"] for r in lies] == [job]


def test_le_tableau_tenu_par_l_app_seule_ne_suffit_pas(monde):
    """`grant_through_app` écrit par les gestes de l'app ; le run, lui, écrit hors de
    l'appel : refusé AVANT de brûler un jeton, jamais un travail voué à l'échec."""
    m = monde
    _app(m, m["auteur"], op="grant_through_app", principal_type="user", principal_id=m["lecteur"])
    corps = dict(action="add_row", table="factures", values={"name": "Acme"})
    accord = _consent(m, m["lecteur"], recipe=None, params=None, **corps)
    assert _call(m, m["lecteur"], consent=accord["consent"], confirmed=True, **corps)["row"]
    assert _refus(_consent, m, m["lecteur"]).code == "datastore_not_found"
    _partager(m, "datastore_namespace", m["ns"], m["lecteur"], "viewer")
    assert _refus(_consent, m, m["lecteur"]).code == "datastore_read_only"
    _partager(m, "datastore_namespace", m["ns"], m["lecteur"], "editor")
    assert _lancer(m, m["lecteur"])


def test_le_tableau_prete_par_act_as_ne_suffit_pas(monde):
    from oto_mcp import db
    m = monde
    db.apps.poser_apps_act_as(m["org"], True)
    rev = _app(m, m["auteur"], op="get")["app"]["rev"]
    _app(m, m["auteur"], op="act_as", enabled=True, expected_rev=rev)
    assert "rows" in _call(m, m["lecteur"], action="read_rows", table="factures")
    assert _refus(_consent, m, m["lecteur"]).code == "datastore_not_found"


def test_une_version_publiee_plus_tard_ne_tourne_pas(monde):
    m = monde
    _partager(m, "datastore_namespace", m["ns"], m["lecteur"], "editor")
    assert _publier(m, 2) == 2
    assert _charge(_lancer(m, m["lecteur"]))["payload"]["recipe"]["version"] == 1


def test_un_accord_vaut_pour_la_version_montree(monde):
    """L'app est réécrite entre l'accord et l'appel : la recette épinglée n'est plus celle
    du résumé, l'accord ne vaut plus et rien ne part."""
    from oto_mcp import db
    m = monde
    _partager(m, "datastore_namespace", m["ns"], m["lecteur"], "editor")
    accord = _consent(m, m["lecteur"])
    assert accord["summary"]["target"]["version"] == 1
    assert _publier(m, 2) == 2
    rev = _app(m, m["auteur"], op="get")["app"]["rev"]
    _app(m, m["auteur"], op="update", expected_rev=rev, manifest=m["manifest"])
    assert _refus(_call, m, m["lecteur"], consent=accord["consent"], confirmed=True,
                  **LANCER).code == "consent_invalid"
    assert db.apps.recipe_jobs_in_flight(m["org"], m["app"], "brouillons", m["lecteur"]) == 0
    assert _charge(_lancer(m, m["lecteur"]))["payload"]["recipe"]["version"] == 2


def test_la_version_d_un_membre_attend_un_administrateur(monde):
    """Épinglée par l'app, elle ne tourne que pour qui l'a publiée ; publiée par un
    administrateur, le même numéro s'ouvre à tous sans réécrire l'app."""
    from oto_mcp import db, org_store
    from oto_mcp.db import recipes as R
    m = monde
    _partager(m, "datastore_namespace", m["ns"], m["lecteur"], "editor")
    collegue = f"col_{uuid.uuid4().hex[:8]}"
    db.upsert_user(collegue, email=f"{collegue}@example.test")
    org_store.add_org_member(m["org"], collegue, "org_member")
    assert _publier(m, 2, par=collegue) == 2
    rev = _app(m, m["auteur"], op="get")["app"]["rev"]
    ecrite = _app(m, m["auteur"], op="update", expected_rev=rev, manifest=m["manifest"])
    assert any(f"{collegue}@example.test" in w for w in ecrite["warnings"])
    assert any(f"{collegue}@example.test" in w for w in _app(
        m, m["auteur"], op="validate", manifest=m["manifest"])["warnings"])
    assert _refus(_consent, m, m["lecteur"]).code == "recipe_version_not_approved"
    f = R.get_recipe("org", str(m["org"]), SLUG)
    R.decide_version(f["id"], 2, status="publiee", decided_by=m["auteur"], test_report=None)
    assert _charge(_lancer(m, m["lecteur"]))["payload"]["recipe"]["version"] == 2


def test_une_version_jamais_publiee_ne_se_declare_pas(monde):
    from oto_mcp.db import recipes as R
    m = monde
    f = R.get_recipe("org", str(m["org"]), SLUG)
    R.propose_version(f["id"], expected_version=1, body=_corps(2), note=None,
                      proposed_by=m["auteur"])
    rev = _app(m, m["auteur"], op="get")["app"]["rev"]
    recettes = {"brouillons": {**m["manifest"]["recipes"]["brouillons"], "version": 2}}
    e = _refus(_app, m, m["auteur"], op="update", expected_rev=rev,
               manifest={**m["manifest"], "recipes": recettes})
    assert "recipes.brouillons" in e.message


def test_un_brouillon_juge_son_propre_manifeste(monde):
    """Le brouillon épingle v2 : l'essai lance v2, l'app publiée v1 — et le jeton de l'un
    ne se brûle pas sur l'autre."""
    m = monde
    assert _publier(m, 2) == 2
    _app(m, m["auteur"], op="set_drafts", enabled=True)
    rev = _app(m, m["auteur"], op="get")["app"]["rev"]
    recettes = {"brouillons": {**m["manifest"]["recipes"]["brouillons"], "version": 2}}
    out = _app(m, m["auteur"], op="update", expected_rev=rev,
               manifest={**m["manifest"], "recipes": recettes})
    assert out["target"] == "draft"
    essai = _consent(m, m["auteur"], draft=True)
    assert essai["summary"]["target"]["version"] == 2
    assert _consent(m, m["auteur"])["summary"]["target"]["version"] == 1
    assert _refus(_call, m, m["auteur"], consent=essai["consent"], confirmed=True,
                  **LANCER).code == "consent_invalid"
    job = _call(m, m["auteur"], consent=essai["consent"], draft=True, confirmed=True,
                **LANCER)["job_id"]
    assert _charge(job)["payload"]["recipe"]["version"] == 2


def test_le_role_retire_la_recette(monde):
    """`viewer` la retire par sa liste, `externe` en n'ouvrant pas son tableau : ni
    servie dans le manifeste ouvert, ni lançable — droits sur le tableau ou non."""
    m = monde
    _partager(m, "datastore_namespace", m["ns"], m["lecteur"], "editor")
    for role in ("viewer", "externe"):
        _app(m, m["auteur"], op="set_role", principal_type="user", principal_id=m["lecteur"],
             role=role)
        assert "recipes" not in _app(m, m["lecteur"], op="get")["app"]["manifest"]
        assert _refus(_consent, m, m["lecteur"]).code == "undeclared_recipe"


def test_un_role_qui_lit_ne_lance_que_ce_qu_il_nomme(monde):
    m = monde
    _partager(m, "datastore_namespace", m["ns"], m["lecteur"], "editor")
    _app(m, m["auteur"], op="set_role", principal_type="user", principal_id=m["lecteur"],
         role="viewer")

    def role_viewer(**cles):
        rev = _app(m, m["auteur"], op="get")["app"]["rev"]
        roles = {**m["manifest"]["roles"],
                 "viewer": {"tables": {"factures": {"set": {}, "add": []}}, **cles}}
        _app(m, m["auteur"], op="update", expected_rev=rev,
             manifest={**m["manifest"], "roles": roles})

    role_viewer()
    assert "recipes" not in _app(m, m["lecteur"], op="get")["app"]["manifest"]
    assert _refus(_consent, m, m["lecteur"]).code == "undeclared_recipe"
    role_viewer(recipes=["brouillons"])
    assert "brouillons" in _app(m, m["lecteur"], op="get")["app"]["manifest"]["recipes"]
    assert _lancer(m, m["lecteur"])


def test_un_role_ne_recoit_une_recette_qui_ecrit_dehors_que_nommee(monde):
    m = monde
    _partager(m, "datastore_namespace", m["ns"], m["lecteur"], "editor")
    assert "brouillons" in _app(m, m["lecteur"], op="get")["app"]["manifest"]["recipes"]
    rev = _app(m, m["auteur"], op="get")["app"]["rev"]
    ecrite = _app(m, m["auteur"], op="update", expected_rev=rev, manifest={
        **m["manifest"], "roles": {**m["manifest"]["roles"], "member": {}}})
    assert any("writes outside the app" in w and "`member`" in w for w in ecrite["warnings"])
    assert "recipes" not in _app(m, m["lecteur"], op="get")["app"]["manifest"]
    assert "brouillons" in _app(m, m["auteur"], op="get")["app"]["manifest"]["recipes"]
    assert _refus(_consent, m, m["lecteur"]).code == "recipe_not_open_to_role"


def test_ferme_les_recettes_manquent_au_lecteur_et_l_app_s_ecrit(monde, monkeypatch):
    m = monde
    _partager(m, "datastore_namespace", m["ns"], m["lecteur"], "editor")
    accord = _consent(m, m["lecteur"])

    def recettes(sub, **kw):
        return _app(m, sub, op="get", **kw)["app"]["manifest"].get("recipes")
    for valeur in (str(m["org"] + 1), None):
        (monkeypatch.setenv("OTO_APPS_RECIPES", valeur) if valeur
         else monkeypatch.delenv("OTO_APPS_RECIPES"))
        assert recettes(m["lecteur"]) is None
        assert recettes(m["auteur"], as_role="member") is None
        assert _refus(_consent, m, m["lecteur"]).code == "app_recipes_closed"
        assert _refus(_call, m, m["lecteur"], consent=accord["consent"], confirmed=True,
                      **LANCER).code == "app_recipes_closed"
    # L'éditeur garde sa déclaration ; l'écriture passe, avec un avertissement.
    vu = _app(m, m["auteur"], op="get")["app"]
    assert "brouillons" in vu["manifest"]["recipes"]
    ecrite = _app(m, m["auteur"], op="update", expected_rev=vu["rev"], manifest=vu["manifest"])
    assert any("OTO_APPS_RECIPES" in w for w in ecrite["warnings"])
    # Rouverte à cette organisation : le jeton n'avait pas été brûlé.
    monkeypatch.setenv("OTO_APPS_RECIPES", f"999999,{m['org']}")
    assert "brouillons" in recettes(m["lecteur"])
    assert _call(m, m["lecteur"], consent=accord["consent"], confirmed=True, **LANCER)["job_id"]


def test_qui_a_quitte_l_org_ne_lance_plus(monde):
    from oto_mcp import org_store
    m = monde
    _partager(m, "datastore_namespace", m["ns"], m["lecteur"], "editor")
    org_store.remove_org_member(m["org"], m["lecteur"])
    assert _refus(_consent, m, m["lecteur"]).code == "recipe_members_only"
