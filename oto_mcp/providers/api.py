"""Registry declaration of the `api` connector.

Sole home of its entry: `providers/__init__.py` AGGREGATES it (it does not
describe it). See `providers/_model.py` for the `Connector` contract.
"""
from __future__ import annotations

from ._model import CredentialField, _c

# Multi-auth HTTP client: unlike the bridge, oto HOLDS the target API's
# secret (AES vault: the org's key, byo_org, or a member's own, byo_user) and
# calls the API directly (no remote service). `auth_mode` discriminates the mode (bearer/header/query/basic/oauth2/
# session/visitor/none); the required secret fields depend on the mode (validated at call-time by
# oto_http.build_auth).
# TO BE DISTINGUISHED from the bridge (credential outside the platform): here the key
# is entrusted to oto — no custody on the client side.
#
# ⚠️ This comment announced "read-only (GET), anti-SSRF guard on
# the host" until 2026-08-27 — TWO false claims (oto-backend#449): the
# connector also carries `api_post`, and no SSRF guard existed. The second
# was then presented as intentional, on the grounds that the platform's egress
# filtering compensated; it only blocks one range (link-local), loopback
# and private ranges remained reachable. The guard now exists
# in the code — `oto_mcp/egress.py`, called by `tools/api.py:_client()` —
# and a legitimate internal destination is declared as a NAMED exception.
# CLOSED set of auth modes. COPIED from `oto.tools.http.AUTH_MODES` — not imported:
# the registry stays pure (no module-level runtime dependency, otherwise a missing
# dep would remove the connector from the catalog instead of degrading it). The copy is
# held by the `test_api_auth_modes.py` tripwire, which compares it to oto-core AND checks
# that the fields declared required per mode are EXACTLY the ones `build_auth` requires.
CORE_AUTH_MODES = ("bearer", "header", "query", "basic", "oauth2", "session", "visitor", "none")
# Modes the HOST resolves before oto-core sees the call: `oauth2_user` = each member
# signs in at the API's own authorization server (authorization code + PKCE, a refresh
# token per person in the vault, `auth/api_oauth.py`). At call time it becomes a
# `bearer` for oto-core — the lib never learns it exists.
HOST_AUTH_MODES = ("oauth2_user",)
AUTH_MODES = CORE_AUTH_MODES + HOST_AUTH_MODES

# The header that tells the remote service which oto account makes the call, sent only
# when the card's `caller_header` is `on` (`connectors/api_appelant.py`). Its name is
# reserved whatever the setting: neither a constant header nor the key's header.
CALLER_HEADER = "X-Oto-Sub"
CALLER_FIELD, CALLER_ON = "caller_header", "on"


def is_caller_header(name) -> bool:
    """`name` is read as `X-Oto-Sub` by a server: case ignored, `_` as `-` (CGI and WSGI
    give both the same variable)."""
    return str(name or "").strip().lower().replace("_", "-") == CALLER_HEADER.lower()


