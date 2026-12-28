"""Waalaxy public API `/v1` — `waalaxy`, the connector's reader (`tools/lecture.py`).

Registered by `tools/waalaxy.register`, which also keeps serving the three
historical tools on the deprecated routes (`waalaxy_prospect_list`,
`waalaxy_campaign`, `waalaxy_prospect(op="add")`), for keys below the Advanced plan
and for saved tool lists that name them.

**Plan**: every `/v1` route needs the Waalaxy Advanced plan (403
`PLAN_UPGRADE_REQUIRED`, typed by the client as `WaalaxyPlanUpgradeRequired`).
Two ops FALL BACK to the deprecated routes, which answer for any plan with an
API key, and say so (`"api": "legacy"`):
- `waalaxy(op="lists")` → `GET /prospectLists/getProspectLists`;
- `waalaxy(op="campaigns")` → `GET /campaigns/getAll` (running and paused together,
  without saying which: a `state` that asks for one of them is refused there).
Every other op refuses with a message naming the plan.

**Limits** (per Waalaxy account): 60 req/min (the client waits a short
`Retry-After`, bounded). Lists page by `offset` + `limit` ≤ 100 with `hasMore`: the
tool serves ONE page, never drains.
"""
from __future__ import annotations

from typing import Any, Callable, Dict, List, Literal, Optional

from fastmcp import FastMCP

from .. import output_projection
from .lecture import LECTURE

#: Per-item fields a list leaves out unless `full=true` (the single-item op keeps them).
PROSPECT_HEAVY = ("headline", "customVariables")
TEMPLATE_HEAVY = ("text", "body", "note", "attachments")

ReadOp = Literal[
    "account", "lists", "list", "campaigns", "campaign", "campaign_prospects",
    "sequence_templates", "stats", "daily_stats", "prospects", "prospect", "filter_options",
    "custom_variables", "email_search", "message_templates", "message_template",
    "email_accounts", "email_signatures", "imports", "current_import", "working_settings",
    "next_invoice", "credits",
]

PLAN_MESSAGE = ("Waalaxy: this needs the Waalaxy Advanced plan (or above) on the account of the "
                "API key (403 PLAN_UPGRADE_REQUIRED). Without it, only `waalaxy(op=\"lists\")`, "
                "`waalaxy(op=\"campaigns\")` and `waalaxy_prospect(op=\"add\")` work (through "
                "Waalaxy's older routes).")


def _need(value: Any, name: str, op: str, bad: Callable[[str], Exception]) -> Any:
    if value is None or value == "" or value == []:
        raise bad(f"`{name}` is required for op={op!r}")
    return value


def _local_page(items: List[Dict[str, Any]], offset: Optional[int], limit: Optional[int],
                search: Optional[str]) -> Dict[str, Any]:
    """A legacy answer (everything at once) cut like a `/v1` page."""
    if search:
        needle = search.lower()
        items = [i for i in items if needle in str(i.get("name") or "").lower()]
    start = offset or 0
    size = limit or 50
    page = items[start:start + size]
    return {"items": page, "hasMore": start + size < len(items), "total": len(items),
            "api": "legacy"}


def legacy_lists(raw: Any) -> List[Dict[str, Any]]:
    """`getProspectLists` items in the `/v1` shape (`id`, not `_id`)."""
    out = []
    for item in raw if isinstance(raw, list) else []:
        out.append({"id": item.get("_id"), "name": item.get("name"),
                    "totalProspects": item.get("totalProspects", 0),
                    "doNotContact": bool(item.get("doNotContact", False)),
                    "iconColor": item.get("iconColor")})
    return out


def legacy_campaigns(raw: Any) -> List[Dict[str, Any]]:
    """`campaigns/getAll` items in the `/v1` shape; state is unknown there (running
    or paused, archived ones are absent)."""
    camps = raw.get("campaigns") if isinstance(raw, dict) else None
    return [{"id": c.get("_id"), "name": c.get("name"), "state": None}
            for c in camps or [] if isinstance(c, dict)]


