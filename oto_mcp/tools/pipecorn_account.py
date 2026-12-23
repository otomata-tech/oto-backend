"""The account's searches, company lists and personas at Pipecorn — read by `pipecorn`, written by
`pipecorn_act` — and the people search by the full set of database filters (`create_search`,
Pipecorn's advanced search).

**Reads, on `pipecorn`** (`READS`): `searches` (the account's searches, newest first, paged),
`lists` (its company lists), `personas`, `persona` (one).

**Writes, on `pipecorn_act`** (`lecture.ACTE`, the tool an MCP client asks to confirm,
`tests/test_convention_act.py`; each op classed in `tools/effets.py`): `create_search`,
`update_lead_status` (qualify or disqualify leads of a search), `delete_search`, `create_list`,
`update_list` (append companies), `create_persona`, `update_persona`, `delete_persona`.

**`create_search` is an act, not a read.** Each call CREATES a search on the customer's
Pipecorn account and draws one unit of the plan's daily profile-extraction quota per person
(docs.pipecorn.com, "Credits vs limits": "search leads by filters" is named there). A read
replayed by a recipe would create a new search each time, uncounted: on `pipecorn_act` it is
declared (`tools/effets.py`) and its `max_people` (Pipecorn's `limit`) is capped
(`ADVANCED_LIMIT_MAX`), refused above before anything is sent.

**The caller's own key, always.** A search, a list or a persona belongs to the ACCOUNT behind the
key: on the shared key an index would list every org's, and a delete would remove another org's.
So every op here is refused, BEFORE anything is sent, on any key that is not the caller's own
(`_OWN_KEY`) — whatever the instance opens on the shared key (`platform.ops` never names them).

**No credit.** An index, a persona, a status, a deletion draw on nothing (Pipecorn: "costs no
credits or quota" for a status); a list's matching and `create_search` draw on the plan's import
and extraction limits, not on the enrichment balance.
Every call traces `quantity` 0 and `provider_credits` 0 — measured, never absent.

**Database only.** The library sends `live: false` on a list and on `create_search` (Pipecorn's own
default would also write a Sales Navigator list or search live). `create_search` requires a
`webhook_url`: the address is generated on the instance's own host and only acknowledges
(`pipecorn_receiver.py`) — the leads are read back with `people_result`.

Client calls are written out (`client.list_searches(…)`) for the version-skew probe."""
from __future__ import annotations

from typing import Any, Literal, Optional

from fastmcp import FastMCP
from mcp.types import ErrorData, INVALID_PARAMS

from .. import access, session_org
from ..mcp_errors import McpError
from ..waterfall.ordre import _OWN_KEY
from .lecture import ACTE

_NAME = "pipecorn"

#: The filters of `create_search` (beyond those `people` shares).
ADVANCED = ("keyword", "persona_id", "job_titles", "excluded_job_titles", "firstname", "lastname",
            "included_locations", "excluded_locations", "included_industries", "excluded_industries",
            "included_companies", "excluded_companies", "functions", "seniority_levels",
            "years_at_current_company", "years_in_current_position", "company_size")
#: The read ops of `pipecorn` served here, and the arguments each takes (beyond `op`).
READS = {"searches": {"enriched", "page", "per_page", "cursor"},
         "lists": {"page", "per_page", "cursor"},
         "personas": set(),
         "persona": {"persona_id"}}
#: What a persona carries, on create and update.
PERSONA = ("name", "description", "job_titles", "excluded_job_titles", "ai_expand_job_titles",
           "job_title_languages", "included_industries", "excluded_industries", "included_locations",
           "excluded_locations", "company_size")
#: The ops of `pipecorn_act`, and the arguments each takes (beyond `op`).
ACTS = {"create_search": {*ADVANCED, "max_people"},
        "update_lead_status": {"search_id", "lead_ids", "status", "reason"},
        "delete_search": {"search_id"},
        "create_list": {"name", "companies"},
        "update_list": {"list_id", "companies"},
        "create_persona": set(PERSONA),
        "update_persona": {"persona_id", *PERSONA},
        "delete_persona": {"persona_id"}}
