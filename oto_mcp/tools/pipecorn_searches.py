"""The searches of the `pipecorn` tool, in Pipecorn's own DATABASES (never a LinkedIn session:
the client always sends `live: false`): the people at ONE company and a free people preview;
the companies matching filters and a free company preview.

Three ops of `pipecorn` (the connector serves its read/act pair only,
`tests/test_convention_act.py`), run here: `people` creates a search and answers at once
with its `search_id`; `people_result` reads it back (free, exempt from Pipecorn's rate
limit), `done: false` while it runs; `people_preview` answers at once — how many people
match, and 25 of them. `waterfall_people` submits and reads a search for you
(`waterfall/gens.py`). The company ops mirror them: `companies` starts an import of the
companies matching filters and answers its `list_id`; `companies_result` reads it (`GET
/lists/{id}`, free), the companies whole; `companies_preview` answers at once — how many
match, and 25 of them. Pipecorn requires a webhook for an import: the address is generated
on the instance's own host, and only acknowledges (`pipecorn_receiver.py`) — the result is
read back here.

**No credit.** A people search draws on the plan's extraction limits, a company import on
its import limits, not on the enrichment balance; the previews draw on nothing; a read is
free. Every call traces `provider_credits` = 0 — measured, never absent: the billing lens
bills a `pipecorn` call on it — and `quantity` = 0, no billable result whatever rows it returns. A lead carries `email`, `email_status` and `phone`: never
served (`without_contacts`) — a contact is the contact lookup's, priced as such.

**The shared key** (any key that is not the caller's own) serves them only where the
instance opens them (`pipecorn:people`, `pipecorn:companies` in `platform.ops`,
`tools/pipecorn_shared.py`). There, a search and a preview resolve WITH the usage checks —
the per-org fairness on the shared key (`access/platform_rate.py`), the daily quota, the
spend blocks — and a search extracts at most `SHARED_LIMIT_MAX` people, an import
`SHARED_COMPANIES_MAX` companies: one org's bulk extraction must not exhaust the plan every
other org draws on. A search traces `units` 1 there, a preview and a read 0. A search is
read back with the key that created it."""
from __future__ import annotations

from mcp.types import ErrorData, INVALID_PARAMS

from .. import session_org, travaux_lances
from ..mcp_errors import McpError

#: The ops, and the arguments each takes (beyond `op`).
FILTERS = ("job_titles", "excluded_job_titles", "seniority_levels", "functions",
           "included_locations", "excluded_locations")
COMPANY_FILTERS = ("keyword", "included_industries", "excluded_industries", "included_locations",
                   "excluded_locations", "company_size", "min_headcount", "max_headcount",
                   "min_year_founded", "max_year_founded", "naf_codes")
TAKES = {"people": {*FILTERS, "company_linkedin_url", "company_linkedin_id", "limit"},
         "people_result": {"search_id", "page", "per_page", "full"},
         "people_preview": {*FILTERS, "included_companies", "keyword"},
         "companies": {*COMPANY_FILTERS, "limit"},
         "companies_result": {"list_id", "full"},
         "companies_preview": set(COMPANY_FILTERS)}
#: How many people one search extracts by default, and at most on a shared key (the client's own bound,
#: 2500, applies on the caller's own key).
DEFAULT_LIMIT = 25
SHARED_LIMIT_MAX = 100
#: The same for a company import (Pipecorn's own bound is 1000).
DEFAULT_COMPANIES = 100
SHARED_COMPANIES_MAX = 250
#: A search that will not finish: Pipecorn's error statuses (`GET /searches/{id}`).
_FAILED = frozenset({"rate_limited", "unauthorized", "forbidden", "not_found",
                     "internal_server_error", "error"})
#: An import that will not finish (`GET /lists/{id}`), and one still running.
_LIST_FAILED = frozenset({"ERROR", "NOT_ENOUGH_CREDITS", "FORBIDDEN", "LIMIT_REACHED", "UNAUTHORIZED"})


def _bad(msg: str) -> McpError:
    return McpError(ErrorData(code=INVALID_PARAMS, message=msg))


def _person(item: dict) -> dict:
    """One lead as a list reads it: who, what title, where, which company."""
    lead = item.get("lead") if isinstance(item.get("lead"), dict) else {}
    company = item.get("company") if isinstance(item.get("company"), dict) else {}
    name = " ".join(str(x) for x in (lead.get("first_name"), lead.get("last_name")) if x)
    out = {"lead_id": lead.get("id"), "full_name": name or None, "title": lead.get("title"),
           "linkedin_url": lead.get("linkedin_url"), "location": lead.get("location"),
           "company": company.get("name"), "company_website": company.get("website"),
           "company_linkedin_url": company.get("linkedin_url"),
           "years_in_position": lead.get("years_in_position")}
    return {k: v for k, v in out.items() if v not in (None, "", [], {})}


