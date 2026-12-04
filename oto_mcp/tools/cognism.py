"""Cognism — B2B company/person search + reveal (email/phone) +
identity enrichment.

Classic connector (`kind="tools"`) on Cognism's synchronous REST API
(developers.cognism.com). LLM contract curated here; the HTTP client lives in
oto-core (`oto.tools.cognism.client.CognismClient`). Standard key cascade
(`resolve_api_key("cognism")`: BYO user > BYO org) — no platform mode
(key shared at org scale via BYO org, not an Otomata grant).

The filter DSL (`filters`) is a dict passed almost as is to Cognism — too
large (~150 fields, deep nesting) to be modeled field by field
on the tool side. Full reference: `cognism-filters` guide (`oto_guide`,
op=read, slug="cognism-filters"). CLOSED-value fields are validated
client-side BEFORE the network call (enum typo → explicit error, not a
silent empty page).

**Consolidated surface (ADR 0047 §Amendment, applied to the cognism connector)**:
9 → 6 tools. The homogeneous axis here is the **target** (contact = the person /
account = the company), not the verb: `search` and `redeem` take EXACTLY
the same parameters on both sides (`filters`/`index_size`/`last_returned_key`
on one hand, `ids`/`redeem_ids`/`merge_phones_and_locations` on the other), and
`entitlement` takes none. Hence `cognism_search`, `cognism_redeem` and
`cognism_entitlement`, the target in the `op` parameter.

⚠️ **The free/paid boundary is carried by the TOOL NAME, deliberately**:
`cognism_search` = FREE preview (`has*` flags, no real email/phone);
`cognism_redeem` = reveal **billed in credits**, the whole tool, no free op
inside. Grouping by business object (`cognism_contact(op=search|redeem|enrich)`)
would have drowned the one fact that costs money in a list of ops of a free
search tool — besides merging three disjoint parameter sets. Corollary:
**`op` has no default anywhere in this module** — on `cognism_redeem` because
no credit must be able to go out without an explicit intent, on the two
others because the targets are not interchangeable (the `filters` of a company
search does not have the same root as that of a contact search: a guessed target
would return an empty or wrong page, not an error).

**Batches (04/12/2026)**: Cognism has no batch enrich endpoint and redeems 20
ids per request. `cognism_enrich_contact`/`_account` take `items` (≤ 50, a loop
here, 5 in flight) and answer a compact receipt whose `redeem_ids`/`account_ids`
go straight to `cognism_redeem` — enrich stays a preview (no email/phone), the
reveal stays on its own tool. `cognism_redeem` takes ≤ 100 ids and sends them 20 at a time;
what early chunks revealed (and paid) is never lost when a later one fails.
`cognism_opt_out` covers the Compliance API (free): with it, every request of
Cognism's public API collection has a tool.

Three tools stay STANDALONE:
- `cognism_enrich_contact` / `cognism_enrich_account`: DISJOINT variants —
  11 and 8 identity parameters of which only 3 in common (`linkedin_url`,
  `anchor_fields`, `min_match_score`); the rest (email/sha256/phone_number/
  job_title/account_name/account_website… vs name/website/domain/country/city)
  does not overlap, and even `min_match_score` does not have the same upstream default
  (30 contact / 40 account). Merged, they would weigh in the schema exactly what
  they weigh separately (criterion = parameter homogeneity, not the count).
- `cognism_filter_values`: discovery of the allowed values of a DYNAMIC filter
  field — its `kind` (technologies/regions/naics/…) is a vocabulary unrelated
  to the contact/account target, conflating it with `op` would create two meanings
  for one parameter. Same case as `zoho_modules`.
"""
from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Literal, Optional

from fastmcp import FastMCP
from ..mcp_errors import McpError
from mcp.types import ErrorData, INVALID_PARAMS

from .. import access, session_org
from ..connectors import verify as connector_verify


