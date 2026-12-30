"""`api` connector, second module: `api`, the READER of a Custom API (the pair's
convention, `tests/test_convention_act.py`: `api` reads, `api_act` acts).

`tools/api.py` reaches a configured API by raw path (`api_get`/`api_post`/`api_doc`,
the connector's tools from before the pair). This module adds what makes the connector
usable for a tool we do not ship, without changing anything:

- `api(op="setup_link")` — the link a person opens to connect the API THEMSELVES, the
  key typed in the form. A raw secret is never an MCP argument (CLAUDE.md): the tool
  has no parameter that could carry one. Building a link writes nothing.
- `api(op="list")` — the caller's custom connectors (their own keys, then the org's),
  or one connector's saved definition
  (`custom_ops_definition`: label, description, constant headers, variables, actions),
  stored on the credential's instance (`connectors/api_operations`).
- everything that writes or reaches the API — calls, OpenAPI import, saving the
  definition — is `api_act`, in `api_calls.py`.

The row whose definition is read or written is the one the cascade RESOLVES for the
call (`_account`, team, org) — the same key the calls use.
"""
from __future__ import annotations

import logging
import re
from typing import Literal, Optional
from urllib.parse import urlsplit

from fastmcp import FastMCP
from mcp.types import ErrorData, INVALID_PARAMS

from .. import access, custom_ops, egress, links, roles, session_org
from ..auth.hooks import current_user_sub_from_token
from ..connectors import api_apps
from ..connectors import api_operations as store
from ..mcp_errors import McpError
from ..providers.api import AUTH_MODES, CALLER_HEADER, is_caller_header
from .lecture import LECTURE

log = logging.getLogger("oto_mcp.tools.api_ops")

# A header name is an RFC 9110 token — `api_key` (underscore) is one, and real APIs use it.
_HEADER_RE = re.compile(r"^[!#$%&'*+.^_`|~0-9A-Za-z-]{1,64}$")
_PARAM_RE = re.compile(r"^[A-Za-z0-9_.\-\[\]]{1,64}$")

INSTRUCTIONS = (
    "Send this link to the person who holds the API key, with the base URL and auth "
    "mode to enter: the page never pre-fills an address or a mode. They "
    "open it, type those, and paste the key IN THE FORM: oto keeps it encrypted in the "
    "vault. Never ask for the key in the conversation and never pass it to a tool. "
    "If a key was already pasted in a chat, ask them to revoke it at the provider and "
    "create a new one before connecting. Once saved, the API is reachable with "
    "`api_get`/`api_post`, and by name with `api_act(op=\"call\")` once operations "
    "are described.")


def _bad(message: str) -> McpError:
    return McpError(ErrorData(code=INVALID_PARAMS, message=message))


def refuse_foreign(tool: str, op: str, given: dict, allowed: tuple) -> None:
    """A multiplexed tool refuses an argument its `op` does not read — named, so the
    agent never believes it was applied."""
    foreign = sorted(k for k, v in given.items() if v is not None and k not in allowed)
    if foreign:
        raise _bad(f"`{tool}(op=\"{op}\")` does not take "
                   + ", ".join(f"`{k}`" for k in foreign)
                   + (f" — it takes: {', '.join(f'`{a}`' for a in allowed)}." if allowed
                      else "."))


