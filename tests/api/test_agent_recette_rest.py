"""Les refus DÉCLARÉS de l'agent-recette, REJOUÉS sur les routes servies (revue #2018).

Une déclaration sans rejeu promet un statut que le serveur ne rend peut-être pas
(`_types.DeclaredError`). Chaque cas part d'une requête HTTP sur la table de routes
réelle (`make_routes`), avec l'adaptateur de capacités et un vrai PostgreSQL ; le
porteur est identifié par un vérifieur factice dont le bearer EST le sub.

`delegation_recipe_mismatch` (sous un VRAI jeton délégué) est rejoué dans
`tests/test_delegation_rest_live.py`, avec l'authentification REST réelle.
"""
from __future__ import annotations

import uuid

import pytest
from starlette.applications import Starlette
from starlette.testclient import TestClient

TRIGGERS = "/api/me/runner/triggers"
JOBS = "/api/me/runner/jobs"
SLUG = "veille-rest"
CORPS = {"kind": "code",
         "sources": {"recipe.py": "async def run(oto, params):\n"
                                  "    await oto.call(\"fr_search\", {\"q\": params[\"q\"]})\n"
                                  "    return {\"n\": 0}\n"},
         "entrypoint": "recipe:run", "params": {"q": {"required": True}},
         "limits": {"max_units": 1}}


class _Claims:
    def __init__(self, sub: str):
        self.claims = {"sub": sub, "email": f"{sub}@recette.invalid", "name": sub}


class _Verifier:
    async def verify_token(self, token: str):
        return _Claims(token)


def _h(sub: str) -> dict:
    return {"Authorization": f"Bearer {sub}"}


@pytest.fixture(scope="module")
def live(pg_dsn):
    import os

    psycopg = pytest.importorskip("psycopg")
    from oto_mcp.db import _conn as dbconn

    nom = "oto_recette_rest_" + uuid.uuid4().hex[:8]
    root = psycopg.connect(pg_dsn, autocommit=True)
    root.execute(f'CREATE DATABASE "{nom}"')
    dsn = pg_dsn.rsplit("/", 1)[0] + "/" + nom
    url_avant, pool_avant = os.environ.get("DATABASE_URL"), dbconn._pool
    os.environ["DATABASE_URL"] = dsn
    dbconn._pool = None
    try:
        from oto_mcp.db import init_db
        init_db()
        yield dsn
    finally:
        if dbconn._pool is not None:
            dbconn._pool.close()
        dbconn._pool = pool_avant
        if url_avant is None:
            os.environ.pop("DATABASE_URL", None)
        else:
            os.environ["DATABASE_URL"] = url_avant
        root.execute(f'DROP DATABASE IF EXISTS "{nom}" WITH (FORCE)')
        root.close()


@pytest.fixture(scope="module")
def client(live):
    from oto_mcp.api import routes as api_routes
    return TestClient(Starlette(routes=api_routes.make_routes(_Verifier(),
                                                              mcp_instance=None)))


def _org(nom: str, proprio: str) -> int:
    from oto_mcp import db, org_store
    from oto_mcp.db import recipes as dbr
    db.upsert_user(proprio, email=f"{proprio}@recette.invalid", name=proprio)
    oid = org_store.create_org(nom, created_by=proprio)
    org_store.add_org_member(oid, proprio, "org_member")
    org_store.set_active_org(proprio, oid)
    f = dbr.create_recipe(owner_type="org", owner_id=str(oid), slug=SLUG, title="Veille",
                          description="", created_by=proprio, body=CORPS, note=None)
    dbr.decide_version(f["id"], 1, status="publiee", decided_by=proprio, test_report=None)
    return oid


@pytest.fixture(scope="module")
def org(live):
    """Une org servie : un worker de plateforme a sondé la famille `recette`. Un
    éditeur y est membre (l'agent lui sera partagé en écriture)."""
    from oto_mcp import db, org_store
    proprio, editeur = "usr_recette_proprio", "usr_recette_editeur"
    oid = _org("Org des recettes", proprio)
    db.upsert_user(editeur, email=f"{editeur}@recette.invalid", name=editeur)
    org_store.add_org_member(oid, editeur, "org_member")
    org_store.set_active_org(editeur, oid)
    db.claim_next_job(None, "worker:banc-recette", lease_seconds=60, depot="recette",
                      famille_seule=True)
    return {"id": oid, "proprio": proprio, "editeur": editeur}


