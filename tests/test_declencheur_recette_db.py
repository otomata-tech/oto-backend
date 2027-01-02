"""Un AGENT-RECETTE : un déclencheur qui joue une recette publiée, sans modèle.

Prouvé sur vraie base : la pose épingle la version, les champs d'agent sont refusés,
l'horloge / le webhook / `run_now` enfilent la MÊME charge de famille `recette`, seul
un worker `provider="recette"` la réserve (sans clé de modèle), une recette devenue
indisponible saute l'occurrence avec son motif, et la face REST ne sert au jeton
délégué que le run épinglé de son travail. `X-Oto-Run` lie la requête REST au run.
"""
from __future__ import annotations

import dataclasses
import json
import os
import uuid

import pytest

from oto_mcp.capabilities import runner_jobs as RJ
from oto_mcp.capabilities import runner_triggers as RT
from oto_mcp.capabilities._types import AuthzDenied, ResolvedCtx

ORG = 9733
A = "sub-recette-a"
SLUG = "veille-test"
SLUG_EVT = "veille-evenement"
SLUG_EVT_REQUIS = "veille-evenement-requis"
CORPS = {"kind": "code",
         "sources": {"recipe.py": "async def run(oto, params):\n"
                                  "    await oto.call(\"fr_search\", {\"q\": params[\"q\"]})\n"
                                  "    return {\"n\": 0}\n"},
         "entrypoint": "recipe:run", "params": {"q": {"required": True}},
         "limits": {"max_units": 1}}


@pytest.fixture(scope="module")
def live(pg_dsn):
    psycopg = pytest.importorskip("psycopg")
    from oto_mcp.db import _conn as dbconn

    name = "oto_recette_agent_" + uuid.uuid4().hex[:8]
    root = psycopg.connect(pg_dsn, autocommit=True)
    root.execute(f'CREATE DATABASE "{name}"')
    dsn = pg_dsn.rsplit("/", 1)[0] + "/" + name
    avant_url, avant_pool = os.environ.get("DATABASE_URL"), dbconn._pool
    avant_key = os.environ.get("OTO_MCP_MASTER_KEY")
    os.environ["DATABASE_URL"] = dsn
    os.environ["OTO_MCP_MASTER_KEY"] = "5" * 64
    dbconn._pool = None
    try:
        from oto_mcp.db import init_db
        init_db()
        _poser_la_recette()
        yield
    finally:
        if dbconn._pool is not None:
            dbconn._pool.close()
        dbconn._pool = avant_pool
        for cle, valeur in (("DATABASE_URL", avant_url),
                            ("OTO_MCP_MASTER_KEY", avant_key)):
            if valeur is None:
                os.environ.pop(cle, None)
            else:
                os.environ[cle] = valeur
        root.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        root.close()


def _poser_la_recette():
    from oto_mcp.db import recipes as dbr
    f = dbr.create_recipe(owner_type="org", owner_id=str(ORG), slug=SLUG, title="Veille",
                          description="", created_by=A, body=CORPS, note=None)
    dbr.decide_version(f["id"], 1, status="publiee", decided_by=A, test_report=None)
    for slug, params in ((SLUG_EVT, {"q": {"required": True}, "event": {}}),
                         (SLUG_EVT_REQUIS, {"event": {"required": True}})):
        f = dbr.create_recipe(owner_type="org", owner_id=str(ORG), slug=slug, title=slug,
                              description="", created_by=A,
                              body={**CORPS, "params": params}, note=None)
        dbr.decide_version(f["id"], 1, status="publiee", decided_by=A, test_report=None)
    dbr.create_recipe(owner_type="org", owner_id=str(ORG), slug="brouillon",
                      title="Brouillon", description="", created_by=A, body=CORPS,
                      note=None)


def _worker_recette_vivant():
    """Un worker `recette` sonde la file : sa présence rend la famille servie."""
    from oto_mcp import db
    db.claim_next_job(None, "w-recette", lease_seconds=60, depot="recette",
                      famille_seule=True)


def _ctx():
    return ResolvedCtx(sub=A, org_id=ORG)


def _vider():
    from oto_mcp import db
    with db._connect() as conn:
        conn.execute("DELETE FROM runner_jobs WHERE org_id = %s", (ORG,))


def _creer(**kw):
    _worker_recette_vivant()
    base = dict(op="create", recipe={"slug": SLUG, "params": {"q": "x"}},
                cron="0 7 * * *", private=True)
    base.update(kw)
    return RT._triggers_sync(_ctx(), RT.TriggerInput(**base))["trigger"]


def test_la_pose_epingle_la_version_et_ne_porte_ni_modele_ni_procedure(live):
    from oto_mcp import db
    t = _creer()
    assert t["recipe"] == {"slug": SLUG, "version": 1, "params": {"q": "x"},
                           "datastore": None}
    assert t["procedure"] is None and t["model"] is None
    assert t["recipe_title"] == "Veille" and t["recipe_latest_version"] == 1
    # L'ancien code lit une ligne SANS modèle (il saute l'occurrence) : jamais NULL ici.
    with db._connect() as conn:
        brut = conn.execute("SELECT procedure, tools, model FROM runner_triggers "
                            "WHERE id = %s", (t["id"],)).fetchone()
    assert brut["procedure"] == "" and brut["tools"] == [] and brut["model"] is None


def test_une_version_publiee_plus_tard_ne_change_pas_l_epingle(live):
    from oto_mcp.db import recipes as dbr
    t = _creer()
    f = dbr.get_recipe("org", str(ORG), SLUG)
    n = dbr.propose_version(f["id"], expected_version=f["latest_version"], body=CORPS,
                            note=None, proposed_by=A)
    dbr.decide_version(f["id"], n, status="publiee", decided_by=A, test_report=None)
    lu = RT._triggers_sync(_ctx(), RT.TriggerInput(op="get", trigger_id=t["id"]))["trigger"]
    assert lu["recipe"]["version"] == 1 and lu["recipe_latest_version"] == n
    # Re-épingler est explicite.
    maj = RT._triggers_sync(_ctx(), RT.TriggerInput(
        op="update", trigger_id=t["id"], recipe={"slug": SLUG, "version": n}))["trigger"]
    assert maj["recipe"]["version"] == n and maj["recipe"]["params"] == {"q": "x"}