#: How many people `create_search` extracts when `max_people` is not given (Pipecorn's own default is
#: the whole estimated size, up to 2500 — the plan's extraction limit drained by one call).
DEFAULT_LIMIT = 25
#: The most people one `create_search` extracts: a hard cap, refused above before anything is
#: sent (Pipecorn takes up to 2500, a whole day's quota on most plans).
ADVANCED_LIMIT_MAX = 500


def _bad(msg: str) -> McpError:
    return McpError(ErrorData(code=INVALID_PARAMS, message=msg))


def _client(op: str) -> PipecornClient:
    """The client on the caller's OWN key, or a refusal before anything is sent."""
    from oto.tools.pipecorn import PipecornClient
    rc = access.resolve_credential(_NAME, check_usage=False)
    if rc.mode not in _OWN_KEY:
        from ..auth.hooks import current_user_sub_from_token
        from .. import links
        sub = current_user_sub_from_token()
        raise _bad(
            f"pipecorn op={op!r} needs your own Pipecorn key: searches, lists and personas belong to "
            "the account behind the key, and the shared key is not yours. Set your own key"
            f"{links.ou_poser_la_cle(sub, org=access.current_org(sub), connecteur=_NAME)}. "
            "Nothing was done.")
    return PipecornClient(api_key=rc.key)


def _send(fn):
    """The call, Pipecorn's refusals translated as the `pipecorn` tool does."""
    from oto.tools.common.errors import UpstreamHTTPError
    from oto.tools.pipecorn import PipecornUnreadable

    from .pipecorn_shared import upstream_message
    try:
        answer = fn()
    except ValueError as e:
        raise _bad(f"{e} Nothing was done.")
    except PipecornUnreadable as e:
        raise McpError(ErrorData(
            code=INVALID_PARAMS,
            message=f"Refusal `pipecorn_unreadable_answer`: Pipecorn answered something that is not "
                    f"JSON ({e}). Read the state back before trying again.",
            data={"code": "pipecorn_unreadable_answer", "retryable": False}))
    except UpstreamHTTPError as e:
        raise _bad(upstream_message(e, False))
    session_org.note_call_trace(quantity=0, provider_credits=0)
    return answer


def read(op: str, given: dict) -> dict:
    """One read op of `pipecorn`, on the caller's own key."""
    client = _client(op)
    if op == "searches":
        return _send(lambda: client.list_searches(
            enriched=given.get("enriched"), page=given.get("page"), per_page=given.get("per_page"),
            cursor=given.get("cursor")))
    if op == "lists":
        return _send(lambda: client.list_lists(page=given.get("page"), per_page=given.get("per_page"),
                                               cursor=given.get("cursor")))
    if op == "personas":
        return _send(lambda: client.list_personas())
    if op == "persona":
        if not given.get("persona_id"):
            raise _bad("op='persona' needs the `persona_id` (op='personas' lists them). Nothing was done.")
        return _send(lambda: client.get_persona(given["persona_id"]))
    raise _bad(f"op={op!r} is not a read of the account. Nothing was done.")


def _advanced_limit(given: dict) -> int:
    """The `max_people` of a `create_search`, or a refusal before anything is sent."""
    if not any(given.get(k) not in (None, "", []) for k in ADVANCED):
        raise _bad("op='create_search' needs one filter at least (`keyword`, `persona_id`, "
                   "`job_titles`…). Nothing was done.")
    wanted = DEFAULT_LIMIT if given.get("max_people") is None else given["max_people"]
    if isinstance(wanted, bool) or not isinstance(wanted, int) or not 1 <= wanted <= ADVANCED_LIMIT_MAX:
        raise _bad(f"op='create_search' extracts 1 to {ADVANCED_LIMIT_MAX} people (`max_people`); got "
                   f"{wanted!r}. Each person draws on your plan's daily extraction quota. "
                   "Nothing was done.")
    return wanted


