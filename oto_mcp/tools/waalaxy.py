"""Waalaxy — LinkedIn prospecting automation.

Wraps `oto.tools.waalaxy.client.WaalaxyClient` (developers.waalaxy.com,
Bearer key `zpka_…` — app → Settings → CRM Sync → Generate API key).
keyed `api_key`, byo-only: a key is bound to ONE Waalaxy seat (its LinkedIn
account), a platform key makes no sense.

Two generations of Waalaxy's public API, two sets of tools:
- **`/v1`** (Advanced plan) → the reader `waalaxy` (`tools/waalaxy_v1.py`):
  lists, prospects, campaigns, stats, templates, imports, settings, billing.
  `waalaxy(op="lists"|"campaigns")` falls back to the deprecated routes when the
  plan is below Advanced.
- **the deprecated routes** (any plan with an API key) → the three historical
  tools, still served for saved tool lists and recipes that name
  them: `waalaxy_prospect_list` (op=list), `waalaxy_campaign` (op=list,
  running/paused only), `waalaxy_prospect` (op=add, import into a list ±
  campaign, dry_run).

⚠️ Importing answers HTTP 200 even when every item failed: `waalaxy_prospect`
reads the per-item codes and returns a lean receipt (the raw response embeds the
full prospect object per item, ~2 KB each).
"""
from __future__ import annotations

from typing import Any, Dict, List, Literal, Optional

import requests
from fastmcp import FastMCP
from ..mcp_errors import McpError
from mcp.types import ErrorData, INVALID_PARAMS

from .. import access
from ..connectors import verify as connector_verify
from . import waalaxy_v1
from .waalaxy_v1 import PLAN_MESSAGE

MAX_PROSPECTS_PER_CALL = 100  # one HTTP call whatever the size; cap keeps payload + receipt sane

_IMPORT_OK = {"success", "prospect_successfully_moved_to_another_list"}


def _bad(msg: str) -> McpError:
    return McpError(ErrorData(code=INVALID_PARAMS, message=msg))


def _detail(e) -> str:
    body = e.body
    if isinstance(body, dict):
        return str(body.get("detail") or body.get("title") or body)
    return str(body)


def _maybe_written(cause: str) -> str:
    """A write whose answer was lost: it may have gone through."""
    return (f"Waalaxy: {cause}, so this write may have gone through. Check in Waalaxy before "
            "calling again.")


def _upstream_message(e, *, writes: bool = False) -> str:
    status = e.status_code
    if writes and (status < 300 or status >= 500):
        return _maybe_written(f"no usable answer (HTTP {status})")
    from oto.tools.waalaxy.client import problem_code
    code = problem_code(e)
    if code == "PLAN_UPGRADE_REQUIRED":
        return PLAN_MESSAGE
    if code == "FORBIDDEN":
        return ("Waalaxy: this API key is read-only (403 FORBIDDEN) — generate a key with write "
                "access in Waalaxy (Settings → CRM Sync) to change anything.")
    if status in (401, 403):
        return (f"Waalaxy rejected the key (HTTP {status}) — check the API key set on this "
                "connector (Waalaxy: Settings → CRM Sync → API key, format zpka_…).")
    if status == 409:
        return f"Waalaxy refused the change (409 {code or 'conflict'}) — {_detail(e)}"
    if status == 404:
        return f"Waalaxy: resource not found (HTTP 404) — {_detail(e)}"
    if status in (400, 422):
        return f"Waalaxy: parameters refused (HTTP {status}) — {e.body}"
    if status == 429:
        wait = f" in {int(e.retry_after)} s" if getattr(e, "retry_after", None) else " in a moment"
        return (f"Waalaxy: rate limit reached (429) — retry{wait}. Limits per account: 60 "
                "requests/min, bulk writes 30/hour.")
    if status in (500, 502, 503, 504):
        return f"Waalaxy is temporarily unavailable (HTTP {status}) — retry later."
    return f"Waalaxy refused the request (HTTP {status}): {e.body}"


def _verify(fields: dict, config: dict | None = None) -> None:  # noqa: ARG001
    """"Test the connection": GET /integrations/test, designed for exactly that."""
    from oto.tools.waalaxy.client import WaalaxyClient
    res = WaalaxyClient(api_key=fields["key"]).test_connection()
    if res is not True:
        raise RuntimeError(f"Waalaxy /integrations/test did not answer true: {res!r} "
                           "(key without API access? Advanced/Business plan required)")