@pytest.mark.parametrize("champ,valeur", [("model", "claude-haiku-4-5"),
                                          ("procedure", "p"), ("input", "go"),
                                          ("tools", ["fr_search"])])
def test_un_champ_d_agent_est_refuse_en_le_nommant(live, champ, valeur):
    with pytest.raises(AuthzDenied) as e:
        _creer(**{champ: valeur})
    assert e.value.code == "recipe_trigger_field" and champ in e.value.message


@pytest.mark.parametrize("recette,code", [
    ({"slug": "inconnue"}, "unknown_recipe"),
    ({"slug": "brouillon", "params": {"q": "x"}}, "recipe_not_published"),
    ({"slug": SLUG}, "recipe_missing_params"),
    ({"slug": SLUG, "version": 42, "params": {"q": "x"}}, "recipe_version_unknown"),
])
def test_une_recette_qui_ne_tourne_pas_est_refusee_a_la_pose(live, recette, code):
    with pytest.raises(AuthzDenied) as e:
        _creer(recipe=recette)
    assert e.value.code == code


def test_un_agent_a_modele_ne_devient_pas_un_agent_recette(live):
    from oto_mcp import db
    agent = db.create_trigger(ORG, A, procedure="p", tz="Europe/Paris", tools=["x"],
                              cron="0 7 * * *", model="claude-haiku-4-5")
    with pytest.raises(AuthzDenied) as e:
        RT._triggers_sync(_ctx(), RT.TriggerInput(
            op="update", trigger_id=agent["id"], recipe={"slug": SLUG}))
    assert e.value.code == "recipe_immutable"


def _travaux(trigger_id):
    from oto_mcp import db
    with db._connect() as conn:
        return [dict(r) for r in conn.execute(
            "SELECT id, payload, sub FROM runner_jobs WHERE org_id = %s "
            "AND payload->>'trigger_id' = %s ORDER BY id", (ORG, str(trigger_id)))]


def _rendre_du(trigger_id):
    from oto_mcp import db
    with db._connect() as conn:
        conn.execute("UPDATE runner_triggers SET next_due = NOW() - INTERVAL '1 minute' "
                     "WHERE id = %s", (trigger_id,))


def test_l_horloge_enfile_une_charge_recette_sans_modele(live):
    from oto_mcp import runner_tick
    _vider()
    t = _creer()
    _rendre_du(t["id"])
    runner_tick._tick()
    (job,) = _travaux(t["id"])
    p = job["payload"]
    assert p["model_family"] == "recette" and job["sub"] == A
    assert p["recipe"] == {"slug": SLUG, "version": t["recipe"]["version"],
                           "scope": "org", "params": {"q": "x"}}
    assert p["tools"] == ["oto_recipe", "fr_search"]
    assert not ({"procedure", "input", "model"} & set(p))


def test_une_recette_devenue_indisponible_saute_l_occurrence_avec_son_motif(live):
    from oto_mcp import db, runner_tick
    _vider()
    t = _creer()
    db.update_trigger(t["id"], ORG, {"recipe": {**t["recipe"], "version": 99}})
    _rendre_du(t["id"])
    runner_tick._tick()
    assert _travaux(t["id"]) == []
    with db._connect() as conn:
        issue = conn.execute("SELECT outcome, reason FROM runner_hook_deliveries WHERE "
                             "trigger_id = %s ORDER BY id DESC LIMIT 1",
                             (t["id"],)).fetchone()
    assert issue["outcome"] == db.REFUSE_RECIPE_UNAVAILABLE
    # Le motif, pour le propriétaire (revue #2018, point 3).
    assert issue["reason"].startswith("recipe_version_unknown: ")


def test_run_now_enfile_la_meme_charge_sous_le_proprietaire(live):
    _vider()
    t = _creer()
    rep = RT._triggers_sync(_ctx(), RT.TriggerInput(op="run_now", trigger_id=t["id"]))
    (job,) = _travaux(t["id"])
    assert rep["job"]["id"] == job["id"] and job["payload"]["model_family"] == "recette"
    assert (job["sub"], job["payload"]["_lance_par"]) == (t["sub"], A)
    with pytest.raises(AuthzDenied) as e:
        RT._triggers_sync(_ctx(), RT.TriggerInput(op="run_now", trigger_id=t["id"]))
    assert e.value.code == "run_already_queued"


def test_un_travail_de_recette_n_a_qu_une_tentative(live):
    """Jamais rejoué : un échec ne repart pas en file (sinon le refus du worker
    `recipe_job_not_replayed` écrasait la vraie cause dans `last_error`)."""
    from oto_mcp import db
    _vider()
    t = _creer()
    RT._triggers_sync(_ctx(), RT.TriggerInput(op="run_now", trigger_id=t["id"]))
    (job,) = _travaux(t["id"])
    with db._connect() as conn:
        n = conn.execute("SELECT max_attempts FROM runner_jobs WHERE id = %s",
                         (job["id"],)).fetchone()["max_attempts"]
    assert n == 1


def test_le_webhook_enfile_la_charge_recette_marquee_hook(live):
    from oto_mcp import db, runner_hook
    _vider()
    t = _creer(kind="webhook", cron=None)
    runner_hook.enfiler(db.get_trigger(t["id"], ORG), None, "test")
    (job,) = _travaux(t["id"])
    assert job["payload"]["hook"] is True
    assert job["payload"]["recipe"]["slug"] == SLUG


def test_le_corps_transmis_exige_une_recette_qui_declare_event(live):
    """`payload_mode` inline|fields passe le corps sous `params.event` : une recette qui
    déclare des params sans `event` refuserait chaque livraison — refusé à la pose."""
    with pytest.raises(AuthzDenied) as e:
        _creer(kind="webhook", cron=None, payload_mode="inline")
    assert e.value.code == "recipe_event_param_missing"


