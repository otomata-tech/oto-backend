"""Sellsy — "Connect Sellsy" (OAuth 2 authorization code + PKCE), with the INSTANCE's app.

**Why.** Sellsy validates partner integrations on a *public* OAuth client: the customer
signs in on Sellsy's page (SSO included) and consents, and Sellsy can suspend or
reactivate the integration for all its customers in one place. The former way in —
each customer creating a *personal* API access, ticking every scope, pasting a client
id and secret — stays as the alternative form, for connections made before.

**Protocol** (`oto.tools.sellsy.auth`, oto-core, imported at call time): authorize at
`login.sellsy.com/oauth2/authorization` with PKCE S256 (REQUIRED by Sellsy), exchange and
refresh on `login.sellsy.com/oauth2/access-tokens` with a JSON body. Access token 24 h,
refresh token 60 days, and each refresh ROTATES the refresh token. No `scope` in the
authorization URL: Sellsy grants the scopes ticked on the app itself.

**The app** is the instance operator's, set once (the `hubspot` / `meta_ads` pattern,
`auth/app_instance`): `client_id` at the PLATFORM scope of `connector_settings`,
`client_secret` in the vault, both set over REST (`auth/app_instance.commande`).
Its redirect URI is `<public base>/api/sellsy/oauth/callback`, registered byte for byte
on the Sellsy app (one per instance: prod and preprod each).

**The two shapes live on the SAME vault row** (connector `sellsy`, `secret_kind fields`):

- pasted personal access: `{"client_id", "client_secret"}`, `meta` carries nothing of ours;
- OAuth (this module): `{"refresh_token"}`, `meta.auth = "oauth"`, with the app's
  `client_id` it was granted under, who connected, and when. Pasting a personal access
  over it rewrites `meta`, so the row goes back to the pasted shape.

**Renewal is safe under concurrency** (the `hubspot` / `ubersuggest` pattern): under a PG
advisory lock on the ROW (across processes and instances), the row is re-read and a token
a concurrent caller just got is reused. Sellsy's answer is written, cached or marked only
on the row that was read (`auth/ligne_relue.py`); a dead grant marks it "to reconnect" —
never purged. Never refreshed in the callback.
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

from .. import credentials_store
from ..connectors import flow as connector_flow
from . import flow as oauth_flow
from . import pkce
from .app_instance import commande

logger = logging.getLogger(__name__)

CONNECTOR = "sellsy"
AUTH_OAUTH = "oauth"   # `meta.auth` of a row this module wrote

AUD = "sellsy"
CALLBACK_PATH = "/api/sellsy/oauth/callback"

_LEVELS = ("member", "org", "group")


class SellsyOAuthError(RuntimeError):
    """Acquisition or renewal failure — message WITHOUT secrets (incident #284)."""


class SellsyReauthRequired(SellsyOAuthError):
    """Sellsy no longer accepts this connection's refresh token: reconnect."""


def _coeur():
    """oto-core's `oto.tools.sellsy.auth`, imported AT CALL TIME: the connector stays
    mounted (and refuses, saying so) when the pinned tag predates the consent flow."""
    import importlib

    try:
        return importlib.import_module("oto.tools.sellsy.auth")
    except ImportError as e:
        raise SellsyOAuthError(
            "Connecting Sellsy by sign-in is not installed on this instance: the pinned "
            "oto-core does not ship it yet. This is an instance configuration issue, not "
            f"your account — tell the operator. Detail: {e}") from e


# --- the app (client_id / client_secret) -------------------------------------

_SETTINGS = ("client_id", "client_secret")
def _settings() -> dict:
    """COLD read: start of a flow, return of a consent, a renewal (once a day per row)."""
    from . import app_instance

    return app_instance.reglages(CONNECTOR, _SETTINGS)


def app() -> tuple[str, str]:
    """`(client_id, client_secret)` of the instance's Sellsy app, or a refusal that NAMES
    what is missing and who sets it."""
    poses = _settings()
    missing = [k for k in _SETTINGS if not poses.get(k)]
    if missing:
        raise SellsyOAuthError(
            f"The Sellsy app is not configured on this instance: missing "
            f"{', '.join(missing)}. Nothing to do on your account — the instance operator "
            f"sets them with {commande(CONNECTOR, '<client_id|client_secret>')}. Meanwhile, a "
            "Sellsy personal API access pasted on "
            "the connector card works.")
    return poses["client_id"], poses["client_secret"]


def app_ready_scopes(sub: str) -> list[str]:
    """The levels the card offers "Connect" on: all three once the app is set (one app
    serves them all). Presence only: nothing is decrypted to draw a card."""
    del sub
    from . import app_instance

    try:
        manque = app_instance.manquantes(CONNECTOR, _SETTINGS)
    except Exception as e:  # noqa: BLE001 — a settings outage must not break /api/me
        logger.warning("sellsy: app settings unreadable (%s)", type(e).__name__)
        return []
    return [] if manque else list(_LEVELS)


def app_ready(sub: str) -> bool:
    return bool(app_ready_scopes(sub))


# --- the signed state --------------------------------------------------------

def make_state(sub: str, org_id: int, scope: str, verifier: str,
               group_id: Optional[int] = None, return_app: str = "") -> str:
    """Bound to the `sellsy` audience, single-use (`jti`), and carrying the PKCE
    verifier SEALED (`vs`, bound to the `jti`): only this server reads it back."""
    payload = {"sub": sub, "org": org_id, "scope": scope, "app": return_app,
               "jti": oauth_flow.new_jti()}
    payload["vs"] = oauth_flow.seal_code(AUD, payload["jti"], {"v": verifier})
    if group_id is not None:
        payload["group"] = group_id
    return oauth_flow.sign_state(AUD, payload)


def read_state(state: Optional[str]) -> Optional[dict]:
    """The payload if valid, unexpired, issued FOR this flow and complete — else None."""
    data = oauth_flow.read_state(AUD, state)
    if not data:
        return None
    if (not isinstance(data.get("sub"), str) or not isinstance(data.get("org"), int)
            or data.get("scope") not in _LEVELS
            or not isinstance(data.get("vs"), str) or not data["vs"]
            or not isinstance(data.get("jti"), str) or not data["jti"]):
        return None
    if data["scope"] == "group" and not isinstance(data.get("group"), int):
        return None
    scelle = oauth_flow.unseal_code(AUD, data["jti"], data.pop("vs"))
    if not scelle or not isinstance(scelle.get("v"), str) or not scelle["v"]:
        return None
    data["v"] = scelle["v"]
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


def still_allowed(parsed: dict) -> bool:
    """Re-read ON RETURN: still a member of the org, still allowed to write at the
    level, connector still open there."""
    from .. import roles
    from ..connectors import activation

    if not roles.is_org_member(parsed["sub"], parsed["org"]):
        return False
    if not can_write(parsed["sub"], parsed["org"], parsed["scope"], parsed.get("group")):
        return False
    return activation.cran_qui_coupe(CONNECTOR, parsed["org"], parsed.get("group")) is None


#: Said at removal of a signed-in connection: nothing revokes the grant at Sellsy.
AVIS_DE_RETRAIT = (
    "The connection is removed here, but the authorization stays at Sellsy: an "
    "administrator of the Sellsy account can remove the integration there, among the "
    "account's connected applications.")


# --- flow start --------------------------------------------------------------

def build_auth_url(sub: str, scope: str = "member", return_app: str = "") -> str:
    """Sellsy's sign-in URL. Raises `ValueError` (bad scope), `PermissionError` (not
    admin of the requested level) or `SellsyOAuthError` (app not configured)."""
    from .. import access

    if scope not in _LEVELS:
        raise ValueError(f"invalid scope: {scope!r} (expected 'member', 'org' or 'group')")
    org_id = access.current_org(sub)
    if org_id is None:
        raise SellsyOAuthError(
            "No org in context — cannot scope the Sellsy connection. Sign in again "
            "and retry.")
    group_id = access.current_group(sub) if scope == "group" else None
    if scope == "group" and group_id is None:
        raise SellsyOAuthError("No active team — select one to connect Sellsy for your team.")
    if not can_write(sub, org_id, scope, group_id):
        who = "an org admin" if scope == "org" else "a team lead"
        raise PermissionError(
            f"Only {who} can connect Sellsy on behalf of the whole "
            f"{'org' if scope == 'org' else 'team'}.")
    client_id, _ = app()
    verifier, challenge = pkce.pkce_pair()
    state = make_state(sub, org_id, scope, verifier, group_id,
                       oauth_flow.resolve_return_app(return_app))
    return _coeur().authorize_url(client_id, _redirect(), state, challenge)


def _redirect() -> str:
    return oauth_flow.redirect_uri(CALLBACK_PATH)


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
    except SellsyOAuthError as e:
        raise AuthzDenied(503, "oauth_misconfigured", str(e))
    return connector_flow.FlowStart(auth_url=url, details={"scope": scope})


connector_flow.declare(
    CONNECTOR,
    start=_start_flow,
    label="Connect Sellsy",
    callback_path=CALLBACK_PATH,
    app_ready=app_ready,
    app_ready_scopes=app_ready_scopes,
)


# --- the vault ---------------------------------------------------------------

def _iso_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def pack(refresh_token: str) -> str:
    """The stored secret of an OAuth row: the `fields` pack, one key."""
    return json.dumps({"refresh_token": refresh_token})


def is_oauth(meta_or_config: Optional[dict]) -> bool:
    return (meta_or_config or {}).get("auth") == AUTH_OAUTH


def persist(sub: str, org_id: int, scope: str, group_id: Optional[int], grant,
            client_id: str) -> dict:
    """Writes the row at the requested level, under the row's renewal lock (a renewal
    running on the previous connection cannot write its rotation over this one), and
    seeds the cache with the access token the exchange already gave."""
    if not grant.refresh_token:
        raise SellsyOAuthError("Sellsy did not return a refresh token: nothing was saved, "
                               "restart the connection.")
    entity_type, entity_id = credentials_store.entity_for_scope(scope, org_id, sub, group_id)
    row = (entity_type, entity_id, "")
    meta = {"auth": AUTH_OAUTH, "client_id": client_id, "installed_by": sub,
            "connected_at": _iso_now()}
    if grant.scope:
        meta["scopes"] = grant.scope
    with _verrou_ligne(row) as conn:
        credentials_store.set_credential(entity_type, entity_id, CONNECTOR,
                                         pack(grant.refresh_token), set_by=sub, meta=meta,
                                         conn=conn)
    _keep(row, grant.refresh_token, grant.access_token, int(grant.expires_in))
    return {"scope": scope}


# --- the access token the tools use -------------------------------------------

_TOKENS: dict[str, tuple[str, float]] = {}
_LOCK = threading.Lock()


def _key(row: tuple, refresh_token: str) -> str:
    """The row and its refresh token, hashed — a reconnection changes the key."""
    return hashlib.sha256("|".join((*row, refresh_token)).encode()).hexdigest()


def _keep(row: tuple, refresh_token: str, access_token: str, expires_in: int) -> None:
    with _LOCK:
        _TOKENS[_key(row, refresh_token)] = (access_token, time.time() + expires_in)


def _cached(row: tuple, refresh_token: str) -> Optional[str]:
    with _LOCK:
        cached = _TOKENS.get(_key(row, refresh_token))
    return cached[0] if cached and cached[1] > time.time() + 60 else None


def forget(access_token: str) -> None:
    """Drops a cached access token Sellsy refused (401): the next read renews."""
    with _LOCK:
        for k in [k for k, (tok, _) in _TOKENS.items() if tok == access_token]:
            del _TOKENS[k]


@contextmanager
def _verrou_ligne(row: tuple) -> Iterator[object]:
    """A transaction holding the renewal lock of ONE vault row (PG advisory lock)."""
    from ..db import _connect
    from . import ligne_relue

    with ligne_relue.un_a_la_fois("Sellsy", row), _connect() as conn:
        conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))",
                     ("sellsy-refresh|" + "|".join(row),))
        yield conn


