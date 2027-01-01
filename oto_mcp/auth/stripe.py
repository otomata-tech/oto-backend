"""Stripe — "Connect with Stripe" (Stripe App OAuth), next to the pasted key.

**Why.** A pasted restricted key (`rk_…`) makes the customer tick read/write
permissions by hand in their dashboard, resource by resource, and they get them wrong
(`tools/stripe.py`, `_upstream_message`). With the instance's Stripe App, the app
declares its permissions once (its manifest) and the customer only clicks "Install".

**The two shapes live on the SAME vault row** (connector `stripe`, `secret_kind
fields`):

- pasted: the secret is the packed fields (`api_key`, `api_version`,
  `stripe_account`), `meta` carries nothing of ours — unchanged;
- OAuth (this module): the secret is `{"refresh_token": …}`, `meta.auth = "oauth"`
  with the connected account (`stripe_user_id`, `acct_…`), `livemode`, who installed
  (`installed_by`) and when. Pasting a key over it rewrites `meta` (the upsert
  replaces it), so the row goes back to the pasted shape without anything to clean.

Under OAuth `stripe_account` is IGNORED: the access token IS the connected account's;
sending `Stripe-Account` with it would ask for a Connect sub-account of THAT account.

**The app is the instance's** (docs.stripe.com/stripe-apps/api-authentication/oauth):
its `client_id` (`ca_…`, the app's OAuth client) at PLATFORM scope of
`connector_settings`, and the app developer account's **secret key** (or a restricted
key with Write on "Connect OAuth") as `client_secret` in the vault, encrypted
(`auth/app_instance`). Stripe authenticates the token endpoint with THAT key (HTTP
Basic), not with a client secret. Missing, "Connect" is not offered (`app_ready`) and a
start refuses `503 oauth_misconfigured` naming what is missing.

**Mode = the key's.** An instance runs ONE mode, read from its key (`key_mode`):
`sk_test_`/`rk_test_` = test (a preprod set up with the app's TEST `client_id` and the
External test link), anything else = live. The grant's `livemode` must match it — a
test install is refused on a live instance and vice versa — and the state carries the
mode of its start, so a key swapped during the consent is refused too.

**Renewal** (the `hubspot`/`jefacture` pattern). Access tokens live 1 h; refresh tokens
1 year and ROTATE on every use (the previous one dies at once). Renewal therefore runs
under a lock on the ROW (a PG advisory lock: across processes AND instances), re-reads
the row once the lock is held, reuses a token a concurrent caller just got, and writes
the new refresh token in the SAME transaction. Stripe's answer is applied only to the row
it was asked for: re-read `FOR UPDATE` on the lock's connection before a write or a mark,
and a row that changed keeps its own state. The key's mode is compared to the row's before
the call, the answer's mode and account after it. A refusal of OUR key (`invalid_client`)
marks nothing — the customer is not at fault.
"""
from __future__ import annotations

import hashlib
import json
import logging
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Iterator, Optional
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import requests

from .. import credentials_store, egress, egress_transport
from ..connectors import flow as connector_flow
from . import flow as oauth_flow
from .app_instance import commande

logger = logging.getLogger("oto_mcp.auth.stripe")

CONNECTOR = "stripe"
AUTH_OAUTH = "oauth"   # `meta.auth` of a row this module wrote
AUD = "stripe"
CALLBACK_PATH = "/api/stripe/oauth/callback"

AUTHORIZE_URL = "https://marketplace.stripe.com/oauth/v2/authorize"
TOKEN_URL = "https://api.stripe.com/v1/oauth/token"
_TIMEOUT = 20
#: Stripe's token answer carries no `expires_in`: access tokens live one hour (docs).
ACCESS_TTL_S = 3600

#: `client_id` is public, `client_secret` (the app developer account's secret key, live
#: or test: it sets the instance's mode, `key_mode`) is a vault secret.
_SETTINGS = ("client_id", "client_secret")
#: Optional, public: the install link to use instead of `AUTHORIZE_URL` — the public
#: link only works once the app is PUBLISHED; before that, the "External test" link of
#: the app's dashboard page goes here. Only `_AUTHORIZE_HOST` over https is accepted.
_AUTHORIZE_OVERRIDE = "authorize_url"
_AUTHORIZE_HOST = "marketplace.stripe.com"