def setup_params(label: str, base_url: Optional[str], auth_mode: Optional[str],
                 header_name: Optional[str], query_param: Optional[str],
                 doc_path: Optional[str]) -> dict:
    """The NON-secret pre-fill of the card, validated — split out to stay testable
    without an MCP context."""
    label = (label or "").strip()
    if not label or len(label) > 80:
        raise _bad("`label` is required (the tool's name, 80 characters max).")
    out = {"label": label}
    if auth_mode:
        if auth_mode not in AUTH_MODES:
            raise _bad(f"`auth_mode` must be one of {', '.join(AUTH_MODES)}.")
        out["auth_mode"] = auth_mode
    if base_url:
        p = urlsplit(base_url.strip())
        if p.username or p.password or p.query or p.fragment:
            raise _bad("`base_url` is the API root only: no user, no `?query`, no `#` — "
                       "a key never travels in a link; it is typed in the form.")
        try:
            # A pre-fill the AGENT chose for a setup link: no exception.
            egress.check_url(base_url.strip(), connector="api", field="base_url",
                             titulaire=egress.AGENT)
        except egress.EgressRefused as e:
            raise _bad(str(e))
        out["base_url"] = base_url.strip().rstrip("/")
    if header_name:
        if not _HEADER_RE.match(header_name):
            raise _bad("`header_name` is a header NAME (e.g. x-api-key), not its value.")
        if is_caller_header(header_name):
            raise _bad(f"`header_name`: `{CALLER_HEADER}` is reserved, oto sets it itself.")
        out["header_name"] = header_name
    if query_param:
        if not _PARAM_RE.match(query_param):
            raise _bad("`query_param` is a parameter NAME (e.g. api_key), not its value.")
        out["query_param"] = query_param
    if doc_path:
        if not doc_path.startswith("/") or any(c in doc_path for c in "?# "):
            raise _bad("`doc_path` is a path relative to base_url (e.g. /openapi.json).")
        out["doc_path"] = doc_path
    return out


def _sub() -> str:
    sub = current_user_sub_from_token()
    if sub is None:
        raise _bad("`api` connector unavailable in local stdio (org credential required).")
    return sub


def resolve_api(account: Optional[str] = None):
    """`access.resolve_credential("api", …)`, a named account that is an APP of the
    caller's org but holds no key of theirs said as such: "not connected yet, click
    Connect" (per-member sign-in) or "set your key on its card" — not "not found",
    which reads as a missing connector. Same type (`CompteIntrouvable`), same account."""
    try:
        return access.resolve_credential("api", want="byo", account=account)
    except access.CompteIntrouvable as e:
        raise _sans_cle_de_l_app(e) from None


def _sans_cle_de_l_app(e) -> McpError:
    # The identity was resolved by the call that refused: read it outside any guard.
    sub = current_user_sub_from_token()
    app = _app_nommee(sub, e.account) if sub and e.account else None
    if app is None:
        return e
    conn = app.get("connection") or {}
    if conn.get("auth_mode") == "oauth2_user":
        texte = (f"You are not connected to the custom connector `{e.account}` yet: each "
                 "person signs in with their own account. Open it in Connectors, click "
                 "Connect, then try again.")
    else:
        texte = (f"No key of yours serves the custom connector `{e.account}` yet: set "
                 "yours on its card in Connectors, or ask an admin of your organization.")
    if conn.get("protocol") == "mcp":
        texte += (" It is an MCP server: once connected, list its tools with "
                  "`api(op=\"mcp_tools\")`.")
    return access.CompteIntrouvable(ErrorData(code=INVALID_PARAMS, message=texte),
                                    e.account)


def _app_nommee(sub: str, account: str) -> Optional[dict]:
    """The live app of the caller's org by that name, or None."""
    from ..db import api_apps as apps_store
    try:
        org = access.current_org(sub)
        return apps_store.vivante(org, account) if org else None
    # The rewording is a courtesy: the original refusal stands without it. The type
    # only — the message may carry what the caller must not read.
    except Exception as e:  # noqa: BLE001
        log.debug("custom connector refusal not reworded: %s", type(e).__name__)
        return None


def _resolved(account: Optional[str] = None):
    """The vault row the cascade serves for this call — `account` when given (an
    action resolved by name), else `_account`, team, org."""
    rc = resolve_api(account)
    if rc.entity_type is None:
        raise _bad("`api` connector: no Custom API account of yours, your team's or your "
                   "org's resolves — connect one first (`api(op=\"setup_link\")`).")
    return servie(rc)


def servie(rc) -> api_apps.CleServie:
    """The key the `api*` tools use: the resolved row, composed with its Custom API app
    when it is bound to one (`connectors/api_apps.servie`) — refused by name otherwise."""
    try:
        return api_apps.servie(rc)
    except api_apps.AppRefused as e:
        raise _bad(f"`api` connector: {e.message}")


