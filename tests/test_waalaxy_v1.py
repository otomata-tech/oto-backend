"""Waalaxy `/v1` — le lecteur `waalaxy`.

Verrouille : son annotation, chaque op déléguée à la bonne méthode du client, les
replis sur les routes dépréciées quand le plan est sous Advanced (listes, campagnes,
et seulement elles), le refus nommé du plan pour les autres ops, le refus d'un
argument vide. Client mocké (classe), aucun appel réel.
"""
import asyncio
from unittest.mock import patch

import pytest

from oto_mcp.mcp_errors import McpError


@pytest.fixture(autouse=True)
def _fake_key(monkeypatch):
    monkeypatch.setattr(
        "oto_mcp.access.resolve_api_key", lambda provider, account=None: ("k", False))


@pytest.fixture()
def tools():
    """(read fn, client instance mock)."""
    from fastmcp import FastMCP
    from oto_mcp.tools import waalaxy

    with patch("oto.tools.waalaxy.client.WaalaxyClient") as cls:
        m = FastMCP("t")
        waalaxy.register(m)
        read = asyncio.run(m.get_tool("waalaxy")).fn
        yield read, cls.return_value


def _plan_error():
    from oto.tools.common.errors import UpstreamHTTPError
    from oto.tools.waalaxy.client import WaalaxyPlanUpgradeRequired
    return WaalaxyPlanUpgradeRequired(UpstreamHTTPError(
        403, {"code": "PLAN_UPGRADE_REQUIRED", "detail": "Advanced"}, service="waalaxy"))


def test_reader_annotations():
    from fastmcp import FastMCP
    from oto_mcp.tools import waalaxy

    m = FastMCP("t")
    waalaxy.register(m)
    tools = {t.name: t for t in asyncio.run(m.list_tools())}
    assert tools["waalaxy"].annotations.readOnlyHint is True
    assert tools["waalaxy"].description


def test_client_exposes_every_method_the_reader_calls():
    import re
    from pathlib import Path

    from oto.tools.waalaxy.client import WaalaxyClient
    import oto_mcp.tools.waalaxy_v1 as mod

    src = Path(mod.__file__).read_text(encoding="utf-8")
    called = set(re.findall(r"c\(\)\.(\w+)\(", src))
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
    read, inst = tools
    getattr(inst, method).return_value = {"ok": True}
    assert read(**kwargs) == {"ok": True}
    assert getattr(inst, method).call_args.args == args


def test_read_pagination_and_filters_pass_through(tools):
    read, inst = tools
    inst.search_prospects.return_value = {"items": [], "hasMore": False}
    read(op="prospects", prospect_list_id="l1", filters={"inCampaign": False}, offset=100,
         limit=100)
    assert inst.search_prospects.call_args.kwargs == {
        "prospect_list_id": "l1", "search": None, "filters": {"inCampaign": False},
        "sort": None, "offset": 100, "limit": 100}


def test_read_requires_its_ids(tools):
    read, _ = tools
    with pytest.raises(McpError, match="campaign_id"):
        read(op="campaign")
    with pytest.raises(McpError, match="date_from"):
        read(op="stats")


def test_lists_fall_back_to_legacy_below_advanced(tools):
    read, inst = tools
    inst.list_prospect_lists_page.side_effect = _plan_error()
    inst.list_prospect_lists.return_value = [
        {"_id": "l1", "name": "Webinar", "totalProspects": 3},
        {"_id": "l2", "name": "Other", "totalProspects": 0, "doNotContact": True}]
    out = read(op="lists", search="web")
    assert out["api"] == "legacy" and out["total"] == 1 and out["hasMore"] is False
    assert out["items"] == [{"id": "l1", "name": "Webinar", "totalProspects": 3,
                             "doNotContact": False, "iconColor": None}]


def test_campaigns_fall_back_and_page_locally(tools):
    read, inst = tools
    inst.list_campaigns_page.side_effect = _plan_error()
    inst.list_campaigns.return_value = {"total": 3, "campaigns": [
        {"_id": "a", "name": "A"}, {"_id": "b", "name": "B"}, {"_id": "c", "name": "C"}]}
    out = read(op="campaigns", limit=2)
    assert [i["id"] for i in out["items"]] == ["a", "b"] and out["hasMore"] is True
    assert len(read(op="campaigns", state=["running", "paused"])["items"]) == 3
    for state in (["archived"], ["paused"], ["running"], ["running", "archived"]):
        with pytest.raises(McpError, match="filtering campaigns by `state`"):
            read(op="campaigns", state=state)


@pytest.mark.parametrize("kwargs", [
    {"op": "prospects", "prospect_list_id": ""},
    {"op": "prospects", "prospect_list_id": " "},
    {"op": "filter_options", "filter": "tags", "prospect_list_id": ""},
    {"op": "stats", "date_from": "2026-11-01", "campaign_ids": []},
    {"op": "stats", "date_from": "2026-11-01", "campaign_id": ""},
    {"op": "campaign_prospects", "campaign_id": "c1", "step_id": ""},
    {"op": "campaigns", "state": []},
])
def test_an_empty_argument_is_refused_never_ignored(tools, kwargs):
    read, *_, inst = tools
    with pytest.raises(McpError, match="is empty: give a value, or leave it out"):
        read(**kwargs)
    assert inst.method_calls == []


def test_other_ops_name_the_plan(tools):
    read, inst = tools
    inst.get_stats.side_effect = _plan_error()
    with pytest.raises(McpError, match="Advanced plan"):
        read(op="stats", date_from="2026-11-01")


def test_rate_limit_message_carries_the_wait(tools):
    from oto.tools.common.errors import UpstreamHTTPError
    read, inst = tools
    inst.get_credits.side_effect = UpstreamHTTPError(429, {"code": "RATE_LIMITED"},
                                                     service="waalaxy", retry_after=1800)
    with pytest.raises(McpError, match="in 1800 s"):
        read(op="credits")


def test_list_ops_leave_heavy_fields_out_unless_full(tools):
    read, inst = tools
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
