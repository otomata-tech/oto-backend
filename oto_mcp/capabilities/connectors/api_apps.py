"""Capabilities "Custom API apps" — the REST face of an org's Custom API APPLICATIONS
(`connectors/api_apps.py`, `docs/connector-vault.md` § Les applications de Custom API).

An app is one tool an org configures once — its address, its auth mode, its actions —
used through KEYS at any tier: a member's own, a team's, the org's. The keys are posed by
the usual routes (`me.credential.set`, `group.secret.set`, `org.secret.set`) under the
app's `account`, with their secret fields only: the app fills the rest and binds them.

- `GET    /api/orgs/{id}/connectors/api/apps`                — members: the org's apps,
  each with `access` (the tier of the key that serves the caller, `null` = none) and
  `masked_by` (the tier of a same-name card that serves instead of the app);
- `GET    /api/orgs/{id}/connectors/api/apps/{account}`      — members: one app, its
  connection (never a secret) and definition; for an org admin, also its `keys`
  (tier and owner of each, never a secret);
- `POST   /api/orgs/{id}/connectors/api/apps`                — org admin: create an app,
  or turn the org's existing Custom API card of that name into one (`adopt_org_key`);
- `PATCH  /api/orgs/{id}/connectors/api/apps/{account}`      — org admin: change its
  connection or definition (only the parts given) — `stale_keys` counts the keys that
  must be set again because the host or the auth mode changed (in `oauth2_user`, also
  the client or the token endpoint: each member connects again); each is marked, and
  the members' views say so (`access_health`);
- `POST   /api/orgs/{id}/connectors/api/apps/{account}/import` — org admin: candidate
  actions from an OpenAPI document (`url` or `inline`), saved by a PATCH;
- `DELETE /api/orgs/{id}/connectors/api/apps/{account}`      — org admin: retire it
  (archived); its keys stay in the vault and refuse by name until removed;
- `POST   /api/orgs/{id}/connectors/api/apps/{account}/test` — members: an MCP server
  app — tries the caller's OWN connection now: `ok` and the server's tools (name and a
  short description, all of them, the allowlist apart), or `ok: false` and the named
  refusal, said as is (never a 500);
- `POST   /api/orgs/{id}/connectors/api/apps/{account}/connect` — members: an app in
  `oauth2_user` mode — the URL of the API's sign-in page for the caller; on return the
  front completes (`POST /api/me/connectors/api/complete`) and the caller's own key of
  the app holds their refresh token (`auth/api_oauth.py`).
"""
from __future__ import annotations

import logging
from types import SimpleNamespace
from typing import Any, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field

from ... import credentials_store, egress, roles
from ...auth import hooks as auth_hooks, mcp_discovery
from ...connectors import api_apps as apps
from ...connectors import api_operations as ops_store
from ...db import api_apps as store
from .._authz import ORG_ADMIN_OF, ORG_MEMBER_OF
from .._types import AuthzDenied, Capability, DeclaredError, ResolvedCtx, RestBinding
from ..registry import CAPABILITIES

logger = logging.getLogger(__name__)

_ID = {"id": "org_id"}
_PATH = "/api/orgs/{id}/connectors/api/apps"
_ONE = _PATH + "/{account}"
_DEF_KEYS = ("label", "description", "logo_domain", "headers", "variables", "operations",
             "mcp_tools")


