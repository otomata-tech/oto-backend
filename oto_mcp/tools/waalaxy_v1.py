"""Waalaxy public API `/v1` — the connector's read/act pair: `waalaxy` reads,
`waalaxy_act` acts (`tools/lecture.py`, `tests/test_convention_act.py`).

Registered by `tools/waalaxy.register`, which also keeps serving the three
historical tools on the deprecated routes (`waalaxy_prospect_list`,
`waalaxy_campaign`, `waalaxy_prospect(op="add")`) — unchanged, for keys below
the Advanced plan and for saved tool lists that name them.

**Plan**: every `/v1` route needs the Waalaxy Advanced plan (403
`PLAN_UPGRADE_REQUIRED`, typed by the client as `WaalaxyPlanUpgradeRequired`).
Three ops FALL BACK to the deprecated routes, which answer for any plan with an
API key, and say so (`"api": "legacy"`):
- `waalaxy(op="lists")` → `GET /prospectLists/getProspectLists`;
- `waalaxy(op="campaigns")` → `GET /campaigns/getAll` (running/paused only);
- `waalaxy_act(op="import_prospects")` → `POST /prospects/addProspectFromIntegration`
  (a superset of import-by-url's fields: nothing is lost in the translation).
Every other op refuses with a message naming the plan.

**Limits** (per Waalaxy account): 60 req/min (the client waits a short
`Retry-After`, bounded), bulk writes 30/hour, 20 campaigns + 20 cloud imports a
day, one import at a time, email finder 20/min and 300/day. Lists page by
`offset` + `limit` ≤ 100 with `hasMore`: the tools serve ONE page, never drain.
"""
from __future__ import annotations

from typing import Any, Callable, Dict, List, Literal, Optional

from fastmcp import FastMCP

from .. import output_projection
from .lecture import ACTE, LECTURE

#: Per-item fields a list leaves out unless `full=true` (the single-item op keeps them).
PROSPECT_HEAVY = ("headline", "customVariables")
TEMPLATE_HEAVY = ("text", "body", "note", "attachments")

#: Statuses of import-by-url / importCode of the legacy route that mean "in the list".
IMPORT_OK = {"success", "prospect_successfully_moved_to_another_list"}

ReadOp = Literal[
    "account", "lists", "list", "campaigns", "campaign", "campaign_prospects",
    "sequence_templates", "stats", "daily_stats", "prospects", "prospect", "filter_options",
    "custom_variables", "email_search", "message_templates", "message_template",
    "email_accounts", "email_signatures", "imports", "current_import", "working_settings",
    "next_invoice", "credits",
]

ActOp = Literal[
    "create_list", "update_list", "delete_list",
    "import_prospects", "update_prospect", "set_state", "set_custom_variable",
    "create_custom_variable", "move_prospects", "set_do_not_contact", "delete_prospects",
    "request_email",
    "create_campaign", "update_campaign", "set_campaign_state", "archive_campaign",
    "update_campaign_step", "add_to_campaign",
    "create_message_template", "update_message_template", "delete_message_template",
    "import_from_linkedin", "cancel_import", "replace_working_settings",
]

#: The ops whose `dry_run` previews (marked † in the docstring). Any other op refuses
#: `dry_run=true` rather than ignore it and act for real.
DRY_RUN_OPS = frozenset({
    "delete_list", "import_prospects", "update_prospect", "move_prospects",
    "set_do_not_contact", "delete_prospects", "request_email", "create_campaign",
    "add_to_campaign", "archive_campaign", "delete_message_template", "import_from_linkedin",
    "replace_working_settings",
})

#: The details `update_prospect` may override (the client refuses any other).
PROSPECT_FIELDS = frozenset({"firstName", "lastName", "headline", "occupation", "company",
                             "email", "location"})