@pytest.mark.parametrize("recette, code", [
    # Requis : la pose le refuse déjà (aucun corps à la pose ni à `run_now`).
    ({"slug": SLUG_EVT_REQUIS}, "recipe_missing_params"),
    ({"slug": SLUG_EVT, "params": {"q": "x", "event": {"forge": 1}}},
     "recipe_event_param_pinned"),
])
def test_event_ni_requis_ni_epingle(live, recette, code):
    with pytest.raises(AuthzDenied) as e:
        _creer(kind="webhook", cron=None, payload_mode="inline", recipe=recette)
    assert e.value.code == code


def test_le_webhook_passe_le_corps_sous_params_event_sans_toucher_l_epingle(live):
    from oto_mcp import db, runner_hook
    _vider()
    t = _creer(kind="webhook", cron=None, payload_mode="inline",
               recipe={"slug": SLUG_EVT, "params": {"q": "x"}})
    # Le corps d'un tiers qui tente de réécrire un paramètre épinglé : il reste
    # DANS `event`, jamais étalé sur `q`.
    corps = {"q": "forge", "lead": {"id": 42}}
    runner_hook.enfiler(db.get_trigger(t["id"], ORG), None, "test", corps=corps)
    (job,) = _travaux(t["id"])
    assert job["payload"]["recipe"]["params"] == {"q": "x", "event": corps}


def test_le_mode_fields_ne_passe_que_les_chemins_nommes(live):
    from oto_mcp import db, runner_hook
    _vider()
    t = _creer(kind="webhook", cron=None, payload_mode="fields",
               payload_fields={"lead_id": "lead.id", "absent": "x.y"},
               recipe={"slug": SLUG_EVT, "params": {"q": "x"}})
    runner_hook.enfiler(db.get_trigger(t["id"], ORG), None, "test",
                        corps={"lead": {"id": 42}, "secret_data": "non"})
    (job,) = _travaux(t["id"])
    assert job["payload"]["recipe"]["params"]["event"] == {"lead_id": "42"}


def test_ignore_par_defaut_ne_passe_rien(live):
    from oto_mcp import db, runner_hook
    _vider()
    t = _creer(kind="webhook", cron=None, recipe={"slug": SLUG_EVT, "params": {"q": "x"}})
    runner_hook.enfiler(db.get_trigger(t["id"], ORG), None, "test", corps={"a": 1})
    (job,) = _travaux(t["id"])
    assert job["payload"]["recipe"]["params"] == {"q": "x"}


def test_poser_le_mode_en_retouche_se_juge_sur_la_recette_epinglee(live):
    t = _creer(kind="webhook", cron=None)
    with pytest.raises(AuthzDenied) as e:
        RT._triggers_sync(_ctx(), RT.TriggerInput(op="update", trigger_id=t["id"],
                                                  payload_mode="inline"))
    assert e.value.code == "recipe_event_param_missing"
    # Re-épinglée sur une recette qui déclare `event`, dans le même geste : accepté.
    out = RT._triggers_sync(_ctx(), RT.TriggerInput(
        op="update", trigger_id=t["id"], payload_mode="inline",
        recipe={"slug": SLUG_EVT, "params": {"q": "x"}}))["trigger"]
    assert out["payload_mode"] == "inline"


def test_le_jeton_delegue_rejoue_le_corps_du_travail_et_rien_d_autre(live):
    from oto_mcp import db, runner_hook
    from oto_mcp.capabilities import recipes as cap
    _vider()
    t = _creer(kind="webhook", cron=None, payload_mode="inline",
               recipe={"slug": SLUG_EVT, "params": {"q": "x"}})
    runner_hook.enfiler(db.get_trigger(t["id"], ORG), None, "test", corps={"a": 1})
    (job,) = _travaux(t["id"])
    bon = cap.RecipeInput(op="run", slug=SLUG_EVT, scope="org",
                          version=t["recipe"]["version"],
                          params={"q": "x", "event": {"a": 1}})
    cap._exiger_la_recette_du_travail(bon, job["id"])
    with pytest.raises(AuthzDenied) as e:
        cap._exiger_la_recette_du_travail(
            bon.model_copy(update={"params": {"q": "x", "event": {"a": 2}}}), job["id"])
    assert e.value.code == "delegation_recipe_mismatch"


# ── La réservation ────────────────────────────────────────────────────────────

def _delegue_factice(monkeypatch):
    # Hors sujet ici : l'émission du jeton (comptes, appartenances).
    monkeypatch.setattr(RJ, "_delegue",
                        lambda job, bail, claimant: {**job, "delegated_token": "otd_x"})


def test_seul_le_worker_recette_reserve_un_travail_recette_sans_cle(live, monkeypatch):
    _vider()
    _delegue_factice(monkeypatch)
    t = _creer()
    RT._triggers_sync(_ctx(), RT.TriggerInput(op="run_now", trigger_id=t["id"]))
    autre = ResolvedCtx(sub="w-anthropic", org_id=None, platform_worker=True)
    assert RJ._jobs(autre, RJ.JobsInput(op="claim", provider="anthropic",
                                         org_ids=[ORG])) == {"job": None}
    assert RJ._jobs(autre, RJ.JobsInput(op="claim", org_ids=[ORG])) == {"job": None}
    worker = ResolvedCtx(sub="w-recette", org_id=None, platform_worker=True)
    pris = RJ._jobs(worker, RJ.JobsInput(op="claim", provider="recette",
                                          org_ids=[ORG], lease_seconds=900))["job"]
    assert pris["payload"]["recipe"]["slug"] == SLUG
    assert pris["delegated_token"] == "otd_x"
    assert not pris.get("model_key") and not pris.get("delegation_refusee")