class ApiApp(BaseModel):
    """A Custom API app of the org, NEVER a secret: `account` (its id, the name its keys
    are set under), `label`, `description`, `logo_domain`, `actions_count`, `access`
    (`member` | `group` | `org` = the tier of the key that serves the caller, `null` =
    no key for them yet), `masked_by` (`member` | `group` | `org`: a key of the SAME name
    that is not this app's — a card set before the app — wins the cascade at this tier
    and serves the caller instead of the app; `access` is then `null`), `access_team`
    (when `access` is `group`: the id of the team
    whose key serves the caller — their active team, even on a page that views the org
    without one), `connection` (base_url, auth_mode and the other non-secret
    fields every key uses), `definition` (headers, variables, operations) — and, for an
    org admin, `keys`: one `{level, owner, set_at, set_by}` per key bound to it."""
    model_config = ConfigDict(extra="allow")
    account: str
    label: str
    description: Optional[str] = None
    logo_domain: Optional[str] = None
    actions_count: int
    access: Optional[str] = None
    masked_by: Optional[str] = None
    access_team: Optional[int] = None
    access_health: Optional[Literal["ok", "rejected", "no_quota"]] = Field(
        default=None, description=(
            "What is known of the key that serves the caller (`access`), from its last "
            "recorded check, no network call: `ok`; `rejected` = it no longer works "
            "(sign-in expired or revoked, the app's host or sign-in changed, a failed "
            "check) — set it again, or click « Connect » again in `oauth2_user` mode; "
            "`no_quota` = the account behind it is out of credits. `null` when "
            "`access` is `null`."))
    access_issue: Optional[str] = Field(default=None, description=(
        "When `access_health` is not `ok`: the recorded reason, and what to do."))
    client_secret_set: Optional[bool] = Field(default=None, description=(
        "`oauth2_user` mode only: a client secret is set for the app's client "
        "(confidential client). Never the secret itself."))
    per_member: bool = Field(default=False, description=(
        "Each member signs in with their own account (`oauth2_user`): with `access` "
        "null, the caller is not connected yet."))
    testable: bool = Field(default=False, description=(
        "The app is an MCP server: the caller's own connection can be tried with "
        "`POST …/apps/{account}/test`."))


class ApiApps(BaseModel):
    """The org's Custom API apps, by account."""
    apps: list[ApiApp]


class ApiAppSaved(ApiApp):
    """The app after the change. `stale_keys` = keys set for another host or auth mode
    — in `oauth2_user` mode, also for another client or token endpoint — which refuse
    until set again, or connected again (`api_app_key_stale`); each is marked, its
    holder sees it (`access_health`). `client_secret_removed` = the change of client,
    API or token endpoint removed the client secret: set it again."""
    stale_keys: int = 0
    client_secret_removed: bool = False


class ApiAppImport(BaseModel):
    """CANDIDATE actions converted from an OpenAPI/Swagger JSON document — nothing is
    saved: review them, then PATCH the `operations` kept. `skipped` = what the format
    cannot express, with the reason."""
    account: str
    operations: list[dict]
    skipped: list[dict]


class ApiAppRemoved(BaseModel):
    """The app is retired. `keys_left` = keys still bound to it: they refuse by name
    (`api_app_removed`) until their holders remove them."""
    ok: bool
    keys_left: int


class ListInput(BaseModel):
    org_id: int


class OneInput(BaseModel):
    org_id: int
    account: str


class _DefinitionParts(BaseModel):
    label: Optional[str] = None
    description: Optional[str] = None
    logo_domain: Optional[str] = None
    headers: Optional[dict] = None
    variables: Optional[dict] = None
    operations: Optional[list[Any]] = Field(default=None, description=(
        "When given, REPLACES the action list."))
    mcp_tools: Optional[list[str]] = Field(default=None, description=(
        "Protocol `mcp`: the remote tools open to agents (names); [] = all."))


_CLIENT_SECRET = (
    "`oauth2_user` mode: the secret of the app's client (`oauth_client_id`), for a "
    "sign-in server that only accepts a confidential client. Write-only, kept in the "
    "vault apart from the app and sent only to the token endpoint it was set for; never "
    "returned (`client_secret_set` says whether one is set). An empty string removes it. "
    "Changing the client, the API's origin or the token endpoint's origin without "
    "sending it again removes it too.")


