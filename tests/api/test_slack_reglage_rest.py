"""Le réglage Slack de l'org, SUR LA ROUTE et sur une vraie base :
`GET|PUT /api/orgs/{id}/slack-settings`. Lire est un geste de membre, régler un geste
d'admin d'org. Le défaut n'est pas jugé ici (`tests/test_slack_reglage.py`).
"""
from __future__ import annotations

import uuid

import pytest
from starlette.applications import Starlette
from starlette.testclient import TestClient


class _Claims:
    def __init__(self, sub: str):
        self.claims = {"sub": sub, "email": f"{sub}@slack.invalid", "name": sub}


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

    nom = "oto_slack_rest_" + uuid.uuid4().hex[:8]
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


@pytest.fixture(scope="module")
def org(live):
    from oto_mcp import db, org_store
    admin, membre, dehors = "usr_slack_admin", "usr_slack_membre", "usr_slack_dehors"
    plateforme = "usr_slack_plateforme"
    for sub in (admin, membre, dehors, plateforme):
        db.upsert_user(sub, email=f"{sub}@slack.invalid", name=sub)
    oid = org_store.create_org("Org de Slack", created_by=admin)
    org_store.add_org_member(oid, admin, "org_admin")
    org_store.add_org_member(oid, membre, "org_member")
    db.set_user_role(plateforme, "super_admin")
    return {"id": oid, "admin": admin, "membre": membre, "dehors": dehors,
            "plateforme": plateforme, "route": f"/api/orgs/{oid}/slack-settings"}


def test_un_admin_regle_et_un_membre_relit(client, org):
    from oto_mcp import db
    for valeur in (True, False, True):
        attendu = {"org_id": org["id"], "mention_only": valeur}
        r = client.put(org["route"], json={"mention_only": valeur}, headers=_h(org["admin"]))
        assert r.status_code == 200, r.text
        assert r.json() == attendu
        r = client.get(org["route"], headers=_h(org["membre"]))
        assert r.status_code == 200, r.text
        assert r.json() == attendu
        assert db.slack_reglage.mention_seule(org["id"]) is valeur, "ce que la route Slack lit"


def test_un_membre_ne_regle_pas_et_un_etranger_ne_lit_pas(client, org):
    from oto_mcp import db
    db.slack_reglage.poser_mention_seule(org["id"], True)
    r = client.put(org["route"], json={"mention_only": False}, headers=_h(org["membre"]))
    assert r.status_code == 403, r.text
    assert db.slack_reglage.mention_seule(org["id"]) is True
    assert client.get(org["route"], headers=_h(org["dehors"])).status_code in (403, 404)


def test_un_corps_sans_le_reglage_est_refuse(client, org):
    from oto_mcp import db
    db.slack_reglage.poser_mention_seule(org["id"], True)
    r = client.put(org["route"], json={}, headers=_h(org["admin"]))
    assert r.status_code == 400, r.text
    assert db.slack_reglage.mention_seule(org["id"]) is True


def test_une_org_inconnue_est_un_404(client, org):
    """Pour qui passe l'autorisation : un compte ordinaire est refusé avant (403)."""
    route = f"/api/orgs/{10**9}/slack-settings"
    for r in (client.get(route, headers=_h(org["plateforme"])),
              client.put(route, json={"mention_only": True}, headers=_h(org["plateforme"]))):
        assert r.status_code == 404, r.text