def _verify(fields: dict, config: dict | None = None) -> None:
    """"Test the connection" probe — otomata-tech/oto#69. Covers `auth` ONLY.

    `verify_key()` (already in the client — a `GET
    entitlement/contactEntitlementSubscription` call, written in oto-core for
    exactly this use: "Validate the key via an entitlement call. Raises the
    upstream HTTPError (401 = invalid key) on failure."). Bearer token, read with no
    side effect.

    **Authenticated ≠ usable** (class oto#69): does not distinguish scope
    here — the Contact entitlement is a BASE subscription, not one of the two
    targets (`contact`/`account`) that `_target()` already refuses upstream for an
    unknown op.
    """
    from oto.tools.cognism.client import CognismClient

    CognismClient(api_key=fields["key"]).verify_key()


# The connector's two TARGETS, values of `op`: the contact (the person) and
# the account (the company). Single source — input validation AND the
# refusal message derive from it, so an added target cannot be accepted without being
# announced (nor the reverse).
_TARGETS = ("contact", "account")
_TARGETS_ERROR = "op must be 'contact' or 'account'"

# Default page size AT COGNISM, which differs by target (25 contacts,
# 100 companies). `index_size=None` = "the target's default": freezing a single
# value would silently change pagination on one of the two sides.
_DEFAULT_INDEX_SIZE = {"contact": 25, "account": 100}


def _bad(msg: str) -> McpError:
    return McpError(ErrorData(code=INVALID_PARAMS, message=msg))


def _target(op: str) -> str:
    """Validate `op` BEFORE any key resolution and any network call — an unknown
    target must never reach the client (hence never, via a derived path,
    consume a credit)."""
    if op not in _TARGETS:
        raise _bad(_TARGETS_ERROR)
    return op


HIRING_EVENTS_KEPT = 5


def _trim_one(holder, keep: int) -> None:
    events = holder.get("hiringEvent") if isinstance(holder, dict) else None
    if isinstance(events, list) and len(events) > keep:
        holder["hiringEvent"] = events[:keep]
        holder["hiringEvent_total"] = len(events)


def trim_hiring_events(result, keep: Optional[int]):
    """Cut each redeemed record's job-posting events to `keep` (None = untouched).

    A redeem answers `{"total", "result": [records]}`. A hiring company's events
    (`account.hiringEvent` on a contact, `hiringEvent` on an account) can run to
    hundreds of entries, written by the client as ONE line that no reader can page —
    the email and phone the credit paid for end up out of reach. Only that list is
    cut, and `hiringEvent_total` says how long it was; any other shape passes as is.
    """
    if keep is None or not isinstance(result, dict):
        return result
    records = result.get("result", result.get("results"))
    if not isinstance(records, list):
        return result
    for rec in records:
        if isinstance(rec, dict):
            _trim_one(rec, keep)
            _trim_one(rec.get("account"), keep)
    return result


# --- batches -----------------------------------------------------------------
#
# Cognism has NO batch enrich endpoint (one identity per `/enrich` call) and its
# redeem takes at most 20 ids per call (developers.cognism.com, Redeem API:
# "Provide one or up to 20 IDs"). The batch paths below loop server-side.
#
# Caps come from the REST invoke timeout (`capabilities/tools_me.py`, 45 s): 50
# enrich calls at 5 in flight is ~10 round-trips of ~1-2 s; 100 redeem ids is 5
# sequential calls, cut by `_REDEEM_BUDGET_S` so a slow Cognism never makes the
# caller time out AFTER credits were spent (paid records would be lost).
_REDEEM_BUDGET_S = 25.0
_BULK_MAX_ITEMS = 50
_BULK_CONCURRENCY = 5
_REDEEM_CHUNK = 20
_REDEEM_MAX_IDS = 100

# The keys a batch item may carry = the solo tool's parameters, same names.
_CONTACT_ITEM_KEYS = ("first_name", "last_name", "email", "sha256", "linkedin_url",
                      "phone_number", "job_title", "account_name", "account_website",
                      "anchor_fields", "min_match_score")
_ACCOUNT_ITEM_KEYS = ("name", "website", "domain", "linkedin_url", "country", "city",
                      "anchor_fields", "min_match_score")
_IDENTITY_FREE_KEYS = ("anchor_fields", "min_match_score")


def _status(exc: Exception) -> Optional[int]:
    code = getattr(exc, "status_code", None)
    if code is None:
        code = getattr(getattr(exc, "response", None), "status_code", None)
    return code