def _advanced(client, given: dict, limit: int) -> dict:
    from .. import pipecorn_receiver
    filters = {k: given.get(k) for k in ADVANCED if k not in ("firstname", "lastname")}
    answer = _send(lambda: client.advanced_search(
        webhook_url=pipecorn_receiver.url_de_reception(), name="Advanced search",
        first_name=given.get("firstname"), last_name=given.get("lastname"),
        limit=limit, **filters))
    message = answer.get("message") if isinstance(answer, dict) else None
    search_id = message.get("id") if isinstance(message, dict) else None
    if not search_id:
        raise McpError(ErrorData(
            code=INVALID_PARAMS,
            message="Refusal `pipecorn_search_not_created`: Pipecorn answered without a search id — "
                    f"{str(answer)[:300]}. Do not create it again blindly: it may be queued.",
            data={"code": "pipecorn_search_not_created", "retryable": False}))
    return {"found": True, "search_id": search_id, "status": "ongoing", "pipecorn_credits": 0,
            "expected_count": message.get("expected_profiles_count"),
            "next_step": f"Call pipecorn(op='people_result', search_id='{search_id}') in a few seconds; "
                         "reads are free."}


def act(op: str, given: dict) -> dict:
    """One op of `pipecorn_act`, on the caller's own key."""
    if op == "create_search":
        limit = _advanced_limit(given)
        return _advanced(_client(op), given, limit)
    needs = {"update_lead_status": ("search_id", "lead_ids", "status"), "delete_search": ("search_id",),
             "create_list": ("name", "companies"), "update_list": ("list_id", "companies"),
             "create_persona": ("name", "job_titles"), "update_persona": ("persona_id",),
             "delete_persona": ("persona_id",)}[op]
    missing = [k for k in needs if given.get(k) in (None, "", [])]
    if missing:
        raise _bad(f"op='{op}' needs {', '.join(f'`{k}`' for k in missing)}. Nothing was done.")
    client = _client(op)
    persona = {k: given.get(k) for k in PERSONA}
    calls = {
        "update_lead_status": lambda: client.update_search_lead_status(
            given["search_id"], lead_ids=given["lead_ids"], status=given["status"],
            reason=given.get("reason")),
        "delete_search": lambda: client.delete_search(given["search_id"]),
        "create_list": lambda: client.create_list(name=given["name"], companies=given["companies"]),
        "update_list": lambda: client.update_list(given["list_id"], companies=given["companies"]),
        "create_persona": lambda: client.create_persona(**persona),
        "update_persona": lambda: client.update_persona(given["persona_id"], **persona),
        "delete_persona": lambda: client.delete_persona(given["persona_id"]),
    }
    answer = _send(calls[op])
    if op in ("create_list", "update_list") and isinstance(answer, dict) and answer.get("id"):
        answer = {**answer, "next_step": f"Call pipecorn(op='companies_result', list_id='{answer['id']}') "
                                         "until it is FINISHED; reads are free."}
    return answer