def mount(mcp: FastMCP, client: Callable[[], Any], run: Callable[[Callable[[], Any]], Any],
          bad: Callable[[str], Exception]) -> None:
    """Mount `waalaxy`. `client()` builds a `WaalaxyClient` for the caller's key,
    `run(fn)` maps client errors to MCP errors, `bad(msg)` builds an INVALID_PARAMS
    error."""
    from oto.tools.waalaxy.client import WaalaxyPlanUpgradeRequired

    def _v1(fn):
        try:
            return run(fn)
        except WaalaxyPlanUpgradeRequired:  # pragma: no cover — run() maps it first
            raise bad(PLAN_MESSAGE)

    def _with_fallback(v1_fn, legacy_fn):
        """`v1_fn()`, or `legacy_fn()` when the plan is below Advanced."""
        def call():
            try:
                return v1_fn()
            except WaalaxyPlanUpgradeRequired:
                return legacy_fn()
        return run(call)

    @mcp.tool(annotations=LECTURE)
    def waalaxy(
        op: ReadOp,
        prospect_list_id: Optional[str] = None,
        campaign_id: Optional[str] = None,
        prospect_id: Optional[str] = None,
        message_template_id: Optional[str] = None,
        search: Optional[str] = None,
        filters: Optional[Dict[str, Any]] = None,
        sort: Optional[Any] = None,
        state: Optional[List[str]] = None,
        step_id: Optional[str] = None,
        status: Optional[str] = None,
        filter: Optional[str] = None,
        type: Optional[str] = None,
        date_from: Optional[str] = None,
        date_to: Optional[str] = None,
        campaign_ids: Optional[List[str]] = None,
        timezone: Optional[str] = None,
        action_type: Optional[str] = None,
        offset: Optional[int] = None,
        limit: Optional[int] = None,
        full: bool = False,
    ) -> dict:
        """Read a Waalaxy account (LinkedIn + email prospecting automation): lists,
        prospects, campaigns and their results, templates, imports, settings, billing.
        Changes NOTHING. Needs the Waalaxy Advanced plan, except `lists` and `campaigns`, which fall back to Waalaxy's older routes
        (`"api": "legacy"` in the answer). Lists answer ONE page `{items, hasMore,
        total?}`: next page = `offset` + `limit` (limit 1–100, default 50). By default
        the list ops leave out the heavy per-item fields named below (`full=true` keeps
        everything; the single-item op always returns them).

        Ops:
        - `account` — `{ok, userId, canWrite}`: `canWrite` false = read-only key.
        - `lists` (search?, sort? recently_created|recently_updated|alphabetical) —
          `[{id, name, totalProspects, doNotContact, iconColor}]`; the do-not-contact
          list is included. `list` (prospect_list_id) — one list.
        - `prospects` — search prospects of one list (prospect_list_id) or of all but
          do-not-contact: `search` text, `filters` {state: [none|replied|interested|
          not_interested|later_interested|finalized], connectionStatus: [connected|
          pending|not_connected|unknown], email: [has_email|has_linkedin_email|
          has_no_linkedin_email|has_pro_email|has_no_pro_email], inCampaign: bool,
          importedFrom/importedTo: ISO date-time, tagIds|company|job|location|country:
          {include: [...], exclude: [...]}}, `sort` {by: name|job|company|status|
          pro_email|campaign|import_date|country|gender, order: asc|desc}. Items:
          {id, prospectListId, firstName, lastName, headline, occupation, company,
          location, country, linkedinUrl, email, connectionStatus, prospectionState,
          inCampaign, tags, importedAt} — `headline` and `customVariables` only with
          `full=true` or op=`prospect`.
        - `filter_options` (filter: tags|company|job|location|country, prospect_list_id?,
          search?) — the values `filters` takes. `prospect` (prospect_id) — one prospect.
        - `custom_variables` — `[{key, label}]`. `email_search` (prospect_id) — where the
          email finder stands for a prospect `{status, email?}`.
        - `campaigns` (state? [running|paused|archived], default running+paused;
          search?) — `[{id, name, state, sequenceName, activeProspectsCount, frozen,
          createdAt}]`; the older route does not tell running from paused (`state` null).
          `campaign` (campaign_id) — state + prospects by status overall and per step.
          `campaign_prospects` (campaign_id, step_id?, status?) — where each
          prospect stands. `sequence_templates` (search?) — the sequences a campaign can
          run, each step with what it `needs`.
        - `stats` (date_from YYYY-MM-DD, date_to?, campaign_ids? ≤100, timezone?) —
          dashboard totals and rates: LinkedIn invitations/acceptance/replies, emails
          sent/delivered/bounced/opened/replied, email finder. `daily_stats`
          (action_type: linkedin_invitation|linkedin_message|linkedin_message_request|
          linkedin_visit|linkedin_follow|email|email_finder, date_from, date_to?,
          campaign_ids?) — day by day (UTC).
        - `message_templates` (type: message|connect|email, search?) — names and ids;
          the text, body and attachments with `full=true` or `message_template`
          (message_template_id). `email_accounts`, `email_signatures`.
        - `imports` — past cloud imports. `current_import` — the one running, or null.
        - `working_settings` — days and hours actions may run. `next_invoice` — plan and
          what is due next. `credits` — email finder credits left (team-wide).
        """
        def c():
            return client()

        def _slim(payload, heavy):
            return payload if full else output_projection.project(
                payload, items_path="items", item_drop=heavy)

        for arg, given in (("prospect_list_id", prospect_list_id), ("campaign_id", campaign_id),
                           ("prospect_id", prospect_id), ("step_id", step_id),
                           ("message_template_id", message_template_id),
                           ("state", state), ("campaign_ids", campaign_ids)):
            # Dropped in silence, an empty one would answer for the whole account.
            if given is not None and (not given or isinstance(given, str) and not given.strip()):
                raise bad(f"`{arg}` is empty: give a value, or leave it out")

        page = {"offset": offset, "limit": limit}
        if op == "account":
            return _v1(lambda: c().get_connection())
        if op == "lists":
            def legacy():
                return _local_page(legacy_lists(c().list_prospect_lists()), offset, limit, search)
            return _with_fallback(
                lambda: c().list_prospect_lists_page(search=search, sort=sort, **page), legacy)
        if op == "list":
            _need(prospect_list_id, "prospect_list_id", op, bad)
            return _v1(lambda: c().get_prospect_list(prospect_list_id))
        if op == "campaigns":
            def legacy():
                if state and set(state) != {"running", "paused"}:
                    raise bad("filtering campaigns by `state` needs the Waalaxy Advanced plan: the "
                              "older route lists running and paused campaigns together, without "
                              "their state, and no archived one. Leave `state` out to get them all.")
                return _local_page(legacy_campaigns(c().list_campaigns()), offset, limit, search)
            return _with_fallback(
                lambda: c().list_campaigns_page(state=state, search=search, **page), legacy)
        if op == "campaign":
            _need(campaign_id, "campaign_id", op, bad)
            return _v1(lambda: c().get_campaign(campaign_id))
        if op == "campaign_prospects":
            _need(campaign_id, "campaign_id", op, bad)
            return _v1(lambda: c().list_campaign_prospects(campaign_id, step_id=step_id,
                                                           status=status, **page))
        if op == "sequence_templates":
            return _v1(lambda: c().list_sequence_templates(search=search, **page))
        if op == "stats":
            _need(date_from, "date_from", op, bad)
            return _v1(lambda: c().get_stats(date_from, date_to=date_to,
                                             campaign_ids=campaign_ids, timezone=timezone))
        if op == "daily_stats":
            _need(action_type, "action_type", op, bad)
            _need(date_from, "date_from", op, bad)
            return _v1(lambda: c().get_daily_action_stats(action_type, date_from,
                                                          date_to=date_to,
                                                          campaign_ids=campaign_ids))
        if op == "prospects":
            return _slim(_v1(lambda: c().search_prospects(
                prospect_list_id=prospect_list_id, search=search, filters=filters, sort=sort,
                **page)), PROSPECT_HEAVY)
        if op == "prospect":
            _need(prospect_id, "prospect_id", op, bad)
            return _v1(lambda: c().get_prospect(prospect_id))
        if op == "filter_options":
            _need(filter, "filter", op, bad)
            return _v1(lambda: c().list_prospect_filter_options(
                filter, prospect_list_id=prospect_list_id, search=search, **page))
        if op == "custom_variables":
            return _v1(lambda: c().list_custom_variables())
        if op == "email_search":
            _need(prospect_id, "prospect_id", op, bad)
            return _v1(lambda: c().get_prospect_email_search(prospect_id))
        if op == "message_templates":
            _need(type, "type", op, bad)
            return _slim(_v1(lambda: c().list_message_templates(type, search=search, **page)),
                         TEMPLATE_HEAVY)
        if op == "message_template":
            _need(message_template_id, "message_template_id", op, bad)
            return _v1(lambda: c().get_message_template(message_template_id))
        if op == "email_accounts":
            return _v1(lambda: c().list_email_accounts(**page))
        if op == "email_signatures":
            return _v1(lambda: c().list_email_signatures(**page))
        if op == "imports":
            return _v1(lambda: c().list_imports(**page))
        if op == "current_import":
            return _v1(lambda: c().get_current_import())
        if op == "working_settings":
            return _v1(lambda: c().get_working_settings())
        if op == "next_invoice":
            return _v1(lambda: c().get_next_invoice())
        if op == "credits":
            return _v1(lambda: c().get_credits())
        raise bad(f"unknown op {op!r}")