class CreateInput(_DefinitionParts):
    org_id: int
    account: str = Field(description=(
        "The app's name — the one its keys are set under (80 characters max, no `/`)."))
    connection: Optional[dict] = Field(default=None, description=(
        "base_url, auth_mode and, per mode, header_name / query_param / token_url / "
        "scope / session; doc_path optional; caller_header (`off` by default, `on`: the "
        "API receives the caller's oto account id in `X-Oto-Sub`). Never a secret. "
        "Omitted with "
        "`adopt_org_key`: taken from the org's card."))
    adopt_org_key: bool = Field(default=False, description=(
        "Turn the org's existing Custom API card of this account into the app: its "
        "connection and definition move to the app, its key becomes the app's org key."))
    oauth_client_secret: Optional[str] = Field(default=None, description=_CLIENT_SECRET)


class PatchInput(_DefinitionParts):
    org_id: int
    account: str
    connection: Optional[dict] = Field(default=None, description=(
        "Only the fields given change; an empty value clears an optional one."))
    oauth_client_secret: Optional[str] = Field(default=None, description=_CLIENT_SECRET)


class ConnectInput(BaseModel):
    org_id: int
    account: str
    app: Optional[str] = Field(default=None, description=(
        "The front to come back to after sign-in (a front key the platform knows); "
        "unknown or absent = the default dashboard."))


class ApiAppConnect(BaseModel):
    """The API's own sign-in page for the caller. The client MUST show `sign_in_host` and
    `api_host` to the member before any redirection to `auth_url`, and redirect only
    after the member confirms."""
    auth_url: str = Field(description=(
        "The sign-in page to open in the browser — only AFTER the member has seen "
        "`sign_in_host` and `api_host` and confirmed."))
    redirect_uri: str = Field(description=(
        "oto's callback, the one registered for the app's client at the sign-in server."))
    sign_in_host: str = Field(description=(
        "Host of the sign-in server the member is sent to. The client MUST show it to "
        "the member before any redirection to `auth_url`."))
    api_host: str = Field(description=(
        "Host of the API the member's access is then used on. The client MUST show it to "
        "the member before any redirection to `auth_url`."))


class ImportInput(BaseModel):
    org_id: int
    account: str
    source: Literal["url", "inline"]
    url: Optional[str] = None
    document: Optional[Any] = None


def _refus(e: apps.AppRefused) -> AuthzDenied:
    # `details.errors`: each problem of a refused definition, as the card's routes say
    # them — the dashboard places them against the rows they name.
    return AuthzDenied(e.status, e.code, e.message,
                       **({"details": {"errors": e.errors}} if e.errors else {}))


def _app(org_id: int, account: str) -> dict:
    app = store.vivante(org_id, (account or "").strip())
    if app is None:
        raise AuthzDenied(404, "api_app_not_found",
                          f"No Custom API app `{account}` in org #{org_id}.")
    return app


def _traits(connection: Optional[dict]) -> dict:
    """What a client shows without reading the connection: per-member sign-in, and
    whether the caller's connection can be tested (`custom_api.apps.test`)."""
    c = connection or {}
    return {"per_member": c.get("auth_mode") == "oauth2_user",
            "testable": c.get("protocol") == "mcp"}


def _vue(ctx: ResolvedCtx, app: dict) -> dict:
    org = int(app["org_id"])
    out = apps.apercu(app, avec_cles=roles.is_org_admin(ctx.sub, org))
    team = apps.equipe_active(ctx.sub, org)
    servi = apps.acces(app, org, ctx.sub, team)
    out["access"], out["masked_by"] = servi.access, servi.masked_by
    out.update(apps.sante_d_acces(servi))
    out["access_team"] = team if out["access"] == "group" else None
    for k in ("operations", "scope", "id"):
        out.pop(k, None)
    out.update(_traits(app.get("connection")))
    if (out.get("connection") or {}).get("auth_mode") == "oauth2_user":
        from ...auth import api_oauth
        out["redirect_uri"] = api_oauth.redirect()
        out["client_secret_set"] = apps.secret_client_pose(app)
    return out