def _poser(client, sub, **champs):
    return client.post(TRIGGERS, headers=_h(sub), json={
        "op": "create", "cron": "0 7 * * *", "private": True,
        "recipe": {"slug": SLUG, "params": {"q": "x"}}, **champs})


def _err(r) -> tuple:
    return r.status_code, r.json().get("error")


def test_sans_execution_des_recettes_assuree(client, live):
    """Un worker sert l'org, aucun la famille `recette` : la pose est refusée. ⚠️ PREMIER test du
    module, avant la fixture `org` — son worker de PLATEFORME sert toutes les orgs."""
    from oto_mcp import db
    proprio = "usr_recette_sans_worker"
    _org("Org sans worker", proprio)
    # Un worker À MODÈLE sert l'org (sans lui : `no_runner_armed`, la garde générale) ;
    # aucun ne sert la famille `recette`.
    db.claim_next_job(None, "worker:banc-modele", lease_seconds=60, depot="anthropic")
    r = _poser(client, proprio)
    assert _err(r) == (409, "recipe_worker_unavailable"), r.text
    r = _poser(client, proprio, enabled=True)
    assert _err(r) == (409, "recipe_worker_unavailable"), r.text


def test_sans_worker_un_agent_ne_eteint_se_pose_puis_ne_se_rallume_pas(client, live):
    """Un agent-recette né ÉTEINT ne promet rien, il se pose sans worker
    `recette`. Le rallumer, ou le lancer, promet une exécution : 409. ⚠️ Avant la
    fixture `org` (son worker de PLATEFORME sert toutes les orgs)."""
    from oto_mcp import db
    proprio = "usr_recette_eteint"
    oid = _org("Org agent éteint", proprio)
    db.claim_next_job(None, "worker:banc-modele", lease_seconds=60, depot="anthropic")
    r = _poser(client, proprio, enabled=False)
    assert r.status_code == 200, r.text
    tid = r.json()["trigger"]["id"]
    assert r.json()["trigger"]["enabled"] is False
    r = client.post(TRIGGERS, headers=_h(proprio),
                    json={"op": "update", "trigger_id": tid, "enabled": True})
    assert _err(r) == (409, "recipe_worker_unavailable"), r.text
    assert db.get_trigger(tid, oid)["enabled"] is False
    r = client.post(TRIGGERS, headers=_h(proprio),
                    json={"op": "run_now", "trigger_id": tid})
    assert _err(r) == (409, "recipe_worker_unavailable"), r.text
    # Éteint, il se retouche toujours (renommer ne promet rien).
    r = client.post(TRIGGERS, headers=_h(proprio),
                    json={"op": "update", "trigger_id": tid, "label": "renommé"})
    assert r.status_code == 200, r.text


def test_recipe_hors_de_create_et_update(client, org):
    r = client.post(TRIGGERS, headers=_h(org["proprio"]),
                    json={"op": "list", "recipe": {"slug": SLUG}})
    assert _err(r) == (400, "recipe_create_update_only"), r.text


def test_une_recette_mal_formee(client, org):
    r = _poser(client, org["proprio"], recipe={"slug": SLUG, "version": "deux"})
    assert _err(r) == (400, "invalid_recipe_spec"), r.text


def test_un_champ_d_agent_a_modele(client, org):
    r = _poser(client, org["proprio"], model="claude-opus-5")
    assert _err(r) == (400, "recipe_trigger_field"), r.text


def test_un_agent_a_modele_ne_devient_pas_un_agent_recette(client, org):
    from oto_mcp import db
    agent = db.create_trigger(org["id"], org["proprio"], procedure="p", tz="Europe/Paris",
                              tools=["x"], cron="0 7 * * *", model="claude-haiku-4-5")
    r = client.post(TRIGGERS, headers=_h(org["proprio"]), json={
        "op": "update", "trigger_id": agent["id"], "recipe": {"slug": SLUG}})
    assert _err(r) == (400, "recipe_immutable"), r.text