class StripeOAuthError(RuntimeError):
    """The flow or a renewal failed for a reason that is not the customer's grant."""


class StripeReauthRequired(StripeOAuthError):
    """The customer's authorization is dead (app uninstalled, revoked): reconnect."""


# --- the application's coordinates -------------------------------------------

def _settings() -> dict:
    """COLD read: start of a flow, return of a consent, a renewal (once an hour per
    row) — never per tool call."""
    from . import app_instance

    return app_instance.reglages(CONNECTOR, _SETTINGS)


def missing_settings() -> list[str]:
    from . import app_instance

    return app_instance.manquantes(CONNECTOR, _SETTINGS)


def app() -> tuple[str, str]:
    """`(client_id, secret_key)` of the instance's Stripe App, or a refusal that NAMES
    what is missing and who sets it."""
    poses = _settings()
    missing = [k for k in _SETTINGS if not poses.get(k)]
    if missing:
        raise StripeOAuthError(
            f"The Stripe app is not configured on this instance: missing "
            f"{', '.join(missing)}. Nothing to do on your account — the instance "
            f"operator sets them with {commande(CONNECTOR, '<client_id|client_secret>')}. "
            "Meanwhile, a restricted key pasted on the connector card works.")
    return poses["client_id"], poses["client_secret"]


_TEST_PREFIXES = ("sk_test_", "rk_test_")


def key_mode(secret_key: str) -> str:
    """`"test"` for a test-mode key (`sk_test_…`/`rk_test_…`), else `"live"`."""
    return "test" if (secret_key or "").strip().startswith(_TEST_PREFIXES) else "live"


def app_ready_scopes(sub: str) -> list[str]:
    """The levels "Connect with Stripe" is offered on: all, once the app is set."""
    del sub
    try:
        if missing_settings():  # presence only: nothing decrypted to draw a card
            return []
    except Exception as e:  # noqa: BLE001 — a settings outage must not break /api/me
        logger.warning("stripe: app settings unreadable (%s)", type(e).__name__)
        return []
    return ["member", "org", "group"]


def app_ready(sub: str) -> bool:
    return bool(app_ready_scopes(sub))


# --- the signed state --------------------------------------------------------

def make_state(sub: str, org_id: int, scope: str, group_id: Optional[int] = None,
               return_app: str = "", mode: str = "live") -> str:
    """Bound to the `stripe` audience and single-use (`jti`): the return WRITES a
    credential, a replayed state must not write it twice. `mode` = the link type
    (Stripe asks for it in the state: the code is exchanged with that mode's key)."""
    payload = {"sub": sub, "org": org_id, "scope": scope, "app": return_app,
               "mode": mode, "jti": oauth_flow.new_jti()}
    if group_id is not None:
        payload["group"] = group_id
    return oauth_flow.sign_state(AUD, payload)


def read_state(state: Optional[str]) -> Optional[dict]:
    data = oauth_flow.read_state(AUD, state)
    if not data:
        return None
    if (not isinstance(data.get("sub"), str) or not isinstance(data.get("org"), int)
            or data.get("scope") not in ("member", "org", "group")
            or not isinstance(data.get("jti"), str) or not data["jti"]
            or data.get("mode") not in ("live", "test")):
        return None
    if data["scope"] == "group" and not isinstance(data.get("group"), int):
        return None
    if not isinstance(data.get("app"), str):
        data["app"] = ""
    return data


def can_write(sub: str, org_id: int, scope: str, group_id: Optional[int]) -> bool:
    """The right to write at `scope` — checked at start AND again on return (the state
    lives 10 min, a role can be lost in between: ADR 0038)."""
    from .. import roles
    if scope == "org":
        return roles.is_org_admin(sub, org_id)
    if scope == "group":
        return group_id is not None and roles.can_admin_group(sub, group_id)
    return True


# --- flow start --------------------------------------------------------------

def authorize_url() -> str:
    """The install link: the operator's override (`authorize_url`, e.g. the External
    test link before publication) when it is a plain https URL on `_AUTHORIZE_HOST`,
    else the public one."""
    from . import app_instance

    override = (app_instance.reglages(CONNECTOR, (_AUTHORIZE_OVERRIDE,))
                .get(_AUTHORIZE_OVERRIDE) or "").strip()
    if not override:
        return AUTHORIZE_URL
    if not _is_install_link(override):
        raise StripeOAuthError(
            "The instance's Stripe `authorize_url` setting is not an install link on "
            f"https://{_AUTHORIZE_HOST}/: the operator must fix or clear it.")
    return override