def test_le_worker_recette_ne_prend_pas_un_travail_sans_famille(live, monkeypatch):
    from oto_mcp import db
    _vider()
    _delegue_factice(monkeypatch)
    db.enqueue_job(ORG, "start", payload={"input": "go", "tools": []}, sub=A)
    worker = ResolvedCtx(sub="w-recette", org_id=None, platform_worker=True)
    assert RJ._jobs(worker, RJ.JobsInput(op="claim", provider="recette",
                                          org_ids=[ORG])) == {"job": None}
    _vider()


def test_un_membre_ne_reserve_pas_en_worker_recette(live):
    with pytest.raises(AuthzDenied) as e:
        RJ._jobs(_ctx(), RJ.JobsInput(op="claim", provider="recette"))
    assert e.value.code == "recipe_worker_platform_only"


# ── La face REST sous jeton délégué ───────────────────────────────────────────

def test_le_jeton_delegue_ne_joue_que_la_recette_epinglee_de_son_travail(live):
    from oto_mcp.api import base as api_base
    from oto_mcp.capabilities import recipes as cap
    assert ("POST", "/api/me/recipes") in api_base.ROUTES_DE_LA_DELEGATION
    _vider()
    t = _creer()
    RT._triggers_sync(_ctx(), RT.TriggerInput(op="run_now", trigger_id=t["id"]))
    (job,) = _travaux(t["id"])
    bon = cap.RecipeInput(op="run", slug=SLUG, scope="org",
                          version=t["recipe"]["version"], params={"q": "x"})
    cap._exiger_la_recette_du_travail(bon, job["id"])
    for autre in (bon.model_copy(update={"slug": "brouillon"}),
                  bon.model_copy(update={"version": 77}),
                  bon.model_copy(update={"params": {"q": "y"}}),
                  bon.model_copy(update={"datastore": 12}),
                  bon.model_copy(update={"op": "get"})):
        with pytest.raises(AuthzDenied) as e:
            cap._exiger_la_recette_du_travail(autre, job["id"])
        assert e.value.code == "delegation_recipe_mismatch"


def test_un_jeton_delegue_sans_travail_est_refuse():
    """La garde se ferme sur le genre du jeton : un jeton délégué qui ne nomme aucun
    travail ne passe pas sur `POST /api/me/recipes`."""
    import asyncio

    from oto_mcp import garde_admin, verrou_org
    from oto_mcp.capabilities import recipes as cap
    from oto_mcp.capabilities._types import ResolvedCtx
    jeton = garde_admin.poser(garde_admin.Porteur(garde_admin.DELEGATION, "u_delegue"))
    try:
        assert verrou_org.travail_de_la_requete() is None
        with pytest.raises(AuthzDenied) as e:
            asyncio.run(cap._recipe(ResolvedCtx(sub="u_delegue", org_id=ORG, channel="rest"),
                                    cap.RecipeInput(op="run", slug=SLUG, scope="org")))
        assert e.value.code == "delegation_recipe_mismatch"
    finally:
        garde_admin._PORTEUR_REST.reset(jeton)


def test_x_oto_run_lie_la_requete_rest_au_run(monkeypatch):
    """Le worker lie le run par l'en-tête `X-Oto-Run` (pas de `_run_id` dans le corps) :
    l'adaptateur REST le pose là où le MCP pose `_run_id`, que l'exécution d'une recette
    lit pour ranger ses appels sous ce run."""
    from starlette.applications import Starlette
    from starlette.testclient import TestClient

    from oto_mcp import session_org
    from oto_mcp.api import base as api_base
    from oto_mcp.capabilities import _rest_adapter, run_thread
    from oto_mcp.capabilities import recipes as cap
    from oto_mcp.capabilities.registry import CAPABILITIES

    vu = {}

    async def handler(ctx, inp):
        vu["run"] = session_org.current_call_run()
        return {"receipt": {}}

    async def authentifie(request, verifier, **kw):
        return "u-rest", None

    monkeypatch.setattr(run_thread, "run_de_l_en_tete", lambda sub, run: ORG)
    (c,) = [c for c in CAPABILITIES if c.key == "me.recipe"]
    c = dataclasses.replace(c, handler=handler,
                            authz=lambda raw, inp: ResolvedCtx(sub=raw.sub, org_id=None))
    routes = _rest_adapter.make_routes(None, authentifie, api_base._json,
                                       api_base._json_error, api_base.options_handler, [c])
    r = TestClient(Starlette(routes=routes)).post(
        "/api/me/recipes", json={"op": "run", "slug": SLUG}, headers={"X-Oto-Run": "run-42"})
    assert r.status_code == 200, r.text
    assert vu["run"] == "run-42"
    assert cap  # la capacité est enregistrée


def test_recipe_est_un_objet_nu_valide_par_recipespec():
    """Le schéma d'outil reste PLAT (`recipe` = dict) ; la forme se valide au geste."""
    import pytest as _pytest
    from oto_mcp.capabilities import _declencheur_recette as dr
    from oto_mcp.capabilities._types import AuthzDenied
    assert dr.spec({"slug": "x", "version": 2, "params": {"a": 1}, "datastore": 5}) == {
        "slug": "x", "version": 2, "params": {"a": 1}, "datastore": 5}
    with _pytest.raises(AuthzDenied) as e:
        dr.spec({"version": "deux"})
    assert e.value.code == "invalid_recipe_spec"


# ── Le report : un refus AVANT démarrage rend le travail à la file ──────────

def _prendre_en_worker_recette(monkeypatch, t):
    _delegue_factice(monkeypatch)
    RT._triggers_sync(_ctx(), RT.TriggerInput(op="run_now", trigger_id=t["id"]))
    worker = ResolvedCtx(sub="w-recette", org_id=None, platform_worker=True)
    pris = RJ._jobs(worker, RJ.JobsInput(op="claim", provider="recette",
                                          org_ids=[ORG], lease_seconds=900))["job"]
    return worker, pris


def _ligne(job_id):
    from oto_mcp import db
    with db._connect() as conn:
        return dict(conn.execute(
            "SELECT status, attempts, max_attempts, run_id, claimed_by, last_error, "
            "payload, due_at > NOW() AS plus_tard FROM runner_jobs WHERE id = %s",
            (job_id,)).fetchone())