def _company(item: dict) -> dict:
    """One company as a list reads it."""
    out = {"name": item.get("company_name"),
           "website": item.get("company_website") or item.get("website"),
           "domain": item.get("domain"), "linkedin_url": item.get("linkedin_url"),
           "industry": item.get("industry"), "location": item.get("location"),
           "employees": item.get("employee_count"), "employees_band": item.get("employee_range"),
           "year_founded": item.get("year_founded")}
    return {k: v for k, v in out.items() if v not in (None, "", [], {})}


def _trace(rc, *, units: int) -> None:
    # `quantity` keeps the tool's meaning (`tools/pipecorn.py`, Metering): 1 a billable result
    # found, else 0 — a search, a read and a preview bill nothing, so 0 whatever rows they return
    # (the aggregated view sums `quantity` per tool, without the op). The row count is in the
    # answer (`count`). `units` is the shared key's quota axis: noted on the platform key only.
    if rc.is_platform:
        session_org.note_call_trace(quantity=0, provider_credits=0, units=units)
    else:
        session_org.note_call_trace(quantity=0, provider_credits=0)


def check(op: str, given: dict) -> None:
    """What an op needs before any key is resolved."""
    if op == "people" and not (given.get("company_linkedin_url") or given.get("company_linkedin_id")):
        raise _bad("op='people' needs the company: `company_linkedin_url` (linkedin.com/company/…) or "
                   "`company_linkedin_id` — not a domain. Nothing was done.")
    if op == "people_result" and not given.get("search_id"):
        raise _bad("op='people_result' needs the `search_id` op='people' returned.")
    if op == "companies_result" and not given.get("list_id"):
        raise _bad("op='companies_result' needs the `list_id` op='companies' returned.")


def run(op: str, client, rc, given: dict, call, own_key: bool) -> dict:
    """One people op, on a resolved key. `call(fn)` sends through the tool's own translation of
    Pipecorn's refusals; `own_key`: the caller's own key (no extraction bound but the client's)."""
    from oto.tools.pipecorn import without_contacts
    if op.startswith("companies"):
        return _companies(op, client, rc, given, call, own_key)
    filters = {k: given.get(k) for k in FILTERS}

    if op == "people_result":
        search_id = given["search_id"]
        answer = call(lambda: client.get_search(search_id, page=given.get("page"),
                                                per_page=given.get("per_page")))
        search = answer.get("search") if isinstance(answer, dict) else None
        status = (search or {}).get("status")
        if status in _FAILED:
            _trace(rc, units=0)
            raise McpError(ErrorData(
                code=INVALID_PARAMS,
                message=f"Refusal `pipecorn_search_failed`: Pipecorn stopped search {search_id} ({status}); "
                        "nothing more will come. Create it again later.",
                data={"code": "pipecorn_search_failed", "retryable": False, "status": status}))
        if not (search or {}).get("results_ready"):
            _trace(rc, units=0)
            return {"done": False, "search_id": search_id, "status": status or "ongoing",
                    "next_step": "Still running: read it again in a few seconds."}
        leads = [x for x in (answer.get("leads") or []) if isinstance(x, dict)]
        _trace(rc, units=0)
        found = without_contacts(leads) if given.get("full") else [_person(x) for x in leads]
        return {"done": True, "search_id": search_id, "people": found, "count": len(found),
                "pagination": answer.get("pagination"), "pipecorn_credits": 0}

    if op == "people_preview":
        answer = call(lambda: client.preview_people(
            included_companies=given.get("included_companies"), keyword=given.get("keyword"), **filters))
        preview = [p for p in (answer.get("preview") or []) if isinstance(p, dict)]
        _trace(rc, units=0)
        return {"total_count": answer.get("total_count"), "people": without_contacts(preview),
                "count": len(preview), "pipecorn_credits": 0}

    wanted = DEFAULT_LIMIT if given.get("limit") is None else given["limit"]
    if not own_key and wanted > SHARED_LIMIT_MAX:
        raise _bad(f"On the shared key a people search extracts at most {SHARED_LIMIT_MAX} people "
                   f"(`limit`); got {wanted}. Narrow it, or use your own Pipecorn key. Nothing was done.")
    url, ident = given.get("company_linkedin_url"), given.get("company_linkedin_id")
    page_of = (url or "").rstrip("/").rsplit("/", 1)[-1] or ident
    answer = call(lambda: client.search_people_at_company(
        name=f"People at {page_of}", company_linkedin_url=url, company_linkedin_id=ident,
        limit=wanted, **filters))
    _trace(rc, units=1)
    message = answer.get("message") if isinstance(answer, dict) else None
    search_id = message.get("id") if isinstance(message, dict) else None
    if not search_id:
        if isinstance(message, str) and "no company" in message.lower():
            # An unknown company: Pipecorn answers 200 without a search.
            return {"found": False, "search_id": None, "pipecorn_credits": 0, "message": message,
                    "next_step": "Check the LinkedIn page (waterfall_company returns it)."}
        # Anything else without an id (a search queued until the plan's limit resets…): never read
        # as « no company » — Pipecorn's own answer, named.
        raise McpError(ErrorData(
            code=INVALID_PARAMS,
            message="Refusal `pipecorn_search_not_created`: Pipecorn answered without a search id — "
                    f"{str(answer)[:300]}. Do not create it again blindly: it may be queued.",
            data={"code": "pipecorn_search_not_created", "retryable": False}))
    travaux_lances.noter("pipecorn_search", search_id)
    return {"found": True, "search_id": search_id, "status": "ongoing", "pipecorn_credits": 0,
            "expected_count": message.get("expected_profiles_count"),
            "next_step": f"Call pipecorn(op='people_result', search_id='{search_id}') in a few seconds; "
                         "reads are free."}


