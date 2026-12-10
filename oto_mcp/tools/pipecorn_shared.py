"""What the `pipecorn` tool's modules share: what the SHARED Pipecorn key serves beyond the
contact lookup — a choice of the instance, never of the code (Forager's `platform.ops`,
`tools/forager.py`) — the translation of Pipecorn's refusals (`upstream_message`), and the
key probe (`verify`).

The shared key — any key that is not the caller's own: the platform's, a tenant's — always
serves the contact lookup (`pipecorn` op `enrich` and its `result`), in the units budget
(`tools/pipecorn.py`). Every other gesture asks for the customer's own key, UNLESS this
instance lists it in the `platform.ops` setting of `pipecorn` (`connector_settings`,
platform scope, `oto_admin_connector_setting`), comma-separated: `tool:op` names one op,
`tool` every op of that tool. Unset or empty: nothing more than the contact lookup.

What may be listed, and why only that:
- `pipecorn:company` — one company's firmographics, a synchronous lookup billed by Pipecorn
  when a company is resolved (`LOOKUP_CREDITS`, 1 credit). Outside the units budget (no
  hold: Pipecorn's answer does not say what it cost); served on the shared key, it traces
  `provider_credits` on its call, and the billing service settles it from that trace.
- `pipecorn:people` — the people searches in Pipecorn's people database, its three ops
  together (`people`, `people_result`, `people_preview`; `tools/pipecorn_searches.py`): no
  credit, they draw on the plan's extraction limits (the preview on nothing).
- `pipecorn:companies` — the company searches in its companies database, its three ops
  together (`companies`, `companies_result`, `companies_preview`): no credit, they draw on
  the plan's company import limits (the preview on nothing). The profile, the technologies
  and the job postings stay on the customer's own key: a job list can cost a hundred credits
  with nothing reserved before it. The balance and the account are the key owner's: never."""
from __future__ import annotations

from typing import Optional

PLATFORM_OPS_KEY = "platform.ops"
PLATFORM_OPS_DEFAULT = ""

#: What `platform.ops` may name: each tool, the ops of it the shared key may be opened to.
OPS: dict[str, frozenset[str]] = {"pipecorn": frozenset({"company", "people", "companies"})}
#: The ops one opened name covers: `people` opens the search, its read and its preview; `companies` the same.
_GROUP = {"people_result": "people", "people_preview": "people",
          "companies_result": "companies", "companies_preview": "companies"}


def parse_platform_ops(value: str) -> frozenset[tuple[str, Optional[str]]]:
    """`platform.ops` as `(tool, op)` pairs, each op named. Raises `ValueError` naming what it does not
    know — the admin console refuses the value with it, rather than storing a list that would silently
    open less (`capabilities/platform_connectors.py`). `pipecorn` alone is refused: it would read as
    every op of the contact tool, the balance included."""
    out = set()
    for item in (x.strip() for x in str(value or "").split(",")):
        if not item:
            continue
        tool, _, op = item.partition(":")
        tool, op = tool.strip(), op.strip() or None
        if tool not in OPS:
            raise ValueError(f"{tool!r} is not a Pipecorn tool the shared key can be opened to "
                             f"(one of: {', '.join(sorted(OPS))})")
        if op is None:
            named = ", ".join(f"{tool}:{o}" for o in sorted(OPS[tool]))
            raise ValueError(f"`{tool}` must name its op ({named}): its other ops stay on the "
                             "customer's own key")
        if op not in OPS[tool]:
            raise ValueError(f"{tool} has no op {op!r} the shared key can be opened to (one of: "
                             f"{', '.join(sorted(OPS[tool]))})")
        out.add((tool, op))
    return frozenset(out)


def platform_ops() -> frozenset[tuple[str, Optional[str]]]:
    """What this instance opened on the shared key, read at each call. Unset: nothing. A stored value
    the code no longer understands RAISES — serving less instead would hide that the instance's choice
    is not applied (the console refuses such a value; only a code change can strand one)."""
    from ..db import connector_settings
    value = connector_settings.get_connector_setting("platform", "platform", "pipecorn", PLATFORM_OPS_KEY)
    if value is None:
        return parse_platform_ops(PLATFORM_OPS_DEFAULT)
    try:
        return parse_platform_ops(value)
    except ValueError as e:
        raise RuntimeError(f"pipecorn: the instance setting `{PLATFORM_OPS_KEY}` ({value!r}) is not "
                           f"understood: {e} — fix it with oto_admin_connector_setting") from e


