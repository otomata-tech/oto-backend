"""`hubspot_sequence` (lecture) et `hubspot_sequence_enroll` (envoi) — séquences HubSpot.

Le client est mocké (classe `HubSpotClient`), comme `test_hubspot_visits.py`. Ce que ces
tests figent : la paire lecture/envoi et ses annotations, la validation (un seul de
`contact_id`/`contact_ids`, plafond du lot), les pré-contrôles par contact (sans email,
désabonné, hard bounce, déjà inscrit, introuvable) qui tournent aussi en `dry_run`, et
l'arrêt du lot sur un refus qui frapperait tous les contacts (401/403/429, scope manquant).
"""
from __future__ import annotations

import asyncio
from unittest.mock import MagicMock

import pytest

from oto_mcp.mcp_errors import McpError
from oto_mcp.tools import hubspot_sequences as Q
from oto_mcp.tools.lecture import ENVOI, LECTURE


def _err(status, body=None):
    from oto.tools.common.errors import UpstreamHTTPError
    return UpstreamHTTPError(status, body or {"message": f"refused {status}"}, service="hubspot")


def _contact(email="a@acme.test", **props):
    return {"id": "1", "properties": {"email": email, **props}}


@pytest.fixture
def client(monkeypatch):
    import oto.tools.hubspot.client as hs

    inst = MagicMock()
    inst.get_object.return_value = _contact()
    inst.get_contact_enrollment.side_effect = _err(404)
    inst.enroll_in_sequence.side_effect = lambda s, c, e, **k: {
        "id": f"enr-{c}", "toEmail": "a@acme.test", "enrolledAt": "2026-12-17T10:00:00Z"}
    monkeypatch.setattr(hs, "HubSpotClient", lambda *a, **k: inst)
    monkeypatch.setattr("oto_mcp.auth.hubspot.bearer", lambda *a, **k: "k")
    monkeypatch.setattr(Q, "_PAUSE_S", 0)
    return inst


def _tools():
    from fastmcp import FastMCP
    m = FastMCP("t")
    Q.register(m)
    return {t.name: t for t in asyncio.run(m._list_tools())}


def _tool(name):
    return _tools()[name].fn


# --- surface -------------------------------------------------------------------

def test_two_tools_reader_and_sender_with_descriptions():
    tools = _tools()
    assert set(tools) == {"hubspot_sequence", "hubspot_sequence_enroll"}
    assert tools["hubspot_sequence"].annotations == LECTURE
    assert tools["hubspot_sequence_enroll"].annotations == ENVOI
    for t in tools.values():
        assert t.description and "automation.sequences" in t.description


def test_the_scopes_are_known_to_the_scope_reference():
    from oto_mcp.tools import hubspot_scopes as S
    assert S.known_scope("automation.sequences.read")
    assert S.known_scope("automation.sequences.enrollments.write")
    assert "sequences" not in S.SCOPES          # never measured by the connection probe


def test_the_provider_serves_the_module():
    from oto_mcp.providers.hubspot import CONNECTOR
    assert "hubspot_sequences" in CONNECTOR.modules


# --- reads ---------------------------------------------------------------------

def test_list_returns_compact_rows_and_the_cursor(client):
    client.list_sequences.return_value = {
        "total": 2, "paging": {"next": {"after": "x"}},
        "results": [{"id": "1", "name": "Outbound", "userId": "9", "folderId": None,
                     "createdAt": "c", "updatedAt": "u", "extra": "dropped"}]}
    out = _tool("hubspot_sequence")(op="list", user_id="9", limit=500)
    client.list_sequences.assert_called_once_with(user_id="9", limit=100, after=None)
    assert out["results"] == [{"id": "1", "name": "Outbound", "userId": "9",
                               "createdAt": "c", "updatedAt": "u"}]
    assert out["total"] == 2 and out["paging"]["next"]["after"] == "x"


def test_get_counts_the_steps(client):
    client.get_sequence.return_value = {"id": "5", "steps": [{}, {}, {}]}
    out = _tool("hubspot_sequence")(op="get", sequence_id="5")
    assert out["steps_count"] == 3


@pytest.mark.parametrize("op", ["get", "enrollment_status"])
def test_reads_require_their_id(client, op):
    with pytest.raises(McpError):
        _tool("hubspot_sequence")(op=op)


def test_enrollment_status_404_reads_not_enrolled(client):
    out = _tool("hubspot_sequence")(op="enrollment_status", contact_id="33")
    assert out["enrolled"] is False


def test_enrollment_status_enrolled(client):
    client.get_contact_enrollment.side_effect = None
    client.get_contact_enrollment.return_value = {"id": "e1", "sequenceId": "5",
                                                  "sequenceName": "Outbound"}
    out = _tool("hubspot_sequence")(op="enrollment_status", contact_id="33")
    assert out["enrolled"] is True and out["sequenceId"] == "5"


def test_a_missing_scope_on_a_read_names_the_scope(client):
    client.list_sequences.side_effect = _err(403, {"category": "MISSING_SCOPES", "message": "x"})
    with pytest.raises(McpError) as e:
        _tool("hubspot_sequence")(op="list")
    assert "automation.sequences.read" in str(e.value)


# --- enroll --------------------------------------------------------------------