def _companies(op: str, client, rc, given: dict, call, own_key: bool) -> dict:
    """One company op, on a resolved key — `run`'s twin."""
    from oto.tools.pipecorn import without_contacts

    from .. import pipecorn_receiver
    filters = {k: given.get(k) for k in COMPANY_FILTERS}

    if op == "companies_result":
        list_id = given["list_id"]
        answer = call(lambda: client.get_list(list_id))
        status = answer.get("status") if isinstance(answer, dict) else None
        if status in _LIST_FAILED:
            _trace(rc, units=0)
            raise McpError(ErrorData(
                code=INVALID_PARAMS,
                message=f"Refusal `pipecorn_import_failed`: Pipecorn stopped import {list_id} ({status}); "
                        "nothing more will come.",
                data={"code": "pipecorn_import_failed", "retryable": False, "status": status}))
        if status != "FINISHED":
            _trace(rc, units=0)
            return {"done": False, "list_id": list_id, "status": status or "ONGOING",
                    "next_step": "Still importing: read it again in a few seconds."}
        found = [c for c in (answer.get("companies") or []) if isinstance(c, dict)]
        _trace(rc, units=0)
        companies = without_contacts(found) if given.get("full") else [_company(c) for c in found]
        return {"done": True, "list_id": list_id, "companies": companies, "count": len(companies),
                "not_found": answer.get("companies_not_found") or [], "pipecorn_credits": 0}

    if op == "companies_preview":
        answer = call(lambda: client.preview_companies(**filters))
        preview = [c for c in (answer.get("preview") or []) if isinstance(c, dict)]
        _trace(rc, units=0)
        return {"total_count": answer.get("total_count"), "count": len(preview),
                "companies": [_company(c) for c in preview], "pipecorn_credits": 0}

    wanted = DEFAULT_COMPANIES if given.get("limit") is None else given["limit"]
    if not own_key and wanted > SHARED_COMPANIES_MAX:
        raise _bad(f"On the shared key a company search imports at most {SHARED_COMPANIES_MAX} companies "
                   f"(`limit`); got {wanted}. Narrow it, or use your own Pipecorn key. Nothing was done.")
    answer = call(lambda: client.search_companies(
        webhook_url=pipecorn_receiver.url_de_reception(), name="Company search", limit=wanted, **filters))
    _trace(rc, units=1)
    list_id = answer.get("id") if isinstance(answer, dict) else None
    if not list_id:
        raise McpError(ErrorData(
            code=INVALID_PARAMS,
            message="Refusal `pipecorn_import_not_created`: Pipecorn answered without an import id — "
                    f"{str(answer)[:300]}. Do not start it again blindly.",
            data={"code": "pipecorn_import_not_created", "retryable": False}))
    travaux_lances.noter("pipecorn_list", list_id)
    return {"found": True, "list_id": list_id, "status": "ONGOING", "total": answer.get("total"),
            "preview": [_company(c) for c in (answer.get("preview") or []) if isinstance(c, dict)][:5],
            "pipecorn_credits": 0,
            "next_step": f"Call pipecorn(op='companies_result', list_id='{list_id}') in a few seconds; "
                         "reads are free."}
