"""Waalaxy `/v1` — la paire `waalaxy` (lecture) / `waalaxy_act` (acte).

Verrouille : les annotations de la paire, chaque op déléguée à la bonne méthode
du client, les replis sur les routes dépréciées quand le plan est sous Advanced
(listes, campagnes, import — et seulement eux), le refus nommé du plan pour les
autres ops, la distinction FORBIDDEN (clé en lecture seule) / plan, les dry_run
(aucune écriture, état courant lu), le reçu d'import par item et la traduction
vers la route dépréciée. Client mocké (classe), aucun appel réel.
"""
import asyncio
from unittest.mock import patch

import pytest

from oto_mcp.mcp_errors import McpError

URL = "https://www.linkedin.com/in/jane-doe"
_BUILDERS = ("build_import_by_url_body", "build_move_body", "build_do_not_contact_body",
             "build_delete_prospects_body", "build_create_campaign_body", "build_import_body",
             "build_working_settings_body", "build_add_prospects_body")


@pytest.fixture(autouse=True)
def _fake_key(monkeypatch):
    monkeypatch.setattr(
        "oto_mcp.access.resolve_api_key", lambda provider, account=None: ("k", False))


@pytest.fixture()
def tools():
    """(read fn, act fn, client instance mock) — builders kept real (pure)."""
    from fastmcp import FastMCP
    from oto.tools.waalaxy.client import WaalaxyClient as real
    from oto_mcp.tools import waalaxy

    with patch("oto.tools.waalaxy.client.WaalaxyClient") as cls:
        for b in _BUILDERS:
            setattr(cls, b, staticmethod(getattr(real, b)))
        m = FastMCP("t")
        waalaxy.register(m)
        read = asyncio.run(m.get_tool("waalaxy")).fn
        act = asyncio.run(m.get_tool("waalaxy_act")).fn
        yield read, act, cls.return_value


def _plan_error():
    from oto.tools.common.errors import UpstreamHTTPError
    from oto.tools.waalaxy.client import WaalaxyPlanUpgradeRequired
    return WaalaxyPlanUpgradeRequired(UpstreamHTTPError(
        403, {"code": "PLAN_UPGRADE_REQUIRED", "detail": "Advanced"}, service="waalaxy"))


def test_pair_annotations():
    from fastmcp import FastMCP
    from oto_mcp.tools import waalaxy

    m = FastMCP("t")
    waalaxy.register(m)
    tools = {t.name: t for t in asyncio.run(m.list_tools())}
    assert tools["waalaxy"].annotations.readOnlyHint is True
    a = tools["waalaxy_act"].annotations
    assert (a.readOnlyHint, a.destructiveHint, a.openWorldHint) == (False, True, True)
    assert tools["waalaxy"].description and tools["waalaxy_act"].description


def test_client_exposes_every_method_the_pair_calls():
    import re
    from pathlib import Path

    from oto.tools.waalaxy.client import WaalaxyClient
    import oto_mcp.tools.waalaxy_v1 as mod

    src = Path(mod.__file__).read_text(encoding="utf-8")
    called = set(re.findall(r"c\(\)\.(\w+)\(", src)) | set(re.findall(r"WaalaxyClient\.(\w+)\(", src))
    assert called
    for meth in called:
        assert callable(getattr(WaalaxyClient, meth, None)), f"WaalaxyClient.{meth} manquant"


@pytest.mark.parametrize("kwargs,method,args", [
    ({"op": "account"}, "get_connection", ()),
    ({"op": "list", "prospect_list_id": "l1"}, "get_prospect_list", ("l1",)),
    ({"op": "campaign", "campaign_id": "c1"}, "get_campaign", ("c1",)),
    ({"op": "prospect", "prospect_id": "p1"}, "get_prospect", ("p1",)),
    ({"op": "custom_variables"}, "list_custom_variables", ()),
    ({"op": "email_search", "prospect_id": "p1"}, "get_prospect_email_search", ("p1",)),
    ({"op": "message_template", "message_template_id": "t1"}, "get_message_template", ("t1",)),
    ({"op": "current_import"}, "get_current_import", ()),
    ({"op": "working_settings"}, "get_working_settings", ()),
    ({"op": "next_invoice"}, "get_next_invoice", ()),
    ({"op": "credits"}, "get_credits", ()),
    ({"op": "stats", "date_from": "2026-11-01"}, "get_stats", ("2026-11-01",)),
    ({"op": "daily_stats", "action_type": "email", "date_from": "2026-11-01"},
     "get_daily_action_stats", ("email", "2026-11-01")),
])
def test_read_ops_delegate(tools, kwargs, method, args):
    read, _, inst = tools
    getattr(inst, method).return_value = {"ok": True}
    assert read(**kwargs) == {"ok": True}
    assert getattr(inst, method).call_args.args == args


