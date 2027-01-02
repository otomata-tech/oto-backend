"""PayFit — the client, argument guards, upstream-error translation, file rendering
and the probe, shared by all of the connector's tool modules.

Split out of the tool modules to keep them under 500 lines. Five rules live here:

- **no argument is silently dropped**: "provided" reads as `is not None`,
  never truthiness — `fr=False` and `limit=0` are provided values;
- **an upstream error is classified on `status_code`**, never on the message text;
- **an empty key is refused BEFORE the client**: passed empty, `PayfitClient`
  would resolve `PAYFIT_API_KEY` from the SERVER's environment and work on a
  different company than the one whose key is set;
- **a write lives in `payfit_act`** (wired 21/10/2026, refused since 24/09/2026): an
  MCP client authorizes TOOLS, not ops, and "always allow" on a reader must never
  record an absence in payroll. The old write ops of the readers stay in their enum
  and answer the named refusal `op_moved`, which names the `payfit_act` op — without
  resolving the key or calling PayFit;
- **a document only goes out with the org's named consent** (`documents: true`
  in its `payfit` policy): a PDF or a file cannot be filtered, so it stays
  locked until the org has opened it, and opening it lifts no mask from the
  JSON responses (`serve_document`). A verbatim EXCERPT of a document (the raw
  line of a payslip) follows the same lock (`documents_unlocked`).
"""
from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any, Callable, Optional

from mcp.types import ErrorData, INVALID_PARAMS

from .. import access, file_content
from ..connectors import verify as connector_verify
from ..mcp_errors import McpError

if TYPE_CHECKING:
    from oto.tools.payfit import PayfitClient

_NAME = "payfit"
logger = logging.getLogger(__name__)
DEFAULT_LIMIT = 50


def _bad(msg: str) -> McpError:
    return McpError(ErrorData(code=INVALID_PARAMS, message=msg))


def _client() -> PayfitClient:
    """The client for THIS caller's key. The real import is in the body: tests
    replace the package's class."""
    from oto.tools.payfit import PayfitClient

    key, _ = access.resolve_api_key(_NAME)
    if not isinstance(key, str) or not key.strip():
        # Empty, the client would look for a key in the server's environment.
        raise _bad("PayFit: no API key set for this connector.")
    return PayfitClient(api_key=key.strip())


def run(fn: Callable[[], Any]) -> Any:
    """Runs a client call; a validation or upstream error becomes an
    `INVALID_PARAMS` instruction."""
    from oto.tools.common.errors import UpstreamHTTPError

    try:
        return fn()
    except ValueError as e:
        raise _bad(str(e)) from None
    except UpstreamHTTPError as e:
        raise _bad(upstream_message(e)) from None


def need(op: str, **required: Any) -> None:
    missing = [n for n, v in required.items() if v is None or v == ""]
    if missing:
        raise _bad(f"op={op!r} requires {', '.join('`' + m + '`' for m in missing)}.")


def refuse_ignored(op: str, **provided: Any) -> None:
    """An argument provided that THIS op does not use is an intent error.
    `is not None`, never truthiness: `False` and `0` are provided values."""
    for name, value in provided.items():
        if value is not None:
            raise _bad(f"op={op!r} does not use `{name}`.")


def limit_or_default(limit: Optional[int]) -> int:
    return DEFAULT_LIMIT if limit is None else limit


def refuse_unknown_op(op: str, *allowed: str) -> McpError:
    return _bad(f"op={op!r} unknown — expected {', '.join(repr(a) for a in allowed)}.")


# ---------------------------------------------------------------------------
# Writes: in `payfit_act`, never as an op of a reader
# ---------------------------------------------------------------------------

ACT_TOOL = "payfit_act"


def ecritures_permises(scopes: list) -> list:
    """The `payfit_act` ops a key's scopes allow — read from the connector's
    access-level declaration (`providers/payfit.ACCESS_LEVELS`), the single place
    that says which scope each op requires."""
    from ..providers import payfit as declaration

    portes = set(scopes)
    return [op for op, exige in declaration.ACCESS_LEVELS["tools"][ACT_TOOL].items()
            if set(exige) <= portes]


