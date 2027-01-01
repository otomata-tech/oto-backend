"""mento.cc — a PERSON's connection (OAuth 2.0 authorization code with PKCE, at the
service's OIDC provider, auth.mento.cc).

Flow hosted by oto, on the common pattern (`connectors/flow` + `auth/flow`), same
shape as `jefacture`, with the PKCE verifier of `ubersuggest`:

1. "Connect" on the card → `_start_flow` returns the mento.cc sign-in URL, with a
   signed, single-use `state` carrying the identity AND the PKCE verifier (integrity,
   not secrecy: the code only ever reaches our HTTPS callback — `auth/pkce.py`);
2. mento.cc sends the browser back to `/api/mento/oauth/callback`
   (`api/oauth_returns.py`); the callback hands the code to the front, which completes
   with its own token (`auth/flow.py`); the code then becomes a refresh token;
3. the refresh token goes to the vault, MEMBER tier, with the account's `owner_id`
   (and its address, when the service has one) in `meta`: the agent reads what THAT
   person sees — their personal meetings and those of their teams.

**What the provider requires** (described in the connectors library, `mento`):

- the resource indicator `resource=https://mento.cc/api` (RFC 8707) at THREE places —
  the authorization, the code exchange and every renewal. Without it the provider
  issues an opaque token that the API refuses;
- `prompt=consent` at the authorization: without it no refresh token is issued;
- PKCE S256; the client secret in the body of the token requests.

⚠️ **The application is the platform's**: its `client_id` at PLATFORM scope of
`connector_settings` and its `client_secret` in the vault, encrypted
(`auth/app_instance`), connector `mento`, set by the operator. Missing, « connect »
refuses NAMING what is missing, and so does a renewal. No shared key: each person
connects their own account.

**Renewal.** `access_token_for` asks for a fresh access token with the refresh token
when the cached one expires within a minute. The provider ROTATES the refresh token:
renewal runs under a lock on the ROW (an advisory lock in the shared base, so across
processes AND instances), re-reads the row once the lock is held, and writes the
rotation in the same transaction — a second caller finds the renewed token instead of
replaying a spent one. A dead grant (`invalid_grant`) is re-checked against the row
before it marks anything (a secret that changed meanwhile is a reconnection, retried
once). The access token never goes to the database: a process cache keyed by the hash
of the row and its refresh token. A dead authorization MARKS the row (`health_ko`),
never purges it; a refusal of the application (bad secret, server error) marks
nothing — the person is not at fault.

Every request (token server, identity) goes out through oto's egress guard
(`egress_transport`), on behalf of the holder of the person's vault row.
"""
from __future__ import annotations

import hashlib
import logging
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Iterator, Optional
from urllib.parse import urlencode

import requests

from .. import credentials_store, egress, egress_transport, status_hints
from ..connectors import flow as connector_flow
from ..connectors import health as connector_health
from ..connectors import link as connector_link
from . import flow as oauth_flow
from . import pkce
from .app_instance import commande

logger = logging.getLogger("oto_mcp.auth.mento")

CONNECTOR = "mento"

_AUD = "mento"
CALLBACK_PATH = "/api/mento/oauth/callback"

AUTHORIZE_URL = "https://auth.mento.cc/oidc/auth"
TOKEN_URL = "https://auth.mento.cc/oidc/token"
#: The API resource the access token must target (RFC 8707), at the three places.
RESOURCE = "https://mento.cc/api"
SCOPES = ("openid", "offline_access", "read:recordings")

_TIMEOUT = 20

#: `client_id` is a public setting, `client_secret` lives in the vault (`auth/app_instance`).
_REGLAGES = ("client_id", "client_secret")


_RECONNECTER = "reconnect from your connectors page, connector « mento »"

# {opaque key: (access_token, epoch expiry)} — never in the database.
_JETONS: dict[str, tuple[str, float]] = {}
_VERROU = threading.Lock()


class MentoReauthRequired(RuntimeError):
    """The person's authorization is dead: they must reconnect."""


class MentoRenewalRefused(RuntimeError):
    """The authorization server refused a renewal for another reason than a dead
    grant (application refused, server error): nothing is marked."""


# --- the application's coordinates -------------------------------------------

def _reglages() -> dict:
    """Database read: at the start of a flow, on return from a consent, and at the
    RENEWAL of an access token (about once per hour per person)."""
    from . import app_instance

    return app_instance.reglages(CONNECTOR, _REGLAGES)


def coordonnees_manquantes() -> list[str]:
    from . import app_instance

    return app_instance.manquantes(CONNECTOR, _REGLAGES)