PLAN_MESSAGE = ("Waalaxy: this needs the Waalaxy Advanced plan (or above) on the account of the "
                "API key (403 PLAN_UPGRADE_REQUIRED). Without it, only `waalaxy(op=\"lists\")`, "
                "`waalaxy(op=\"campaigns\")` and `waalaxy_act(op=\"import_prospects\")` work "
                "(through Waalaxy's older routes).")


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


def to_legacy_prospect(p: Dict[str, Any]) -> Dict[str, Any]:
    """An import-by-url prospect as the legacy route takes it."""
    profile = {k: p[k] for k in ("firstName", "lastName", "email", "occupation") if p.get(k)}
    if p.get("company"):
        profile["company"] = {"name": p["company"]}
    out: Dict[str, Any] = {"url": p.get("linkedinUrl")}
    if profile:
        out["customProfile"] = profile
    if p.get("customVariables"):
        out["customVariables"] = p["customVariables"]
    return out


def import_receipt(rows: List[Dict[str, Any]], urls: List[str], with_campaign: bool,
                   api: str) -> Dict[str, Any]:
    """Lean receipt over normalised per-item rows `{status, campaign_status,
    prospect_id, message}` (the raw answers embed whole prospect objects)."""
    total = len(urls)
    imported = enrolled = 0
    failed: List[Dict[str, Any]] = []
    items: List[Dict[str, Any]] = []
    for i, row in enumerate(rows):
        url = urls[i] if i < total else row.get("url")
        status = row.get("status")
        item = {"index": i, "url": url, "status": status, "prospect_id": row.get("prospect_id")}
        if with_campaign:
            item["campaign_status"] = row.get("campaign_status")
        items.append(item)
        ok = status in IMPORT_OK
        if ok:
            imported += 1
        else:
            failed.append({"index": i, "url": url, "code": status, "message": row.get("message")})
        if with_campaign and ok:
            if row.get("campaign_status") == "success":
                enrolled += 1
            else:
                failed.append({"index": i, "url": url, "stage": "campaign",
                               "code": row.get("campaign_status") or "not_enrolled",
                               "message": row.get("message")})
    out: Dict[str, Any] = {"api": api, "total": total, "imported": imported, "failed": failed,
                           "items": items}
    if with_campaign:
        out["enrolled"] = enrolled
    if len(rows) != total:
        out["warning"] = (f"Waalaxy returned {len(rows)} results for {total} prospects sent — "
                          "matching by position is uncertain, check in the app")
        for i in range(len(rows), total):
            failed.append({"index": i, "url": urls[i], "code": "no_result",
                           "message": "no result returned by Waalaxy for this prospect"})
    return out


def v1_rows(raw: Any) -> List[Dict[str, Any]]:
    results = raw.get("results") if isinstance(raw, dict) else None
    return [{"status": r.get("importStatus"), "campaign_status": r.get("campaignStatus"),
             "prospect_id": r.get("prospectId"), "message": r.get("message"),
             "url": r.get("linkedinUrl")}
            for r in results or [] if isinstance(r, dict)]


def legacy_rows(raw: Any) -> List[Dict[str, Any]]:
    results = raw.get("result") if isinstance(raw, dict) else None
    rows = []
    for r in results or []:
        r = r or {}
        rows.append({"status": r.get("importCode"), "campaign_status": r.get("addToCampaignCode"),
                     "prospect_id": (r.get("prospect") or {}).get("_id"),
                     "message": r.get("message")})
    return rows