def moved(op: str, act_op: str) -> McpError:
    """The refusal of a reader's old write op: the write exists, in `payfit_act`.
    Nothing is sent and neither the key nor the client is touched — the agent
    replays the call on the tool its client will ask the person to confirm."""
    return McpError(ErrorData(
        code=INVALID_PARAMS,
        message=(f"Refusal `op_moved`: op={op!r} is a WRITE, and PayFit writes live in "
                 f"their own tool — call `{ACT_TOOL}(op=\"{act_op}\", …)` with the same "
                 "arguments. Nothing was sent to PayFit."),
        data={"code": "op_moved", "retryable": False, "op": op,
              "tool": ACT_TOOL, "act_op": act_op},
    ))


# ---------------------------------------------------------------------------
# The redaction notice: what the EFFECTIVE policy masks, not what it would
# mask by default
# ---------------------------------------------------------------------------

def redaction_notice() -> str:
    """The notice served with every response that may carry a sensitive field.

    It says what the caller's EFFECTIVE policy masks — the same cascade
    as the output (`access.resolve_field_filter`: the active org's policy, else
    the server default). A constant notice used to announce "NIR, IBAN/BIC masked"
    even when the org had lifted the rule (oto signal #1269): the agent believed it
    was serving protected data, and told the user so.

    The sensitive fields are those of the server default (`SERVER_DEFAULTS["payfit"]`),
    named as they come out: those are the names the agent reads them under. An
    unreadable policy RAISES: the output is withheld anyway (`redaction.redact_payload`)."""
    from .. import field_filter_defaults

    ff = access.resolve_field_filter(_NAME)
    clairs = field_filter_defaults.champs_du_plancher_en_clair(_NAME, ff)
    masques = [c for c in field_filter_defaults.champs_du_plancher(_NAME) if c not in clairs]
    lever = ("an org_admin sets this connector's policy (dashboard, or "
             "`oto_org_settings domain=field_filters service=payfit`)")
    if not clairs:
        return (f"Effective redaction for PayFit (server redaction default, or org "
                f"policy): {', '.join(masques)} are masked. This is not missing "
                f"data — {lever}. `absence_category` stays readable in all "
                f"cases.")
    reste = (f"Still masked: {', '.join(masques)}." if masques
             else "No sensitive field is masked.")
    return (f"Effective redaction for PayFit: the org's policy leaves IN CLEAR "
            f"{', '.join(clairs)} — served as PayFit returns them. {reste} To "
            f"change this, {lever}.")


# ---------------------------------------------------------------------------
# Documents: PDF payslip, accounting export, payment file, document
# ---------------------------------------------------------------------------

# Refusals served to the agent: they say WHY and WHO can open — never a
# workaround. An agent that is suggested another route takes it.
DOCUMENTS_LOCKED = (
    "PayFit: document not served. It contains per-employee data (NIR, IBAN, "
    "names and amounts), and a field filter cannot mask the inside of a "
    "file: PayFit documents only go out if the org has opened them. An "
    "org_admin of the org does so by setting `documents: true` on the "
    "field-filter policy of the `payfit` connector — this consent lifts no mask "
    "from the JSON responses.")
DOCUMENTS_POLICY_UNREADABLE = (
    "PayFit: document not served. Your org's field-filter policy could "
    "not be read, and a document carrying NIR or IBAN does not go out without it. "
    "Retry in a moment; if it persists, it is an incident on oto's side.")
OVERTIME_LINE_LOCKED = (
    "PayFit: the raw payslip line (`line`) is not served. It is document text, "
    "which a field filter cannot see, and your org's field-filter policy "
    "has not opened PayFit documents. `kind`, `label`, "
    "`numbers` and `rates` are still served, filtered by this policy. To get "
    "the raw line, an org_admin of the org sets `documents: true` on the policy of "
    "the `payfit` connector — this consent lifts no mask from the JSON responses.")