def _definition_given(inp: _DefinitionParts) -> dict:
    return {k: getattr(inp, k) for k in _DEF_KEYS if getattr(inp, k) is not None}


def _list(ctx: ResolvedCtx, inp: ListInput) -> dict:
    # The traits come from the apps the list already read: one read of the org's apps.
    found = apps.pour_membre(inp.org_id, ctx.sub,
                             avec=lambda a: _traits(a.get("connection")))
    return {"apps": [{k: v for k, v in a.items() if k not in ("operations", "scope")}
                     for a in found]}


def _get(ctx: ResolvedCtx, inp: OneInput) -> dict:
    return _vue(ctx, _app(inp.org_id, inp.account))


def _org_card(org_id: int, account: str) -> Optional[dict]:
    """The org's existing Custom API card of this name: its non-secret connection
    fields and its saved definition — or None."""
    cred = credentials_store.get_credential_with_meta(
        credentials_store.ORG, str(org_id), store.CONNECTOR, account)
    if not cred:
        return None
    fields = credentials_store.unpack_secret(store.CONNECTOR, cred["secret"])
    try:
        d = ops_store.load_definition(credentials_store.ORG, str(org_id), account)
    except ops_store.InstanceMissing:
        d = ops_store.definition_of({})
    label = (cred.get("meta") or {}).get("label") or d.get("label")
    return {"bound": (cred.get("meta") or {}).get(store.META_KEY) is not None,
            "connection": {k: fields[k] for k in apps.CONNECTION_FIELDS if fields.get(k)},
            "definition": {**{k: v for k, v in d.items() if v not in (None, {}, [])},
                           **({"label": label} if label else {})}}


def _create(ctx: ResolvedCtx, inp: CreateInput) -> dict:
    try:
        account = apps.valider_nom(inp.account)
        card = _org_card(inp.org_id, account)
        if card is not None and not card["bound"] and not inp.adopt_org_key:
            raise AuthzDenied(409, "api_app_org_key_exists", (
                f"The org already has a Custom API card `{account}`: pass "
                "`adopt_org_key: true` to turn it into the app (its key becomes the "
                "app's org key), or choose another account."))
        if inp.adopt_org_key and (card is None or card["bound"]):
            raise AuthzDenied(404, "api_app_no_card_to_adopt",
                              f"No unbound org Custom API card `{account}` to adopt.")
        base = card["connection"] if inp.adopt_org_key else {}
        connection = apps.valider_connexion(
            inp.connection or {}, base=base,
            titulaire=egress.titulaire_de("org", inp.org_id))
        given = {**(card["definition"] if inp.adopt_org_key else {}),
                 **_definition_given(inp)}
        definition = apps.valider_definition(
            given, connection, saved=card["definition"] if inp.adopt_org_key else None)
    except apps.AppRefused as e:
        raise _refus(e)
    secret = (inp.oauth_client_secret or "").strip()
    if secret:
        try:
            apps.exiger_secret_client_admissible(connection)
        except apps.AppRefused as e:
            raise _refus(e)
    try:
        app = store.creer(inp.org_id, account, connection, definition, ctx.sub)
    except store.NameTaken:
        raise AuthzDenied(409, "api_app_exists",
                          f"A Custom API app `{account}` already exists in this org.")
    if secret:
        apps.poser_secret_client(app, secret, ctx.sub)
    if inp.adopt_org_key:
        credentials_store.update_meta(credentials_store.ORG, str(inp.org_id),
                                      store.CONNECTOR, account,
                                      {store.META_KEY: int(app["id"])})
    return {**_vue(ctx, app), "stale_keys": 0}


