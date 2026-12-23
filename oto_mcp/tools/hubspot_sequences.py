"""HubSpot sales sequences — read them, and enroll contacts in one.

Two tools, split on purpose (`tools/lecture.py`): an MCP client authorizes TOOLS, not
ops, and enrolling a contact makes the sequence SEND emails in a rep's name. So:

- `hubspot_sequence` (`LECTURE`): `list`, `get`, `enrollment_status`.
- `hubspot_sequence_enroll` (`ENVOI`): one contact, or a small batch.

**Token.** HubSpot serves its Sequences API only to a token with USER-LEVEL access,
whose user holds a Sales Hub or Service Hub Professional/Enterprise seat. Scopes:
`automation.sequences.read` (every call) and `automation.sequences.enrollments.write`
(enroll). Keys issued before these tools lack them: a 403 `MISSING_SCOPES` here means
"re-issue the key with the scope", not "invalid key" — and the refusal names it.

**Batch.** HubSpot has no bulk enrollment endpoint: a batch is a server-side loop of
single enrollments (`_enroll_batch`). Its cap comes from the 45 s REST invoke timeout
(`api_routes`), not from HubSpot: each contact costs up to three calls (contact read,
enrollment-status read, enrollment), and the loop stops starting new contacts after
`_TIME_BUDGET_S`, returning the rest as `not_attempted`. HubSpot's documented quota is
1,000 enrollments per connected inbox per day; no per-minute limit is documented.

**Pre-checks** (each contact, before enrolling — they also run under `dry_run`): the
contact has an email; it has not opted out of email (`hs_email_optout`) nor
hard-bounced (`hs_email_hard_bounce_reason_enum`); it is not already enrolled in a
sequence (enroll therefore also needs `crm.objects.contacts.read`). HubSpot
documents no error codes for enrollment: a refusal that passes the
pre-checks comes back per contact with HubSpot's own status and message.
"""
from __future__ import annotations

import time
from typing import Literal, Optional

from fastmcp import FastMCP
from mcp.types import ErrorData, INVALID_PARAMS

from ..auth import hubspot as hubspot_auth
from ..mcp_errors import McpError
from .lecture import ENVOI, LECTURE

#: Contacts per `hubspot_sequence_enroll` call — sized against the 45 s invoke
#: timeout at up to three HubSpot calls per contact.
ENROLL_MAX = 10
#: Stop STARTING new contacts past this many seconds; the rest is `not_attempted`.
_TIME_BUDGET_S = 30.0
#: Courtesy pause between two enrollments.
_PAUSE_S = 0.2
#: The clock of the time budget (a seam for tests).
_now = time.monotonic

#: Contact properties the pre-checks read. A single GET ignores an unknown name
#: (unlike a batch read), so a portal without one of them does not fail the read.
_PRECHECK_PROPS = ("email", "hs_email_optout", "hs_email_hard_bounce_reason_enum")

#: The scopes, named in refusals and in the docstrings.
SCOPE_READ = "automation.sequences.read"
SCOPE_ENROLL = "automation.sequences.enrollments.write"


def _truthy(v) -> bool:
    return str(v or "").strip().lower() in ("true", "1", "yes")


def _upstream_message(e) -> str:
    body = getattr(e, "body", None)
    if isinstance(body, dict) and body.get("message"):
        return str(body["message"])
    return str(e)


def _is_missing_scopes(e) -> bool:
    body = getattr(e, "body", None)
    return getattr(e, "status_code", None) == 403 and isinstance(body, dict) \
        and body.get("category") == "MISSING_SCOPES"


def _summary(seq: dict) -> dict:
    """One sequence as `list` returns it — HubSpot's list carries no steps."""
    return {k: seq.get(k) for k in ("id", "name", "folderId", "userId", "createdAt",
                                    "updatedAt") if seq.get(k) is not None}


