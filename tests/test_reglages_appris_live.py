"""The settings a probe gives, kept in `meta` (`connectors/reglages_appris.py`), on a real PostgreSQL.

A token set before the setting existed learns it once, on the row the cascade chose: the member's own, the team's
or the org's; the encrypted token, `version` and `set_at` never move; a token set again meanwhile keeps nothing of the
old one's; a typed value is never replaced.
"""
from __future__ import annotations

import asyncio
import base64
import uuid

import pytest

import _decrit_d_essai as essai

NOM = "metricool"


@pytest.fixture
def org(live, monkeypatch):
    from oto_mcp import db, org_store
    monkeypatch.setenv("OTO_MCP_MASTER_KEY", base64.b64encode(b"\x37" * 32).decode())
    u = uuid.uuid4().hex[:8]
    sub = f"membre_{u}"
    db.upsert_user(sub, email=f"{sub}@example.test")
    org = org_store.create_org(f"org_{u}", created_by=sub)
    org_store.add_org_member(org, sub, "org_admin")
    org_store.set_active_org(sub, org)
    return sub, str(org)


def _ligne(entite, eid, account=""):
    from oto_mcp.db import _connect
    with _connect() as c:
        return dict(c.execute("SELECT secret_enc, version, set_at, meta FROM connector_credentials WHERE entity_type=%s "
                              "AND entity_id=%s AND connector=%s AND account=%s", (entite, eid, NOM, account)).fetchone())


def _fiche(sub, monkeypatch):
    from oto_mcp import access
    from oto_mcp.connectors import reglages_appris
    vraie = access.resolve_credential
    monkeypatch.setattr(reglages_appris.access, "resolve_credential",
                        lambda nom, want, **k: vraie(nom, want, sub=sub, emit_on_failure=False))
    try:
        return reglages_appris.fiche(NOM)
    finally:
        monkeypatch.setattr(reglages_appris.access, "resolve_credential", vraie)


@pytest.mark.parametrize("palier", ["org", "member"])
def test_a_token_set_before_learns_its_setting_once(org, monkeypatch, palier):
    from oto_mcp import credentials_store as cs
    from oto_mcp.connectors import reglages_appris
    sub, oid = org
    entite, eid = ("org", oid) if palier == "org" else (cs.MEMBER, f"{oid}:{sub}")
    cs.set_credential(entite, eid, NOM, "jeton-1", set_by=sub, meta={"verified_at": "2026-12-01"})
    avant = _ligne(entite, eid)
    champs, ligne = _fiche(sub, monkeypatch)
    assert dict(champs) == {"user_token": "jeton-1"} and ligne == (entite, eid, "")
    reglages_appris.ranger(NOM, ligne, dict(champs), {"user_id": "1234567"})
    apres = _ligne(entite, eid)
    assert {k: apres[k] for k in ("version", "set_at")} == {k: avant[k] for k in ("version", "set_at")}
    assert bytes(apres["secret_enc"]) == bytes(avant["secret_enc"]) if not isinstance(avant["secret_enc"], str) \
        else apres["secret_enc"] == avant["secret_enc"]
    assert apres["meta"] == {"verified_at": "2026-12-01", "user_id": "1234567"}
    assert dict(_fiche(sub, monkeypatch)[0]) == {"user_token": "jeton-1", "user_id": "1234567"}
    # A failed or successful connection test leaves it in place, and it is never replaced.
    cs.update_meta(entite, eid, NOM, "", {"health_ko": False, "health_reason": None})
    reglages_appris.ranger(NOM, ligne, dict(champs), {"user_id": "7654321"})
    assert _ligne(entite, eid)["meta"]["user_id"] == "1234567"


def test_a_token_set_again_meanwhile_learns_nothing_of_the_old_one(org, monkeypatch):
    from oto_mcp import credentials_store as cs
    from oto_mcp.connectors import reglages_appris
    sub, oid = org
    cs.set_credential("org", oid, NOM, "jeton-1", set_by=sub)
    champs, ligne = _fiche(sub, monkeypatch)
    cs.set_credential("org", oid, NOM, "jeton-2", set_by=sub)
    reglages_appris.ranger(NOM, ligne, dict(champs), {"user_id": "1234567"})
    assert "user_id" not in _ligne("org", oid)["meta"]


def test_a_named_account_learns_on_its_own_row(org):
    from oto_mcp import credentials_store as cs
    from oto_mcp.connectors import reglages_appris
    sub, oid = org
    for compte in ("a", "b"):
        cs.set_credential("org", oid, NOM, f"jeton-{compte}", set_by=sub, account=compte)
    reglages_appris.ranger(NOM, ("org", oid, "b"), {"user_token": "jeton-b"}, {"user_id": "2"})
    assert (_ligne("org", oid, "a")["meta"], _ligne("org", oid, "b")["meta"]["user_id"]) == ({}, "2")


# --- the whole call: the served tool behind the real `CallContextMiddleware`, `_account` read as a client sends it ---