def _enroll(**kw):
    kw.setdefault("sequence_id", "5")
    kw.setdefault("sender_email", "rep@acme.test")
    return _tool("hubspot_sequence_enroll")(**kw)


def test_exactly_one_of_contact_id_or_contact_ids(client):
    with pytest.raises(McpError):
        _enroll()
    with pytest.raises(McpError):
        _enroll(contact_id="1", contact_ids=["2"])


def test_the_batch_is_capped(client):
    with pytest.raises(McpError) as e:
        _enroll(contact_ids=[str(i) for i in range(Q.ENROLL_MAX + 1)])
    assert "at most" in str(e.value)
    client.enroll_in_sequence.assert_not_called()


def test_sender_email_is_required(client):
    with pytest.raises(McpError):
        _enroll(contact_id="1", sender_email="nope")


def test_one_contact_is_enrolled_with_the_given_sender(client):
    out = _enroll(contact_id="33", user_id="9")
    client.enroll_in_sequence.assert_called_once_with(
        "5", "33", "rep@acme.test", user_id="9", sender_alias_address=None)
    assert out["succeeded"] == 1 and out["enrolled"][0]["enrollment_id"] == "enr-33"


def test_prechecks_skip_with_their_reason(client):
    def contact(_t, cid, properties=None):
        return {"no": _contact(email=None),
                "unsub": _contact(hs_email_optout="true"),
                "bounce": _contact(hs_email_hard_bounce_reason_enum="BOUNCED_MAILBOX"),
                "ok": _contact()}.get(cid) or (_ for _ in ()).throw(_err(404))
    client.get_object.side_effect = contact
    out = _enroll(contact_ids=["no", "unsub", "bounce", "gone", "ok"])
    reasons = {s["contact_id"]: s["reason"] for s in out["skipped"]}
    assert reasons == {"no": "no_email", "unsub": "unsubscribed", "bounce": "hard_bounced",
                       "gone": "contact_not_found"}
    assert [e["contact_id"] for e in out["enrolled"]] == ["ok"]


def test_already_enrolled_is_skipped(client):
    client.get_contact_enrollment.side_effect = None
    client.get_contact_enrollment.return_value = {"sequenceId": "7", "sequenceName": "Other"}
    out = _enroll(contact_id="33")
    assert out["skipped"][0]["reason"] == "already_enrolled"
    assert out["skipped"][0]["sequence_id"] == "7"
    client.enroll_in_sequence.assert_not_called()


def test_dry_run_prechecks_but_enrolls_nobody(client):
    out = _enroll(contact_ids=["1", "2"], dry_run=True)
    assert out["dry_run"] is True and out["would_enroll"] == ["1", "2"]
    client.enroll_in_sequence.assert_not_called()


def test_a_per_contact_400_is_reported_and_the_batch_goes_on(client):
    def enroll(s, c, e, **k):
        if c == "1":
            raise _err(400, {"message": "contact cannot be enrolled"})
        return {"id": f"enr-{c}"}
    client.enroll_in_sequence.side_effect = enroll
    out = _enroll(contact_ids=["1", "2"])
    assert out["failed"] == [{"contact_id": "1", "status": 400,
                              "error": "contact cannot be enrolled"}]
    assert out["succeeded"] == 1 and "stopped" not in out


@pytest.mark.parametrize("status,stopped", [(401, "token_refused"), (403, "forbidden"),
                                            (429, "rate_limited")])
def test_a_refusal_for_everyone_stops_the_batch(client, status, stopped):
    client.enroll_in_sequence.side_effect = _err(status)
    out = _enroll(contact_ids=["1", "2", "3"])
    assert out["stopped"] == stopped
    assert out["not_attempted"] == ["2", "3"]
    assert client.enroll_in_sequence.call_count == 1


def test_a_missing_enroll_scope_is_a_named_refusal(client):
    client.enroll_in_sequence.side_effect = _err(403, {"category": "MISSING_SCOPES", "message": "x"})
    with pytest.raises(McpError) as e:
        _enroll(contact_id="1")
    assert "automation.sequences.enrollments.write" in str(e.value)


def test_the_time_budget_leaves_the_rest_not_attempted(client, monkeypatch):
    ticks = iter([0.0, 0.0, 100.0, 100.0])
    monkeypatch.setattr(Q, "_now", lambda: next(ticks, 100.0))
    out = _enroll(contact_ids=["1", "2", "3"])
    assert out["succeeded"] == 1
    assert out["stopped"] == "time_budget" and out["not_attempted"] == ["2", "3"]


def test_a_missing_contacts_scope_in_the_precheck_names_the_contacts_scope(client):
    client.get_object.side_effect = _err(403, {"category": "MISSING_SCOPES", "message": "x"})
    with pytest.raises(McpError) as e:
        _enroll(contact_id="1")
    assert "crm.objects.contacts.read" in str(e.value)
    assert "enrollments.write" not in str(e.value)
    client.enroll_in_sequence.assert_not_called()


def test_a_missing_read_scope_on_the_status_precheck_names_the_read_scope(client):
    client.get_contact_enrollment.side_effect = _err(403, {"category": "MISSING_SCOPES",
                                                           "message": "x"})
    with pytest.raises(McpError) as e:
        _enroll(contact_id="1")
    assert "automation.sequences.read" in str(e.value)