CONNECTOR = _c(
    "api", ["api"], auth_modes={"byo_user", "byo_org"}, secret_kind="fields",
    # Presented as "Custom API": the connector a person looks for when the tool they
    # use (a payroll or ERP SaaS…) is not in the catalogue. Named `http` until
    # 12/11/2026: the old connector name refuses, naming `api`
    # (`providers.CONNECTEURS_RENOMMES`); its old tool names and REST routes still
    # answer as deprecated aliases (`deprecations.OUTILS_CONNECTEUR_API`).
    label="Custom API",
    # The pair (`tests/test_convention_act.py`): `tools/api_ops.py` serves `api`
    # (reads: custom connectors, definition, setup link), `tools/api_calls.py` serves
    # `api_act` (calls, OpenAPI import, saving the definition). `tools/api.py` keeps
    # the raw-path tools from before the pair (`api_get`/`api_post`/`api_doc`).
    modules=("api", "api_ops", "api_calls"),
    # `_account` ANNOUNCED in the schema of its tools, statically: each account of the
    # card is a different API (or a member's personal key next to the org's), and the
    # served docs tell the agent to choose it with `_account` on every call. Announced
    # only from two held accounts, the axis was missing from the list a session froze
    # before its second key was set — the agent then had nothing but `oto_call`.
    account_axis_static=True,
    # `auth_mode` SELECTS the other fields (oto-backend#449): a `bearer` form
    # need not show the six oauth2 and basic fields, and the write
    # refuses an inconsistent mode instead of accepting it then failing on the 1st call.
    field_discriminator="auth_mode",
    help="connect any tool that has an API key but no connector in the catalogue "
         "(e.g. a payroll or ERP tool): fill in the API's base URL, the auth mode "
         "(bearer / key in header or query / basic / oauth2 / session) and paste the key "
         "here — never in a chat. In `oauth2_user` mode nobody pastes a key: each member "
         "clicks Connect and signs in at the API's own sign-in page (SSO), and oto keeps "
         "their personal refresh token, so the API applies its own rights per person. oto stores it encrypted and calls the API directly; the "
         "operations you describe (or import from its OpenAPI) become callable by name. "
         "The session mode is for a service with no API key: oto signs in with an "
         "account's login and password, keeps the session cookie encrypted in the vault, "
         "and only reads (GET). The visitor mode is for a public site with no account: oto "
         "opens the entry page the card names, keeps the cookies it sets (encrypted in the "
         "vault) and calls with them.",
    # `when=` = the modes that make the field RELEVANT; `required` then applies
    # WITHIN those modes. The three fields without `when` apply whatever the mode.
    credential_fields=(
        CredentialField("base_url", "Base URL", secret=False, destination="url",
                        help="root of the API (e.g. https://api.acme.com). `http://` "
                             "is accepted. An INTERNAL address (loopback, "
                             "private network) is refused until it has been "
                             "declared as a named exception by the platform "
                             "operator — the refusal says how. A service behind an HTTP "
                             "authentication: `https://user:password@host`, sent beside "
                             "the key, never shown again; ignored in `basic` mode, "
                             "refused in `bearer` and `oauth2` modes"),
        # `mcp` (23/11/2026): the base URL is a remote MCP server (Streamable HTTP), its
        # tools reached by name (`connectors/api_mcp.py`) — never mounted in the catalogue.
        CredentialField("protocol", "Protocol", secret=False, required=False,
                        choices=("http", "mcp"),
                        help="`http` (default): a REST API, called by path or by saved "
                             "action. `mcp`: the base URL is an MCP server (Streamable "
                             "HTTP); agents list its tools (`api(op=\"mcp_tools\")`) and "
                             "call them (`api_act(op=\"call_mcp\")`), same auth"),
        CredentialField("auth_mode", "Auth mode", secret=False, destination="setting",
                        choices=AUTH_MODES,
                        help="what the API expects to authenticate you — it decides the "
                             "fields to fill in next"),
        # `in_meta` (17/10/2026): the display name is what every member's agent and
        # the roster show for this custom connector — read in clear from `meta`,
        # without decrypting the card. A card set before keeps it in the blob until
        # its next save (`preparer_pose` merges, then moves it); meanwhile the
        # account name stands in.
        # A NAME, not a key: "Acme Payroll" must not come back as "AcmePayroll".
        CredentialField("label", "Display name", secret=False, in_meta=True,
                        required=False, whitespace_significant=True,
                        help="e.g. \"Acme API\" — visible to your org only"),
        CredentialField("doc_path", "Doc route", secret=False,
                        required=False,
                        help="path relative to base_url that returns the API's "
                             "documentation (e.g. /openapi.json) — serves the `api_doc` tool, "
                             "when set. Same auth as the rest, no separate "
                             "public route"),
        CredentialField(CALLER_FIELD, "Tell the API which oto account calls", secret=False,
                        required=False, choices=("off", CALLER_ON),
                        help="`off` (default): nothing is sent. `on`: every call to the base "
                             "URL carries the caller's oto account id in the `X-Oto-Sub` "
                             "header, never an email address, so that the service can "
                             "trace its callers. The id is the one the caller's sign-in "
                             "server gives; a call made while viewing oto as someone else "
                             "is refused. Turn it on only for a service of yours: "
                             "a third-party API should not receive this id. It names the "
                             "account, it does not prove that a person was present, and it "
                             "is only worth trusting if the service also requires the "
                             "card's key"),
        CredentialField("token", "Token / API key", secret=True,
                        when=("bearer", "header", "query"),
                        help="value of the bearer, or of the key (header/query modes)"),
        CredentialField("header_name", "Header name", secret=False,
                        when=("header",), reserved=is_caller_header,
                        help="e.g. x-api-key (`X-Oto-Sub` is reserved)"),
        CredentialField("query_param", "Param name", secret=False,
                        when=("query",), help="e.g. api_key"),
        CredentialField("username", "Username", secret=False,
                        when=("basic", "session"),
                        help="identifier of the basic pair, or the account's login "
                             "(session mode)"),
        CredentialField("password", "Password", secret=True, when=("basic", "session"),
                        whitespace_significant=True,
                        help="password of the basic pair, or of the account (session "
                             "mode)"),
        # The session and visitor modes' steps, as ONE JSON object read strictly by oto-core
        # (`oto.tools.http.session.SessionConfig`: an unknown key raises, and the visitor
        # mode has its own closed set). Not a secret: paths, field names, hosts. Its
        # whitespace is kept — a constant may hold one.
        CredentialField("session", "Session steps", secret=False, destination="setting",
                        when=("session", "visitor"),
                        whitespace_significant=True,
                        help="JSON object describing the sign-in. `login`: {path, "
                             "user_field, password_field, constants} — a POST of a JSON "
                             "body to a path of the base URL. Optional `follow`: {field, "
                             "query} — GET the URL the login answer gives in `field`, then "
                             "follow its redirects (`max_redirects`, 5 by default). "
                             "`login_pages`: the paths that mean \"signed out\". Every "
                             "step stays on the base URL's host, a host listed in `hosts`, "
                             "or a host under `domain`. E.g. {\"login\": {\"path\": "
                             "\"/api/login\"}, \"follow\": {\"field\": \"auth_url\"}, "
                             "\"domain\": \"example.org\"}. Visitor mode (no account): "
                             "`login` is {path, method: \"GET\", query} — the entry page "
                             "whose answer sets the visitor's cookies, its redirects "
                             "followed; no `follow`, no login pages by default. E.g. "
                             "{\"login\": {\"path\": \"/api/session\", \"method\": "
                             "\"GET\"}}"),
        CredentialField("token_url", "Token URL", secret=False, destination="url",
                        when=("oauth2", "oauth2_user"),
                        help="token endpoint of the authorization server (client "
                             "credentials in `oauth2` mode; code exchange and renewal "
                             "in `oauth2_user` mode)"),
        CredentialField("client_id", "Client ID", secret=False,
                        when=("oauth2",), help="identifier of the client application"),
        CredentialField("client_secret", "Client secret", secret=True,
                        when=("oauth2",), help="secret of the client application"),
        CredentialField("scope", "Scope", secret=False,
                        when=("oauth2", "oauth2_user"), required=False,
                        help="scopes requested from the token server (space-separated; "
                             "`oauth2_user`: add `offline_access` if the server needs it "
                             "to issue a refresh token)"),
        # `oauth2_user`: the app's sign-in coordinates, common to every member and never
        # a secret — a PUBLIC client (PKCE S256, no client secret), registered at the
        # API's authorization server with oto's callback as redirect URI.
        CredentialField("authorize_url", "Authorization URL", secret=False,
                        destination="url",
                        when=("oauth2_user",),
                        help="authorization endpoint of the API's sign-in server "
                             "(`authorization_endpoint` of its "
                             "/.well-known/openid-configuration)"),
        CredentialField("oauth_client_id", "Client ID (public)", secret=False,
                        when=("oauth2_user",),
                        help="identifier of the public client (native / SPA type, PKCE, "
                             "no secret) registered for oto at the sign-in server, with "
                             "oto's callback as redirect URI"),
        CredentialField("resource", "Resource (audience)", secret=False,
                        when=("oauth2_user",), required=False,
                        help="resource indicator of the API at the sign-in server (RFC "
                             "8707), sent on authorization, exchange and renewal — e.g. "
                             "the API identifier a Logto or Auth0 server issues tokens for"),
        # The member's own grant, written by the Connect flow — never typed by anyone.
        CredentialField("refresh_token", "Refresh token", secret=True,
                        when=("oauth2_user",),
                        help="set by the Connect flow, never by hand"),
    ),
)