def _is_install_link(url: str) -> bool:
    """An https URL whose authority is exactly `_AUTHORIZE_HOST`, in printable ASCII
    without space or backslash (checked first: `urlsplit` drops tabs and newlines)."""
    if not (url.isascii() and url.isprintable()) or " " in url or "\\" in url:
        return False
    try:
        parts = urlsplit(url)
    except ValueError:
        return False
    return parts.scheme == "https" and parts.netloc == _AUTHORIZE_HOST


def build_auth_url(sub: str, scope: str = "member", return_app: str = "") -> str:
    """Stripe's install link. Raises `ValueError` (bad scope), `PermissionError` (not
    admin of the level) or `StripeOAuthError` (app not configured, no org)."""
    from .. import access

    if scope not in ("member", "org", "group"):
        raise ValueError(f"invalid scope: {scope!r} (expected 'member', 'org' or 'group')")
    org_id = access.current_org(sub)
    if org_id is None:
        raise StripeOAuthError("No org in context — cannot scope the Stripe connection. "
                               "Sign in again and retry.")
    group_id = access.current_group(sub) if scope == "group" else None
    if scope == "group" and group_id is None:
        raise StripeOAuthError("No active team — select one to connect Stripe for your "
                               "team.")
    if not can_write(sub, org_id, scope, group_id):
        who = "an org admin" if scope == "org" else "a team lead"
        raise PermissionError(
            f"Only {who} can connect Stripe on behalf of the whole "
            f"{'org' if scope == 'org' else 'team'}.")
    client_id, secret_key = app()
    params = {
        "client_id": client_id,
        "redirect_uri": oauth_flow.redirect_uri(CALLBACK_PATH),
        "state": make_state(sub, org_id, scope, group_id,
                            oauth_flow.resolve_return_app(return_app),
                            key_mode(secret_key)),
    }
    return _with_params(authorize_url(), params)


def _with_params(base: str, params: dict) -> str:
    """`base` (e.g. the External test link `…/oauth/v2/chnlink_…/authorize?client_id=…
    &redirect_uri=…`) with OUR `params`: its path and other parameters kept, any
    `client_id` / `redirect_uri` / `state` already in it replaced."""
    parts = urlsplit(base)
    kept = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True)
            if k not in params]
    return urlunsplit(parts._replace(query=urlencode(kept + list(params.items())),
                                     fragment=""))


def _start_flow(ctx, values: dict) -> "connector_flow.FlowStart":
    from ..capabilities._types import AuthzDenied

    values = values or {}
    scope = values.get("scope") or "member"
    try:
        url = build_auth_url(ctx.sub, scope, values.get("app") or "")
    except ValueError as e:
        raise AuthzDenied(400, "invalid_scope_param", str(e))
    except PermissionError as e:
        raise AuthzDenied(403, "org_admin_required", str(e))
    except StripeOAuthError as e:
        raise AuthzDenied(503, "oauth_misconfigured", str(e))
    return connector_flow.FlowStart(auth_url=url, details={"scope": scope})


connector_flow.declare(
    CONNECTOR,
    start=_start_flow,
    label="Connect with Stripe",
    callback_path=CALLBACK_PATH,
    app_ready=app_ready,
    app_ready_scopes=app_ready_scopes,
)


# --- the token endpoint ------------------------------------------------------

def _post(data: dict, secret_key: str, *, titulaire: tuple) -> requests.Response:
    """Form-encoded body, the instance's secret key as HTTP Basic user (Stripe's own
    scheme) — never in a URL or a log line. Goes out through the egress guard, on
    behalf of `titulaire`, the holder of the vault row."""
    with egress_transport.session(connector=CONNECTOR, field="token_url",
                                  titulaire=titulaire) as s:
        return s.post(TOKEN_URL, data=data, auth=(secret_key, ""), timeout=_TIMEOUT)


def _error_of(body: dict, status: int) -> str:
    """Stripe's error code, whatever its shape: OAuth's flat `{"error": "invalid_grant"}`
    or the API's `{"error": {"type", "code", "message"}}` — never a dict in a message."""
    err = body.get("error")
    if isinstance(err, dict):
        err = err.get("code") or err.get("type")
    return str(err) if err else f"HTTP {status}"