def _fatal(exc: Exception) -> bool:
    """Errors that would repeat on every item: bad key, network down. They stop
    a batch at once; anything else (one identity Cognism rejects) stays per item."""
    import requests
    if _status(exc) in (401, 403):
        return True
    return isinstance(exc, (requests.exceptions.ConnectionError, requests.exceptions.Timeout))


def _check_items(items, allowed: tuple, tool: str) -> list:
    """Refuse the whole batch on a shape error BEFORE any call: a misspelt key
    would otherwise enrich on fewer fields than meant, silently."""
    if not isinstance(items, list) or not items:
        raise _bad(f"{tool}: `items` must be a non-empty list of objects.")
    if len(items) > _BULK_MAX_ITEMS:
        raise _bad(f"{tool}: {len(items)} items — max {_BULK_MAX_ITEMS} per call, "
                   "split into several calls (or a recipe for a whole table).")
    for i, it in enumerate(items):
        if not isinstance(it, dict):
            raise _bad(f"{tool}: items[{i}] is not an object.")
        unknown = sorted(set(it) - set(allowed))
        if unknown:
            raise _bad(f"{tool}: items[{i}] has unknown key(s) {unknown}; "
                       f"allowed: {list(allowed)}.")
    return items


_CONTACT_SUMMARY = ("id", "redeemId", "fullName", "jobTitle")
_ACCOUNT_SUMMARY = ("id", "name")


def _summary(res, target: str) -> dict:
    """The match of one enrich call, compact: who it is, its score, the ids to
    redeem it with, and which paid fields it holds (`available`, from Cognism's
    `has*` flags) — never the whole preview record N times over."""
    rows = res.get("results") if isinstance(res, dict) else None
    if not rows:
        return {"match": None}
    rec = rows[0] if isinstance(rows[0], dict) else {}
    keys = _CONTACT_SUMMARY if target == "contact" else _ACCOUNT_SUMMARY
    out = {k: rec[k] for k in keys if rec.get(k) is not None}
    acct = rec.get("account")
    if target == "contact" and isinstance(acct, dict):
        out["account"] = {k: acct[k] for k in ("id", "name") if acct.get(k)}
    out["matchScore"] = res.get("matchScore")
    out["available"] = sorted(k[3].lower() + k[4:] for k, v in rec.items()
                              if k.startswith("has") and len(k) > 3 and v is True)
    return out


def _run_batch(items: list, fn) -> list:
    """`fn(item)` for each item, `_BULK_CONCURRENCY` in flight. Returns
    `(index, ok, value_or_error)` in INDEX order. A fatal error (see `_fatal`)
    cancels what has not started and re-raises."""
    results: list = [None] * len(items)
    pool = ThreadPoolExecutor(max_workers=min(_BULK_CONCURRENCY, len(items)))
    futures = {pool.submit(fn, it): i for i, it in enumerate(items)}
    try:
        for fut in as_completed(futures):
            i = futures[fut]
            try:
                results[i] = (i, True, fut.result())
            except Exception as e:
                if _fatal(e):
                    pool.shutdown(wait=False, cancel_futures=True)
                    raise
                results[i] = (i, False, str(e))
    finally:
        pool.shutdown(wait=True)
    return [r for r in results if r is not None]


def _check_values(values, name: str) -> list:
    if not isinstance(values, list) or not values:
        raise _bad(f"`{name}` must be a non-empty list.")
    if len(values) > _BULK_MAX_ITEMS:
        raise _bad(f"`{name}`: {len(values)} values — max {_BULK_MAX_ITEMS} per call.")
    return values


def _enrich_receipt(target: str, outcomes: list, compact: bool) -> dict:
    results, failed = [], []
    for i, ok, val in outcomes:
        if not ok:
            failed.append({"index": i, "error": val})
            continue
        row = {"index": i, **_summary(val, target)}
        if not compact and row.get("match", True) is not None:
            row["record"] = (val.get("results") or [None])[0]
        results.append(row)
    matched = [r for r in results if r.get("match", True) is not None]
    receipt = {
        "total": len(outcomes),
        "matched": len(matched),
        "unmatched": len(results) - len(matched),
        "failed": failed,
        "results": results,
    }
    if target == "contact":
        receipt["redeem_ids"] = [r["redeemId"] for r in matched if r.get("redeemId")]
    else:
        receipt["account_ids"] = [r["id"] for r in matched if r.get("id")]
    receipt["next_step"] = (
        "Enrich is a preview: no email or phone yet. Reveal the matches with "
        + ("cognism_redeem(op='contact', redeem_ids=<redeem_ids>) — SPENDS CREDITS, "
           "one per contact." if target == "contact" else
           "cognism_redeem(op='account', ids=<account_ids>).")
    )
    return receipt