def test_read_pagination_and_filters_pass_through(tools):
    read, _, inst = tools
    inst.search_prospects.return_value = {"items": [], "hasMore": False}
    read(op="prospects", prospect_list_id="l1", filters={"inCampaign": False}, offset=100,
         limit=100)
    assert inst.search_prospects.call_args.kwargs == {
        "prospect_list_id": "l1", "search": None, "filters": {"inCampaign": False},
        "sort": None, "offset": 100, "limit": 100}


def test_read_requires_its_ids(tools):
    read, _, _ = tools
    with pytest.raises(McpError, match="campaign_id"):
        read(op="campaign")
    with pytest.raises(McpError, match="date_from"):
        read(op="stats")


def test_lists_fall_back_to_legacy_below_advanced(tools):
    read, _, inst = tools
    inst.list_prospect_lists_page.side_effect = _plan_error()
    inst.list_prospect_lists.return_value = [
        {"_id": "l1", "name": "Webinar", "totalProspects": 3},
        {"_id": "l2", "name": "Other", "totalProspects": 0, "doNotContact": True}]
    out = read(op="lists", search="web")
    assert out["api"] == "legacy" and out["total"] == 1 and out["hasMore"] is False
    assert out["items"] == [{"id": "l1", "name": "Webinar", "totalProspects": 3,
                             "doNotContact": False, "iconColor": None}]


def test_campaigns_fall_back_and_page_locally(tools):
    read, _, inst = tools
    inst.list_campaigns_page.side_effect = _plan_error()
    inst.list_campaigns.return_value = {"total": 3, "campaigns": [
        {"_id": "a", "name": "A"}, {"_id": "b", "name": "B"}, {"_id": "c", "name": "C"}]}
    out = read(op="campaigns", limit=2)
    assert [i["id"] for i in out["items"]] == ["a", "b"] and out["hasMore"] is True
    with pytest.raises(McpError, match="archived"):
        read(op="campaigns", state=["archived"])


def test_other_ops_name_the_plan(tools):
    read, act, inst = tools
    inst.get_stats.side_effect = _plan_error()
    with pytest.raises(McpError, match="Advanced plan"):
        read(op="stats", date_from="2026-11-01")
    inst.pause_campaign.side_effect = _plan_error()
    with pytest.raises(McpError, match="Advanced plan"):
        act(op="set_campaign_state", campaign_id="c1", state="paused")


def test_read_only_key_is_not_reported_as_plan_or_bad_key(tools):
    from oto.tools.common.errors import UpstreamHTTPError
    _, act, inst = tools
    inst.create_prospect_list.side_effect = UpstreamHTTPError(
        403, {"code": "FORBIDDEN", "detail": "read-only"}, service="waalaxy")
    with pytest.raises(McpError, match="read-only"):
        act(op="create_list", name="x")


def test_rate_limit_message_carries_the_wait(tools):
    from oto.tools.common.errors import UpstreamHTTPError
    read, _, inst = tools
    inst.get_credits.side_effect = UpstreamHTTPError(429, {"code": "RATE_LIMITED"},
                                                     service="waalaxy", retry_after=1800)
    with pytest.raises(McpError, match="in 1800 s"):
        read(op="credits")


def test_import_v1_receipt(tools):
    _, act, inst = tools
    inst.import_prospects_by_url.return_value = {"results": [
        {"linkedinUrl": URL, "prospectId": "p1", "importStatus": "success",
         "campaignStatus": "success"},
        {"linkedinUrl": URL + "2", "importStatus": "duplicated_prospect", "message": "dup"},
        {"linkedinUrl": URL + "3", "prospectId": "p3", "importStatus": "success",
         "campaignStatus": "already_in_campaign"}]}
    out = act(op="import_prospects", prospect_list_id="l1", campaign_id="c1",
              prospects=[{"linkedinUrl": URL}, {"linkedinUrl": URL + "2"},
                         {"linkedinUrl": URL + "3"}])
    assert (out["api"], out["total"], out["imported"], out["enrolled"]) == ("v1", 3, 2, 1)
    assert [f["code"] for f in out["failed"]] == ["duplicated_prospect", "already_in_campaign"]
    assert out["items"][0] == {"index": 0, "url": URL, "status": "success", "prospect_id": "p1",
                               "campaign_status": "success"}
    inst.add_prospects.assert_not_called()


