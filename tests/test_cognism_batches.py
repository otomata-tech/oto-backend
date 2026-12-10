"""Cognism batches: enrich many identities in one call, redeem more than 20 ids.

Cognism has no batch enrich endpoint and its redeem takes 20 ids per request;
the tool loops server-side. What is locked here: the receipt shape, the refusals
BEFORE any call (mixed solo/items, unknown key, caps), the per-item vs fatal
error split, the 20-id chunking with both response shapes, and that credits
already spent on early chunks are never lost when a later one fails.
"""
import asyncio
from types import SimpleNamespace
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
                        lambda provider, account=None, units=1: ("k", False))
    return inst


@pytest.fixture
def platform(monkeypatch):
    """Platform key: records the `units` asked of the resolver (quota checked
    before the call) and the `units` traced (debited after it)."""
    asked, traced = [], []

    def resolve(provider, account=None, units=1):
        asked.append(units)
        return "k", True
    monkeypatch.setattr("oto_mcp.access.resolve_api_key", resolve)
    monkeypatch.setattr("oto_mcp.session_org.note_call_trace",
                        lambda units=None, **kw: traced.append(units))
    return SimpleNamespace(asked=asked, traced=traced)


@pytest.fixture
def clock(monkeypatch):
    """A fake clock in the cognism module only: `clock.t` seconds since the call."""
    from oto_mcp.tools import cognism as C
    c = SimpleNamespace(t=0.0)
    monkeypatch.setattr(C, "time", SimpleNamespace(monotonic=lambda: c.t))
    return c


def _sequential(monkeypatch):
    from oto_mcp.tools import cognism as C
    monkeypatch.setattr(C, "_BULK_CONCURRENCY", 1)


def _records(ids, step=None, clock=None):
    def redeem(*, ids=None, redeem_ids=None, merge_phones_and_locations=False):
        if clock is not None:
            clock.t += step
        vals = ids or redeem_ids
        return {"total": len(vals), "result": [{"id": i} for i in vals]}
    return redeem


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


def test_platform_batch_meters_one_unit_per_item(client, platform):
    client.enrich_contact.return_value = _contact_hit(1)
    _tool("cognism_enrich_contact")(items=[{"email": "a@x.io"}, {"email": "b@x.io"}])
    assert platform.traced == [2]


def test_platform_quota_checked_for_the_whole_enrich_batch(client, platform):
    def enrich(**kw):
        if kw["email"].startswith("bad"):
            raise _http(400)
        return _contact_hit(1)
    client.enrich_contact.side_effect = enrich
    _tool("cognism_enrich_contact")(items=[{"email": f"{i}@x.io"} for i in range(6)]
                                    + [{"email": "bad@x.io"}])
    assert platform.asked == [7]     # before any call: the whole batch
    assert platform.traced == [6]    # after: only the items Cognism answered


def test_item_error_is_the_guided_message(client):
    def enrich(**kw):
        if kw["email"] == "5xx@x.io":
            raise _http(503)
        if kw["email"] == "429@x.io":
            raise _http(429)
        return _contact_hit(1)
    client.enrich_contact.side_effect = enrich
    out = _tool("cognism_enrich_contact")(items=[
        {"email": "5xx@x.io"}, {"email": "429@x.io"}, {"email": "ok@x.io"}])
    errors = {f["index"]: f["error"] for f in out["failed"]}
    assert errors[0].startswith("Cognism returned a server error (503)")
    assert errors[1].startswith("Cognism rate limit reached (429)")


def test_fatal_mid_enrich_keeps_what_was_answered(client, monkeypatch):
    _sequential(monkeypatch)

    def enrich(**kw):
        if kw["email"] != "0@x.io":
            raise _http(401)
        return _contact_hit(0)
    client.enrich_contact.side_effect = enrich
    out = _tool("cognism_enrich_contact")(items=[{"email": f"{i}@x.io"} for i in range(5)])
    assert out["redeem_ids"] == ["r0"]
    assert out["error"].startswith("Cognism key invalid or revoked (401)")
    assert out["failed"] == [{"index": 1, "error": out["error"]}]
    assert out["not_attempted"] == [2, 3, 4]
    assert client.enrich_contact.call_count == 2
    assert out["next_step"].startswith("PARTIAL: 3 item(s)")


def test_enrich_stops_before_the_item_that_could_not_finish(client, clock, monkeypatch):
    _sequential(monkeypatch)

    def enrich(**kw):
        clock.t += 6.0  # 0 → 6 → 12: a 3rd request would end at 12 + 30 > 40
        return _contact_hit(kw["email"][0])
    client.enrich_contact.side_effect = enrich
    out = _tool("cognism_enrich_contact")(items=[{"email": f"{i}@x.io"} for i in range(5)])
    assert client.enrich_contact.call_count == 2
    assert out["total"] == 5 and out["matched"] == 2
    assert out["not_attempted"] == [2, 3, 4]
    assert "error" not in out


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


def test_redeem_meters_one_unit_per_contact_revealed(client, platform):
    # 25 ids submitted, Cognism reveals 23 (two unknown in the 2nd request).
    def redeem(*, ids=None, **k):
        kept = [i for i in ids if i not in ("c23", "c24")]
        return {"total": len(kept), "result": [{"id": i} for i in kept]}
    client.redeem_contacts.side_effect = redeem
    out = _tool("cognism_redeem")(op="contact", ids=[f"c{i}" for i in range(25)])
    assert platform.asked == [25]    # quota checked on every id, before any call
    assert platform.traced == [23]   # debited per record revealed, not per request
    assert out["calls"] == 2