def _patch(ctx: ResolvedCtx, inp: PatchInput) -> dict:
    app = _app(inp.org_id, inp.account)
    old = app["connection"] or {}
    given = dict(inp.connection) if inp.connection is not None else None
    if given is not None and _rediscover(old, given):
        # Another MCP server: its sign-in is found again at the next Connect, never
        # carried over from the old one (unless the admin sends new values).
        for k in mcp_discovery.FILLED:
            if k not in given or given.get(k) == old.get(k):
                given[k] = ""
    try:
        connection = (apps.valider_connexion(
            given, base=old, titulaire=egress.titulaire_de("org", app["org_id"]))
                      if given is not None else old)
        definition = apps.valider_definition(_definition_given(inp), connection,
                                             saved=app["definition"])
        secret = inp.oauth_client_secret
        if (secret or "").strip():
            apps.exiger_secret_client_admissible(connection)
    except apps.AppRefused as e:
        raise _refus(e)
    saved = store.modifier(int(app["id"]), definition=definition, by=ctx.sub,
                           connection=connection if inp.connection is not None else None)
    if saved is None:
        raise AuthzDenied(404, "api_app_not_found",
                          f"No Custom API app `{inp.account}` in org #{inp.org_id}.")
    # Même prédicat qu'à l'appel (`apps.destination`) : ce que compte `stale_keys` est
    # exactement ce qui refusera `api_app_key_stale`. Chacune est MARQUÉE (sa marque de
    # santé, lue par la vue du membre) : qui la détient voit qu'il doit la reposer, ou se
    # reconnecter, sans attendre qu'un appel échoue.
    moved = apps.destination(old) != apps.destination(connection)
    stale = (store.marquer_cles_liees(int(app["id"]), apps.raison_perimee(saved))
             if moved else 0)
    # The client secret: set (bound to the connection just saved), removed (""), or
    # removed because the client or a destination changed without it being sent again.
    retire = False
    if secret is not None and not secret.strip():
        apps.retirer_secret_client(saved)
    elif secret is not None:
        apps.poser_secret_client(saved, secret, ctx.sub)
    elif apps.secret_client_perime(old, connection) and apps.secret_client_pose(saved):
        retire = apps.retirer_secret_client(saved)
    return {**_vue(ctx, saved), "stale_keys": stale, "client_secret_removed": retire}


def _rediscover(old: dict, given: dict) -> bool:
    """An mcp + oauth2_user app whose server address moves to another origin."""
    new = {**old, **{k: v for k, v in given.items() if v is not None}}
    if new.get("protocol") != "mcp" or new.get("auth_mode") != "oauth2_user":
        return False
    return apps._origine(old.get("base_url", "")) != apps._origine(new.get("base_url", ""))


def _import(ctx: ResolvedCtx, inp: ImportInput) -> dict:
    app = _app(inp.org_id, inp.account)
    try:
        cands, skipped = ops_store.import_candidates(inp.source, url=inp.url,
                                                     document=inp.document)
    except ops_store.ImportFailed as e:
        raise AuthzDenied(400, "import_failed", str(e))
    return {"account": app["account"], "operations": cands, "skipped": skipped}


def _connect(ctx: ResolvedCtx, inp: ConnectInput) -> dict:
    from ...auth import api_oauth
    from ...connectors import activation_gate, cle_perso
    app = _app(inp.org_id, inp.account)
    if cle_perso.interdite(inp.org_id, store.CONNECTOR):
        raise AuthzDenied(403, "personal_key_forbidden", cle_perso.texte_refus(
            inp.org_id, store.CONNECTOR, cle_perso.A_LA_CONNEXION))
    activation_gate.exiger_connectable_capacite(store.CONNECTOR, ctx.sub, perso=True)
    conn = app.get("connection") or {}
    if conn.get("protocol") == "mcp" and conn.get("auth_mode") == "oauth2_user":
        # Like Claude: the MCP server says where to sign in (`auth/mcp_discovery.py`).
        try:
            app = mcp_discovery.complete_app(app, ctx.sub)
        except mcp_discovery.DiscoveryRefused as e:
            raise AuthzDenied(409, e.code, e.message)
        except egress.EgressRefused as e:
            raise AuthzDenied(400, "egress_refused", str(e))
    try:
        url = api_oauth.authorize_url(app, ctx.sub, inp.app or "")
    except api_oauth.ApiOAuthRefused as e:
        if e.code == "api_app_not_oauth_user":
            raise AuthzDenied(409, "api_app_not_oauth_user", e.message)
        if e.code == "api_app_origin_mixed":
            raise AuthzDenied(409, "api_app_origin_mixed", e.message)
        raise AuthzDenied(409, "api_app_incomplete", e.message)
    return {"auth_url": url, "redirect_uri": api_oauth.redirect(), **api_oauth.hotes(app)}