def mount(mcp: FastMCP, client: Callable[[], Any], run: Callable[[Callable[[], Any]], Any],
             bad: Callable[[str], Exception]) -> None:
    """Mount `waalaxy` and `waalaxy_act`. `client()` builds a `WaalaxyClient` for the
    caller's key, `run(fn)` maps client errors to MCP errors, `bad(msg)` builds an
    INVALID_PARAMS error."""
    from oto.tools.waalaxy.client import WaalaxyClient, WaalaxyPlanUpgradeRequired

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
        Changes NOTHING — writes are `waalaxy_act`. Needs the Waalaxy Advanced plan,
        except `lists` and `campaigns`, which fall back to Waalaxy's older routes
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
          createdAt}]`. `campaign` (campaign_id) — state + prospects by status overall
          and per step. `campaign_prospects` (campaign_id, step_id?, status?) — where each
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
                if state and set(state) - {"running", "paused"}:
                    raise bad("archived campaigns need the Waalaxy Advanced plan: the older "
                              "route lists running and paused ones only")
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

    @mcp.tool(annotations=ACTE)
    def waalaxy_act(
        op: ActOp,
        prospect_list_id: Optional[str] = None,
        to_prospect_list_id: Optional[str] = None,
        campaign_id: Optional[str] = None,
        prospect_id: Optional[str] = None,
        prospect_ids: Optional[List[str]] = None,
        prospects: Optional[List[Dict[str, Any]]] = None,
        prospects_in_campaign: Optional[str] = None,
        message_template_id: Optional[str] = None,
        import_id: Optional[str] = None,
        name: Optional[str] = None,
        icon_color: Optional[str] = None,
        fields: Optional[Dict[str, Any]] = None,
        state: Optional[str] = None,
        key: Optional[str] = None,
        value: Optional[str] = None,
        label: Optional[str] = None,
        sequence_template_id: Optional[str] = None,
        steps: Optional[List[Dict[str, Any]]] = None,
        color: Optional[str] = None,
        step_id: Optional[str] = None,
        email_account_id: Optional[str] = None,
        delay: Optional[int] = None,
        template: Optional[Dict[str, Any]] = None,
        kind: Optional[str] = None,
        url: Optional[str] = None,
        quantity: Optional[int] = None,
        allow_duplicates: Optional[bool] = None,
        move_duplicates: Optional[bool] = None,
        integration_name: str = "oto",
        timezone: Optional[str] = None,
        days: Optional[List[Dict[str, str]]] = None,
        dry_run: bool = False,
    ) -> dict:
        """Change a Waalaxy account: lists, prospects, campaigns (which SEND LinkedIn
        invitations, messages and emails), templates, imports, working settings. Ids come
        from `waalaxy`. Needs the Waalaxy Advanced plan, except `import_prospects`, which
        falls back to Waalaxy's older import route. Limits per account: bulk writes
        30/hour, 20 campaigns and 20 cloud imports a day, email finder 20/min and
        300/day. `dry_run=true` (on the bulk, destructive or sending ops marked †)
        validates everything and returns what would be sent — with the current state when
        Waalaxy can read it — without changing anything.

        Lists: `create_list` (name, icon_color?), `update_list` (prospect_list_id, name?,
        icon_color?), `delete_list`† (prospect_list_id) — deletes the list AND all its
        prospects, who leave their campaigns (only Waalaxy support restores, 14 days).

        Prospects:
        - `import_prospects`† (prospect_list_id, prospects ≤ 100, campaign_id?,
          allow_duplicates?, move_duplicates?, integration_name) — each prospect
          {linkedinUrl (required), firstName?, lastName?, email?, company?, occupation?,
          customVariables?: [{label, value ≤ 1000}] ≤ 20}. Receipt `{api, total, imported,
          enrolled?, failed: [{index, url, code, message, stage?}], items: [{index, url,
          status, campaign_status?, prospect_id}]}` — Waalaxy answers 200 even when
          items fail: read `failed` (codes: duplicated_prospect, max_limit_crm,
          profile_deleted, already_in_campaign, prospect_does_not_match_preconditions…).
        - `update_prospect`† (prospect_id, fields {firstName, lastName, headline,
          occupation, company, email, location}; null removes an override) — dry_run
          shows the diff.
        - `set_state` (prospect_id, state none|replied|interested|not_interested|
          later_interested|finalized). `create_custom_variable` (label).
          `set_custom_variable` (prospect_id, key from `waalaxy(op="custom_variables")`,
          value ≤ 1000).
        - `move_prospects`† (prospect_list_id = from, to_prospect_list_id, prospect_ids ≤ 1000).
        - `set_do_not_contact`† (prospect_list_id, prospect_ids ≤ 1000,
          prospects_in_campaign remove_from_campaign|skip) and `delete_prospects`†
          (prospect_list_id, prospect_ids ≤ 1000, prospects_in_campaign delete|skip):
          `prospects_in_campaign` has NO default — ask the user what to do with
          prospects a campaign is working on.
        - `request_email`† (prospect_id) — starts Waalaxy's email finder: SPENDS 1 email
          finder credit (given back if nothing is found); poll
          `waalaxy(op="email_search")`.

        Campaigns:
        - `create_campaign`† (name, sequence_template_id, steps [{stepId,
          messageTemplateId?, emailAccountId?, signatureId?, delay?}], prospect_list_id?,
          prospect_ids?, color?) — ⚠️ creates AND LAUNCHES at once: LinkedIn and email
          actions start within the working settings. Steps and what each needs come from
          `waalaxy(op="sequence_templates")`.
        - `add_to_campaign`† (campaign_id, prospect_list_id, prospect_ids ≤ 1000, all in
          that list) — starts the sequence (it sends) for them.
        - `update_campaign` (campaign_id, name) — rename. `set_campaign_state`
          (campaign_id, state paused|running) — pause or resume. `archive_campaign`†
          (campaign_id) — stops it FOR GOOD, never resumable.
        - `update_campaign_step` (campaign_id, step_id, message_template_id?,
          email_account_id?, delay?) — from now on, prospects waiting there included.

        Templates: `create_message_template` (template: {type: message, name, text?,
        attachments?} | {type: connect, name, note ≤ 300} | {type: email, name, subject,
        body (HTML), attachments?}; attachments [{fileName, mediaType, dataBase64}] ≤ 4),
        `update_message_template` (message_template_id, template with `type` + only the
        changed fields, addAttachments?, removeAttachmentIds?), `delete_message_template`†
        (message_template_id; refused while a campaign uses it).

        Imports: `import_from_linkedin`† (kind linkedin_profile|linkedin_search|
        post_reactions|post_comments|post_reposts, url, prospect_list_id, quantity 1–1000
        except a profile, campaign_id?, allow_duplicates?, move_duplicates?) — a cloud
        import reading LinkedIn with the user's account; one at a time. `cancel_import`
        (import_id).

        Settings: `replace_working_settings`† (timezone, days [{day monday…sunday, start
        HH:MM, end HH:MM}]) — REPLACES all: a day left out becomes a day off; dry_run
        shows the current settings.
        """
        def c():
            return client()

        def need(v, n):
            return _need(v, n, op, bad)

        def preview(body: Any = None, **current) -> dict:
            out = {"dry_run": True, "op": op, "would_send": body}
            out.update(current)
            return out

        if dry_run and op not in DRY_RUN_OPS:
            raise bad(f"dry_run is not available for op={op!r} (a single, reversible change): "
                      f"call it without dry_run, or not at all. dry_run ops: "
                      f"{', '.join(sorted(DRY_RUN_OPS))}")

        if op == "create_list":
            need(name, "name")
            return _v1(lambda: c().create_prospect_list(name, icon_color=icon_color))
        if op == "update_list":
            need(prospect_list_id, "prospect_list_id")
            return _v1(lambda: c().update_prospect_list(prospect_list_id, name=name,
                                                        icon_color=icon_color))
        if op == "delete_list":
            need(prospect_list_id, "prospect_list_id")
            if dry_run:
                return preview(None, would_delete=_v1(lambda: c().get_prospect_list(prospect_list_id)))
            _v1(lambda: c().delete_prospect_list(prospect_list_id))
            return {"deleted": True, "prospect_list_id": prospect_list_id}

        if op == "import_prospects":
            need(prospect_list_id, "prospect_list_id")
            batch = list(prospects or [])
            for i, p in enumerate(batch):
                if isinstance(p, dict) and "linkedin.com/" not in str(p.get("linkedinUrl") or "linkedin.com/"):
                    raise bad(f"prospects[{i}]: `linkedinUrl` must be a LinkedIn profile URL "
                              f"(received {p.get('linkedinUrl')!r})")
            opts = dict(campaign_id=campaign_id, allow_duplicates=allow_duplicates,
                        move_duplicates=move_duplicates, integration_name=integration_name)
            body = run(lambda: WaalaxyClient.build_import_by_url_body(batch, prospect_list_id,
                                                                      **opts))
            if dry_run:
                return preview(body, note="without the Advanced plan, the same prospects go "
                                          "through Waalaxy's older import route")
            urls = [p.get("linkedinUrl") for p in batch]

            def v1():
                raw = c().import_prospects_by_url(batch, prospect_list_id, **opts)
                return import_receipt(v1_rows(raw), urls, bool(campaign_id), "v1")

            def legacy():
                raw = c().add_prospects(
                    [to_legacy_prospect(p) for p in batch], prospect_list_id,
                    origin=integration_name or "oto", campaign_id=campaign_id,
                    can_create_duplicates=allow_duplicates,
                    move_duplicates_to_other_list=move_duplicates)
                return import_receipt(legacy_rows(raw), urls, bool(campaign_id), "legacy")
            return _with_fallback(v1, legacy)

        if op == "update_prospect":
            need(prospect_id, "prospect_id")
            need(fields, "fields")
            unknown = set(fields) - PROSPECT_FIELDS
            if unknown:
                raise bad(f"unknown prospect fields {sorted(unknown)}; allowed: "
                          f"{sorted(PROSPECT_FIELDS)}")
            if dry_run:
                current = _v1(lambda: c().get_prospect(prospect_id)) or {}
                changes = {k: {"from": current.get(k), "to": v} for k, v in fields.items()
                           if current.get(k) != v}
                return preview(fields, changes=changes)
            return _v1(lambda: c().update_prospect(prospect_id, fields))
        if op == "set_state":
            need(prospect_id, "prospect_id")
            need(state, "state")
            return _v1(lambda: c().set_prospect_state(prospect_id, state))
        if op == "create_custom_variable":
            need(label, "label")
            return _v1(lambda: c().create_custom_variable(label))
        if op == "set_custom_variable":
            need(prospect_id, "prospect_id")
            need(key, "key")
            need(value, "value")
            return _v1(lambda: c().set_prospect_custom_variable(prospect_id, key, value))
        if op == "move_prospects":
            need(prospect_list_id, "prospect_list_id")
            need(to_prospect_list_id, "to_prospect_list_id")
            body = run(lambda: WaalaxyClient.build_move_body(prospect_list_id, to_prospect_list_id,
                                                             prospect_ids))
            if dry_run:
                return preview(body, target_list=_v1(lambda: c().get_prospect_list(to_prospect_list_id)))
            return _v1(lambda: c().move_prospects(prospect_list_id, to_prospect_list_id,
                                                  prospect_ids))
        if op == "set_do_not_contact":
            body = run(lambda: WaalaxyClient.build_do_not_contact_body(
                prospect_list_id, prospect_ids, prospects_in_campaign))
            if dry_run:
                return preview(body, source_list=_v1(lambda: c().get_prospect_list(prospect_list_id)))
            return _v1(lambda: c().mark_prospects_do_not_contact(
                prospect_list_id, prospect_ids, prospects_in_campaign))
        if op == "delete_prospects":
            body = run(lambda: WaalaxyClient.build_delete_prospects_body(
                prospect_list_id, prospect_ids, prospects_in_campaign))
            if dry_run:
                return preview(body, source_list=_v1(lambda: c().get_prospect_list(prospect_list_id)))
            return _v1(lambda: c().delete_prospects(prospect_list_id, prospect_ids,
                                                    prospects_in_campaign))
        if op == "request_email":
            need(prospect_id, "prospect_id")
            if dry_run:
                return preview(None, current=_v1(lambda: c().get_prospect_email_search(prospect_id)),
                               credits=_v1(lambda: c().get_credits()))
            return _v1(lambda: c().find_prospect_email(prospect_id))

        if op == "create_campaign":
            body = run(lambda: WaalaxyClient.build_create_campaign_body(
                name, sequence_template_id, steps, prospect_list_id=prospect_list_id,
                prospect_ids=prospect_ids, color=color))
            if dry_run:
                return preview(body, warning="the real call creates AND launches the campaign")
            return _v1(lambda: c().create_campaign(
                name, sequence_template_id, steps, prospect_list_id=prospect_list_id,
                prospect_ids=prospect_ids, color=color))
        if op == "add_to_campaign":
            need(campaign_id, "campaign_id")
            need(prospect_list_id, "prospect_list_id")
            need(prospect_ids, "prospect_ids")
            if len(prospect_ids) > 1000:
                raise bad("prospect_ids: at most 1000 per call")
            if dry_run:
                return preview({"prospectListId": prospect_list_id, "prospectIds": prospect_ids},
                               campaign=_v1(lambda: c().get_campaign(campaign_id)))
            return _v1(lambda: c().add_prospects_to_campaign(campaign_id, prospect_list_id,
                                                             prospect_ids))
        if op == "update_campaign":
            need(campaign_id, "campaign_id")
            need(name, "name")
            return _v1(lambda: c().rename_campaign(campaign_id, name))
        if op == "set_campaign_state":
            need(campaign_id, "campaign_id")
            if state == "paused":
                return _v1(lambda: c().pause_campaign(campaign_id))
            if state == "running":
                return _v1(lambda: c().resume_campaign(campaign_id))
            raise bad("`state` must be 'paused' or 'running' (to stop for good: "
                      "op='archive_campaign')")
        if op == "archive_campaign":
            need(campaign_id, "campaign_id")
            if dry_run:
                return preview(None, would_archive=_v1(lambda: c().get_campaign(campaign_id)))
            return _v1(lambda: c().archive_campaign(campaign_id))
        if op == "update_campaign_step":
            need(campaign_id, "campaign_id")
            need(step_id, "step_id")
            return _v1(lambda: c().update_campaign_step(
                campaign_id, step_id, message_template_id=message_template_id,
                email_account_id=email_account_id, delay=delay))

        if op == "create_message_template":
            need(template, "template")
            return _v1(lambda: c().create_message_template(template))
        if op == "update_message_template":
            need(message_template_id, "message_template_id")
            need(template, "template")
            return _v1(lambda: c().update_message_template(message_template_id, template))
        if op == "delete_message_template":
            need(message_template_id, "message_template_id")
            if dry_run:
                return preview(None, would_delete=_v1(
                    lambda: c().get_message_template(message_template_id)))
            _v1(lambda: c().delete_message_template(message_template_id))
            return {"deleted": True, "message_template_id": message_template_id}

        if op == "import_from_linkedin":
            body = run(lambda: WaalaxyClient.build_import_body(
                kind, url, prospect_list_id, quantity=quantity, campaign_id=campaign_id,
                can_create_duplicates=allow_duplicates,
                move_duplicates_to_other_list=move_duplicates))
            if dry_run:
                return preview(body, current_import=_v1(lambda: c().get_current_import()))
            return _v1(lambda: c().start_prospect_import(
                kind, url, prospect_list_id, quantity=quantity, campaign_id=campaign_id,
                can_create_duplicates=allow_duplicates,
                move_duplicates_to_other_list=move_duplicates))
        if op == "cancel_import":
            need(import_id, "import_id")
            _v1(lambda: c().cancel_import(import_id))
            return {"cancelled": True, "import_id": import_id}
        if op == "replace_working_settings":
            body = run(lambda: WaalaxyClient.build_working_settings_body(timezone, days))
            if dry_run:
                return preview(body, current=_v1(lambda: c().get_working_settings()))
            return _v1(lambda: c().update_working_settings(timezone, days))
        raise bad(f"unknown op {op!r}")