def app() -> tuple[str, str]:
    """The instance's `(client_id, client_secret)`, or a refusal that NAMES what is
    missing."""
    poses = _reglages()
    manquantes = [nom for nom in _REGLAGES if not poses.get(nom)]
    if manquantes:
        raise RuntimeError(
            f"The `mento` connector is not configured on this instance: missing "
            f"{', '.join(manquantes)}. Nothing to do on your account — the instance "
            f"operator sets them with {commande('mento')}.")
    return poses["client_id"], poses["client_secret"]


def app_disponible(sub: str) -> bool:
    del sub
    return not coordonnees_manquantes()


# --- the signed state --------------------------------------------------------

def _redirect() -> str:
    return oauth_flow.redirect_uri(CALLBACK_PATH)


def _ctx_org(sub: str) -> int:
    from .. import access  # lazy: avoids any import cycle at boot

    org = access.current_org(sub)
    if org is None:
        raise RuntimeError(
            "No org in context — cannot scope the mento.cc connection. Sign in again "
            "and retry.")
    return org


def make_state(sub: str, org_id: int, verifier: str, return_app: str = "",
               group_id: Optional[int] = None) -> str:
    return oauth_flow.sign_state(_AUD, {"sub": sub, "org": org_id, "group": group_id,
                                        "v": verifier, "app": return_app,
                                        "jti": oauth_flow.new_jti()})


def verify_state(state: str) -> Optional[dict]:
    """The state's payload if it is valid, issued FOR this flow, and complete
    (`sub`, `org`, verifier, `jti`); `None` otherwise."""
    data = oauth_flow.read_state(_AUD, state)
    if not data:
        return None
    ok = (isinstance(data.get("sub"), str) and isinstance(data.get("org"), int)
          and isinstance(data.get("v"), str) and data["v"]
          and isinstance(data.get("jti"), str) and data["jti"]
          and (data.get("group") is None or isinstance(data.get("group"), int)))
    if not ok:
        return None
    if not isinstance(data.get("app"), str):
        data["app"] = ""
    return data


def still_allowed(parsed: dict) -> bool:
    """Re-read ON RETURN, not at start: the person is still a member of the org, and
    the connector is still open there. Synchronous (SQL)."""
    from .. import roles
    from ..connectors import activation

    if not roles.is_org_member(parsed["sub"], parsed["org"]):
        return False
    return activation.cran_qui_coupe(CONNECTOR, parsed["org"], parsed.get("group")) is None


# --- starting the flow -------------------------------------------------------

def authorize_url(client_id: str, redirect: str, state: str, challenge: str) -> str:
    """The provider's consent URL: the resource indicator and `prompt=consent` (no
    refresh token without it), PKCE S256."""
    return AUTHORIZE_URL + "?" + urlencode({
        "response_type": "code", "client_id": client_id, "redirect_uri": redirect,
        "scope": " ".join(SCOPES), "resource": RESOURCE, "prompt": "consent",
        "state": state, "code_challenge": challenge, "code_challenge_method": "S256"})


def build_auth_url(sub: str, return_app: str = "") -> str:
    from .. import access  # lazy: avoids any import cycle at boot

    org_id = _ctx_org(sub)
    client_id, _ = app()
    verifier, challenge = pkce.pkce_pair()
    return authorize_url(
        client_id, _redirect(),
        make_state(sub, org_id, verifier, oauth_flow.resolve_return_app(return_app),
                   access.current_group(sub)),
        challenge)


def _start_flow(ctx, values: dict) -> "connector_flow.FlowStart":
    from ..capabilities._types import AuthzDenied

    try:
        return connector_flow.FlowStart(
            auth_url=build_auth_url(ctx.sub, (values or {}).get("app") or ""))
    except RuntimeError as e:  # application not configured, no org
        raise AuthzDenied(503, "oauth_misconfigured", str(e))


connector_flow.declare(
    CONNECTOR,
    start=_start_flow,
    label="Sign in with mento",
    callback_path=CALLBACK_PATH,
    app_ready=app_disponible,
)


# --- the token requests ------------------------------------------------------

def _session(titulaire: tuple) -> requests.Session:
    """The guarded session a token request goes out through (`egress_transport`)."""
    return egress_transport.session(connector=CONNECTOR, field="token_url",
                                    titulaire=titulaire)


def exchange_code(client_id: str, client_secret: str, code: str, redirect: str,
                  verifier: str, *, titulaire: tuple) -> dict:
    """The code → tokens: PKCE verifier and resource indicator, secret in the body."""
    with _session(titulaire) as s:
        return oauth_flow.exchange_code(
            TOKEN_URL, code=code, client_id=client_id, client_secret=client_secret,
            redirect=redirect, extra={"code_verifier": verifier, "resource": RESOURCE},
            timeout=_TIMEOUT, session=s)