def test_import_falls_back_to_legacy_route_with_translated_fields(tools):
    _, act, inst = tools
    inst.import_prospects_by_url.side_effect = _plan_error()
    inst.add_prospects.return_value = {"result": [
        {"importCode": "success", "prospect": {"_id": "p1", "profile": {}}}]}
    out = act(op="import_prospects", prospect_list_id="l1", allow_duplicates=True,
              prospects=[{"linkedinUrl": URL, "firstName": "Jane", "company": "Acme",
                          "customVariables": [{"label": "a", "value": "b"}]}])
    assert out["api"] == "legacy" and out["imported"] == 1 and out["items"][0]["prospect_id"] == "p1"
    args, kwargs = inst.add_prospects.call_args
    assert args == ([{"url": URL, "customProfile": {"firstName": "Jane",
                                                     "company": {"name": "Acme"}},
                      "customVariables": [{"label": "a", "value": "b"}]}], "l1")
    assert kwargs["can_create_duplicates"] is True and kwargs["origin"] == "oto"


def test_import_guards_and_dry_run(tools):
    _, act, inst = tools
    with pytest.raises(McpError, match="LinkedIn"):
        act(op="import_prospects", prospect_list_id="l1",
            prospects=[{"linkedinUrl": "https://acme.com"}])
    with pytest.raises(McpError, match="100"):
        act(op="import_prospects", prospect_list_id="l1", prospects=[{"linkedinUrl": URL}] * 101)
    out = act(op="import_prospects", prospect_list_id="l1", prospects=[{"linkedinUrl": URL}],
              dry_run=True)
    assert out["dry_run"] is True
    assert out["would_send"] == {"prospects": [{"linkedinUrl": URL}], "prospectListId": "l1",
                                 "integrationName": "oto"}
    inst.import_prospects_by_url.assert_not_called()
    inst.add_prospects.assert_not_called()


@pytest.mark.parametrize("kwargs,read_method,write_method", [
    ({"op": "delete_list", "prospect_list_id": "l1"}, "get_prospect_list", "delete_prospect_list"),
    ({"op": "archive_campaign", "campaign_id": "c1"}, "get_campaign", "archive_campaign"),
    ({"op": "delete_prospects", "prospect_list_id": "l1", "prospect_ids": ["p1"],
      "prospects_in_campaign": "skip"}, "get_prospect_list", "delete_prospects"),
    ({"op": "set_do_not_contact", "prospect_list_id": "l1", "prospect_ids": ["p1"],
      "prospects_in_campaign": "remove_from_campaign"}, "get_prospect_list",
     "mark_prospects_do_not_contact"),
    ({"op": "move_prospects", "prospect_list_id": "l1", "to_prospect_list_id": "l2",
      "prospect_ids": ["p1"]}, "get_prospect_list", "move_prospects"),
    ({"op": "add_to_campaign", "campaign_id": "c1", "prospect_list_id": "l1",
      "prospect_ids": ["p1"]}, "get_campaign", "add_prospects_to_campaign"),
    ({"op": "delete_message_template", "message_template_id": "t1"}, "get_message_template",
     "delete_message_template"),
    ({"op": "replace_working_settings", "timezone": "Europe/Paris",
      "days": [{"day": "monday", "start": "09:00", "end": "18:00"}]}, "get_working_settings",
     "update_working_settings"),
    ({"op": "request_email", "prospect_id": "p1"}, "get_credits", "find_prospect_email"),
])
def test_dry_run_reads_current_state_and_writes_nothing(tools, kwargs, read_method, write_method):
    _, act, inst = tools
    getattr(inst, read_method).return_value = {"current": True}
    out = act(dry_run=True, **kwargs)
    assert out["dry_run"] is True and {"current": True} in out.values()
    getattr(inst, write_method).assert_not_called()