def test_defer_rend_le_travail_sans_tentative_et_sans_run(live, monkeypatch):
    """Le bac à sable plein ne tue plus l'unique tentative : `pending`, tentative
    rendue, run détaché (la reprise ouvre un run neuf), échéance reculée."""
    from oto_mcp import db
    _vider()
    t = _creer()
    worker, pris = _prendre_en_worker_recette(monkeypatch, t)
    with db._connect() as conn:
        conn.execute("INSERT INTO runs (run_id, sub, org_id, label) VALUES "
                     "('run-avant', %s, %s, 'recette') ON CONFLICT DO NOTHING", (A, ORG))
    db.bind_job_run(pris["id"], "w-recette", "run-avant")
    rep = RJ._jobs(worker, RJ.JobsInput(op="defer", job_id=pris["id"],
                                         retry_after_seconds=1,
                                         reason="sandbox_busy: account slot held"))
    assert rep["status"] == "pending" and rep["reports"] == 1
    ligne = _ligne(pris["id"])
    assert ligne["status"] == "pending" and ligne["attempts"] == 0
    assert ligne["run_id"] is None and ligne["claimed_by"] is None
    assert ligne["plus_tard"] is True          # borné à 5 s minimum
    assert ligne["last_error"].startswith("deferred: sandbox_busy")
    # Repris : la tentative est la première, aucun run lié — la garde « jamais
    # rejouée » du worker (tentative > 1 ou run lié) ne le prend pas pour un rejeu.
    with db._connect() as conn:
        conn.execute("UPDATE runner_jobs SET due_at = NOW() WHERE id = %s", (pris["id"],))
    repris = RJ._jobs(worker, RJ.JobsInput(op="claim", provider="recette",
                                            org_ids=[ORG], lease_seconds=900))["job"]
    assert repris["id"] == pris["id"]
    assert repris["attempts"] == 1 and not repris.get("run_id")


def test_defer_au_dela_du_plafond_echoue_recipe_never_started(live, monkeypatch):
    from oto_mcp import db
    _vider()
    t = _creer()
    worker, pris = _prendre_en_worker_recette(monkeypatch, t)
    with db._connect() as conn:
        conn.execute("UPDATE runner_jobs SET payload = jsonb_set(payload, '{_reports}', "
                     "to_jsonb(%s::int)) WHERE id = %s", (db.REPORTS_RECETTE_MAX, pris["id"]))
    rep = RJ._jobs(worker, RJ.JobsInput(op="defer", job_id=pris["id"],
                                         retry_after_seconds=30, reason="sandbox_busy"))
    assert rep["status"] == "failed"
    ligne = _ligne(pris["id"])
    assert ligne["status"] == "failed"
    assert ligne["last_error"].startswith("recipe_never_started: sandbox_busy")


def test_defer_refuse_hors_prise_et_hors_recette(live, monkeypatch):
    from oto_mcp import db
    _vider()
    t = _creer()
    worker, pris = _prendre_en_worker_recette(monkeypatch, t)
    intrus = ResolvedCtx(sub="w-autre", org_id=None, platform_worker=True)
    with pytest.raises(AuthzDenied) as e:
        RJ._jobs(intrus, RJ.JobsInput(op="defer", job_id=pris["id"],
                                       retry_after_seconds=10, reason="x"))
    assert e.value.code == "job_not_found"
    with pytest.raises(AuthzDenied) as e:
        RJ._jobs(worker, RJ.JobsInput(op="defer", job_id=pris["id"]))
    assert e.value.code == "missing_fields"
    # Un travail d'agent à modèle ne se reporte pas : il a ses tentatives.
    job = db.enqueue_job(ORG, "start", payload={"input": "go", "tools": [],
                                                "model_family": "anthropic"}, sub=A)
    jid = job["id"] if isinstance(job, dict) else job
    with db._connect() as conn:
        conn.execute("UPDATE runner_jobs SET status = 'claimed', claimed_by = 'w-recette', "
                     "lease_until = NOW() + INTERVAL '5 minutes' WHERE id = %s", (jid,))
    with pytest.raises(AuthzDenied) as e:
        RJ._jobs(worker, RJ.JobsInput(op="defer", job_id=jid,
                                       retry_after_seconds=10, reason="x"))
    assert e.value.code == "defer_recipe_only"
    _vider()


# ── Retoucher un agent-recette (revue #2018, 29/11) ───────────────────────────

B = "sub-recette-editeur"
AUTRE = "veille-serper"
CORPS_AUTRE = {**CORPS, "sources": {"recipe.py": (
    "async def run(oto, params):\n"
    "    await oto.call(\"serper_search\", {\"q\": params[\"q\"]})\n"
    "    return {\"n\": 0}\n")}}


def _poser_l_autre_recette():
    from oto_mcp.db import recipes as dbr
    if dbr.get_recipe("org", str(ORG), AUTRE):
        return
    f = dbr.create_recipe(owner_type="org", owner_id=str(ORG), slug=AUTRE, title="Autre",
                          description="", created_by=A, body=CORPS_AUTRE, note=None)
    dbr.decide_version(f["id"], 1, status="publiee", decided_by=A, test_report=None)


def _partager_en_edition(t):
    from oto_mcp import ownership
    from oto_mcp.capabilities import _acces_agent
    ownership.grant(_acces_agent.KIND, str(t["id"]), "user", B, role="editor",
                    granted_by=A)


