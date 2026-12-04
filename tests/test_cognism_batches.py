"""Cognism batches: enrich many identities in one call, redeem more than 20 ids.

Cognism has no batch enrich endpoint and its redeem takes 20 ids per request;
the tool loops server-side. What is locked here: the receipt shape, the refusals
BEFORE any call (mixed solo/items, unknown key, caps), the per-item vs fatal
error split, the 20-id chunking with both response shapes, and that credits
already spent on early chunks are never lost when a later one fails.
"""
import asyncio
from unittest.mock import MagicMock

import pytest
import requests
from oto_mcp.mcp_errors import McpError


def _tool(name: str):
    from fastmcp import FastMCP
    from oto_mcp.tools import cognism as C

    m = FastMCP("t")
    C.register(m)
    return asyncio.run(m.get_tool(name)).fn


@pytest.fixture
def client(monkeypatch):
    inst = MagicMock()
    monkeypatch.setattr("oto.tools.cognism.client.CognismClient",
                        lambda api_key=None: inst)
    monkeypatch.setattr("oto_mcp.access.resolve_api_key",
                        lambda provider, account=None: ("k", False))
    return inst


def _http(status):
    resp = MagicMock(status_code=status)
    return requests.HTTPError(f"{status}", response=resp)


def _contact_hit(i):
    return {"matchScore": 48, "results": [{
        "id": f"c{i}", "redeemId": f"r{i}", "fullName": f"P {i}", "jobTitle": "CTO",
        "account": {"id": "a", "name": "Acme"},
        "hasEmail": True, "hasMobilePhoneNumbers": False, "hasDirectPhoneNumbers": True,
    }]}


# --- enrich batch ---------------------------------------------------------------

def test_enrich_contacts_batch_receipt(client):
    def enrich(**kw):
        if kw.get("email") == "none@x.io":
            return {"matchScore": 0, "results": []}
        if kw.get("email") == "bad@x.io":
            raise _http(400)
        return _contact_hit(kw["email"][0])
    client.enrich_contact.side_effect = enrich
    out = _tool("cognism_enrich_contact")(items=[
        {"email": "1@x.io"}, {"email": "none@x.io"}, {"email": "bad@x.io"},
        {"email": "4@x.io", "anchor_fields": ["email"]}])
    assert out["total"] == 4 and out["matched"] == 2 and out["unmatched"] == 1
    assert out["failed"][0]["index"] == 2
    assert out["redeem_ids"] == ["r1", "r4"]
    first = out["results"][0]
    assert first["index"] == 0 and first["matchScore"] == 48
    assert first["available"] == ["directPhoneNumbers", "email"]
    assert first["account"] == {"id": "a", "name": "Acme"}
    assert "record" not in first
    assert out["results"][1] == {"index": 1, "match": None}
    assert "SPENDS CREDITS" in out["next_step"]


def test_enrich_batch_full_records_on_request(client):
    client.enrich_contact.return_value = _contact_hit(1)
    out = _tool("cognism_enrich_contact")(items=[{"email": "a@x.io"}], compact=False)
    assert out["results"][0]["record"]["redeemId"] == "r1"


def test_enrich_accounts_batch(client):
    client.enrich_account.return_value = {"matchScore": 50, "results": [
        {"id": "acc1", "name": "Acme", "hasDomain": True, "hasRevenue": False}]}
    out = _tool("cognism_enrich_account")(items=[{"domain": "acme.io"}])
    assert out["account_ids"] == ["acc1"]
    assert out["results"][0]["available"] == ["domain"]


def test_item_without_identity_fails_alone(client):
    client.enrich_contact.return_value = _contact_hit(1)
    out = _tool("cognism_enrich_contact")(items=[{"min_match_score": 40}, {"email": "a@x.io"}])
    assert out["failed"] == [{"index": 0, "error": "no identity field"}]
    assert out["matched"] == 1
    assert client.enrich_contact.call_count == 1


@pytest.mark.parametrize("kwargs, msg", [
    (dict(items=[{"email": "a@x.io"}], email="b@x.io"), "not both"),
    (dict(items=[{"mail": "a@x.io"}]), "unknown key"),
    (dict(items=[]), "non-empty"),
    (dict(items=[{"email": f"{i}@x.io"} for i in range(51)]), "max 50"),
])
def test_batch_refused_before_any_call(client, kwargs, msg):
    with pytest.raises(McpError, match=msg):
        _tool("cognism_enrich_contact")(**kwargs)
    client.enrich_contact.assert_not_called()


def test_bad_key_stops_the_batch(client):
    client.enrich_contact.side_effect = _http(401)
    with pytest.raises(McpError, match="401"):
        _tool("cognism_enrich_contact")(items=[{"email": f"{i}@x.io"} for i in range(10)])


def test_solo_enrich_unchanged(client):
    client.enrich_contact.return_value = _contact_hit(1)
    out = _tool("cognism_enrich_contact")(email="a@x.io")
    assert out == _contact_hit(1)


def test_platform_batch_meters_one_unit_per_item(client, monkeypatch):
    monkeypatch.setattr("oto_mcp.access.resolve_api_key",
                        lambda provider, account=None: ("k", True))
    seen = []
    monkeypatch.setattr("oto_mcp.session_org.note_call_trace",
                        lambda units=1, **kw: seen.append(units))
    client.enrich_contact.return_value = _contact_hit(1)
    _tool("cognism_enrich_contact")(items=[{"email": "a@x.io"}, {"email": "b@x.io"}])
    assert seen == [2]