def documents_open() -> bool:
    """The document LOCK: true only if the caller's active org has consented,
    by name, to serving PayFit documents (`documents: true` in its `payfit`
    policy).

    Decision of 2026-10-06 (oto signal #1269), which replaces the one of 2026-09-18
    where the lock only opened on a policy that masked NOTHING (`rules: []`):
    opening the documents then lifted, in the same gesture, the NIR, the IBAN and the
    absence reason from all JSON responses. The two needs are now separate — consent
    to documents lifts no field, and a floor field is only lifted by naming it
    (`field_filter_defaults.bloc_effectif`).

    The policy is read through `access.resolve_org_field_policy`, the same source as
    the JSON output. Without an org policy, or without `documents: true`, the lock
    is closed."""
    return bool((access.resolve_org_field_policy(_NAME) or {}).get("documents"))


def documents_unlocked() -> bool:
    """`documents_open`, **fail-closed**: an unreadable policy (database
    unavailable…) is a named refusal, never an open lock — exactly as
    `redaction.redact_payload` withholds a service's JSON output when it has a server default.
    To be read BEFORE any upstream call: what we will not serve is not downloaded."""
    try:
        return documents_open()
    except Exception as e:  # noqa: BLE001 — named refusal, fail-closed
        logger.warning("payfit: field-filter policy unreadable, document refused",
                       exc_info=True)
        raise _bad(DOCUMENTS_POLICY_UNREADABLE) from e


def serve_document(fetch: Callable[[], dict]) -> dict:
    """The ONLY path of a PayFit document to the agent: lock, THEN upstream call,
    THEN rendering. The document is not even downloaded when the lock is closed, nor
    when the policy is unreadable (`documents_unlocked`).

    Rendering goes through `file_content.render_for_agent`, the single home of the
    inline-vs-signed-URL rule."""
    if not documents_unlocked():
        raise _bad(DOCUMENTS_LOCKED)
    return _telecharger_et_rendre(fetch)


@file_content.fichier_tenu(file_content.FICHIER_SANS_TAILLE)
def _telecharger_et_rendre(fetch: Callable[[], dict]) -> dict:
    blob = run(fetch)
    sub = access.current_user_sub_or_raise()
    try:
        return file_content.render_for_agent(
            blob.get("data") or b"", blob.get("filename") or "payfit",
            blob.get("mimetype") or "application/octet-stream",
            sub=sub, prefix="payfit-files")
    except file_content.MediaUnavailable as e:
        raise _bad(str(e)) from None


# ---------------------------------------------------------------------------
# Upstream errors & probe
# ---------------------------------------------------------------------------

def upstream_message(e: Any) -> str:
    status = e.status_code
    if status == 401:
        return "PayFit: API key rejected (HTTP 401) — invalid, revoked or inactive."
    if status == 403:
        return ("PayFit: access denied (HTTP 403) — the key does not carry the scope "
                "required by this resource (collaborators:read, contracts:read, "
                "time:read, contracts:payslips:read, accounting:read, "
                "payment-files:read, health-insurance:read/write, "
                "collaborators:meal-vouchers:read, or a write scope).")
    if status == 404:
        return "PayFit: resource not found (HTTP 404)."
    if status == 429:
        return "PayFit: too many requests (HTTP 429) — retry in a moment."
    if status >= 500:
        return f"PayFit is temporarily unavailable (HTTP {status})."
    return f"PayFit rejected the request (HTTP {status}): {e.body}"


def verify(fields: dict, config: dict | None = None) -> None:  # noqa: ARG001
    """"Test the connection" probe: key introspection then
    `GET /companies/{id}` (no scope required), with no side effect."""
    from oto.tools.common.errors import UpstreamHTTPError
    from oto.tools.payfit import PayfitClient

    key = (fields or {}).get("key")
    if not isinstance(key, str) or not key.strip():
        raise connector_verify.NonAutorise("PayFit: empty API key.")
    try:
        PayfitClient(api_key=key.strip()).get_company()
    except UpstreamHTTPError as e:
        if e.status_code in (401, 403):
            raise connector_verify.NonAutorise(upstream_message(e)) from e
        raise


def register_probe() -> None:
    connector_verify.register(_NAME, verify)
