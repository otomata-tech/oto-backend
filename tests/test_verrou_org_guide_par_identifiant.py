"""Une procédure se lit par son identifiant (`GET /api/me/guides/{guide_id}`,
`oto_procedure op=get guide_id=…`) : sous un jeton verrouillé sur une org, celle d'une
AUTRE org du même porteur est refusée comme une procédure qu'il ne lit pas."""
from __future__ import annotations

import pytest
from starlette.applications import Starlette
from starlette.testclient import TestClient

from oto_mcp import db, org_store
from oto_mcp.api import base
from oto_mcp.capabilities import _rest_adapter
from oto_mcp.capabilities.registry import CAPABILITIES
from oto_mcp.org_store import instructions

SUB = "u-verrou-guide"


@pytest.fixture(scope="module")
def orgs(live):
    db.upsert_user(SUB, email=f"{SUB}@exemple.test", name=SUB)
    ids = []
    for nom in ("Org du travail", "Autre org"):
        org = org_store.create_org(nom, created_by=SUB)
        org_store.add_org_member(org, SUB, "org_admin")
        instructions.set_instruction("org", org, "relance", f"Corps {nom}", set_by=SUB)
        with db._connect() as conn:
            ids.append((org, conn.execute(
                "SELECT id FROM org_instructions WHERE owner_type = 'org' AND owner_id = %s",
                (str(org),)).fetchone()["id"]))
    return ids


def _lire(guide_id: int, **jeton):
    class _Aucun:
        async def verify_token(self, token):
            return None
    cap = next(c for c in CAPABILITIES for b in c.rest_bindings()
               if (b.verb, b.path) == ("GET", "/api/me/guides/{guide_id}"))
    app = Starlette(routes=_rest_adapter.make_routes(
        _Aucun(), base._authenticate, base._json, base._json_error, base.options_handler,
        [cap]))
    bearer = db.create_api_token(SUB, label="banc", **jeton)
    with TestClient(app) as c:
        return c.get(f"/api/me/guides/{guide_id}",
                     headers={"authorization": f"Bearer {bearer}"})


def test_sous_le_verrou_l_autre_org_est_refusee(orgs):
    (a, ici), (_, ailleurs) = orgs
    assert _lire(ici, verrou_org=True, verrou_org_id=a).status_code == 200
    r = _lire(ailleurs, verrou_org=True, verrou_org_id=a)
    assert r.status_code in (403, 404), r.text
    assert "Corps" not in r.text


def test_sans_verrou_le_porteur_lit_ses_deux_orgs(orgs):
    for _, guide in orgs:
        assert _lire(guide).status_code == 200