def _body(r: requests.Response) -> dict:
    try:
        body = r.json()
    except ValueError:
        return {}
    return body if isinstance(body, dict) else {}


def exchange_code(code: str, mode: Optional[str] = None, *, titulaire: tuple) -> dict:
    """The code (5 min, single use) → `{access_token, refresh_token, stripe_user_id,
    livemode, scope}`. A refusal by Stripe stays `OAuthExchangeRefused`: the callback
    tells it apart from a fault of ours. `mode` (the state's): the instance's key must
    still be of that mode, else nothing is exchanged."""
    _, secret_key = app()
    if mode is not None and key_mode(secret_key) != mode:
        raise StripeOAuthError(
            f"The instance's Stripe key changed mode during the connection (started in "
            f"{mode} mode): nothing was saved, restart the connection.")
    r = _post({"grant_type": "authorization_code", "code": code}, secret_key,
              titulaire=titulaire)
    body = _body(r)
    if r.status_code >= 400 or "error" in body or not body.get("access_token"):
        desc = body.get("error_description")
        detail = _error_of(body, r.status_code) + (f": {desc}" if isinstance(desc, str)
                                                   and desc else "")
        raise oauth_flow.OAuthExchangeRefused(
            f"Stripe refused the authorization code ({detail}).")
    return body


def refresh(refresh_token: str, meta: dict, *, titulaire: tuple) -> dict:
    """`refresh_token` → a new `{access_token, refresh_token, …}`; the old refresh
    token is dead from now on. A dead grant raises `StripeReauthRequired`; a refusal of
    OUR key raises `StripeOAuthError` and marks nothing (`grant_is_dead`).

    `meta` (the row's): the instance's key must be of its `livemode`, else nothing is
    sent; the answer must be for its `livemode` and `stripe_user_id`, a missing field
    counting as a difference (Stripe documents both on a renewal)."""
    _, secret_key = app()
    livemode, account = meta.get("livemode"), meta.get("stripe_user_id")
    mode = key_mode(secret_key)
    if not isinstance(livemode, bool) or livemode != (mode == "live"):
        raise StripeOAuthError(
            f"This Stripe connection was not made in {mode} mode, the mode this "
            "instance's Stripe app now runs in: nothing was sent to Stripe. Reconnect "
            "Stripe from the connector card, or ask the instance operator to restore "
            "the app's key.")
    r = _post({"grant_type": "refresh_token", "refresh_token": refresh_token}, secret_key,
              titulaire=titulaire)
    body = _body(r)
    if r.status_code < 400 and body.get("access_token") and body.get("refresh_token"):
        if not account or body.get("livemode") is not livemode \
                or body.get("stripe_user_id") != account:
            raise StripeOAuthError(
                "Stripe's renewal does not match this connection (another account or "
                "mode, or neither stated): nothing was saved. Reconnect Stripe from the "
                "connector card.")
        return body
    if oauth_flow.grant_is_dead(r.status_code, json.dumps(body) if body else ""):
        raise StripeReauthRequired(
            "Stripe no longer accepts this connection (the app was uninstalled from the "
            "Stripe account, or the authorization was revoked). Reconnect Stripe from "
            "the connector card. Nothing was done.")
    raise StripeOAuthError(
        f"Stripe refused to renew the connection's token (HTTP {r.status_code}, "
        f"{_error_of(body, r.status_code)}). This is usually the instance's "
        "Stripe app configuration, not your account.")


# --- the vault ---------------------------------------------------------------

def pack(refresh_token: str) -> str:
    """The secret of an OAuth row (a `fields` connector stores a JSON object)."""
    return json.dumps({"refresh_token": refresh_token})


def refresh_token_of(secret: str) -> str:
    try:
        rt = json.loads(secret or "").get("refresh_token")
    except (ValueError, AttributeError):
        rt = None
    if not rt:
        raise StripeOAuthError("This Stripe connection is not a signed-in one any more "
                               "(replaced by a pasted key): retry the call.")
    return rt


def is_oauth(meta_or_config: Optional[dict]) -> bool:
    return (meta_or_config or {}).get("auth") == AUTH_OAUTH