def served(tool: str, op: Optional[str] = None) -> bool:
    """Whether the shared key serves `tool` (op `op`) on this instance."""
    return (tool, _GROUP.get(op, op)) in platform_ops()


def described(ops: frozenset) -> str:
    """What the shared key serves, for a refusal."""
    extra = sorted(f"{t} op={o!r}" for t, o in ops)
    return ", ".join(["phone and work email lookups"] + extra)


# --- Pipecorn's refusals, as an agent can act on them ------------------------------------------------

def _code(e) -> str:
    return e.body.get("code", "") if isinstance(e.body, dict) else ""


def _error(e) -> str:
    if isinstance(e.body, dict):
        return str(e.body.get("error") or e.body)
    return str(e.body or "")


def upstream_message(e, is_platform: bool = False) -> str:
    """Turn a Pipecorn refusal into an actionable message, by status and `code`."""
    status = e.status_code
    if status == 402 or _code(e) == "insufficient_credits":
        if is_platform:
            return ("Pipecorn: the shared key's credit balance is empty (402) — nothing "
                    "was spent. Tell the instance's administrator; do not retry.")
        return ("Pipecorn: not enough credits left on your account for this lookup (402) "
                "— nothing was spent. Top up in Pipecorn, then retry.")
    if status == 403 and _code(e) == "workspace_limit_exceeded":
        return ("Pipecorn: this key's weekly credit limit for its workspace is reached "
                "(403) — a workspace admin raises it in Pipecorn, or wait for the week "
                "to reset.")
    if status == 401:
        return ("Pipecorn rejected the API key (401): copy it again from Settings → API "
                "keys; a rotated key stops working at once.")
    if status == 403:
        return f"Pipecorn refused this call (403): {_error(e)}"
    if status == 404:
        return ("Pipecorn has no such lookup or search for this key (404): check the "
                "`enrichment_id` or `search_id` — each is read with the key that created it.")
    if status in (400, 422):
        return (f"Pipecorn rejected the request ({status}): {_error(e)} — an input it "
                "does not accept, or (a people search) a plan limit reached.")
    if status == 429:
        return "Pipecorn: too many requests (429) — retry in a few seconds."
    if status in (500, 502, 503, 504):
        return (f"Pipecorn failed or timed out (HTTP {status}). A read or the balance "
                "can be retried; a submitted lookup may have been accepted: do not submit "
                "it again blindly.")
    return f"Pipecorn refused the request (HTTP {status}): {_error(e)}"


# --- The "test the connection" probe -------------------------------------------------------------------

def verify(fields: dict, config: dict | None = None) -> dict:  # noqa: ARG001
    """"Test the connection" probe: the balance (`GET /credits`), free — it also says
    whether enrichment credits are left. An unreadable answer or balance is an outage,
    never a refused key nor a healthy account. Returns that balance (`{"quota": …}`):
    it used to be read then thrown away, so the platform key showed `balance: null`."""
    from oto.tools.common.credentials import MissingCredential
    from ..connectors import verify as connector_verify
    from oto.tools.common.errors import UpstreamHTTPError
    from oto.tools.pipecorn import PipecornClient, PipecornUnreadable

    try:
        balance = PipecornClient(api_key=fields.get("key")).probe()
    except MissingCredential as e:
        raise connector_verify.NonAutorise(str(e))
    except UpstreamHTTPError as e:
        if e.status_code in (401, 403):
            raise connector_verify.NonAutorise(f"Pipecorn HTTP {e.status_code}: {e.body}")
        raise RuntimeError(f"Pipecorn HTTP {e.status_code}: {e.body}")
    except PipecornUnreadable as e:
        raise RuntimeError(f"Pipecorn: unreadable answer to the balance read — {e}")
    left = connector_verify.nombre_lu(
        ((balance if isinstance(balance, dict) else {}).get("credits") or {}).get("enrichment"))
    if left is None:
        raise RuntimeError("Pipecorn answered without a readable enrichment balance: "
                           f"{str(balance)[:200]}")
    if left <= 0:
        raise connector_verify.QuotaEpuise("Pipecorn: no enrichment credits left.")
    return {"quota": {"restant": left, "unite": "credits"}}