# Publisher: the connector is OURS, and there is no intermediary to name — oto
# holds the secret and calls DIRECTLY the API the org configured (no remote
# service). The host called is the `base_url` of each credential: it does not exist
# at the registry level, and nothing passes itself off as something else. DECLARED, not derived
# from a default: since 2026-09-02 there is none (`Connector.publisher_name`).
PUBLISHER = "Otomata"
# Its own shelf: what a person browses when their tool has no card of its own.
CATEGORY = "Custom & industry apps"
SANS_LOGO_DE_MARQUE = True

DESCRIPTION = (
    "Connect any tool that has an API key but no dedicated connector — a payroll, "
    "an ERP, an internal service: fill in the base URL, choose the authentication "
    "mode (bearer, header, query, basic, OAuth2, session, visitor or none) and paste the key in "
    "the form, where the vault encrypts it. The agent calls the API by path, or by name "
    "through the operations you describe or import from its OpenAPI document. A service "
    "with no API key is read in session mode: oto signs in with an account's login and "
    "password, keeps the session cookie encrypted in the vault, and only reads. A public "
    "site with no account is read in visitor mode: oto opens its entry page and calls with "
    "the cookies it sets."
)

# The arguments whose shape the remote API decides: the call log keeps their field names and sizes,
# never the values (`journal_valeurs.py`).
VALEURS_LIBRES = {
    "api_act": "args params body document headers variables",
    "api_get": "params",
    "api_post": "body params",
}