@pytest.fixture
def servi(live, monkeypatch):
    """`appel(sub, org, equipe, **arguments)`: the vendor's requests of one call. Each token has its own account."""
    from fastmcp import Client, FastMCP
    from oto.connectors import engine
    from oto_mcp import access, call_axes
    from oto_mcp.connectors import access_level_gate, activation_gate, descriptions
    from oto_mcp.connectors import verify as connector_verify
    from oto_mcp.middleware.call_context import CallContextMiddleware
    from oto_mcp.tools import decrits
    vendeur = essai.Vendeur()
    ids = {"jeton-a": 111, "jeton-b": 222, "jeton-equipe": 333, "jeton-perso": 444}

    def repondre(requete):
        env = essai.envoyee(requete)
        return 200, ({"userId": ids[env["headers"]["x-mc-auth"]]} if env["path"].endswith("/userstatus") else {"data": []})
    monkeypatch.setattr(engine.run, "_session", vendeur.session)
    monkeypatch.setattr(decrits.egress_transport, "session", lambda **k: vendeur.session())

    async def ouvert(*a, **k):
        return None
    monkeypatch.setattr(activation_gate, "require_active", ouvert)
    monkeypatch.setattr(access_level_gate, "require_covered", ouvert)
    mcp = FastMCP("live")
    mcp.add_middleware(CallContextMiddleware())
    decrits.monter(mcp, NOM, descriptions.charger(NOM))

    def appel(sub, org, equipe=None, **arguments):
        monkeypatch.setattr(call_axes, "current_user_sub_from_token", lambda: sub)
        monkeypatch.setattr(access, "current_user_sub_or_raise", lambda: sub)
        monkeypatch.setattr(access, "current_org", lambda s: int(org))
        monkeypatch.setattr(access, "current_group", lambda s: equipe)
        monkeypatch.setattr(access, "project_pinned_instance", lambda p: None)
        vendeur.requests.clear()
        vendeur.answers[:] = [repondre] * 5

        async def jouer():
            async with Client(mcp) as c:
                await c.call_tool(NOM, {"op": "list_brands", **arguments})
        asyncio.run(jouer())
        return [(e["path"].rsplit("/", 1)[1], e["headers"]["x-mc-auth"], dict(e["query"]).get("userId"))
                for e in map(essai.envoyee, vendeur.requests)]
    yield appel
    connector_verify._REGISTRY.pop(NOM, None)
    connector_verify._COUVERTURE.pop(NOM, None)


def test_account_named_at_the_call_learns_and_serves_that_account_only(org, servi):
    from fastmcp.exceptions import ToolError
    from oto_mcp import credentials_store as cs
    sub, oid = org
    for compte in ("a", "b"):
        cs.set_credential("org", oid, NOM, f"jeton-{compte}", set_by=sub, account=compte)
    assert servi(sub, oid, _account="b") == [("userstatus", "jeton-b", None), ("brands", "jeton-b", "222")]
    assert (_ligne("org", oid, "a")["meta"], _ligne("org", oid, "b")["meta"]["user_id"]) == ({}, "222")
    assert servi(sub, oid, _account="b") == [("brands", "jeton-b", "222")]
    assert servi(sub, oid, _account="a")[-1] == ("brands", "jeton-a", "111")
    with pytest.raises(ToolError):
        servi(sub, oid, _account="absent")


def test_a_team_account_learns_once_for_the_team_and_stays_in_it(org, servi):
    """The team's account serves its members, learnt by the first call; a member's own account wins over it, and a
    member of the org outside the team gets neither the token nor the setting."""
    from fastmcp.exceptions import ToolError
    from oto_mcp import credentials_store as cs
    from oto_mcp import db, group_store, org_store
    sub, oid = org
    un, deux, dehors = (f"{r}_{uuid.uuid4().hex[:8]}" for r in ("un", "deux", "dehors"))
    for s in (un, deux, dehors):
        db.upsert_user(s, email=f"{s}@example.test")
        org_store.add_org_member(int(oid), s)
    equipe = group_store.create_group(int(oid), "Equipe")
    for s in (un, deux):
        group_store.add_group_member(equipe, s)
    cs.set_credential("group", str(equipe), NOM, "jeton-equipe", set_by=sub)
    assert servi(un, oid, equipe) == [("userstatus", "jeton-equipe", None), ("brands", "jeton-equipe", "333")]
    assert _ligne("group", str(equipe))["meta"]["user_id"] == "333"
    assert servi(deux, oid, equipe) == [("brands", "jeton-equipe", "333")]
    cs.set_credential(cs.MEMBER, f"{oid}:{deux}", NOM, "jeton-perso", set_by=deux)
    assert servi(deux, oid, equipe) == [("userstatus", "jeton-perso", None), ("brands", "jeton-perso", "444")]
    assert _ligne("group", str(equipe))["meta"]["user_id"] == "333"
    with pytest.raises(ToolError):
        servi(dehors, oid)