def refresh(client_id: str, client_secret: str, refresh_token: str, *,
            titulaire: tuple) -> dict:
    """A renewal, with the resource indicator: without it the provider returns an
    opaque token the API refuses. `MentoReauthRequired` when the grant is dead
    (`invalid_grant`), `MentoRenewalRefused` otherwise. The body is never echoed: it
    answers about a token."""
    try:
        with _session(titulaire) as s:
            r = s.post(TOKEN_URL, timeout=_TIMEOUT, data={
                "grant_type": "refresh_token", "refresh_token": refresh_token,
                "client_id": client_id, "client_secret": client_secret,
                "resource": RESOURCE})
    except requests.RequestException as e:
        raise MentoRenewalRefused(
            f"mento.cc could not be reached to renew the access ({type(e).__name__})."
        ) from None
    if r.status_code >= 400:
        if oauth_flow.grant_is_dead(r.status_code, r.text):
            raise MentoReauthRequired("invalid_grant")
        raise MentoRenewalRefused(
            f"mento.cc refused the renewal (HTTP {r.status_code}).")
    try:
        body = r.json()
    except ValueError:
        body = None
    if not isinstance(body, dict) or not body.get("access_token"):
        raise MentoRenewalRefused("mento.cc answered the renewal without an access token.")
    return body


# --- the vault ---------------------------------------------------------------

def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _scope(org_id: int, sub: str) -> tuple[str, str]:
    return credentials_store.MEMBER, credentials_store.member_id(org_id, sub)


def _titulaire(ligne: tuple) -> tuple:
    """On whose behalf a request of this row goes out (`egress.titulaire_de`)."""
    return egress.titulaire_de(ligne[0], ligne[1])


def _cle(ligne: tuple, refresh_token: str) -> str:
    """Cache key: the row and its refresh token, hashed (never a clear-text secret
    as a key)."""
    return hashlib.sha256("|".join((*ligne, refresh_token)).encode()).hexdigest()


def _duree(jetons: dict) -> Optional[int]:
    """The lifetime of the access token, in seconds, as the provider states it;
    `None` when it does not (absent, not a positive integer): no lifetime is assumed."""
    duree = jetons.get("expires_in")
    if isinstance(duree, bool) or not isinstance(duree, int) or duree <= 0:
        return None
    return duree


def _garder(ligne: tuple, jetons: dict) -> None:
    """Caches the access token for its stated lifetime (`_duree`, already checked)."""
    with _VERROU:
        _JETONS[_cle(ligne, jetons["refresh_token"])] = (
            jetons["access_token"], time.time() + _duree(jetons))


def _en_cache(ligne: tuple, refresh_token: str) -> Optional[str]:
    with _VERROU:
        cached = _JETONS.get(_cle(ligne, refresh_token))
    return cached[0] if cached and cached[1] > time.time() + 60 else None


@contextmanager
def _verrou_ligne(ligne: tuple) -> Iterator[object]:
    """A transaction holding the renewal lock of ONE vault row — an advisory lock in
    the shared base, so it holds across processes and across instances. Yields the
    connection, for the rotation to be written under the lock."""
    from ..db import _connect
    from . import ligne_relue

    with ligne_relue.un_a_la_fois("mento.cc", ligne), _connect() as conn:
        conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))",
                     ("mento-refresh|" + "|".join(ligne),))
        yield conn


def exchange_and_persist(parsed: dict, code: str) -> dict:
    """The code brought back by the browser → tokens → the vault. The refresh token is
    the secret (`secret_kind="oauth"`), the account's `owner_id` and address go to
    `meta`; a reconnection replaces the row — under the row's renewal lock — and
    clears its health mark."""
    from ..tools import mento as mento_outil  # lazy: the tool module mounts later

    sub, org_id = parsed["sub"], parsed["org"]
    entity_type, entity_id = _scope(org_id, sub)
    ligne = (entity_type, entity_id, "")
    client_id, client_secret = app()
    jetons = exchange_code(client_id, client_secret, code, _redirect(), parsed["v"],
                           titulaire=_titulaire(ligne))
    if not jetons.get("refresh_token"):
        raise RuntimeError("mento.cc did not issue a refresh token: nothing was saved.")
    if not jetons.get("access_token"):
        raise RuntimeError("mento.cc did not issue an access token: nothing was saved.")
    if _duree(jetons) is None:
        raise RuntimeError("mento.cc did not state the access token's lifetime "
                           "(`expires_in`): nothing was saved.")
    moi = mento_outil.appeler(jetons["access_token"], "/me", titulaire=_titulaire(ligne))
    owner_id = moi.get("owner_id") if isinstance(moi, dict) else None
    if not owner_id:
        raise RuntimeError("mento.cc did not say which account signed in "
                           "(`owner_id` missing from /me): nothing was saved.")
    meta = {"owner_id": owner_id, "email": moi.get("email"),
            "scopes": jetons.get("scope"),
            "connected_at": _iso(datetime.now(timezone.utc))}
    with _verrou_ligne(ligne) as conn:
        credentials_store.set_credential(entity_type, entity_id, CONNECTOR,
                                         jetons["refresh_token"], set_by=sub, meta=meta,
                                         conn=conn)
    _garder(ligne, jetons)
    logger.info("mento: account connected (org=%s)", org_id)
    return {"connected": True}