def test_un_editeur_ne_repointe_pas_la_recette(client, org):
    from oto_mcp import ownership
    from oto_mcp.capabilities import _acces_agent
    r = _poser(client, org["proprio"])
    assert r.status_code == 200, r.text
    tid = r.json()["trigger"]["id"]
    ownership.grant(_acces_agent.KIND, str(tid), "user", org["editeur"], role="editor",
                    granted_by=org["proprio"])
    r = client.post(TRIGGERS, headers=_h(org["editeur"]), json={
        "op": "update", "trigger_id": tid, "recipe": {"params": {"q": "autre"}}})
    assert _err(r) == (403, "recipe_owner_only"), r.text
    r = client.post(TRIGGERS, headers=_h(org["editeur"]), json={
        "op": "update", "trigger_id": tid, "label": "renommé"})
    assert r.status_code == 200, r.text


def test_run_now_d_un_agent_partage_par_un_autre_que_son_proprietaire(client, org):
    """`trigger_run_forbidden` : l'éditeur nommé par un admin modifie, ne lance pas. Nommé
    par le propriétaire, il lance — et le run tourne sous le propriétaire."""
    from oto_mcp import db, ownership
    from oto_mcp.capabilities import _acces_agent
    r = _poser(client, org["proprio"])
    tid = r.json()["trigger"]["id"]
    lancer = {"op": "run_now", "trigger_id": tid}
    ownership.grant(_acces_agent.KIND, str(tid), "user", org["editeur"], role="editor",
                    granted_by="usr_recette_admin")
    r = client.post(TRIGGERS, headers=_h(org["editeur"]), json=lancer)
    assert _err(r) == (403, "trigger_run_forbidden"), r.text
    ownership.grant(_acces_agent.KIND, str(tid), "user", org["editeur"], role="editor",
                    granted_by=org["proprio"])
    r = client.post(TRIGGERS, headers=_h(org["editeur"]), json=lancer)
    assert r.status_code == 200, r.text
    job = db.get_job(r.json()["job"]["id"], org["id"])
    assert (job["sub"], job["payload"]["_lance_par"]) == (org["proprio"], org["editeur"])


def test_run_now_d_une_recette_qui_ne_tourne_plus(client, org):
    from oto_mcp import db
    r = _poser(client, org["proprio"])
    t = r.json()["trigger"]
    db.update_trigger(t["id"], org["id"], {"recipe": {**t["recipe"], "version": 99}})
    r = client.post(TRIGGERS, headers=_h(org["proprio"]),
                    json={"op": "run_now", "trigger_id": t["id"]})
    assert _err(r) == (409, "trigger_recipe_unavailable"), r.text


def test_un_membre_ne_reserve_pas_en_worker_recette(client, org):
    r = client.post(JOBS, headers=_h(org["proprio"]),
                    json={"op": "claim", "provider": "recette"})
    assert _err(r) == (403, "recipe_worker_platform_only"), r.text


def test_defer_d_un_travail_d_agent_a_modele(client, org, monkeypatch):
    """Le worker de plateforme (son secret de machine vérifié est hors sujet ici :
    `platform_worker.current` le pose) tient un travail d'agent à modèle."""
    from oto_mcp import db
    from oto_mcp.auth import platform_worker
    w = "worker:banc-recette-defer"
    monkeypatch.setattr(platform_worker, "current", lambda: {"worker_sub": w})
    job = db.enqueue_job(org["id"], "start", sub=org["proprio"],
                         payload={"input": "go", "tools": [], "model_family": "anthropic"})
    jid = job["id"] if isinstance(job, dict) else job
    with db._connect() as conn:
        conn.execute("UPDATE runner_jobs SET status = 'claimed', claimed_by = %s, "
                     "lease_until = NOW() + INTERVAL '5 minutes' WHERE id = %s", (w, jid))
    r = client.post(JOBS, headers=_h(w), json={
        "op": "defer", "job_id": jid, "retry_after_seconds": 10, "reason": "x"})
    assert _err(r) == (400, "defer_recipe_only"), r.text