class ApiAppTool(BaseModel):
    """One tool of the remote MCP server: its name and the start of its description,
    plain text written by that server (shown to a person, never given to an agent)."""
    name: str
    description: Optional[str] = None


class ApiAppTest(BaseModel):
    """The caller's own connection, tried now. `ok: false` is a RESULT, not an error:
    `code` names it (`not_connected`, `api_app_key_stale`, `mcp_unauthorized`,
    `mcp_unreachable`, `egress_refused`, `test_failed`…) and `message` says it to a
    person. On success, `tools` = every tool the server lists (`allowlist` = the names an
    admin opened to agents, empty = all of them)."""
    ok: bool
    code: Optional[str] = None
    message: Optional[str] = None
    tools: list[ApiAppTool] = Field(default_factory=list)
    truncated: bool = False
    allowlist: list[str] = Field(default_factory=list)


_TEST_DESC = 240


def _test(ctx: ResolvedCtx, inp: OneInput) -> dict:
    from ...connectors import api_mcp
    app = _app(inp.org_id, inp.account)
    if (app.get("connection") or {}).get("protocol") != "mcp":
        raise AuthzDenied(409, "api_app_test_unavailable", (
            "Only an MCP server app can be tested here: for an API, run one of its "
            "actions."))

    def refus(code: str, message: str) -> dict:
        return {"ok": False, "code": code, "message": message}

    from ...connectors import activation_gate, cle_perso
    if cle_perso.interdite(inp.org_id, store.CONNECTOR):
        return refus("personal_key_forbidden", cle_perso.texte_refus(
            inp.org_id, store.CONNECTOR, cle_perso.A_LA_CONNEXION))
    # The same gate as « Connect »: a connector cut for the caller's org or team is not
    # called, not even to test a connection.
    activation_gate.exiger_connectable_capacite(store.CONNECTOR, ctx.sub, perso=True)
    # The caller's OWN key of this app — never a team's or the org's: the test says
    # whether YOUR connection works.
    eid = credentials_store.member_id(inp.org_id, ctx.sub)
    row = credentials_store.get_credential_with_meta(
        credentials_store.MEMBER, eid, store.CONNECTOR, app["account"])
    if not row:
        return refus("not_connected", "You are not connected to this app yet: click "
                                      "Connect.")
    try:
        cle = apps.servie(SimpleNamespace(
            entity_type=credentials_store.MEMBER, entity_id=eid, account=app["account"],
            fields=credentials_store.unpack_secret(store.CONNECTOR, row["secret"])))
    except apps.AppRefused as e:
        return refus(e.code, e.message)
    if cle.app is None or int(cle.app["id"]) != int(app["id"]):
        return refus("api_app_masked", (
            "Your key of this name was set before the app existed and is not the app's: "
            "remove it, then click Connect."))

    def lister(c) -> dict:
        tools: list[dict] = []
        cursor = None
        for _ in range(api_mcp.MAX_PAGES):
            res = c.request("tools/list", {"cursor": cursor} if cursor else {}) or {}
            tools += [t for t in (res.get("tools") or []) if isinstance(t, dict)]
            cursor = res.get("nextCursor")
            if not cursor or len(tools) >= api_mcp.MAX_TOOLS:
                break
        vus, coupe = [], False
        for t in tools:
            if not api_mcp.nom_valide(t.get("name")):
                continue
            if len(vus) >= api_mcp.MAX_TOOLS:
                coupe = True
                break
            d = t.get("description")
            d = " ".join(str(d).split()) if d else None
            vus.append({"name": t["name"],
                        "description": (d[:_TEST_DESC] + "…") if d and len(d) > _TEST_DESC
                        else d})
        return {"tools": vus, "truncated": bool(cursor) or coupe}

    ligne = (credentials_store.MEMBER, eid, app["account"])
    try:
        with auth_hooks.sub_override(ctx.sub):
            out = api_mcp._une_fois(cle.fields, ligne, lister)
    except api_mcp.McpRefused as e:
        return refus(e.code, e.ecran or e.message)
    except egress.EgressRefused as e:
        return refus("egress_refused", str(e))
    # noqa: SILENT — the failure IS the result for the person; the trace goes to the log
    except Exception:  # noqa: BLE001
        logger.exception("custom api test: failed (org=%s app=%s)", inp.org_id,
                         app["id"])
        return refus("test_failed", "The test could not run. Try again; if it keeps "
                                    "failing, tell an admin of your organization.")
    return {"ok": True, **out,
            "allowlist": api_mcp.allowlist(apps.definition(app)) or []}