def _lire(ligne: tuple) -> dict:
    entity_type, entity_id, account = ligne
    row = credentials_store.get_credential_with_meta(entity_type, entity_id, CONNECTOR,
                                                     account=account)
    if not row:
        raise MentoReauthRequired(
            f"No mento.cc connection any more for this account: {_RECONNECTER}.")
    return row


def _renouveler(ligne: tuple, resolu: str, *, depart: Optional[dict] = None,
                reprise: bool = False) -> str:
    """Under the row's lock: re-read, reuse a token a concurrent caller just got,
    otherwise renew and write the rotation in the same transaction. An answer without
    the token's lifetime is refused AFTER the rotation is written: the new refresh
    token is kept, the old one is already spent. The answer is kept, or the row marked,
    only if the row still holds the token that was sent; reconnected meanwhile to the same
    account, the call is taken up once."""
    from . import ligne_relue

    message = f"mento.cc no longer accepts this sign-in (expired or revoked): {_RECONNECTER}."
    if depart is None:  # the call's account, read before any wait
        depart = ligne_relue.meta_au_depart(_lire(ligne), resolu)
    with _verrou_ligne(ligne) as conn:
        row = _lire(ligne)
        if (deja := _en_cache(ligne, resolu)):
            return deja  # renewed by the call we waited for
        if not ligne_relue.est_le_compte(depart, resolu, row, "owner_id", "email"):
            raise MentoRenewalRefused(ligne_relue.changee("mento.cc"))
        refresh_token = row["secret"]
        if (deja := _en_cache(ligne, refresh_token)):
            return deja  # renewed while we waited for the lock
        client_id, client_secret = app()
        try:
            jetons = refresh(client_id, client_secret, refresh_token,
                             titulaire=_titulaire(ligne))
        except MentoReauthRequired as e:
            refus = e
            meme = connector_health.mark_rejected_if_unchanged(
                conn, ligne[0], ligne[1], CONNECTOR, ligne[2], message, sent=refresh_token)
        except MentoRenewalRefused as e:
            # The application is refused, or the server failed: the person's grant is
            # not at fault — nothing is marked.
            raise MentoRenewalRefused(
                f"{e} — the access could not be renewed; if it persists, tell the "
                "instance operator (application coordinates).") from e
        else:
            jetons = {**jetons, "refresh_token": jetons.get("refresh_token") or refresh_token}
            meme = credentials_store.remplacer_secret(
                conn, ligne[0], ligne[1], CONNECTOR, ligne[2], attendu=refresh_token,
                nouveau=jetons["refresh_token"])
            if meme and _duree(jetons) is not None:
                _garder(ligne, jetons)
                ligne_relue.suivre_la_rotation(_JETONS, _VERROU, _cle(ligne, resolu),
                                               _cle(ligne, jetons["refresh_token"]))
            refus = None
    if meme and refus is None:
        if _duree(jetons) is None:
            raise MentoRenewalRefused(
                "mento.cc renewed the access without stating its lifetime (`expires_in`): "
                "the access token is not used; if it persists, tell the instance "
                "operator.")
        connector_health.record_health(CONNECTOR, ligne, True, None)
        return jetons["access_token"]
    if meme:  # raised once the transaction is committed: the mark stays
        raise MentoReauthRequired(message) from refus
    relue = _lire(ligne)
    if reprise or not ligne_relue.meme_compte(row.get("meta"), relue.get("meta"), "owner_id",
                                              "email", inconnu=True):
        raise MentoRenewalRefused(ligne_relue.changee("mento.cc")) from refus
    return _renouveler(ligne, resolu, depart=row.get("meta") or {}, reprise=True)