def test_un_editeur_non_proprietaire_ne_repointe_pas_la_recette(live):
    """La règle de #1499 : le run part sous l'identité du PROPRIÉTAIRE — un éditeur ne
    choisit pas ce qui s'exécute en son nom. Il garde la pause, l'horaire, le libellé."""
    t = _creer()
    _partager_en_edition(t)
    editeur = ResolvedCtx(sub=B, org_id=ORG)
    for spec in ({"params": {"q": "autre"}}, {"version": 1},
                 {"slug": SLUG, "datastore": None}):
        with pytest.raises(AuthzDenied) as e:
            RT._triggers_sync(editeur, RT.TriggerInput(
                op="update", trigger_id=t["id"], recipe=spec))
        assert (e.value.status, e.value.code) == (403, "recipe_owner_only")
    maj = RT._triggers_sync(editeur, RT.TriggerInput(
        op="update", trigger_id=t["id"], label="renommé", enabled=False))["trigger"]
    assert maj["label"] == "renommé" and maj["recipe"]["params"] == {"q": "x"}


def test_un_admin_d_org_repointe_et_le_tableau_se_juge_pour_le_proprietaire(
        live, monkeypatch):
    from oto_mcp.capabilities import _acces_agent, _declencheur_recette as DR
    t = _creer()
    monkeypatch.setattr(_acces_agent.roles, "is_org_admin",
                        lambda sub, org_id: sub == "sub-admin")
    juges = []
    monkeypatch.setattr(DR, "_tableau_ecrivable", lambda ds, sub, org_id: juges.append((ds, sub)))
    admin = ResolvedCtx(sub="sub-admin", org_id=ORG)
    maj = RT._triggers_sync(admin, RT.TriggerInput(
        op="update", trigger_id=t["id"], recipe={"params": {"q": "y"}, "datastore": 77}))
    assert maj["trigger"]["recipe"]["params"] == {"q": "y"}
    assert juges == [(77, A)]          # le PROPRIÉTAIRE, pas l'admin qui retouche


def test_re_epingler_sans_repasser_le_slug_et_vider_le_tableau(live, monkeypatch):
    from oto_mcp.capabilities import _declencheur_recette as DR
    monkeypatch.setattr(DR, "_tableau_ecrivable", lambda ds, sub, org_id: None)
    t = _creer(recipe={"slug": SLUG, "params": {"q": "x"}, "datastore": 12})
    assert t["recipe"]["datastore"] == 12
    maj = RT._triggers_sync(_ctx(), RT.TriggerInput(
        op="update", trigger_id=t["id"], recipe={"version": 1}))["trigger"]
    assert maj["recipe"] == {"slug": SLUG, "version": 1, "params": {"q": "x"},
                             "datastore": 12}
    # `datastore: null` VIDE (une recette-code n'en exige pas) ; une clé absente garde.
    maj = RT._triggers_sync(_ctx(), RT.TriggerInput(
        op="update", trigger_id=t["id"], recipe={"datastore": None}))["trigger"]
    assert maj["recipe"]["datastore"] is None and maj["recipe"]["params"] == {"q": "x"}


class _Travail:
    job_id = 424242


def test_sous_jeton_delegue_repointer_n_elargit_pas_les_outils(live, monkeypatch):
    """Les contrôles de la création rejoués : la nouvelle recette ne cite pas d'outil
    hors du travail appelant ni hors de la liste déjà posée (`tools_human_only`)."""
    from oto_mcp import outils_du_travail, verrou_org
    _poser_l_autre_recette()
    t = _creer()
    monkeypatch.setattr(verrou_org, "travail_de_la_requete", lambda: _Travail())
    monkeypatch.setattr(outils_du_travail, "permis_du_travail",
                        lambda job_id: frozenset({"oto_recipe", "fr_search",
                                                  "serper_search", "oto_trigger"}))
    with pytest.raises(AuthzDenied) as e:
        RT._triggers_sync(_ctx(), RT.TriggerInput(
            op="update", trigger_id=t["id"], recipe={"slug": AUTRE, "params": {"q": "x"}}))
    assert (e.value.status, e.value.code) == (403, "tools_human_only")
    # La même recette (aucun outil ajouté) passe.
    RT._triggers_sync(_ctx(), RT.TriggerInput(
        op="update", trigger_id=t["id"], recipe={"params": {"q": "z"}}))


def test_sous_jeton_delegue_la_recette_d_un_webhook_ne_se_repointe_pas(live, monkeypatch):
    from oto_mcp import verrou_org
    t = _creer(kind="webhook", cron=None)
    monkeypatch.setattr(verrou_org, "travail_de_la_requete", lambda: _Travail())
    with pytest.raises(AuthzDenied) as e:
        RT._triggers_sync(_ctx(), RT.TriggerInput(
            op="update", trigger_id=t["id"], recipe={"params": {"q": "z"}}))
    assert e.value.code == "hook_door_human_only"


# ── Un refus nommé, jamais une exception (revue #2018, points 3 et 4) ─────────

def test_le_webhook_rend_un_code_nu_sans_le_motif(live):
    from oto_mcp import db, runner_hook
    _vider()
    t = _creer(kind="webhook", cron=None)
    db.update_trigger(t["id"], ORG, {"recipe": {**t["recipe"], "version": 99}})
    with pytest.raises(runner_hook.HookRefus) as e:
        runner_hook.enfiler(db.get_trigger(t["id"], ORG), None, "test")
    assert (e.value.statut, e.value.code) == (409, "trigger_recipe_unavailable")
    assert SLUG not in str(e.value) and "99" not in str(e.value)
    assert _travaux(t["id"]) == []
    # Le motif va au journal des livraisons, que le propriétaire lit (`op=deliveries`).
    (livraison,) = db.livraisons(t["id"], ORG)[:1]
    assert livraison["outcome"] == db.REFUSE_RECIPE_UNAVAILABLE
    assert livraison["reason"].startswith("recipe_version_unknown: ")


def test_run_now_d_une_recette_indisponible_dit_son_motif_en_details(live):
    from oto_mcp import db
    _vider()
    t = _creer()
    db.update_trigger(t["id"], ORG, {"recipe": {**t["recipe"], "version": 99}})
    with pytest.raises(AuthzDenied) as e:
        RT._triggers_sync(_ctx(), RT.TriggerInput(op="run_now", trigger_id=t["id"]))
    assert (e.value.status, e.value.code) == (409, "trigger_recipe_unavailable")
    assert e.value.details == {"reason": "recipe_version_unknown"}