def _definition(rc) -> dict:
    if rc.app is not None:
        return api_apps.definition(rc.app)
    try:
        return store.load_definition(rc.entity_type, str(rc.entity_id), rc.account)
    except store.InstanceMissing as e:
        raise _bad(f"`api` connector: {e}.")


#: Where an agent goes on a custom connector that is an MCP server.
MCP_NEXT = ("This custom connector is an MCP server, not a REST API: list its tools with "
            "`api(op=\"mcp_tools\")`, call one with `api_act(op=\"call_mcp\", "
            "operation=<tool>, args={…})` — never `api_get`, `api_post` or `api_doc`.")


def refuse_mcp(rc) -> None:
    """The REST tools (`api_get`, `api_post`, `api_doc`, `api_act` call/request) on a
    custom connector that is an MCP server: refused by name, pointing at its tools —
    rather than a raw HTTP call the server answers 404 or 406."""
    from ..connectors import api_mcp
    if api_mcp.is_mcp(rc.fields):
        raise _bad(f"`{rc.account}`: {MCP_NEXT}")


def _org_connectors(sub: str) -> list[dict]:
    """The custom connectors the caller reaches in their org — their own personal keys
    first, then the org's (`store.org_connectors`) — empty without an org."""
    org = access.current_org(sub)
    return store.org_connectors(org, sub) if org else []


def _auth_header(rc) -> Optional[str]:
    f = rc.fields
    return f.get("header_name") if (f.get("auth_mode") or "") == "header" else None


def _require_admin(sub: str, rc) -> None:
    """Same right as setting the credential itself: org admin for an org account,
    team lead for a team account, the person for their own."""
    et, eid = rc.entity_type, str(rc.entity_id)
    if rc.app is not None:
        # A Custom API app is the org's, whatever the key's tier: only an org admin
        # changes it — never the holder of a personal or team key.
        if not roles.is_org_admin(sub, int(rc.app["org_id"])):
            raise _bad(f"The Custom API app `{rc.account}` is set up by the org's admins "
                       "for all its keys — ask one of them to change its actions.")
        return
    if et == "org":
        ok = roles.is_org_admin(sub, int(eid))
    elif et == "group":
        ok = roles.can_admin_group(sub, int(eid))
    elif et == "member":
        ok = eid.split(":", 1)[-1] == sub
    else:
        ok = et == "user" and eid == sub
    if not ok:
        raise _bad(f"Describing operations of this Custom API account is reserved to "
                   f"whoever administers it (the {et} admin) — ask them, or send them "
                   "the operations to save from the connector's page.")