def _records_key(res: dict) -> Optional[str]:
    for k in ("result", "results"):
        if isinstance(res.get(k), list):
            return k
    return None


def _redeem_chunked(call, key: str, values: list) -> dict:
    """Redeem `values` 20 at a time and merge the pages into ONE answer, in
    Cognism's own shape (`total`/`result`, or `totalResults`/`results`).

    The first chunk failing raises (nothing was spent). A later chunk failing
    must NOT lose what earlier chunks already paid for: its ids go to
    `failed`, and after a fatal error — or once `_REDEEM_BUDGET_S` is spent —
    the rest to `not_attempted`."""
    started = time.monotonic()
    chunks = [values[i:i + _REDEEM_CHUNK] for i in range(0, len(values), _REDEEM_CHUNK)]
    if len(chunks) == 1:
        return call(**{key: values})  # Cognism's answer, untouched
    merged: Optional[dict] = None
    failed: list = []
    not_attempted: list = []
    for n, chunk in enumerate(chunks):
        if n and time.monotonic() - started > _REDEEM_BUDGET_S:
            for rest in chunks[n:]:
                not_attempted.extend(rest)
            break
        try:
            res = call(**{key: chunk})
        except Exception as e:
            if n == 0:
                raise
            failed.append({key: chunk, "error": str(e)})
            if _fatal(e):
                for rest in chunks[n + 1:]:
                    not_attempted.extend(rest)
                break
            continue
        if not isinstance(res, dict):
            continue
        if merged is None:
            merged = dict(res)
            rk = _records_key(merged)
            if rk:
                merged[rk] = list(merged[rk])
            continue
        rk = _records_key(merged) or _records_key(res)
        if rk:
            merged.setdefault(rk, []).extend(res.get(rk) or [])
        for tk in ("total", "totalResults"):
            if isinstance(res.get(tk), int):
                merged[tk] = (merged.get(tk) or 0) + res[tk]
    merged = merged or {"total": 0, "result": []}
    if len(chunks) > 1:
        merged["calls"] = len(chunks)
    if failed:
        merged["failed"] = failed
    if not_attempted:
        merged["not_attempted"] = {key: not_attempted}
    return merged