def refresh_token_of(secret: str) -> str:
    try:
        rt = json.loads(secret or "").get("refresh_token")
    except (ValueError, AttributeError):
        rt = None
    if not rt:
        raise SellsyOAuthError("This Sellsy connection holds no refresh token: reconnect "
                               "Sellsy from the connector card.")
    return rt


def _read_row(row: tuple) -> dict:
    """The row as it is NOW — re-read under the lock. Gone, or no longer an OAuth row
    (a personal access pasted over it meanwhile): the call is refused, never served
    with the token it started with."""
    entity_type, entity_id, account = row
    current = credentials_store.get_credential_with_meta(
        entity_type, entity_id, CONNECTOR, account=account)
    if not current or not is_oauth(current.get("meta")):
        raise SellsyOAuthError(
            "This Sellsy connection changed during the call (removed, or replaced by a "
            "pasted access): retry the call.")
    return current


def _renew(row: tuple, resolu: str, *, depart: Optional[dict] = None,
           retry: bool = False) -> str:
    """Under the row's lock: re-read, reuse a token a concurrent caller just got,
    otherwise renew with the instance's app. Sellsy's answer is written or marked only if
    the row still holds the secret that was sent. The connection is identified by
    `connected_at`: a rotation keeps it, a reconnection changes it, and the call is then
    refused rather than served on another connection."""
    from ..connectors import health as connector_health
    from . import ligne_relue

    coeur = _coeur()
    dead: Optional[SellsyReauthRequired] = None
    if depart is None:  # the call's connection, read before any wait
        depart = ligne_relue.meta_au_depart(_read_row(row), pack(resolu))
    with _verrou_ligne(row) as conn:
        current = _read_row(row)
        if (hit := _cached(row, resolu)):
            return hit  # renewed by the call we waited for
        if not ligne_relue.est_le_compte(depart, pack(resolu), current, "connected_at"):
            raise SellsyOAuthError(ligne_relue.changee("Sellsy"))
        sent = current["secret"]
        refresh_token = refresh_token_of(sent)
        if (hit := _cached(row, refresh_token)):
            return hit  # renewed while we waited for the lock
        meta = current.get("meta") or {}
        client_id, client_secret = app()
        if meta.get("client_id") and meta["client_id"] != client_id:
            dead = SellsyReauthRequired(
                "This Sellsy connection was granted to another Sellsy app than the one "
                "this instance now uses: reconnect Sellsy from the connector card.")
        else:
            try:
                grant = coeur.refresh(client_id, client_secret, refresh_token)
            except coeur.SellsyGrantExpired as e:
                dead = SellsyReauthRequired(
                    "Sellsy no longer accepts this connection (unused for 60 days, revoked, "
                    "or the integration was suspended at Sellsy). Reconnect Sellsy from the "
                    "connector card. Nothing was done.")
                dead.__cause__ = e
            except coeur.SellsyAuthError as e:
                # A configuration fault (wrong client secret…) destroys nothing.
                raise SellsyOAuthError(
                    "Sellsy refused to renew the connection's token "
                    f"(HTTP {e.status_code}). This is usually the instance's Sellsy app "
                    "configuration, not your account.") from None
        if dead is None:
            new_refresh = grant.refresh_token or refresh_token
            same = credentials_store.remplacer_secret(
                conn, row[0], row[1], CONNECTOR, row[2], attendu=sent,
                nouveau=pack(new_refresh))
            if same:
                _keep(row, new_refresh, grant.access_token, int(grant.expires_in))
                ligne_relue.suivre_la_rotation(_TOKENS, _LOCK, _key(row, resolu),
                                               _key(row, new_refresh))
                return grant.access_token
        else:
            same = connector_health.mark_rejected_if_unchanged(
                conn, row[0], row[1], CONNECTOR, row[2], str(dead), sent=sent,
                verdict=connector_health.UNAUTHORIZED)
    # Raised once the transaction is committed: the mark stays.
    if dead is not None and same:
        raise dead
    now = _read_row(row)
    if retry or not ligne_relue.meme_compte(meta, now.get("meta"), "connected_at",
                                            inconnu=False):
        raise SellsyOAuthError(ligne_relue.changee("Sellsy")) from dead
    return _renew(row, resolu, depart=meta, retry=True)