def test_une_erreur_imprevue_saute_l_occurrence_sans_casser_le_tour(live, monkeypatch):
    """`motif_de_refus` n'attrapait que `AuthzDenied` : une autre erreur sortait de
    `_tick` APRÈS la consommation de l'échéance, et sautait le reste du tour."""
    from oto_mcp import db, runner_tick
    from oto_mcp.capabilities import _declencheur_recette as DR
    _vider()
    casse, sain = _creer(), _creer()
    vrai = DR._fiche_et_version

    def _fiche(org_id, slug, version):
        if _fiche.appels == 0:
            _fiche.appels += 1
            raise RuntimeError("connexion perdue")
        return vrai(org_id, slug, version)
    _fiche.appels = 0
    monkeypatch.setattr(DR, "_fiche_et_version", _fiche)
    with db._connect() as conn:
        conn.execute("UPDATE runner_triggers SET next_due = NULL WHERE org_id = %s "
                     "AND id NOT IN (%s, %s)", (ORG, casse["id"], sain["id"]))
    _rendre_du(casse["id"])
    _rendre_du(sain["id"])
    runner_tick._tick()
    assert len(_travaux(casse["id"])) + len(_travaux(sain["id"])) == 1
    assert DR.motif_de_refus({"id": 1, "org_id": ORG,
                              "recipe": {"slug": SLUG, "params": {"q": "x"}}}) is None
    monkeypatch.setattr(DR, "_fiche_et_version",
                        lambda *a: (_ for _ in ()).throw(RuntimeError("x")))
    assert DR.motif_de_refus({"id": 1, "org_id": ORG,
                              "recipe": {"slug": SLUG}})[0] == "recipe_check_failed"


def test_le_tableau_se_juge_sur_les_droits_reels_du_proprietaire(live, monkeypatch):
    """Sans doublure : la résolution du store (`make_store(propriétaire)`). Le tableau
    PERSONNEL de l'admin qui retouche est refusé (le propriétaire n'y écrit pas) ; celui
    du propriétaire passe, même si l'admin ne le voit pas."""
    from oto_mcp import access, db
    from oto_mcp.capabilities import _acces_agent
    monkeypatch.setattr(_acces_agent.roles, "is_org_admin",
                        lambda sub, org_id: sub == "sub-admin")
    monkeypatch.setattr(access, "current_user_sub_or_raise", lambda: "sub-admin")
    a_l_admin = db.create_datastore("user", "sub-admin", "adm-" + uuid.uuid4().hex[:6])
    au_proprio = db.create_datastore("user", A, "own-" + uuid.uuid4().hex[:6])
    t = _creer()
    admin = ResolvedCtx(sub="sub-admin", org_id=ORG)
    with pytest.raises(AuthzDenied) as e:
        RT._triggers_sync(admin, RT.TriggerInput(
            op="update", trigger_id=t["id"], recipe={"datastore": a_l_admin}))
    assert e.value.code in ("datastore_not_found", "datastore_read_only")
    maj = RT._triggers_sync(admin, RT.TriggerInput(
        op="update", trigger_id=t["id"], recipe={"datastore": au_proprio}))["trigger"]
    assert maj["recipe"]["datastore"] == au_proprio


def test_le_tableau_se_juge_dans_l_org_de_l_agent_pas_dans_l_accueil(live):
    """Le propriétaire est membre de deux orgs, son ACCUEIL n'est pas celle de l'agent :
    le tableau de l'org de l'agent passe, celui de l'org d'accueil est refusé — hors de
    tout contexte de requête (le repli de `current_org` serait l'accueil)."""
    from oto_mcp import db, org_store
    from oto_mcp.capabilities import _declencheur_recette as DR
    proprio = "sub-deux-orgs-" + uuid.uuid4().hex[:6]
    db.upsert_user(proprio, email=f"{proprio}@recette.invalid", name=proprio)
    agent_org = org_store.create_org("Org de l'agent", created_by=proprio)
    accueil = org_store.create_org("Org d'accueil", created_by=proprio)
    org_store.add_org_member(agent_org, proprio, "org_member")
    org_store.add_org_member(accueil, proprio, "org_member")
    org_store.set_active_org(proprio, accueil)
    t_agent = db.create_datastore("org", str(agent_org), "agent-" + uuid.uuid4().hex[:6])
    t_accueil = db.create_datastore("org", str(accueil), "acc-" + uuid.uuid4().hex[:6])
    DR._tableau_ecrivable(t_agent, proprio, agent_org)
    with pytest.raises(AuthzDenied) as e:
        DR._tableau_ecrivable(t_accueil, proprio, agent_org)
    assert e.value.code == "datastore_not_found"


def test_repointee_par_un_admin_la_recette_attend_son_proprietaire(live, monkeypatch):
    """Le run agit avec les comptes du propriétaire : une autre personne qui change ce
    qu'il joue l'éteint, et lui seul le rallume."""
    from oto_mcp.capabilities import _acces_agent, _declencheur_recette as DR
    monkeypatch.setattr(_acces_agent.roles, "is_org_admin",
                        lambda sub, org_id: sub == "sub-admin")
    monkeypatch.setattr(DR, "_tableau_ecrivable", lambda ds, sub, org_id: None)
    t = _creer()
    admin = ResolvedCtx(sub="sub-admin", org_id=ORG)

    def retoucher(ctx, **kw):
        _worker_recette_vivant()
        return RT._triggers_sync(ctx, RT.TriggerInput(
            op="update", trigger_id=t["id"], **kw))["trigger"]

    # La même recette repassée à l'identique, ou le seul libellé : rien ne s'éteint.
    assert retoucher(admin, recipe={"params": {"q": "x"}})["enabled"] is True
    assert retoucher(admin, label="renommé")["enabled"] is True
    # Le propriétaire qui change sa recette garde son agent allumé.
    assert retoucher(_ctx(), recipe={"params": {"q": "z"}})["enabled"] is True
    # Allumer dans le même geste est refusé, rien n'est écrit.
    with pytest.raises(AuthzDenied) as e:
        retoucher(admin, recipe={"params": {"q": "y"}}, enabled=True)
    assert e.value.code == "trigger_awaiting_owner"
    maj = retoucher(admin, recipe={"params": {"q": "y"}})
    assert maj["enabled"] is False and maj["awaiting_owner"] is True
    for geste in (dict(op="update", enabled=True), dict(op="run_now")):
        with pytest.raises(AuthzDenied) as e:
            RT._triggers_sync(admin, RT.TriggerInput(trigger_id=t["id"], **geste))
        assert e.value.code in ("trigger_awaiting_owner", "trigger_owner_required",
                                "trigger_owner_or_admin_required"), e.value.code
    assert retoucher(_ctx(), enabled=True)["enabled"] is True