def register(mcp: FastMCP) -> None:
    @mcp.tool(name="api", annotations=LECTURE)
    def api(op: Literal["list", "setup_link", "mcp_tools"] = "list",
             label: Optional[str] = None, base_url: Optional[str] = None,
             auth_mode: Optional[str] = None, header_name: Optional[str] = None,
             query_param: Optional[str] = None,
             doc_path: Optional[str] = None) -> dict:
        """Read the org's custom connectors (Custom API) — ops: `list`, `setup_link`.
        Calls, import and changes: `api_act`.

        - `list` (default): without `_account`, every custom connector you reach —
          your own personal keys first (`scope: "member"`, yours alone), then the org's
          (`scope: "org"`, shared by its members): account, label, description, action
          names — start here. With `_account`: that connector's definition, its actions
          with their input schema; your personal key is used before the org's. Call an
          action with `api_act(op="call", operation=…, args={…})`.
        - `setup_link`: a link to connect a tool that has no dedicated connector (a
          payroll, ERP or any SaaS with an API key) → `{url, prefilled,
          instructions}`. Send the url to the person who holds the key; they paste the
          key in the form, never in the chat — this tool takes no secret. The page
          pre-fills only the name and the header or parameter NAME: the person types
          the base URL and picks the auth mode themselves (a link may come from a
          manipulated agent). Tell them the values you validated (`prefilled`). If a key was
          already pasted in a chat, tell them to revoke it and create a new one.
        - `mcp_tools`: on a custom connector whose protocol is `mcp` (its base URL is a
          remote MCP server), the remote tools open to agents — name, description,
          input schema. Call one with `api_act(op="call_mcp", operation=<name>,
          args={…})`. `_account` when you reach several custom connectors.

        Args:
            op: list (default) | setup_link | mcp_tools.
            label: setup_link — name of the tool to connect (e.g. "Acme Payroll").
            base_url: setup_link — API root (e.g. https://api.acme.test/v1), no query;
                validated, then typed by the person on the page (never pre-filled).
            auth_mode: setup_link — bearer | header | query | basic | oauth2 | session
                | visitor | none; validated, then picked by the person on the page. `session` = an account's login and password, for a
                service with no API key: read-only, its steps are filled in on the card.
                `visitor` = a public site with no account, read with the cookies its
                entry page sets (named on the card).
            header_name: setup_link — header NAME carrying the key, header mode
                (e.g. x-api-key).
            query_param: setup_link — parameter NAME carrying the key, query mode.
            doc_path: setup_link — path of the API's OpenAPI JSON, relative to base_url.
        """
        setup = {"label": label, "base_url": base_url, "auth_mode": auth_mode,
                 "header_name": header_name, "query_param": query_param,
                 "doc_path": doc_path}
        sub = _sub()
        if op == "setup_link":
            params = setup_params(label, base_url, auth_mode, header_name, query_param,
                                  doc_path)
            org = access.current_org(sub)
            url = links.connector_setup_link("api", sub=sub, org=org, **params)
            out = {"url": url, "prefilled": params, "instructions": INSTRUCTIONS}
            if url is None:
                out["url_missing"] = links.raison_sans_lien("connectors", sub=sub, org=org)
            return out
        refuse_foreign("api", op, setup, ())
        if op == "mcp_tools":
            from .api_calls import mcp_tools
            return mcp_tools()
        if session_org.current_call_account() is None:
            conns = _org_connectors(sub)
            if conns:
                return {"connectors": [
                    {**{k: v for k, v in c.items() if k != "operations"},
                     "actions": [o["name"] for o in c["operations"]]} for c in conns],
                    "next": "api(op=\"list\", _account=<account>) for an action's "
                            "input; api_act(op=\"call\", operation=<action>, "
                            "args={…}) to call it."
                            + (" `scope: \"member\"` = your personal key: it is used "
                               "before the org's for the same account."
                               if any(c["scope"] == store.SCOPE_MEMBER for c in conns)
                               else "")
                            + (" `scope: \"app\"` = an app of the org, used through "
                               "YOUR key: `access` = its tier (member, group, org); "
                               "null = no key of yours yet — set yours on the app's "
                               "card, or ask an admin. `masked_by` = a card of the same "
                               "account, set before the app, is used INSTEAD of the app "
                               "at that tier: remove it to use the app."
                               if any(c["scope"] == store.SCOPE_APP for c in conns)
                               else "")
                            + (" `protocol: \"mcp\"` = an MCP server: no REST actions, "
                               "its tools are listed by `api(op=\"mcp_tools\", "
                               "_account=<account>)` and called with "
                               "`api_act(op=\"call_mcp\")`."
                               if any(c.get("protocol") == "mcp" for c in conns)
                               else "")}
        rc = _resolved()
        d = _definition(rc)
        out = {"account": rc.account, "scope": rc.entity_type, "label": d["label"],
               "description": d["description"], "variables": d["variables"],
               "operations": [custom_ops.summary(o) for o in d["operations"]]}
        from ..connectors import api_mcp
        if api_mcp.is_mcp(rc.fields):
            # An MCP server has no REST actions: its tools are the way in. Without
            # this an agent read `operations: []` and went looking for a REST doc.
            out["protocol"] = "mcp"
            out["next"] = MCP_NEXT
        return out