def _iso_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def persist(sub: str, org_id: int, scope: str, group_id: Optional[int],
            tokens: dict, mode: str = "live") -> dict:
    """Writes the grant at the requested level, if its `livemode` matches the
    instance's `mode`. Returns what a log may say — never a token."""
    refresh_tok = tokens.get("refresh_token")
    account = tokens.get("stripe_user_id")
    if not refresh_tok or not account:
        raise StripeOAuthError("Stripe did not return a refresh token and an account: "
                               "nothing was saved, restart the connection.")
    livemode = tokens.get("livemode")
    if not isinstance(livemode, bool) or livemode != (mode == "live"):
        got = ("a TEST-mode" if livemode is False else "a LIVE-mode" if livemode is True
               else "an install of unknown mode")
        raise StripeOAuthError(
            f"Stripe connected {got} install, but this instance's Stripe app runs in "
            f"{mode} mode — nothing was saved.")
    meta = {"auth": AUTH_OAUTH, "stripe_user_id": account, "livemode": livemode,
            "scope": tokens.get("scope") or "", "installed_by": sub,
            "connected_at": _iso_now()}
    entity_type, entity_id = credentials_store.entity_for_scope(
        scope, org_id, sub, group_id)
    row = (entity_type, entity_id, "")
    with _verrou_ligne(row) as conn:
        credentials_store.set_credential(entity_type, entity_id, CONNECTOR,
                                         pack(refresh_tok), set_by=sub, meta=meta,
                                         conn=conn)
    if tokens.get("access_token"):
        _keep(row, refresh_tok, tokens["access_token"])
    return {"stripe_user_id": account, "scope": scope}


# --- the access token the tools use -----------------------------------------

# {opaque key: (access_token, epoch expiry)} — never in the database.
_TOKENS: dict[str, tuple[str, float]] = {}
_LOCK = threading.Lock()


def _key(row: tuple, refresh_token: str) -> str:
    """The row and its refresh token, hashed — a rotation or reconnection changes it."""
    return hashlib.sha256("|".join((*row, refresh_token)).encode()).hexdigest()


def _keep(row: tuple, refresh_token: str, access_token: str) -> None:
    with _LOCK:
        _TOKENS[_key(row, refresh_token)] = (access_token, time.time() + ACCESS_TTL_S)


def _cached(row: tuple, refresh_token: str) -> Optional[str]:
    with _LOCK:
        cached = _TOKENS.get(_key(row, refresh_token))
    return cached[0] if cached and cached[1] > time.time() + 60 else None


def forget(access_token: str) -> None:
    """Drops a cached access token Stripe just refused (401): the next call renews."""
    with _LOCK:
        for k, (tok, _) in list(_TOKENS.items()):
            if tok == access_token:
                _TOKENS.pop(k, None)


@contextmanager
def _verrou_ligne(row: tuple) -> Iterator[object]:
    """A transaction holding the renewal lock of ONE vault row (PG advisory lock).
    Yields the connection: the rotation is written under the lock."""
    from ..db import _connect
    from . import ligne_relue

    with ligne_relue.un_a_la_fois("Stripe", row), _connect() as conn:
        conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))",
                     ("stripe-refresh|" + "|".join(row),))
        yield conn


_CHANGED = ("This Stripe connection changed during the call (removed, or replaced by a "
            "pasted key or a new sign-in): nothing was done. Retry the call; if Stripe is "
            "no longer connected, connect it again from the connector card.")


def _read_row(row: tuple) -> dict:
    """The row as it is NOW. Gone, or no longer an OAuth row (a key pasted over it):
    the call is refused, never served with the token it started with."""
    entity_type, entity_id, account = row
    current = credentials_store.get_credential_with_meta(
        entity_type, entity_id, CONNECTOR, account=account)
    if not current or not is_oauth(current.get("meta")):
        raise StripeOAuthError(_CHANGED)
    return current