def test_redeem_single_request_meters_per_contact(client, platform):
    client.redeem_contacts.side_effect = _records(None)
    _tool("cognism_redeem")(op="contact", redeem_ids=["r1", "r2", "r3"])
    assert platform.asked == [3] and platform.traced == [3]


def test_redeem_nothing_revealed_debits_nothing(client, platform):
    client.redeem_contacts.return_value = {"total": 0, "result": []}
    _tool("cognism_redeem")(op="contact", ids=["gone"])
    assert platform.traced == [0]


def test_redeem_stops_before_the_chunk_that_could_not_finish(client, clock):
    # Each request takes 6 s: the 3rd would start at 12 s and could end at
    # 12 + 30 > 40 — it is not sent, and `calls` counts the 2 that were.
    client.redeem_contacts.side_effect = _records(None, step=6.0, clock=clock)
    out = _tool("cognism_redeem")(op="contact", ids=[f"c{i}" for i in range(80)])
    assert client.redeem_contacts.call_count == 2
    assert out["calls"] == 2
    assert len(out["result"]) == 40
    assert out["not_attempted"]["ids"] == [f"c{i}" for i in range(40, 80)]
    assert out["next_step"].startswith("PARTIAL: 40 id(s) never sent")


def test_calls_counts_only_requests_sent_after_a_fatal_error(client):
    calls = []

    def redeem(*, ids=None, redeem_ids=None, merge_phones_and_locations=False):
        calls.append(ids)
        if len(calls) == 2:
            raise _http(401)
        return {"total": len(ids), "result": [{"id": i} for i in ids]}
    client.redeem_contacts.side_effect = redeem
    out = _tool("cognism_redeem")(op="contact", ids=[f"c{i}" for i in range(100)])
    assert out["calls"] == 2
    assert out["failed"][0]["error"].startswith("Cognism key invalid or revoked (401)")


def _redeem_failing_at(n_fail, exc):
    """Redeem answering every request but the `n_fail`-th (1-based), which raises."""
    calls = []

    def redeem(*, ids=None, redeem_ids=None, merge_phones_and_locations=False):
        calls.append(ids)
        if len(calls) == n_fail:
            raise exc
        return {"total": len(ids), "result": [{"id": i} for i in ids]}
    return redeem


def _refused_connection():
    from urllib3.exceptions import MaxRetryError, NewConnectionError
    return requests.exceptions.ConnectionError(
        MaxRetryError(None, "/contact/redeem", NewConnectionError(None, "refused")))


@pytest.mark.parametrize("exc", [
    _http(502), requests.exceptions.ReadTimeout("read timed out"),
    requests.exceptions.ConnectionError("Connection aborted: RemoteDisconnected"),
], ids=["5xx", "read-timeout", "cut-after-send"])
def test_ambiguous_chunk_is_counted_and_named_maybe_spent(client, platform, exc):
    client.redeem_contacts.side_effect = _redeem_failing_at(2, exc)
    out = _tool("cognism_redeem")(op="contact", ids=[f"c{i}" for i in range(45)])
    lost = [f"c{i}" for i in range(20, 40)]
    assert out["maybe_spent"] == {"ids": lost}
    assert out["failed"][0]["maybe_spent"] is True
    assert "MAYBE CHARGED: 20 id(s)" in out["next_step"]
    revealed = len(out["result"])
    # revealed + maybe spent; never-sent ids (after a fatal timeout/cut) count nothing
    assert platform.traced == [revealed + 20]
    if "not_attempted" in out:
        assert revealed == 20 and out["not_attempted"] == {"ids": [f"c{i}" for i in range(40, 45)]}
    else:
        assert revealed == 25


@pytest.mark.parametrize("exc", [_http(400), _http(404), _http(422), _http(429),
                                 _refused_connection()],
                         ids=["400", "404", "422", "429", "connection-refused"])
def test_frank_refusal_is_not_counted(client, platform, exc):
    client.redeem_contacts.side_effect = _redeem_failing_at(2, exc)
    out = _tool("cognism_redeem")(op="contact", ids=[f"c{i}" for i in range(45)])
    assert "maybe_spent" not in out
    assert out["failed"][0]["maybe_spent"] is False
    assert platform.traced == [len(out["result"])]
    assert "refused before any charge" in out["next_step"]


def test_single_request_lost_answer_is_a_receipt_not_an_error(client, platform):
    client.redeem_contacts.side_effect = requests.exceptions.ReadTimeout("read timed out")
    out = _tool("cognism_redeem")(op="contact", ids=["a", "b", "c"])
    assert out["result"] == [] and out["calls"] == 1
    assert out["maybe_spent"] == {"ids": ["a", "b", "c"]}
    assert platform.traced == [3]


def test_single_request_frank_refusal_raises_and_debits_nothing(client, platform):
    client.redeem_contacts.side_effect = _http(403)
    with pytest.raises(McpError):
        _tool("cognism_redeem")(op="contact", ids=["a"])
    assert platform.traced == []


def test_client_timeout_copy_matches_oto_core():
    from oto.tools.cognism.client import CognismClient
    from oto_mcp.tools import cognism as C
    assert C._CLIENT_TIMEOUT_S == CognismClient.TIMEOUT
    assert C._CLIENT_TIMEOUT_S < C._DEADLINE_S < 45


def test_trim_applies_to_results_shape(client):
    client.redeem_contacts.return_value = {"totalResults": 1, "results": [
        {"account": {"hiringEvent": [{}] * 12}}]}
    out = _tool("cognism_redeem")(op="contact", ids=["x"])
    assert len(out["results"][0]["account"]["hiringEvent"]) == 5