def register(mcp: FastMCP) -> None:
    from oto.tools.cognism.client import CognismClient

    connector_verify.register("cognism", _verify)

    def _client() -> tuple[CognismClient, bool]:
        key, is_platform = access.resolve_api_key("cognism")
        return CognismClient(api_key=key), is_platform

    def _run(fn, units=lambda result: 1):
        """Run a Cognism call: translates an error into an actionable McpError
        (ValueError = invalid filter detected client-side, no network call;
        upstream 5xx = retry; 401 = invalid key; otherwise = Cognism error as
        is) and counts platform usage on success (platform mode
        currently not open for Cognism, de facto no-op)."""
        client, is_platform = _client()
        try:
            result = fn(client)
        except McpError:
            raise
        except ValueError as e:
            raise McpError(ErrorData(code=INVALID_PARAMS, message=str(e)))
        except Exception as e:
            resp = getattr(e, "response", None)
            status = getattr(resp, "status_code", None)
            if status and status >= 500:
                msg = (f"Cognism returned a server error ({status}). An upstream 5xx "
                       "does not prove an outage: first check the call's "
                       "parameters. If the input is correct: a single new "
                       "attempt, deferred.")
            elif status == 401:
                msg = "Cognism key invalid or revoked (401). Check the key that was set."
            else:
                msg = f"Cognism could not process the request ({e})."
            raise McpError(ErrorData(code=INVALID_PARAMS, message=msg))
        if is_platform:
            session_org.note_call_trace(units=max(1, units(result)))
        return result

    def _enrich_many(target: str, items, solo: dict, compact: bool) -> dict:
        tool = f"cognism_enrich_{target}"
        given = sorted(k for k, v in solo.items() if v is not None)
        if given:
            raise _bad(f"{tool}: pass `items` OR the single-identity fields, not "
                       f"both (got {given} with `items`).")
        allowed = _CONTACT_ITEM_KEYS if target == "contact" else _ACCOUNT_ITEM_KEYS
        batch = _check_items(items, allowed, tool)

        def _one(c, item):
            if not any(item.get(k) for k in allowed if k not in _IDENTITY_FREE_KEYS):
                raise ValueError("no identity field")
            method = c.enrich_contact if target == "contact" else c.enrich_account
            return method(**{k: item.get(k) for k in allowed})

        outcomes = _run(lambda c: _run_batch(batch, lambda it: _one(c, it)),
                        units=lambda out: len(out))
        return _enrich_receipt(target, outcomes, compact)

    @mcp.tool()
    def cognism_search(
        op: Literal["contact", "account"],
        filters: Optional[dict] = None,
        index_size: Optional[int] = None,
        last_returned_key: Optional[str] = None,
    ) -> dict:
        """Search the B2B database — contacts (people) or accounts (companies).
        FREE preview: SPENDS NO CREDITS (Cognism).

        `op` — the target. Required, no default: the two are NOT interchangeable
        (the `filters` dict does not have the same root, see below), so a guessed
        target would return an empty or wrong page rather than an error.
        - **"contact"**: search B2B contacts by name/title/seniority/location/
          company + more.
        - **"account"**: search B2B companies by name/domain/industry/headcount/
          technologies + more.

        Returns the raw Cognism page: `results[]` (contacts/companies with `has*`
        boolean flags — NOT real email/phone), `totalResults`, `lastReturnedKey`
        (cursor for the next page). Use `cognism_redeem` to reveal the real
        email/phone (contact) or the full record (account) for a match — that one
        SPENDS CREDITS, unlike this search.

        Args:
            op: contact | account.
            filters: nested filter dict matching Cognism's exact JSON shape.
                - op="contact": top-level contact fields (firstName, jobTitles,
                  seniority…) plus a nested `account` object for the employer's
                  firmographics (types, industries, headcount, technologies…).
                - op="account": the same firmographic fields, but AT THE ROOT
                  (no `account` prefix — the company IS the root object for this
                  endpoint).
                See the `cognism-filters` guide (oto_guide, op=read) for the full
                DSL (~150 fields) — closed-set fields are validated before the
                network call: op="contact" (seniority, jobFunctions,
                managementLevel, account.types, funding type/series, hiring
                department, sort_fields, accountSearchOptions), op="account"
                (types, funding type/series, hiring department,
                accountSearchOptions).
            index_size: page size, max 100. Omitted = Cognism's own default FOR
                THAT TARGET: 25 for op="contact", 100 for op="account".
            last_returned_key: cursor from the previous page's response. Empty
                = first page. Cognism paginates SEQUENTIALLY only — you cannot
                jump to an arbitrary page. Same for both targets.
        """
        target = _target(op)
        size = index_size if index_size is not None else _DEFAULT_INDEX_SIZE[target]
        if target == "contact":
            return _run(lambda c: c.search_contacts(
                filters, index_size=size, last_returned_key=last_returned_key,
            ))
        return _run(lambda c: c.search_accounts(
            filters, index_size=size, last_returned_key=last_returned_key,
        ))

    @mcp.tool()
    def cognism_redeem(
        op: Literal["contact", "account"],
        ids: Optional[list[str]] = None,
        redeem_ids: Optional[list[str]] = None,
        merge_phones_and_locations: bool = False,
        max_hiring_events: Optional[int] = HIRING_EVENTS_KEPT,
    ) -> dict:
        """⚠️ SPENDS CREDITS. Reveal the full record of matches previously found
        with `cognism_search` — searching is free, THIS call is billed (Cognism).

        `op` — the target. Required, no default: nothing in this tool is free.
        - **"contact"**: reveal full contact data (real email/phone) for contacts
          found via `cognism_search(op="contact")`.
        - **"account"**: reveal full company data for accounts found via
          `cognism_search(op="account")`.

        Returns Cognism's answer with the full records (`total` + `result`, or
        `totalResults` + `results`). Up to 100 ids per call: Cognism takes 20 per
        request, so more are sent 20 at a time and merged into one answer
        (`calls` = requests made). If a later batch fails, what earlier batches
        revealed is still returned — the failed ids are in `failed` (and, after a
        key/network error or when Cognism is too slow to finish in time, the
        unsent ones in `not_attempted`): retry only those.

        Args:
            op: contact | account.
            ids: contact ids (op="contact") / account ids (op="account") from a
                prior search or enrich, OR…
            redeem_ids: redeemIds from a prior search (they encode contact +
                current job title + company — Cognism falls back to the current
                redeemId if this one is stale after a job change). Exactly one of
                `ids`/`redeem_ids` is required — mixing both in one call is not
                supported by Cognism.
            merge_phones_and_locations: merge the phones/locations arrays in the
                response.
            max_hiring_events: the company's job-posting events kept per record
                (`account.hiringEvent` on a contact, `hiringEvent` on an
                account), default 5 — a hiring company carries
                hundreds, enough to bury the email and phone this call paid for.
                The full count stays next to it (`hiringEvent_total`). `None` =
                keep them all.
        """
        target = _target(op)
        if max_hiring_events is not None and max_hiring_events < 0:
            raise _bad("max_hiring_events must be >= 0, or None to keep them all")
        if not ids and not redeem_ids:
            raise _bad(f"cognism_redeem(op='{target}') requires `ids` or "
                       "`redeem_ids` — this call consumes credits, nothing is "
                       "guessed. Both come from a previous `cognism_search`.")
        if ids and redeem_ids:
            raise _bad("cognism_redeem: pass `ids` OR `redeem_ids`, not both — "
                       "Cognism does not mix them in one call.")
        key, values = ("ids", list(ids)) if ids else ("redeem_ids", list(redeem_ids))
        if len(values) > _REDEEM_MAX_IDS:
            raise _bad(f"cognism_redeem: {len(values)} ids — max {_REDEEM_MAX_IDS} "
                       "per call (this call spends credits: split it).")

        def _go(c):
            method = c.redeem_contacts if target == "contact" else c.redeem_accounts
            return _redeem_chunked(
                lambda **kw: method(ids=kw.get("ids"), redeem_ids=kw.get("redeem_ids"),
                                    merge_phones_and_locations=merge_phones_and_locations),
                key, values)

        def _units(result):
            # One unit per upstream request, as before chunking (1 call = 1):
            # the platform price is not changed here.
            return result.get("calls", 1) if isinstance(result, dict) else 1

        result = _run(_go, units=_units)
        return trim_hiring_events(result, max_hiring_events)

    @mcp.tool()
    def cognism_enrich_contact(
        first_name: Optional[str] = None,
        last_name: Optional[str] = None,
        email: Optional[str] = None,
        sha256: Optional[str] = None,
        linkedin_url: Optional[str] = None,
        phone_number: Optional[str] = None,
        job_title: Optional[str] = None,
        account_name: Optional[str] = None,
        account_website: Optional[str] = None,
        anchor_fields: Optional[list[str]] = None,
        min_match_score: Optional[int] = None,
        items: Optional[list[dict]] = None,
        compact: bool = True,
    ) -> dict:
        """Find the best-match contact from identity details — for ONE person, or
        up to 50 in one call (`items`). No search step. A PREVIEW: like
        `cognism_search`, it returns `has*` flags and a `redeemId`, not the email or
        phone — reveal those with `cognism_redeem` (Cognism).

        ONE person: pass the identity fields directly. Returns Cognism's answer
        (`matchScore` + `results[0]`, shape set by your entitlement), or an empty
        `results` if nothing scored above `min_match_score`.

        MANY people: pass `items` instead — a list of objects whose keys are this
        tool's own parameter names (first_name, last_name, email, sha256,
        linkedin_url, phone_number, job_title, account_name, account_website,
        anchor_fields, min_match_score); the other parameters must then stay
        empty. An unknown key refuses the whole batch before any call. Returns a
        receipt: `{total, matched, unmatched, failed: [{index, error}], results:
        [{index, id, redeemId, fullName, jobTitle, account, matchScore,
        available}], redeem_ids}` — `available` lists the paid fields the match
        holds (email, mobilePhoneNumbers, directPhoneNumbers…) and `redeem_ids`
        goes straight to `cognism_redeem(op="contact", redeem_ids=…)`. A bad key
        or network error stops the batch; any other error stays on its item.
        More than 50 rows (a whole table): a recipe or `waterfall_person`.

        Args:
            email / sha256 / linkedin_url: unique identifiers — best accuracy
                alone.
            first_name + last_name + job_title, combined with account_name or
                account_website: second-best accuracy combo.
            phone_number: searched across all phone number types.
            anchor_fields: fields that MUST match for a result to be returned.
            min_match_score: minimum score to return a match (Cognism default
                30; below ~27 is considered low quality). Provide as many
                fields as you have — Cognism returns its best match.
            items: batch mode, up to 50 identities (see above).
            compact: batch mode only — True (default) keeps the summary per
                match; False adds each full preview `record`.
        """
        solo = dict(first_name=first_name, last_name=last_name, email=email,
                    sha256=sha256, linkedin_url=linkedin_url, phone_number=phone_number,
                    job_title=job_title, account_name=account_name,
                    account_website=account_website, anchor_fields=anchor_fields,
                    min_match_score=min_match_score)
        if items is not None:
            return _enrich_many("contact", items, solo, compact)
        return _run(lambda c: c.enrich_contact(
            first_name=first_name, last_name=last_name, email=email,
            sha256=sha256, linkedin_url=linkedin_url, phone_number=phone_number,
            job_title=job_title, account_name=account_name,
            account_website=account_website, anchor_fields=anchor_fields,
            min_match_score=min_match_score,
        ))

    @mcp.tool()
    def cognism_enrich_account(
        name: Optional[str] = None,
        website: Optional[str] = None,
        domain: Optional[str] = None,
        linkedin_url: Optional[str] = None,
        country: Optional[str] = None,
        city: Optional[str] = None,
        anchor_fields: Optional[list[str]] = None,
        min_match_score: Optional[int] = None,
        items: Optional[list[dict]] = None,
        compact: bool = True,
    ) -> dict:
        """Find the best-match company from identity details — for ONE company,
        or up to 50 in one call (`items`). No search step (Cognism).

        ONE company: pass the identity fields directly (at least one).

        MANY companies: pass `items` instead — a list of objects whose keys are
        this tool's own parameter names (name, website, domain, linkedin_url,
        country, city, anchor_fields, min_match_score); the other parameters must
        then stay empty. An unknown key refuses the whole batch before any call.
        Returns a receipt: `{total, matched, unmatched, failed: [{index, error}],
        results: [{index, id, name, matchScore, available}], account_ids}` —
        `account_ids` goes straight to `cognism_redeem(op="account", ids=…)` for
        the full company records.

        Args:
            website / domain / linkedin_url: unique identifiers — best
                accuracy alone.
            name, combined with country or city (HQ or office): second-best
                accuracy combo.
            anchor_fields: fields that MUST match for a result to be returned.
            min_match_score: minimum score to return a match (Cognism default
                40 here — NOTE: different from `cognism_enrich_contact`'s
                default of 30; below ~35 is considered low quality for
                accounts).
            items: batch mode, up to 50 identities (see above).
            compact: batch mode only — True (default) keeps the summary per
                match; False adds each full preview `record`.
        """
        solo = dict(name=name, website=website, domain=domain,
                    linkedin_url=linkedin_url, country=country, city=city,
                    anchor_fields=anchor_fields, min_match_score=min_match_score)
        if items is not None:
            return _enrich_many("account", items, solo, compact)
        return _run(lambda c: c.enrich_account(
            name=name, website=website, domain=domain, linkedin_url=linkedin_url,
            country=country, city=city,
            anchor_fields=anchor_fields, min_match_score=min_match_score,
        ))

    @mcp.tool()
    def cognism_entitlement(op: Literal["contact", "account"]) -> dict:
        """Which fields the configured Cognism key can see — check before assuming
        a field will come back populated (Cognism).

        `op` — the target. Required, no default.
        - **"contact"**: contact fields (email, phones, education, skills…).
        - **"account"**: account/company fields.

        Args:
            op: contact | account.
        """
        target = _target(op)
        if target == "contact":
            return _run(lambda c: c.contact_entitlement())
        return _run(lambda c: c.account_entitlement())

    @mcp.tool()
    def cognism_opt_out(
        op: Literal["email", "id", "list"],
        email: Optional[str] = None,
        emails: Optional[list[str]] = None,
        redeem_id: Optional[str] = None,
        redeem_ids: Optional[list[str]] = None,
        page_size: int = 100,
        page_key: Optional[str] = None,
    ) -> dict:
        """Has a contact opted out of Cognism? Check BEFORE sequencing anyone
        found through Cognism (GDPR). FREE: no credits (Cognism Compliance API).

        `op`:
        - **"email"**: one `email`, or up to 50 `emails`.
        - **"id"**: one `redeem_id`, or up to 50 `redeem_ids` — the `redeemId`
          from a search, enrich or redeem (Cognism looks up opt-outs by redeemId,
          not by the bare contact `id`). Prefer "email" when the email is known:
          it is the reliable check.
        - **"list"**: the full opt-out list, paged — `page_size` (default 100) and
          the `page_key` returned by the previous page.

        `opted_out: false` means Cognism found no opt-out for THIS exact value
        (its 404) — not a proof of consent.

        Returns, for one value: `{"opted_out": bool, "record"?}`. For several:
        `{total, opted_out: [values], not_opted_out: [values], failed: [{value,
        error}]}`. For "list": Cognism's page as is.
        """
        if op not in ("email", "id", "list"):
            raise _bad("op must be 'email', 'id' or 'list'")
        if op == "list":
            return _run(lambda c: c.opt_out_list(page_size=page_size, page_key=page_key))
        one, many = (email, emails) if op == "email" else (redeem_id, redeem_ids)
        names = ("email", "emails") if op == "email" else ("redeem_id", "redeem_ids")
        if (one is None) == (many is None):
            raise _bad(f"cognism_opt_out(op='{op}') needs exactly one of "
                       f"`{names[0]}` or `{names[1]}`.")
        method = "opt_out_by_email" if op == "email" else "opt_out_by_id"
        if one is not None:
            return _run(lambda c: getattr(c, method)(one))
        values = _check_values(many, names[1])

        def _all(c):
            return _run_batch(values, lambda v: getattr(c, method)(v))

        outcomes = _run(_all, units=lambda out: len(out))
        receipt = {"total": len(values), "opted_out": [], "not_opted_out": [], "failed": []}
        for i, ok, val in outcomes:
            if not ok:
                receipt["failed"].append({"value": values[i], "error": val})
            elif val.get("opted_out"):
                receipt["opted_out"].append(values[i])
            else:
                receipt["not_opted_out"].append(values[i])
        return receipt

    @mcp.tool()
    def cognism_filter_values(
        kind: Literal["technologies", "managementLevels", "companySizes",
                      "industries", "jobFunctions", "regions", "countries",
                      "states", "sic", "isic", "naics", "skills",
                      "companyTypes", "seniority"],
        search: Optional[str] = None,
        index_size: int = 20,
        last_returned_key: Optional[str] = None,
    ) -> dict:
        """Allowed values for a DYNAMIC Cognism filter field (Cognism).

        Args:
            kind: one of "technologies", "managementLevels", "companySizes",
                "industries", "jobFunctions", "regions", "countries",
                "states", "sic", "isic", "naics", "skills", "companyTypes",
                "seniority". NOTE: seniority/jobFunctions/managementLevel are
                already validated client-side against a fixed list (see the
                `cognism-filters` guide) — you don't need this tool for those
                unless you suspect Cognism has updated the list.
            search: only for kind="technologies" (the one searchable/paginated
                list) — filters by substring.
            index_size, last_returned_key: pagination, kind="technologies" only.
        """
        return _run(lambda c: c.filter_values(
            kind, search=search, index_size=index_size,
            last_returned_key=last_returned_key,
        ))