def access_token_for_row(row: tuple, secret: str) -> str:
    """A valid access token for the OAuth row `(entity_type, entity_id, account)`,
    renewed under the row's lock when it expires within a minute."""
    refresh_token = refresh_token_of(secret)
    return _cached(row, refresh_token) or _renew(row, refresh_token)


def access_token_for(rc) -> str:
    """Same, from a resolved credential (`access.resolve_credential`)."""
    row = (rc.entity_type or "", rc.entity_id or "", rc.account or "")
    return access_token_for_row(row, rc.secret)


def renew_after_401(rc, refused: str) -> str:
    """Sellsy refused `refused` before its announced expiry: drop it and renew."""
    forget(refused)
    return access_token_for(rc)


# --- the return: the callback hands over, the front completes (`auth/flow.py`) ------

def _return_state(state: Optional[str]) -> Optional[oauth_flow.ReturnState]:
    d = read_state(state)
    if d is None:
        return None
    return oauth_flow.ReturnState(d["sub"], d["org"],
                                  oauth_flow.resolve_return_app(d["app"]), CONNECTOR,
                                  d["jti"], d)


def _finish_return(d: dict, code: str) -> dict:
    """RE-GUARD of membership, right and connector, then the exchange with the
    instance's app and the storage. The `code` and the tokens never enter a log line."""
    sub, org_id, scope, group_id = d["sub"], d["org"], d["scope"], d.get("group")
    if not still_allowed(d):
        oauth_flow.not_allowed(
            "You are no longer a member of this organization, no longer have the right "
            "to connect Sellsy at this level, or Sellsy is now turned off there.")
    try:
        coeur = _coeur()
        client_id, client_secret = app()
    except SellsyOAuthError as e:
        # The instance's app was removed (or oto-core downgraded) between the click and
        # the return: a NAMED refusal that says so and points at the pasted access, not
        # a logged crash read as "Sellsy did not complete the connection".
        raise oauth_flow.CompletionRefused(503, "oauth_misconfigured", str(e)) from None
    try:
        grant = coeur.exchange_code(client_id, client_secret, code, _redirect(), d["v"])
    except coeur.SellsyAuthError as e:
        raise oauth_flow.OAuthExchangeRefused(str(e)) from None
    persist(sub, org_id, scope, group_id, grant, client_id)
    logger.info("sellsy: account connected (scope=%s, org=%s)", scope, org_id)
    return {"account": None, "scope": scope}


RETURN = oauth_flow.OAuthReturn(
    audience=AUD, callback_path=CALLBACK_PATH, label="Sellsy", default_card=CONNECTOR,
    read=_return_state, finish=_finish_return, cards=lambda: (CONNECTOR,))
oauth_flow.declare_return(RETURN)