def _renew(row: tuple, resolu: str, *, depart: Optional[dict] = None,
           retry: bool = False) -> str:
    """Under the row's lock: re-read, reuse a token a concurrent caller just got,
    otherwise renew and write the rotated refresh token in the same transaction. The
    answer is written, cached, returned or marked only if the row, re-read `FOR UPDATE`,
    still holds the secret that was sent."""
    from ..connectors import health as connector_health
    from . import ligne_relue

    dead: Optional[StripeReauthRequired] = None
    if depart is None:  # the call's account, read before any wait
        depart = ligne_relue.meta_au_depart(_read_row(row), pack(resolu))
    with _verrou_ligne(row) as conn:
        sent = _read_row(row)
        if (hit := _cached(row, resolu)):
            return hit  # renewed by the call we waited for
        if not ligne_relue.est_le_compte(depart, pack(resolu), sent, "stripe_user_id"):
            raise StripeOAuthError(_CHANGED)
        refresh_token = refresh_token_of(sent["secret"])
        if (hit := _cached(row, refresh_token)):
            return hit  # renewed while we waited for the lock
        try:
            grant = refresh(refresh_token, sent.get("meta") or {},
                            titulaire=egress.titulaire_de(row[0], row[1]))
        except StripeReauthRequired as e:
            dead = e
        now = credentials_store.get_credential_for_update(
            conn, row[0], row[1], CONNECTOR, account=row[2])
        signed_in = bool(now) and is_oauth(now["meta"])
        same = signed_in and now["secret"] == sent["secret"]
        if dead is None:
            if not same:
                raise StripeOAuthError(_CHANGED)
            new_refresh = grant["refresh_token"]
            if new_refresh != refresh_token:
                credentials_store.remplacer_secret(
                    conn, row[0], row[1], CONNECTOR, row[2], attendu=sent["secret"],
                    nouveau=pack(new_refresh))
            _keep(row, new_refresh, grant["access_token"])
            ligne_relue.suivre_la_rotation(_TOKENS, _LOCK, _key(row, resolu),
                                           _key(row, new_refresh))
            return grant["access_token"]
        if same:
            connector_health.mark_rejected(row[0], row[1], CONNECTOR, row[2], str(dead),
                                           verdict=connector_health.UNAUTHORIZED,
                                           conn=conn)
    # Raised once the transaction is committed: the mark stays.
    if same:
        raise dead
    if retry or not signed_in:
        raise StripeOAuthError(_CHANGED) from dead
    # reconnected meanwhile
    return _renew(row, resolu, depart=sent.get("meta") or {}, retry=True)


def access_token_for_row(row: tuple, secret: str) -> str:
    """A valid access token for the OAuth row `row` (whose stored secret is `secret`),
    renewed under the row's lock when it expires within a minute."""
    row = tuple(str(x or "") for x in row)
    refresh_token = refresh_token_of(secret)
    return _cached(row, refresh_token) or _renew(row, refresh_token)


def access_token_for(rc) -> str:
    """Same, from a resolved credential (`access.resolve_credential`)."""
    return access_token_for_row((rc.entity_type, rc.entity_id, rc.account), rc.secret)


# --- the return: the callback hands over, the front completes (`auth/flow.py`) ------

def _return_state(state: Optional[str]) -> Optional[oauth_flow.ReturnState]:
    d = read_state(state)
    if d is None:
        return None
    return oauth_flow.ReturnState(d["sub"], d["org"],
                                  oauth_flow.resolve_return_app(d["app"]), CONNECTOR,
                                  d["jti"], d)


def _finish_return(d: dict, code: str) -> dict:
    """RE-GUARD of the right to write at this level, then the exchange and the vault.
    The `code` and the tokens never enter a log line."""
    sub, org_id, scope, group_id = d["sub"], d["org"], d["scope"], d.get("group")
    if not can_write(sub, org_id, scope, group_id):
        oauth_flow.not_allowed("You no longer have the right to connect Stripe at this "
                               "level.")
    mode = d.get("mode") or "live"
    titulaire = egress.titulaire_de(
        *credentials_store.entity_for_scope(scope, org_id, sub, group_id))
    tokens = exchange_code(code, mode, titulaire=titulaire)
    result = persist(sub, org_id, scope, group_id, tokens, mode)
    logger.info("stripe: account connected (scope=%s, org=%s)", scope, org_id)
    return {"account": None, "scope": result["scope"]}


RETURN = oauth_flow.OAuthReturn(
    audience=AUD, callback_path=CALLBACK_PATH, label="Stripe", default_card=CONNECTOR,
    read=_return_state, finish=_finish_return, cards=lambda: (CONNECTOR,))
oauth_flow.declare_return(RETURN)