def _receipt(raw: Any, prospects: List[Dict[str, Any]], campaign_id: Optional[str]) -> Dict[str, Any]:
    """Lean receipt over Waalaxy's per-item codes. `total` is always the number
    of prospects SENT; a response shorter/longer than the batch is reported,
    never silently truncated, and an unexpected body still yields the full
    shape (so `failed` is always readable)."""
    total = len(prospects)
    items = raw.get("result") if isinstance(raw, dict) else None
    if not isinstance(items, list):
        return {"total": total, "imported": 0, "items": [],
                "failed": [{"index": None, "url": None, "code": "unexpected_response",
                            "message": "Waalaxy answered 200 without a `result` array"}],
                "raw": raw, **({"enrolled": 0} if campaign_id else {})}
    imported = enrolled = 0
    failed: List[Dict[str, Any]] = []
    lean: List[Dict[str, Any]] = []
    for i, item in enumerate(items):
        item = item or {}
        code = item.get("importCode")
        camp = item.get("addToCampaignCode")
        url = prospects[i].get("url") if i < total else None
        prospect = item.get("prospect") or {}
        profile = prospect.get("profile") or {}
        row: Dict[str, Any] = {"index": i, "url": url, "importCode": code,
                               "prospect_id": prospect.get("_id"),
                               "publicIdentifier": profile.get("publicIdentifier")}
        if campaign_id:
            row["addToCampaignCode"] = camp
        lean.append(row)
        ok = code in _IMPORT_OK
        if ok:
            imported += 1
        else:
            failed.append({"index": i, "url": url, "code": code, "message": item.get("message")})
        if campaign_id and ok:
            if camp == "success":
                enrolled += 1
            else:
                failed.append({"index": i, "url": url, "code": camp or "not_enrolled",
                               "message": item.get("message"), "stage": "campaign"})
    out: Dict[str, Any] = {"total": total, "imported": imported, "failed": failed, "items": lean}
    if campaign_id:
        out["enrolled"] = enrolled
    if len(items) != total:
        out["warning"] = (f"Waalaxy returned {len(items)} results for {total} prospects sent — "
                          "matching by position is uncertain, check in the app")
        for i in range(len(items), total):
            failed.append({"index": i, "url": prospects[i].get("url"), "code": "no_result",
                           "message": "no result returned by Waalaxy for this prospect"})
    return out