def _remove(ctx: ResolvedCtx, inp: OneInput) -> dict:
    app = _app(inp.org_id, inp.account)
    store.archiver(int(app["id"]), ctx.sub)
    apps.retirer_secret_client(app)
    return {"ok": True, "keys_left": len(store.cles_liees(int(app["id"])))}


_NOT_FOUND = DeclaredError(404, "api_app_not_found", "no live Custom API app of this "
                           "account in the org")
_CONNECTION = DeclaredError(400, "invalid_app_connection",
                            "the connection breaks the card's rules (unknown field, mode "
                            "outside the closed set, a field the mode requires missing, "
                            "base_url not an API root)")
_EGRESS = DeclaredError(400, "egress_refused",
                        "base_url or token_url resolves to an internal address not declared")
_DEFINITION = DeclaredError(400, "invalid_operations",
                            "the definition breaks the format")

CAPABILITIES += [
    Capability(key="custom_api.apps.list", handler=_list, Input=ListInput, Output=ApiApps,
               authz=ORG_MEMBER_OF("org_id"), mcp=None,
               description="The org's Custom API apps, each with the caller's access.",
               rest=RestBinding("GET", _PATH, _ID)),
    Capability(key="custom_api.apps.get", handler=_get, Input=OneInput, Output=ApiApp,
               authz=ORG_MEMBER_OF("org_id"), mcp=None,
               description=("One Custom API app: connection, definition, the caller's "
                            "access; its keys for an org admin. Never a secret."),
               errors=(_NOT_FOUND,), rest=RestBinding("GET", _ONE, _ID)),
    Capability(key="custom_api.apps.create", handler=_create, Input=CreateInput,
               Output=ApiAppSaved, authz=ORG_ADMIN_OF("org_id"), mcp=None,
               description=("Create a Custom API app (org admin) — or adopt the org's "
                            "existing card of that account."),
               errors=(_CONNECTION, _EGRESS, _DEFINITION,
                       DeclaredError(400, "invalid_app_account",
                                     "`account` is not a valid app id"),
                       DeclaredError(409, "api_app_exists",
                                     "a live app of this account exists"),
                       DeclaredError(409, "api_app_org_key_exists",
                                     "the org has a Custom API card of this account: "
                                     "adopt it (`adopt_org_key`) or choose another"),
                       DeclaredError(404, "api_app_no_card_to_adopt",
                                     "`adopt_org_key` without an unbound org card")),
               rest=RestBinding("POST", _PATH, _ID)),
    Capability(key="custom_api.apps.update", handler=_patch, Input=PatchInput,
               Output=ApiAppSaved, authz=ORG_ADMIN_OF("org_id"), mcp=None,
               description=("Change a Custom API app's connection or definition (org "
                            "admin; only the parts given)."),
               errors=(_NOT_FOUND, _CONNECTION, _EGRESS, _DEFINITION),
               rest=RestBinding("PATCH", _ONE, _ID)),
    Capability(key="custom_api.apps.import", handler=_import, Input=ImportInput,
               Output=ApiAppImport, authz=ORG_ADMIN_OF("org_id"), mcp=None,
               description=("Candidate actions for a Custom API app from an OpenAPI "
                            "document, without saving (org admin)."),
               errors=(_NOT_FOUND, DeclaredError(400, "import_failed",
                                                 "the document cannot be read")),
               rest=RestBinding("POST", _ONE + "/import", _ID)),
    Capability(key="custom_api.apps.connect", handler=_connect, Input=ConnectInput,
               Output=ApiAppConnect, authz=ORG_MEMBER_OF("org_id"), mcp=None,
               description=("Start the caller's own sign-in to a Custom API app in "
                            "`oauth2_user` mode: the URL of the API's sign-in page. The "
                            "client MUST show `sign_in_host` and `api_host` to the member "
                            "before any redirection to `auth_url`, and redirect only "
                            "after the member confirms."),
               errors=(_NOT_FOUND,
                       DeclaredError(409, "api_app_not_oauth_user",
                                     "the app does not use per-member sign-in"),
                       DeclaredError(409, "api_app_incomplete",
                                     "the app's sign-in coordinates are incomplete"),
                       DeclaredError(409, "api_app_origin_mixed",
                                     "the app's authorization and token endpoints are not "
                                     "on one origin, or an MCP server's resource is not "
                                     "its address"),
                       DeclaredError(403, "personal_key_forbidden",
                                     "the org forbids personal keys for the Custom API"),
                       DeclaredError(400, "egress_refused",
                                     "protocol mcp: an address met while discovering the "
                                     "server's sign-in is refused by the egress policy"),
                       DeclaredError(409, "mcp_discovery_failed",
                                     "protocol mcp: the server's sign-in could not be "
                                     "discovered (no usable metadata, no PKCE S256, "
                                     "endpoints off the issuer's origin)"),
                       DeclaredError(409, "mcp_unreachable",
                                     "protocol mcp: the server could not be reached"),
                       DeclaredError(409, "mcp_no_auth_needed",
                                     "protocol mcp: the server asks for no sign-in"),
                       DeclaredError(409, "mcp_registration_refused",
                                     "protocol mcp: the sign-in server refused to "
                                     "register oto as a client"),
                       DeclaredError(409, "mcp_client_required",
                                     "protocol mcp: the sign-in server accepts no client "
                                     "oto can be: an org admin sets the client ID")),
               # A sub-action of the app resource, like `/import`: the path names the
               # app, not a connector flow (the exemption is in
               # `tests/connectors/test_connector_flow.py`). The common
               # `me.connector_connect` is not used: declaring a flow for `api` would turn
               # EVERY Custom API card's form into an OAuth one.
               rest=RestBinding("POST", _ONE + "/connect", _ID)),
    Capability(key="custom_api.apps.test", handler=_test, Input=OneInput,
               Output=ApiAppTest, authz=ORG_MEMBER_OF("org_id"), mcp=None,
               description=("Try the caller's own connection to a Custom API app that is "
                            "an MCP server, now: the server's tools, or the named reason "
                            "it fails (a result, not an error)."),
               errors=(_NOT_FOUND,
                       DeclaredError(409, "api_app_test_unavailable",
                                     "the app is not an MCP server")),
               # A sub-action of the app resource, like `/connect`.
               rest=RestBinding("POST", _ONE + "/test", _ID)),
    Capability(key="custom_api.apps.remove", handler=_remove, Input=OneInput,
               Output=ApiAppRemoved, authz=ORG_ADMIN_OF("org_id"), mcp=None,
               description="Retire a Custom API app (org admin); its keys then refuse.",
               errors=(_NOT_FOUND,), rest=RestBinding("DELETE", _ONE, _ID)),
]