FILTRE = [{"path": "type", "op": "eq", "value": 1}]

#: (ce qui est posé, la même chose repassée, ce qui change vraiment), par champ.
RECU_OU_FILTRE = {
    "payload_mode": ({}, {"payload_mode": "ignore"}, {"payload_mode": "inline"}),
    "payload_fields": (
        {"payload_mode": "fields", "payload_fields": {"a": "a", "b": "b"}},
        {"payload_mode": "fields", "payload_fields": {"b": "b", "a": "a"}},
        {"payload_fields": {"a": "autre", "b": "b"}}),
    "hook_filter": ({"hook_filter": FILTRE},
                    {"hook_filter": [{**FILTRE[0], "if_missing": "pass"}]},
                    # `true` n'est pas `1`, même si Python les dit égaux.
                    {"hook_filter": [{**FILTRE[0], "value": True}]}),
    "hook_filter retiré": ({"hook_filter": FILTRE}, {"hook_filter": FILTRE},
                           {"hook_filter": []}),
    "hook_filter posé": ({}, {"hook_filter": []}, {"hook_filter": FILTRE}),
}


@pytest.fixture(params=["admin", "editeur"])
def un_autre(request, monkeypatch):
    """Un autre que le propriétaire, qui peut modifier l'agent : `(contexte, préparer)`."""
    from oto_mcp.capabilities import _acces_agent
    if request.param == "admin":
        monkeypatch.setattr(_acces_agent.roles, "is_org_admin",
                            lambda sub, org_id: sub == "sub-admin")
        return ResolvedCtx(sub="sub-admin", org_id=ORG), lambda t: None
    return ResolvedCtx(sub=B, org_id=ORG), _partager_en_edition


def _webhook(**pose):
    return _creer(kind="webhook", cron=None,
                  recipe={"slug": SLUG_EVT, "params": {"q": "x"}}, **pose)


def _retoucher(ctx, t, **kw):
    _worker_recette_vivant()
    return RT._triggers_sync(ctx, RT.TriggerInput(
        op="update", trigger_id=t["id"], **kw))["trigger"]


def _stocke(t):
    from oto_mcp import db
    lu = db.get_trigger(t["id"], ORG)
    return {c: lu[c] for c in ("payload_mode", "payload_fields", "hook_filter", "label",
                               "enabled", "awaiting_owner", "updated_at")}


@pytest.mark.parametrize("champ", RECU_OU_FILTRE)
def test_ce_que_recoit_la_recette_change_par_un_autre_attend_son_proprietaire(
        live, un_autre, champ):
    """Ce que la recette reçoit et ce qui la fait partir suivent la règle de `recipe`."""
    pose, pareil, neuf = RECU_OU_FILTRE[champ]
    autre, preparer = un_autre
    t = _webhook(**pose)
    preparer(t)
    # La valeur déjà posée, repassée : l'agent reste allumé, même allumé dans le geste.
    avant = _stocke(t)
    assert _retoucher(autre, t, **pareil)["enabled"] is True
    assert _retoucher(autre, t, enabled=True, **pareil)["enabled"] is True
    for c in ("payload_mode", "payload_fields", "hook_filter"):
        assert _stocke(t)[c] == avant[c]
    # Changer et allumer dans le même geste : refusé, rien n'est écrit.
    avant = _stocke(t)
    with pytest.raises(AuthzDenied) as e:
        _retoucher(autre, t, label="autre", enabled=True, **neuf)
    assert (e.value.status, e.value.code) == (403, "trigger_awaiting_owner")
    assert _stocke(t) == avant
    # Changer seul : écrit, éteint, et lui seul le rallume.
    maj = _retoucher(autre, t, **neuf)
    assert (maj["enabled"], maj["awaiting_owner"]) == (False, True)
    for c, v in neuf.items():
        assert json.dumps(maj[c] or [], sort_keys=True) == json.dumps(v or [], sort_keys=True)
    with pytest.raises(AuthzDenied) as e:
        _retoucher(autre, t, enabled=True)
    assert e.value.code == "trigger_awaiting_owner"
    assert _retoucher(_ctx(), t, enabled=True)["enabled"] is True


@pytest.mark.parametrize("champ", RECU_OU_FILTRE)
def test_le_proprietaire_garde_la_main_sur_ce_que_recoit_sa_recette(live, champ):
    pose, _, neuf = RECU_OU_FILTRE[champ]
    t = _webhook(**pose)
    assert _retoucher(_ctx(), t, enabled=True, **neuf)["enabled"] is True
    t = _webhook(**pose)
    maj = _retoucher(_ctx(), t, **neuf)
    assert maj["enabled"] is True and not maj["awaiting_owner"]


def test_deja_eteint_change_par_un_autre_il_attend_quand_meme(live, un_autre):
    """Éteint avant la retouche : sans la marque, un autre le rallumerait ensuite."""
    autre, preparer = un_autre
    t = _webhook()
    preparer(t)
    _retoucher(autre, t, enabled=False)
    assert _retoucher(autre, t, hook_filter=FILTRE)["awaiting_owner"] is True
    with pytest.raises(AuthzDenied) as e:
        _retoucher(autre, t, enabled=True)
    assert e.value.code == "trigger_awaiting_owner"