def test_destructive_ops_require_the_in_campaign_choice(tools):
    _, act, inst = tools
    with pytest.raises(McpError, match="prospects_in_campaign"):
        act(op="delete_prospects", prospect_list_id="l1", prospect_ids=["p1"])
    with pytest.raises(McpError, match="prospects_in_campaign"):
        act(op="set_do_not_contact", prospect_list_id="l1", prospect_ids=["p1"],
            prospects_in_campaign="delete")
    inst.delete_prospects.assert_not_called()


def test_update_prospect_dry_run_is_a_diff(tools):
    _, act, inst = tools
    inst.get_prospect.return_value = {"id": "p1", "company": "Old", "email": "a@b.co"}
    out = act(op="update_prospect", prospect_id="p1", fields={"company": "New", "email": "a@b.co"},
              dry_run=True)
    assert out["changes"] == {"company": {"from": "Old", "to": "New"}}
    inst.update_prospect.assert_not_called()


def test_create_campaign_dry_run_and_call(tools):
    _, act, inst = tools
    kw = dict(op="create_campaign", name="W", sequence_template_id="s1",
              steps=[{"stepId": "3", "messageTemplateId": "t1"}], prospect_list_id="l1")
    out = act(dry_run=True, **kw)
    assert out["would_send"]["sequenceTemplateId"] == "s1" and "launches" in out["warning"]
    inst.create_campaign.assert_not_called()
    inst.create_campaign.return_value = {"id": "c1"}
    assert act(**kw) == {"id": "c1"}


def test_set_campaign_state(tools):
    _, act, inst = tools
    inst.resume_campaign.return_value = {"requestedState": "running"}
    assert act(op="set_campaign_state", campaign_id="c1", state="running")["requestedState"] == "running"
    with pytest.raises(McpError, match="archive_campaign"):
        act(op="set_campaign_state", campaign_id="c1", state="archived")
    inst.archive_campaign.assert_not_called()


def test_simple_writes_delegate(tools):
    _, act, inst = tools
    act(op="set_state", prospect_id="p1", state="interested")
    inst.set_prospect_state.assert_called_once_with("p1", "interested")
    act(op="update_campaign_step", campaign_id="c1", step_id="4", delay=2)
    assert inst.update_campaign_step.call_args.kwargs["delay"] == 2
    act(op="cancel_import", import_id="i1")
    inst.cancel_import.assert_called_once_with("i1")
    with pytest.raises(McpError, match="name"):
        act(op="create_list")


@pytest.mark.parametrize("kwargs,method", [
    ({"op": "set_campaign_state", "campaign_id": "c1", "state": "running"}, "resume_campaign"),
    ({"op": "create_list", "name": "x"}, "create_prospect_list"),
    ({"op": "cancel_import", "import_id": "i1"}, "cancel_import"),
    ({"op": "update_campaign_step", "campaign_id": "c1", "step_id": "4", "delay": 1},
     "update_campaign_step"),
])
def test_dry_run_on_an_op_without_preview_is_refused_never_ignored(tools, kwargs, method):
    _, act, inst = tools
    with pytest.raises(McpError, match="dry_run is not available"):
        act(dry_run=True, **kwargs)
    getattr(inst, method).assert_not_called()


def test_every_previewing_op_is_an_act_op():
    from typing import get_args
    from oto_mcp.tools.waalaxy_v1 import DRY_RUN_OPS, ActOp
    assert DRY_RUN_OPS <= set(get_args(ActOp))


def test_update_prospect_dry_run_validates_like_the_call(tools):
    _, act, inst = tools
    with pytest.raises(McpError, match="unknown prospect fields"):
        act(op="update_prospect", prospect_id="p1", fields={"phone": "1"}, dry_run=True)
    inst.get_prospect.assert_not_called()


def test_list_ops_leave_heavy_fields_out_unless_full(tools):
    read, _, inst = tools
    inst.search_prospects.return_value = {"items": [{"id": "p1", "headline": "h" * 300,
                                                     "customVariables": [], "company": "A"}],
                                          "hasMore": False}
    assert read(op="prospects")["items"] == [{"id": "p1", "company": "A"}]
    assert "headline" in read(op="prospects", full=True)["items"][0]
    inst.list_message_templates.return_value = {"items": [{"id": "t1", "name": "n",
                                                           "type": "email", "body": "<p>x</p>"}],
                                                "hasMore": False}
    assert read(op="message_templates", type="email")["items"] == [
        {"id": "t1", "name": "n", "type": "email"}]