def register(mcp: FastMCP) -> None:
    from oto.tools.waalaxy.client import WaalaxyClient
    from oto.tools.common.errors import UpstreamHTTPError

    connector_verify.register("waalaxy", _verify)

    def _client() -> WaalaxyClient:
        key, _ = access.resolve_api_key("waalaxy")
        return WaalaxyClient(api_key=key)

    def _run(fn, *, writes: bool = False):
        try:
            return fn()
        except ValueError as e:
            raise _bad(str(e))
        except UpstreamHTTPError as e:
            raise _bad(_upstream_message(e, writes=writes))
        except (requests.ConnectionError, requests.Timeout) as e:
            if writes:
                raise _bad(_maybe_written(f"no answer (network/timeout, {type(e).__name__})"))
            raise _bad(f"Waalaxy unreachable (network/timeout) — retry later. {e}")

    waalaxy_v1.mount(mcp, _client, _run, _bad)

    @mcp.tool()
    def waalaxy_prospect_list(op: Literal["list"] = "list") -> object:
        """Legacy route (any plan) — prefer `waalaxy(op="lists")`, paginated, which
        falls back here by itself below the Advanced plan.

        The Waalaxy prospect lists of the connected seat: the
        `_id` returned is the `prospect_list_id` that `waalaxy_prospect`
        needs.

        Returns `[{_id, name, totalProspects, user, iconColor, iconLabel}]`
        (no pagination: every list comes back).
        """
        if op != "list":
            raise _bad("unknown op — only op='list' exists (lists are created in Waalaxy)")
        return _run(lambda: _client().list_prospect_lists())

    @mcp.tool()
    def waalaxy_campaign(op: Literal["list"] = "list") -> object:
        """Legacy route (any plan) — prefer `waalaxy(op="campaigns")`, which also
        lists archived campaigns and falls back here below the Advanced plan.

        The Waalaxy campaigns a prospect can be enrolled in — their `_id` is
        the `campaign_id` for `waalaxy_prospect(op="add")`.

        Returns `{total, campaigns: [{_id, name}]}`. ⚠️ Only campaigns in state
        running or paused are listed — archived/finished ones are invisible to
        the API, and enrolling into one fails with
        `cant_add_prospect_campaign_is_archived`.
        """
        if op != "list":
            raise _bad("unknown op — only op='list' exists here; waalaxy(op='campaign') follows "
                       "one (campaigns are created and started in Waalaxy)")
        return _run(lambda: _client().list_campaigns())

    @mcp.tool()
    def waalaxy_prospect(
        op: Literal["add"] = "add",
        prospect_list_id: Optional[str] = None,
        prospect: Optional[Dict[str, Any]] = None,
        prospects: Optional[List[Dict[str, Any]]] = None,
        campaign_id: Optional[str] = None,
        can_create_duplicates: Optional[bool] = None,
        move_duplicates_to_other_list: Optional[bool] = None,
        should_overwrite_custom_profile_data: Optional[bool] = None,
        add_existing_prospect_in_campaign: Optional[bool] = None,
        origin: str = "oto",
        dry_run: bool = False,
    ) -> object:
        """Import prospects into a Waalaxy list (`prospect_list_id`, from
        `waalaxy_prospect_list`) and optionally enrol them in a campaign
        (`campaign_id`, from `waalaxy_campaign`), through Waalaxy's legacy
        import route, which works on any plan and keeps fields the newer route
        drops (phoneNumbers, region, birthday, overwrite/add-existing flags).
        The ONLY write of this connector; reading prospects and campaigns is
        `waalaxy` (Advanced plan).

        Exactly one of `prospect` (one → direct receipt) or `prospects`
        (many, max 100 per call → same receipt over the batch; ONE HTTP call
        either way). Each prospect:
        - `url` (required): the LinkedIn profile URL —
          https://www.linkedin.com/in/<handle>.
        - `customProfile` (optional): firstName, lastName, occupation, email,
          region, company{name, linkedinUrl, website},
          phoneNumbers[{type, number}], birthday{day, month}.
        - `customVariables` (optional): [{label, value}] usable as {{label}}
          in campaign messages — value ≤ 1000 chars.

        Duplicate handling (all default false on Waalaxy's side):
        `can_create_duplicates` (import even if the prospect exists in another
        list — needs the account's import_duplicates permission),
        `move_duplicates_to_other_list` (move the existing prospect into this
        list instead of skipping), `should_overwrite_custom_profile_data`
        (else customProfile only fills blanks),
        `add_existing_prospect_in_campaign` (also enrol prospects that were
        already in the CRM). `origin` is a label Waalaxy shows as
        `API-<origin>` on each imported prospect.

        Receipt: `{total, imported, enrolled?, failed: [{index, url, code,
        message, stage?}], items: [{index, url, importCode,
        addToCampaignCode?, prospect_id, publicIdentifier}]}` — `prospect_id`
        is the Waalaxy prospect `_id` (null on failure). Waalaxy auto-enriches
        the profile from LinkedIn on import (headline, region, company…).
        ⚠️ Waalaxy answers 200 even when every item failed; read `failed`.
        Codes: importCode ∈ success | duplicated_prospect |
        prospect_successfully_moved_to_another_list |
        failed_to_change_prospect_list | max_limit_crm |
        custom_variable_exceeds_1000_chars | profile_deleted | server_error |
        unknown_error ; addToCampaignCode ∈ success | already_in_campaign |
        cant_add_prospect_campaign_not_exist |
        cant_add_prospect_campaign_is_archived |
        prospect_does_not_match_preconditions | unknown_error.

        `dry_run=true` validates everything and returns the exact payload
        that would be POSTed, without calling Waalaxy.
        """
        if op != "add":
            raise _bad("unknown op — only op='add' exists here (reading is `waalaxy`)")
        if (prospect is None) == (prospects is None):
            raise _bad("pass exactly one of `prospect` (a single one) or `prospects` (list)")
        batch = [prospect] if prospect is not None else list(prospects or [])
        if not batch:
            raise _bad("`prospects` is empty")
        if len(batch) > MAX_PROSPECTS_PER_CALL:
            raise _bad(f"max {MAX_PROSPECTS_PER_CALL} prospects per call (received {len(batch)}) — "
                       "split into several calls")
        if not prospect_list_id:
            raise _bad("`prospect_list_id` required — get it via waalaxy_prospect_list")
        for i, p in enumerate(batch):
            if not isinstance(p, dict) or not p.get("url"):
                raise _bad(f"prospects[{i}]: `url` (LinkedIn profile) required")
            if "linkedin.com/" not in str(p["url"]):
                raise _bad(f"prospects[{i}]: `url` must be a LinkedIn profile URL "
                           f"(received {p['url']!r})")
        flags = dict(
            campaign_id=campaign_id,
            can_create_duplicates=can_create_duplicates,
            move_duplicates_to_other_list=move_duplicates_to_other_list,
            should_overwrite_custom_profile_data=should_overwrite_custom_profile_data,
            add_existing_prospect_in_campaign=add_existing_prospect_in_campaign,
        )
        # Same guards + same body as the real call: the preview cannot diverge.
        body = _run(lambda: WaalaxyClient.build_add_prospects_body(
            batch, prospect_list_id, origin=origin, **flags))
        if dry_run:
            return {"dry_run": True, "total": len(batch), "would_post": body}
        raw = _run(lambda: _client().add_prospects(batch, prospect_list_id, origin=origin, **flags),
                   writes=True)
        return _receipt(raw, batch, campaign_id)