def register_act(mcp: FastMCP) -> None:
    @mcp.tool(name="pipecorn_act", annotations=ACTE)
    def pipecorn_act(
        op: Literal["create_search", "update_lead_status", "delete_search", "create_list",
                    "update_list", "create_persona", "update_persona", "delete_persona"],
        search_id: Optional[str] = None,
        lead_ids: Optional[list[str]] = None,
        status: Optional[Literal["qualified", "disqualified"]] = None,
        reason: Optional[str] = None,
        list_id: Optional[str] = None,
        name: Optional[str] = None,
        companies: Optional[list[dict[str, Any]]] = None,
        persona_id: Optional[str] = None,
        description: Optional[str] = None,
        job_titles: Optional[list[str]] = None,
        excluded_job_titles: Optional[list[str]] = None,
        ai_expand_job_titles: Optional[bool] = None,
        job_title_languages: Optional[list[Literal["fr", "en", "es", "de", "it", "pt", "nl"]]] = None,
        included_industries: Optional[list[str]] = None,
        excluded_industries: Optional[list[str]] = None,
        included_locations: Optional[list[str]] = None,
        excluded_locations: Optional[list[str]] = None,
        company_size: Optional[list[str]] = None,
        keyword: Optional[str] = None,
        firstname: Optional[str] = None,
        lastname: Optional[str] = None,
        included_companies: Optional[list[str]] = None,
        excluded_companies: Optional[list[str]] = None,
        functions: Optional[list[str]] = None,
        seniority_levels: Optional[list[str]] = None,
        years_at_current_company: Optional[list[str]] = None,
        years_in_current_position: Optional[list[str]] = None,
        max_people: Optional[int] = None,
    ) -> dict:
        """Pipecorn — change the searches, company lists and personas of YOUR Pipecorn account
        (your own key only). No credit.

        op="create_search" — a people search by the full set of database filters. Each call
          CREATES a search on YOUR Pipecorn account and draws on your plan's daily extraction
          quota, one per person: `keyword`, `persona_id` (a persona's titles; not with
          `job_titles`), `job_titles`, `excluded_job_titles`, `firstname`, `lastname`,
          `included_locations` / `excluded_locations` ("country:fr"), `included_industries` /
          `excluded_industries`, `included_companies` / `excluded_companies` (numeric LinkedIn
          ids), `functions`, `seniority_levels`, `years_at_current_company` /
          `years_in_current_position` ("1"-"8"), `company_size` — one at least. `max_people`
          (Pipecorn's `limit`): default 25, at most 500 (refused above). Check the count first with
          pipecorn(op='people_preview'), free. Answers `search_id`; read with
          pipecorn(op='people_result').

        op="update_lead_status" — mark leads of a search `qualified` or `disqualified`:
          `search_id`, `lead_ids` (the `lead_id` pipecorn(op='people_result') returns, 1 to
          1000), `status`; `reason` why they are disqualified (replaces their current reason;
          qualifying clears it).
        op="delete_search" — delete a search and its leads, for good: `search_id`.
        op="create_list" — a company list from named companies: `name`, `companies`
          [{name, domain?, country_code? ("FR"), linkedin_url?}] (a LinkedIn page is a sure
          match). Matched in Pipecorn's database; read it with pipecorn(op='companies_result',
          list_id=…) until FINISHED.
        op="update_list" — append `companies` to the list `list_id` (no duplicates); its
          import restarts.
        op="create_persona" — `name`, `job_titles` (one at least); `excluded_job_titles`,
          `included_industries` / `excluded_industries` (LinkedIn industry ids),
          `included_locations` / `excluded_locations` (location ids), `company_size`
          ("Self-employed", "1-10", "11-50", "51-200", "201-500", "501-1000", "1001-5000",
          "5001-10000", "10001+"), `description`; `ai_expand_job_titles=True` adds title
          variations, in `job_title_languages`. Its `uuid` feeds op='create_search'
          (`persona_id`).
        op="update_persona" — `persona_id` and the fields to change: each REPLACES the current
          value (a list whole; [] empties an exclusion or a filter); the rest is kept.
        op="delete_persona" — delete a persona, for good: `persona_id`.
        Read them first with pipecorn(op='searches' | 'lists' | 'personas' | 'persona').
        """
        given = {"search_id": search_id, "lead_ids": lead_ids, "status": status, "reason": reason,
                 "list_id": list_id, "name": name, "companies": companies, "persona_id": persona_id,
                 "description": description, "job_titles": job_titles,
                 "excluded_job_titles": excluded_job_titles,
                 "ai_expand_job_titles": ai_expand_job_titles,
                 "job_title_languages": job_title_languages,
                 "included_industries": included_industries,
                 "excluded_industries": excluded_industries,
                 "included_locations": included_locations, "excluded_locations": excluded_locations,
                 "company_size": company_size, "keyword": keyword, "firstname": firstname,
                 "lastname": lastname, "included_companies": included_companies,
                 "excluded_companies": excluded_companies, "functions": functions,
                 "seniority_levels": seniority_levels,
                 "years_at_current_company": years_at_current_company,
                 "years_in_current_position": years_in_current_position, "max_people": max_people}
        stray = sorted(k for k, v in given.items() if v is not None and k not in ACTS[op])
        if stray:
            raise _bad(f"op='{op}' does not take {', '.join(f'`{k}`' for k in stray)}. "
                       "Nothing was done.")
        return act(op, given)