def register(mcp: FastMCP) -> None:
    import requests
    from oto.tools.common.errors import UpstreamHTTPError
    from oto.tools.hubspot.client import HubSpotClient

    from .hubspot_scopes import translate

    def _bad(msg: str) -> McpError:
        return McpError(ErrorData(code=INVALID_PARAMS, message=msg))

    def _client() -> HubSpotClient:
        return HubSpotClient(api_key=hubspot_auth.bearer())

    def _scope_refusal(e, scope: str) -> McpError:
        return McpError(ErrorData(
            code=INVALID_PARAMS,
            message=(f"HubSpot refused: the key lacks the `{scope}` scope (403 MISSING_SCOPES). "
                     f"Sequences need a key with user-level access holding `{SCOPE_READ}` "
                     f"and, to enroll, `{SCOPE_ENROLL}`: re-issue the key with them and "
                     "paste it again. Nothing was enrolled."),
            data={"status": 403, "cause": "MISSING_SCOPES",
                  "scopes": [SCOPE_READ, SCOPE_ENROLL]}))

    def _read_refusal(e):
        if _is_missing_scopes(e):
            return _scope_refusal(e, SCOPE_READ)
        return translate(e, family="sequences", what="sequence")

    # --- reads -------------------------------------------------------------------

    @mcp.tool(annotations=LECTURE)
    def hubspot_sequence(
        op: Literal["list", "get", "enrollment_status"],
        sequence_id: Optional[str] = None,
        contact_id: Optional[str] = None,
        user_id: Optional[str] = None,
        limit: int = 50,
        after: Optional[str] = None,
    ) -> dict:
        """HubSpot sales sequences (Sales/Service Hub Pro+) — read only.

        - op="list": the portal's sequences, one page (`id`, `name`, `folderId`,
          `userId`, dates). HubSpot's list carries no steps: read them with op="get".
          Pass `paging.next.after` back as `after`.
        - op="get": one sequence (`sequence_id`) with its `steps`, `settings`,
          `dependencies`, plus `steps_count`.
        - op="enrollment_status": the sequence a contact (`contact_id`) is enrolled
          in right now, if any (`sequenceId`, `sequenceName`, `enrolledBy`…) — check
          it before enrolling to avoid a double enrollment.

        Enrolling is a separate tool, `hubspot_sequence_enroll` (it sends emails).

        ⚠️ HubSpot serves sequences only to a key with USER-LEVEL access and the
        `automation.sequences.read` scope; a key issued before these tools answers 403
        MISSING_SCOPES until it is re-issued with the scope.

        Args:
            op: list | get | enrollment_status.
            sequence_id: op="get".
            contact_id: op="enrollment_status" — the CRM contact id.
            user_id: HubSpot USER id (not an owner id) to act as — selects HubSpot's
                per-user path; omitted = the key's own (service account) path.
            limit: op="list", page size (≤ 100).
            after: op="list", cursor of the next page.
        """
        c = _client()
        try:
            if op == "list":
                page = c.list_sequences(user_id=user_id, limit=max(1, min(limit, 100)),
                                        after=after) or {}
                out = {"results": [_summary(s) for s in page.get("results") or []]}
                for k in ("total", "paging"):
                    if page.get(k) is not None:
                        out[k] = page[k]
                return out
            if op == "get":
                if not sequence_id:
                    raise _bad("op='get' requires sequence_id")
                seq = c.get_sequence(sequence_id, user_id=user_id) or {}
                return {**seq, "steps_count": len(seq.get("steps") or [])}
            if op == "enrollment_status":
                if not contact_id:
                    raise _bad("op='enrollment_status' requires contact_id")
                try:
                    status = c.get_contact_enrollment(contact_id) or {}
                except UpstreamHTTPError as e:
                    if e.status_code == 404:
                        return {"contact_id": str(contact_id), "enrolled": False,
                                "note": "HubSpot answered 404 (no current enrollment, "
                                        "or no such contact)"}
                    raise
                return {"contact_id": str(contact_id),
                        "enrolled": bool(status.get("sequenceId") or status.get("id")),
                        **status}
            raise _bad(f"unknown op {op!r}")
        except UpstreamHTTPError as e:
            refus = _read_refusal(e)
            if refus is not None:
                raise refus from e
            raise

    # --- enroll ------------------------------------------------------------------

    def _precheck(c, contact_id: str) -> Optional[dict]:
        """None when the contact may be enrolled; else the reason it is skipped.
        Raises `UpstreamHTTPError` on a refusal that must stop the batch."""
        try:
            contact = c.get_object("contacts", contact_id, properties=list(_PRECHECK_PROPS))
        except UpstreamHTTPError as e:
            if e.status_code == 404:
                return {"reason": "contact_not_found"}
            if _is_missing_scopes(e):
                # The contact read needs the CONTACTS scope, not a sequences one.
                refus = translate(e, object_type="contacts")
                if refus is not None:
                    raise refus from e
            raise
        props = (contact or {}).get("properties") or {}
        if not props.get("email"):
            return {"reason": "no_email",
                    "detail": "a sequence emails the contact: it has no email address"}
        if _truthy(props.get("hs_email_optout")):
            return {"reason": "unsubscribed", "email": props.get("email")}
        if props.get("hs_email_hard_bounce_reason_enum"):
            return {"reason": "hard_bounced", "email": props.get("email"),
                    "detail": props.get("hs_email_hard_bounce_reason_enum")}
        try:
            status = c.get_contact_enrollment(contact_id) or {}
        except UpstreamHTTPError as e:
            if e.status_code == 404:
                return None
            if _is_missing_scopes(e):
                raise _scope_refusal(e, SCOPE_READ) from e
            raise
        if status.get("sequenceId"):
            return {"reason": "already_enrolled", "sequence_id": str(status["sequenceId"]),
                    "sequence_name": status.get("sequenceName")}
        return None

    def _enroll_batch(c, ids: list, sequence_id: str, sender_email: str,
                      user_id: Optional[str], alias: Optional[str], dry_run: bool) -> dict:
        start = _now()
        enrolled, would_enroll, skipped, failed = [], [], [], []
        not_attempted: list = []
        stopped = None
        for i, cid in enumerate(ids):
            if stopped or _now() - start > _TIME_BUDGET_S:
                not_attempted = [str(x) for x in ids[i:]]
                stopped = stopped or "time_budget"
                break
            try:
                reason = _precheck(c, cid)
                if reason is not None:
                    skipped.append({"contact_id": cid, **reason})
                    continue
                if dry_run:
                    would_enroll.append(cid)
                    continue
                if enrolled:
                    time.sleep(_PAUSE_S)
                res = c.enroll_in_sequence(sequence_id, cid, sender_email,
                                           user_id=user_id, sender_alias_address=alias) or {}
                enrolled.append({"contact_id": cid, "enrollment_id": res.get("id"),
                                 "to_email": res.get("toEmail"),
                                 "enrolled_at": res.get("enrolledAt")})
            except UpstreamHTTPError as e:
                code = e.status_code
                if _is_missing_scopes(e):
                    raise _scope_refusal(e, SCOPE_ENROLL) from e
                item = {"contact_id": cid, "status": code, "error": _upstream_message(e)}
                if code in (401, 403, 429):
                    # A refused key, a refused seat/app or a spent quota fails the
                    # same way for every contact: stop once, not N times.
                    failed.append(item)
                    not_attempted = [str(x) for x in ids[i + 1:]]
                    stopped = {401: "token_refused", 403: "forbidden",
                               429: "rate_limited"}[code]
                    break
                failed.append(item)
            except (requests.ConnectionError, requests.Timeout) as e:
                failed.append({"contact_id": cid, "error": f"network: {e}"})
                not_attempted = [str(x) for x in ids[i + 1:]]
                stopped = "network"
                break
        out = {"sequence_id": str(sequence_id), "total": len(ids),
               "skipped": skipped, "failed": failed, "not_attempted": not_attempted}
        if dry_run:
            out.update(dry_run=True, would_enroll=would_enroll)
        else:
            out.update(succeeded=len(enrolled), enrolled=enrolled)
        if stopped:
            out["stopped"] = stopped
        return out

    @mcp.tool(annotations=ENVOI)
    def hubspot_sequence_enroll(
        sequence_id: str,
        sender_email: str,
        contact_id: Optional[str] = None,
        contact_ids: Optional[list[str]] = None,
        user_id: Optional[str] = None,
        sender_alias_address: Optional[str] = None,
        dry_run: bool = False,
    ) -> dict:
        """Enroll HubSpot contacts in a sales sequence — the sequence then SENDS
        emails from `sender_email`. Irreversible from here: stopping an enrollment
        is done in HubSpot.

        Exactly one of `contact_id` (one contact) or `contact_ids` (a batch, at most
        10 per call, enrolled one by one). Each contact is pre-checked first and
        skipped, with its reason, when it has no email (`no_email`), opted out of
        email (`unsubscribed`), hard-bounced (`hard_bounced`), is already enrolled in
        a sequence (`already_enrolled`) or does not exist (`contact_not_found`).
        Answer: `{total, succeeded, enrolled[], skipped[], failed[], not_attempted[]}`
        — `failed` carries HubSpot's status and message per contact; a refused key,
        a refused seat (403) or a spent quota (429) stops the batch (`stopped`), the
        rest under `not_attempted`. Run again with `not_attempted` to continue.

        `dry_run=true`: run the pre-checks, enroll nobody, answer `would_enroll`.

        ⚠️ Needs a key with USER-LEVEL access, a Sales/Service Hub Pro+ seat for that
        user, and the scopes `automation.sequences.read` +
        `automation.sequences.enrollments.write` (+ `crm.objects.contacts.read` for the
        pre-checks). HubSpot caps enrollments at 1,000
        per connected inbox per day.

        Args:
            sequence_id: the sequence (ids from `hubspot_sequence` op="list").
            sender_email: an inbox the enrolling user connected to HubSpot.
            contact_id: one CRM contact id.
            contact_ids: several CRM contact ids (≤ 10).
            user_id: HubSpot USER id (not an owner id) who enrolls — selects
                HubSpot's per-user path; omitted = the key's own path.
            sender_alias_address: optional alias of the inbox to send as.
            dry_run: pre-check only, enroll nobody.
        """
        if (contact_id is None) == (contact_ids is None):
            raise _bad("pass exactly one of contact_id (one contact) or contact_ids (a batch)")
        if not sequence_id or not sender_email or "@" not in str(sender_email):
            raise _bad("sequence_id and sender_email (a connected inbox address) are required")
        if contact_ids is not None:
            if not isinstance(contact_ids, list) or not contact_ids:
                raise _bad("contact_ids = a non-empty list of contact ids")
            ids = list(dict.fromkeys(str(x).strip() for x in contact_ids if str(x).strip()))
            if len(ids) > ENROLL_MAX:
                raise _bad(f"contact_ids: at most {ENROLL_MAX} contacts per call "
                           f"(got {len(ids)}) — split the batch")
        else:
            ids = [str(contact_id).strip()]
        return _enroll_batch(_client(), ids, str(sequence_id), sender_email, user_id,
                             sender_alias_address, dry_run)