def _ligne_de(sub: str):
    from .. import access  # lazy: avoids any import cycle at boot

    rc = access.resolve_credential(CONNECTOR, want="byo", sub=sub)
    return (rc.entity_type, rc.entity_id, rc.account or ""), rc.key


def compte(sub: str) -> dict:
    """The `meta` of the row a call starts on (`exiger_le_compte`)."""
    return _lire(_ligne_de(sub)[0]).get("meta") or {}


def exiger_le_compte(sub: str, depart: dict) -> None:
    """Refuses when the row is now of another account than `depart`, the call's. Read
    AFTER the token it is about to use."""
    from . import ligne_relue

    if not ligne_relue.meme_compte(depart, compte(sub), "owner_id",
                                   "email", inconnu=True):
        raise MentoRenewalRefused(ligne_relue.changee("mento.cc"))


def access_for(sub: str) -> tuple[str, tuple]:
    """A valid access token for the person, renewed if it expires within a minute, and
    the holder its calls go out on behalf of. Raises a `McpError` (not connected),
    `RuntimeError` (application not configured), `MentoRenewalRefused` (application
    refused) or `MentoReauthRequired` (dead authorization: the row is marked, the card
    says "reconnect")."""
    ligne, refresh_token = _ligne_de(sub)
    jeton = _en_cache(ligne, refresh_token) or _renouveler(ligne, refresh_token)
    return jeton, _titulaire(ligne)


def access_token_for(sub: str) -> str:
    """`access_for` without the holder."""
    return access_for(sub)[0]


def oublier_jeton(sub: str) -> None:
    """Drops the person's cached access token after the API refused it (401): the next
    call renews instead of replaying it until its announced expiry."""
    ligne, refresh_token = _ligne_de(sub)
    with _VERROU:
        _JETONS.pop(_cle(ligne, refresh_token), None)


# --- what the card displays --------------------------------------------------

def _row(org_id: int, sub: str) -> Optional[dict]:
    """The person's row, WITHOUT its secret, read in the member's inventory
    (`list_credentials`): the very read the presence probe of `status_for` makes,
    memoized per call — the card costs no query of its own on the connector list."""
    entity_type, entity_id = _scope(org_id, sub)
    return next((r for r in credentials_store.list_credentials(entity_type, entity_id)
                 if r["connector"] == CONNECTOR and r["account"] == ""), None)


def _link_state(sub: str) -> connector_link.LinkState:
    from .. import access  # lazy

    org = access.current_org(sub)
    row = _row(org, sub) if org is not None else None
    if not row:
        return connector_link.LinkState(linked=False)
    meta = row.get("meta") or {}
    return connector_link.LinkState(
        linked=True, accounts=1, set_at=str(row.get("set_at") or "") or None,
        health_ko=True if meta.get("health_ko") else None,
        health_reason=meta.get("health_reason") or None)


connector_link.register(CONNECTOR, _link_state)


def _etape_manquante(sub: str, org, group, entry: dict) -> Optional[str]:
    """What remains to be done — and by WHOM. Without the application's coordinates,
    it is not for the person to click "Connect" in a loop."""
    del org, group, entry
    if coordonnees_manquantes():
        return "mento app to be configured by the operator"
    etat = _link_state(sub)
    if not etat.linked:
        return "Sign in with mento"
    if etat.health_ko:
        return "Sign-in expired — reconnect"
    return None


status_hints.register(CONNECTOR, _etape_manquante)


# --- the return: the callback hands over, the front completes (`auth/flow.py`) ------

def _return_state(state: Optional[str]) -> Optional[oauth_flow.ReturnState]:
    d = verify_state(state) if state else None
    if d is None:
        return None
    return oauth_flow.ReturnState(d["sub"], d["org"],
                                  oauth_flow.resolve_return_app(d["app"]), CONNECTOR,
                                  d["jti"], d)


def _finish_return(d: dict, code: str) -> dict:
    """Re-read ON RETURN (`still_allowed`): still a member of the org, connector still
    open there; then the exchange and the vault."""
    if not still_allowed(d):
        oauth_flow.not_allowed(
            "You are no longer a member of this organization, or mento is now turned "
            "off there.")
    exchange_and_persist(d, code)
    return {"account": None, "scope": "member"}


RETURN = oauth_flow.OAuthReturn(
    audience=_AUD, callback_path=CALLBACK_PATH, label="mento", default_card=CONNECTOR,
    read=_return_state, finish=_finish_return, cards=lambda: (CONNECTOR,))
oauth_flow.declare_return(RETURN)
