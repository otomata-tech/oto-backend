"""Dropcontact — contact + company enrichment (email/phone/SIRENE), async bulk.

Wraps `oto.tools.dropcontact.client.DropcontactClient`. byo-only (no platform
key) — each user/org connects its own Dropcontact account.

Async submit/fetch (same idiom as FullEnrich, signal #252):
`dropcontact_enrich` acks a batch of up to 250 contacts immediately, the job
runs server-side on Dropcontact — THEN `dropcontact_result` collects it (a
single un-cached status check, poll again while `done` is false). No inbound
webhook wired on this side; polling is the agent's job.
"""
from __future__ import annotations

import re
from typing import Optional

from fastmcp import FastMCP
from ..mcp_errors import McpError
from mcp.types import ErrorData, INVALID_PARAMS

from .. import access, path_ids
from ..connectors import verify as connector_verify

#: A batch's id. Dropcontact states no format: one word of letters, digits, `_` and `-`.
_REQUEST_ID = re.compile(r"[A-Za-z0-9_-]{8,128}")


def _bad(msg: str) -> McpError:
    return McpError(ErrorData(code=INVALID_PARAMS, message=msg))


#: What Dropcontact documents for a batch still running, and what stands for anything else.
_PENDING = "Request not ready yet, try again in 30 seconds"
_UNDOCUMENTED = "not an answer Dropcontact documents"


def _known_refusal(status: int) -> Optional[str]:
    if status == 401:
        return "Dropcontact rejected the API key (401) — check the key configured on this connector."
    if status == 403:
        return "Dropcontact: token quota exceeded (403) — top up credits or wait for the renewal."
    if status == 429:
        return "Dropcontact: too many requests (429, limit 60/s) — retry in a moment."
    if status in (500, 503, 504, 524):
        return f"Dropcontact is temporarily unavailable (HTTP {status}) — retry in a while."
    return None


def _upstream_message(e) -> str:
    return (_known_refusal(e.status_code)
            or f"Dropcontact refused the request (HTTP {e.status_code}): {e.body}")


def _result_message(status: int) -> str:
    """The refusal of a result's read: its status and a known reason, never the body."""
    said = _known_refusal(status) or f"Dropcontact refused the request (HTTP {status})"
    return f"{said} — double-check `request_id`." if status in (400, 404, 422) else said


def _verify(fields: dict, config: dict | None = None) -> None:  # noqa: ARG001
    """"Test the connection" probe: 0-credit POST (empty contact), authenticates
    the key without consuming quota."""
    from oto.tools.dropcontact.client import DropcontactClient
    DropcontactClient(api_key=fields["key"]).check_credits()


def register(mcp: FastMCP) -> None:
    from oto.tools.common.errors import UpstreamHTTPError
    from oto.tools.dropcontact.client import DropcontactClient

    connector_verify.register("dropcontact", _verify)

    def _client() -> DropcontactClient:
        key, _ = access.resolve_api_key("dropcontact")
        return DropcontactClient(api_key=key)

    @mcp.tool()
    def dropcontact_enrich(
        contacts: list[dict],
        siren: bool = False,
        language: Optional[str] = None,
    ) -> dict:
        """Submit an ASYNC enrichment batch (email, phone, company/SIRENE data) to
        Dropcontact.

        Returns immediately with a `request_id` — the batch runs server-side. THEN
        call `dropcontact_result(request_id)` to collect (first try after ~30s,
        then again every ~20-30s until `done` is true).

        Credits ("pay on success"): 1 credit per email found (refunded if none
        found); 1 credit per email you sent in for pure verification.

        Args:
            contacts: 1-250 contacts in ONE batch (≤15kB each). Each item should
                carry enough to identify a contact — `email`, OR `linkedin`, OR
                `first_name`+`last_name`+`company`, OR `full_name`+`company` — but
                an under-specified item does NOT fail the batch: Dropcontact still
                processes what it can and reports `errors`/`warnings` for that item
                in the result. Other recognized fields: `phone`, `company`,
                `website`, `num_siren`, `siret`, `linkedin`, `company_linkedin`,
                `country` (ISO code), `job`, `custom_fields` (freeform dict,
                echoed back unchanged in the result).
            siren: If true, also resolve French company data (SIREN/SIRET/TVA,
                registered address, legal representative) for each contact's
                company.
            language: `"en"` for English-language processing; omit for French
                (Dropcontact's default).
        """
        client = _client()
        try:
            result = client.submit(contacts, siren=siren, language=language)
        except ValueError as e:
            raise _bad(str(e))
        except UpstreamHTTPError as e:
            raise _bad(_upstream_message(e))
        return {
            "request_id": result.get("request_id"),
            "submitted": len(contacts),
            "credits_left": result.get("credits_left"),
            "items": result.get("data"),
            "next_step": ("Batch accepted. Call dropcontact_result(request_id) "
                          "in ~30s."),
        }

    @mcp.tool()
    def dropcontact_result(request_id: str, force_results: bool = False) -> dict:
        """Collect the result of a Dropcontact batch submitted with
        dropcontact_enrich.

        Single status check, returns immediately. If `done` is false, wait ~20-30s
        and call again. When done, `profiles` holds one entry per submitted
        contact: `email` (array of `{email, qualification}` — qualification is
        `<local_part>@<domain>`, e.g. `nominative@pro`, `generic@perso`,
        `invalid@invalid` — see Dropcontact's email-qualification docs), `phone`,
        `mobile_phone`, plus company fields (`siren`, `siret`, `vat`,
        `nb_employees`, `naf5_code`/`naf5_des`, `industry`, `company_turnover`,
        `job`/`job_level`/`job_function`, `custom_fields` echoed back).

        Args:
            request_id: the id returned by dropcontact_enrich.
            force_results: return partial results now (items Dropcontact hasn't
                finished yet are returned unchanged) instead of waiting for the
                whole batch to complete.
        """
        path_ids.segment("request_id", request_id, form=_REQUEST_ID,
                         source="the `request_id` dropcontact_enrich returned")
        client = _client()
        try:
            res = client.fetch(request_id, force_results=force_results)
        except UpstreamHTTPError as e:
            raise _bad(_result_message(e.status_code))
        if not res["done"]:
            next_step = (
                "Still processing — call dropcontact_result again in ~20-30s."
                if res.get("pending")
                else "Not done, and the reason doesn't match Dropcontact's documented "
                     "'still processing' state — double-check request_id before retrying."
            )
            return {
                "done": False,
                "reason": _PENDING if res.get("pending") else _UNDOCUMENTED,
                "next_step": next_step,
            }
        return {
            "done": True,
            "credits_left": res.get("credits_left"),
            "profiles": res.get("data", []),
        }

    @mcp.tool()
    def dropcontact_credits() -> dict:
        """Check the remaining Dropcontact credit balance for the connected
        account, at zero cost (Dropcontact doesn't charge for this probe)."""
        client = _client()
        try:
            result = client.check_credits()
        except UpstreamHTTPError as e:
            raise _bad(_upstream_message(e))
        return {"credits_left": result.get("credits_left")}