# --- redeem chunking --------------------------------------------------------------

def test_redeem_45_ids_is_three_calls_merged_contact_shape(client):
    def redeem(*, ids=None, redeem_ids=None, merge_phones_and_locations=False):
        return {"totalResults": len(redeem_ids),
                "results": [{"id": r} for r in redeem_ids]}
    client.redeem_contacts.side_effect = redeem
    ids = [f"r{i}" for i in range(45)]
    out = _tool("cognism_redeem")(op="contact", redeem_ids=ids)
    sizes = [len(c.kwargs["redeem_ids"]) for c in client.redeem_contacts.call_args_list]
    assert sizes == [20, 20, 5]
    assert out["totalResults"] == 45 and len(out["results"]) == 45
    assert out["calls"] == 3 and "failed" not in out


def test_redeem_merges_account_shape(client):
    client.redeem_accounts.side_effect = lambda *, ids=None, redeem_ids=None, **k: {
        "total": len(ids), "result": [{"id": i} for i in ids]}
    out = _tool("cognism_redeem")(op="account", ids=[f"a{i}" for i in range(21)])
    assert out["total"] == 21 and len(out["result"]) == 21


def test_redeem_under_20_is_one_call_answer_untouched(client):
    client.redeem_contacts.return_value = {"total": 1, "result": [{"id": "x"}]}
    out = _tool("cognism_redeem")(op="contact", ids=["x"])
    assert out == {"total": 1, "result": [{"id": "x"}]}


def test_later_chunk_failure_keeps_paid_records(client):
    calls = []

    def redeem(*, ids=None, redeem_ids=None, merge_phones_and_locations=False):
        calls.append(ids)
        if len(calls) == 2:
            raise _http(500)
        return {"total": len(ids), "result": [{"id": i} for i in ids]}
    client.redeem_contacts.side_effect = redeem
    out = _tool("cognism_redeem")(op="contact", ids=[f"c{i}" for i in range(50)])
    assert len(out["result"]) == 30
    assert out["failed"][0]["ids"] == [f"c{i}" for i in range(20, 40)]
    assert "not_attempted" not in out


def test_fatal_mid_batch_lists_unsent(client):
    calls = []

    def redeem(*, ids=None, redeem_ids=None, merge_phones_and_locations=False):
        calls.append(ids)
        if len(calls) == 2:
            raise _http(401)
        return {"total": len(ids), "result": [{"id": i} for i in ids]}
    client.redeem_contacts.side_effect = redeem
    out = _tool("cognism_redeem")(op="contact", ids=[f"c{i}" for i in range(60)])
    assert len(calls) == 2
    assert out["not_attempted"]["ids"] == [f"c{i}" for i in range(40, 60)]


def test_first_chunk_failure_raises(client):
    client.redeem_contacts.side_effect = _http(401)
    with pytest.raises(McpError, match="401"):
        _tool("cognism_redeem")(op="contact", ids=["a"] * 30)


@pytest.mark.parametrize("kwargs, msg", [
    (dict(ids=["a"] * 101), "max 100"),
    (dict(ids=["a"], redeem_ids=["b"]), "not both"),
])
def test_redeem_refused_before_any_call(client, kwargs, msg):
    with pytest.raises(McpError, match=msg):
        _tool("cognism_redeem")(op="contact", **kwargs)
    client.redeem_contacts.assert_not_called()


def test_redeem_meters_one_unit_per_upstream_call(client, monkeypatch):
    monkeypatch.setattr("oto_mcp.access.resolve_api_key",
                        lambda provider, account=None: ("k", True))
    seen = []
    monkeypatch.setattr("oto_mcp.session_org.note_call_trace",
                        lambda units=1, **kw: seen.append(units))
    client.redeem_contacts.side_effect = lambda *, ids=None, **k: {
        "total": len(ids), "result": [{"id": i} for i in ids]}
    _tool("cognism_redeem")(op="contact", ids=[f"c{i}" for i in range(25)])
    assert seen == [2]


def test_redeem_stops_when_time_budget_spent(client, monkeypatch):
    from oto_mcp.tools import cognism as C
    monkeypatch.setattr(C, "_REDEEM_BUDGET_S", -1.0)  # spent after chunk 1
    client.redeem_contacts.side_effect = lambda *, ids=None, **k: {
        "total": len(ids), "result": [{"id": i} for i in ids]}
    out = _tool("cognism_redeem")(op="contact", ids=[f"c{i}" for i in range(80)])
    assert len(out["result"]) == 20
    assert client.redeem_contacts.call_count == 1
    assert out["not_attempted"]["ids"] == [f"c{i}" for i in range(20, 80)]


def test_trim_applies_to_results_shape(client):
    client.redeem_contacts.return_value = {"totalResults": 1, "results": [
        {"account": {"hiringEvent": [{}] * 12}}]}
    out = _tool("cognism_redeem")(op="contact", ids=["x"])
    assert len(out["results"][0]["account"]["hiringEvent"]) == 5
