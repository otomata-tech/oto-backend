"""PostHog — "Connect with PostHog": a PERSON signs in at PostHog Cloud (US or EU) and
the agent reads what that person reaches, with no key pasted.

OAuth 2.0 authorization code + PKCE S256, as a **public client identified by a Client
ID Metadata Document** (PostHog announces `client_id_metadata_document_supported` on
both regions): our `client_id` IS the URL of a JSON document we serve
(`CLIENT_DOCUMENT_PATH`, `client_document`). Nothing is registered at PostHog, there
is no secret — so "Connect" never waits on an operator setting (`app_ready` is always
true).

This document is PostHog's own, apart from the Custom API one (`mcp_discovery`): it
lists only PostHog's callback as redirect URI, and declares in `com.posthog.scopes`
the READ scopes the `posthog_*` tools use — PostHog caps every grant to that list.

1. "Connect" on the card, with the region (us/eu) → `_start_flow` returns PostHog's
   authorize URL; the signed, single-use `state` carries the person, the org, the
   region and the PKCE verifier (sealed: only this server reads it back);
2. PostHog sends the browser back to `CALLBACK_PATH` (`api/oauth_returns.py`), the
   front completes with its own token (`auth/flow.complete`);
3. the code becomes a grant; the access token introspects ITSELF
   (`/oauth/introspect/`, allowed without the `introspection` scope) to learn the
   projects the person consented to — a narrowed consent pins `project_id`
   (`projet_par_defaut`);
4. the vault row is the connector's usual `fields` row at the level chosen on the card
   (personal / team / org, like Stripe; team and org need the admin right, checked at
   start AND again on return): `refresh_token` +
   `host` (the region's fixed address) + `project_id`, `meta.auth = "oauth"`. A
   pasted `phx_` key lives in the same row shape with `api_key` instead: the tools
   tell the two apart by `refresh_token` (`is_oauth`). Reconnecting replaces the row.

**Renewal** (`access_token_for`): the cached access token (1 h at PostHog) is renewed
with the refresh token when it expires within a minute, under an advisory lock on the
ROW (across processes and instances); the row is re-read once the lock is held, and
PostHog's answer is written, cached or marked only on the row that was read
(`auth/ligne_relue.py`), re-packing every field.
PostHog does NOT rotate the refresh tokens of CIMD clients today
(`rotate_refresh_token` in posthog/api/oauth/views.py); the code does not rely on it.
A dead grant (`invalid_grant`) MARKS the row it was sent from (`health_ko`) — never
purges it. Any other refusal marks nothing.

**An instance switch, closed by default** (`OTO_POSTHOG_OAUTH_ENABLED`). Closed: no
"Connect" on the card, no start, no return, no client document (404); the pasted key is
unaffected. Rows signed in while it was open keep being served and renewed: only new
connections stop.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Iterator, Optional
from urllib.parse import urlencode

import requests

from .. import credentials_store, egress, egress_transport, interrupteurs
from ..connectors import flow as connector_flow
from ..connectors import health as connector_health
from . import flow as oauth_flow
from . import pkce

logger = logging.getLogger("oto_mcp.auth.posthog")

CONNECTOR = "posthog"
_AUD = "posthog"
CALLBACK_PATH = "/api/posthog/oauth/callback"
CLIENT_DOCUMENT_PATH = "/api/posthog/oauth/client.json"
#: The two PostHog Cloud regions — a US account is unknown to EU and back. The host
#: comes from HERE, never from a callback or a form.
REGIONS = {"us": "https://us.posthog.com", "eu": "https://eu.posthog.com"}
#: The levels the sign-in can be written at (the card's Personal / Org / Team tabs).
SCOPE_LEVELS = ("member", "org", "group")
_REGION_LABELS = (("us", "US Cloud (us.posthog.com)"), ("eu", "EU Cloud (eu.posthog.com)"))

#: Exactly what `oto.tools.posthog.client` calls, read side: identity and projects,
#: HogQL and typed queries, schema, persons/cohorts/activity, groups, insights and
#: dashboards, flags and experiments, recordings, actions, surveys, annotations.
#: The annotation write (`posthog_project op=annotate`) is NOT asked for: a connection
#: by sign-in stays read-only; a pasted key with `annotation:write` still writes.
SCOPES = (
    "user:read", "organization:read", "project:read",
    "query:read", "event_definition:read", "property_definition:read",
    "person:read", "cohort:read", "activity_log:read", "group:read",
    "insight:read", "dashboard:read", "feature_flag:read", "experiment:read",
    "session_recording:read", "action:read", "survey:read", "annotation:read",
)

_TIMEOUT = 20
_RECONNECTER = "reconnect from your connectors page, connector « PostHog »"

# {opaque key: (access_token, epoch expiry)} — never in the database.
_JETONS: dict[str, tuple[str, float]] = {}
_VERROU = threading.Lock()


class PostHogReauthRequired(RuntimeError):
    """The person's PostHog authorization is dead: they must reconnect."""


class PostHogRenewalRefused(RuntimeError):
    """PostHog refused a renewal for another reason than a dead grant: nothing marked."""


# --- the instance switch ------------------------------------------------------

def ouvert() -> bool:
    """Does this instance offer "Connect with PostHog"? Read at each call."""
    return interrupteurs.oui_non("OTO_POSTHOG_OAUTH_ENABLED",
                                 os.environ.get("OTO_POSTHOG_OAUTH_ENABLED"))


#: Said at removal of a signed-in connection: nothing revokes the grant at PostHog.
AVIS_DE_RETRAIT = (
    "The connection is removed here, but the authorization stays at PostHog: the person "
    "who signed in can remove it in their PostHog account settings, among the authorized "
    "applications.")


# --- our client identity ------------------------------------------------------

def redirect() -> str:
    return oauth_flow.redirect_uri(CALLBACK_PATH)


def client_id() -> str:
    """The URL of our metadata document — the `client_id`, character for character."""
    return oauth_flow.redirect_uri(CLIENT_DOCUMENT_PATH)


def client_document() -> dict:
    """OUR Client ID Metadata Document for PostHog (served by `api/oauth_returns`).
    The name, site and logo shown on PostHog's consent page are the INSTANCE's declared
    brand (`OTO_BRAND_NAME`, `OTO_BRAND_SITE`, the `logo` of `OTO_BRAND_CHARTE`).
    "PostHog" is refused in a CIMD name."""
    from .. import email_brand

    marque = email_brand.marque_instance()
    logo = {"logo_uri": marque.logo[0]} if marque.logo else {}
    return {"client_id": client_id(), "client_name": marque.nom,
            "client_uri": f"https://{marque.site}", **logo,
            "redirect_uris": [redirect()],
            "grant_types": ["authorization_code", "refresh_token"],
            "response_types": ["code"], "token_endpoint_auth_method": "none",
            "com.posthog": {"scopes": list(SCOPES)}}


def is_oauth(fields: dict) -> bool:
    """A row written by "Connect with PostHog" (vs a pasted `phx_` key)."""
    return bool((fields or {}).get("refresh_token"))


# --- the signed state ---------------------------------------------------------

def _ctx_org(sub: str) -> int:
    from .. import access  # lazy: avoids any import cycle at boot

    org = access.current_org(sub)
    if org is None:
        raise RuntimeError("No org in context — cannot scope the PostHog connection. "
                           "Sign in again and retry.")
    return org


def make_state(sub: str, org_id: int, region: str, verifier: str, cid: str,
               return_app: str = "", group_id: Optional[int] = None,
               scope: str = "member") -> str:
    """The PKCE verifier rides SEALED (`vs`, bound to the state's `jti`); `cid` = the
    client id used at authorize, reused as is at the exchange; `scope` = the level the
    row is written at (member | org | group)."""
    jti = oauth_flow.new_jti()
    return oauth_flow.sign_state(_AUD, {
        "sub": sub, "org": int(org_id), "group": group_id, "region": region,
        "scope": scope,
        "cid": cid, "vs": oauth_flow.seal_code(_AUD, jti, {"v": verifier}),
        "app": return_app, "jti": jti})


def verify_state(state: Optional[str]) -> Optional[dict]:
    data = oauth_flow.read_state(_AUD, state) if state else None
    if not data:
        return None
    ok = (isinstance(data.get("sub"), str) and isinstance(data.get("org"), int)
          and data.get("region") in REGIONS
          and data.get("scope") in SCOPE_LEVELS
          and isinstance(data.get("cid"), str) and data["cid"]
          and isinstance(data.get("vs"), str) and data["vs"]
          and isinstance(data.get("jti"), str) and data["jti"]
          and (data.get("group") is None or isinstance(data.get("group"), int)))
    if not ok or (data["scope"] == "group" and data.get("group") is None):
        return None
    scelle = oauth_flow.unseal_code(_AUD, data["jti"], data.pop("vs"))
    if not scelle or not isinstance(scelle.get("v"), str) or not scelle["v"]:
        return None
    data["v"] = scelle["v"]
    if not isinstance(data.get("app"), str):
        data["app"] = ""
    return data


def can_write(sub: str, org_id: int, scope: str, group_id: Optional[int]) -> bool:
    """The right to write at `scope` — checked at start AND again on return (the state
    lives 10 min, a role can be lost in between: ADR 0038). Same rule as Stripe."""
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
    if not can_write(parsed["sub"], parsed["org"], parsed.get("scope") or "member",
                     parsed.get("group")):
        return False
    return activation.cran_qui_coupe(CONNECTOR, parsed["org"], parsed.get("group")) is None


# --- starting the flow --------------------------------------------------------

def build_auth_url(sub: str, region: str, return_app: str = "",
                   scope: str = "member") -> str:
    """PostHog's authorize URL. Raises `ValueError` (bad region or scope),
    `PermissionError` (not admin of the level) or `RuntimeError` (no org / no team)."""
    from .. import access  # lazy

    if not ouvert():
        raise RuntimeError("Connecting PostHog by sign-in is not offered on this "
                           "instance: paste a personal API key instead.")
    if region not in REGIONS:
        raise ValueError(f"Unknown PostHog region {region!r}: us or eu.")
    if scope not in SCOPE_LEVELS:
        raise ValueError(f"invalid scope: {scope!r} (expected 'member', 'org' or 'group')")
    org_id = _ctx_org(sub)
    group_id = access.current_group(sub)
    if scope == "group" and group_id is None:
        raise RuntimeError("No active team — select one to connect PostHog for your team.")
    if not can_write(sub, org_id, scope, group_id):
        who = "an org admin" if scope == "org" else "a team lead"
        raise PermissionError(
            f"Only {who} can connect PostHog on behalf of the whole "
            f"{'org' if scope == 'org' else 'team'}.")
    verifier, challenge = pkce.pkce_pair()
    cid = client_id()
    params = {"response_type": "code", "client_id": cid, "redirect_uri": redirect(),
              "scope": " ".join(SCOPES),
              "state": make_state(sub, org_id, region, verifier, cid,
                                  oauth_flow.resolve_return_app(return_app),
                                  group_id, scope),
              "code_challenge": challenge, "code_challenge_method": "S256"}
    return f"{REGIONS[region]}/oauth/authorize/?{urlencode(params)}"


def _start_flow(ctx, values: dict) -> "connector_flow.FlowStart":
    from ..capabilities._types import AuthzDenied

    values = values or {}
    region = (values.get("region") or "us").strip().lower()
    if region not in REGIONS:
        raise AuthzDenied(400, "invalid_region",
                          f"Unknown PostHog region {region!r}: choose us or eu.")
    scope = values.get("scope") or "member"
    try:
        url = build_auth_url(ctx.sub, region, values.get("app") or "", scope)
    except ValueError as e:
        raise AuthzDenied(400, "invalid_scope_param", str(e))
    except PermissionError as e:
        raise AuthzDenied(403, "org_admin_required", str(e))
    except RuntimeError as e:  # no org / no team in context
        raise AuthzDenied(503, "oauth_misconfigured", str(e))
    return connector_flow.FlowStart(auth_url=url, details={"scope": scope})


connector_flow.declare(
    CONNECTOR,
    start=_start_flow,
    params=(connector_flow.FlowParam(
        "region", "PostHog Cloud region", options=_REGION_LABELS, default="us",
        help="where your PostHog account lives: us.posthog.com or eu.posthog.com"),),
    label="Connect with PostHog",
    callback_path=CALLBACK_PATH,
    # Public client with a metadata document: nothing for an operator to set. Offered
    # on every level, like Stripe: team/org need the admin right (`can_write`).
    app_ready=lambda sub: ouvert(),
    app_ready_scopes=lambda sub: list(SCOPE_LEVELS) if ouvert() else [],
    # The pasted personal key stays a complete credential on its own.
    alternative=True,
    offered=ouvert,
)


# --- token requests -----------------------------------------------------------

def _session(titulaire: tuple) -> requests.Session:
    """The guarded session a token request goes out through (`egress_transport`)."""
    return egress_transport.session(connector=CONNECTOR, field="token_url",
                                    titulaire=titulaire)


def _token_request(region: str, data: dict, *, titulaire: tuple) -> dict:
    """POST form to the region's token endpoint, public client (no secret). Refusals
    built by us — never `raise_for_status`, whose message carries the URL."""
    url = f"{REGIONS[region]}/oauth/token/"
    host = url.split("//")[1].split("/")[0]
    try:
        with _session(titulaire) as s:
            r = s.post(url, data=data, timeout=_TIMEOUT, allow_redirects=False,
                       headers={"Accept": "application/json"})
    except requests.RequestException as e:
        raise oauth_flow.OAuthExchangeRefused(
            f"PostHog ({host}) could not be reached ({type(e).__name__}).")
    texte = r.text or ""
    try:
        body = json.loads(texte)
    except ValueError:
        body = None
    if r.status_code >= 400 or not isinstance(body, dict) or "error" in body:
        code = body.get("error") if isinstance(body, dict) else None
        e = oauth_flow.OAuthExchangeRefused(
            f"PostHog ({host}) refused the token request: "
            f"{code or f'HTTP {r.status_code}'}.")
        e.status_code, e.body_text = r.status_code, texte  # type: ignore[attr-defined]
        raise e
    if not body.get("access_token"):
        raise oauth_flow.OAuthExchangeRefused(f"PostHog ({host}) returned no access token.")
    return body


def _projets_consentis(region: str, access_token: str, *,
                       titulaire: tuple) -> tuple[list[int], Optional[int]]:
    """The projects the person consented to — self-introspection of the access token
    (`scoped_teams`; empty = not narrowed) — and their current project
    (`current_team_id`). Best effort: `([], None)` on any failure."""
    try:
        with _session(titulaire) as s:
            r = s.post(f"{REGIONS[region]}/oauth/introspect/",
                       data={"token": access_token}, timeout=_TIMEOUT,
                       allow_redirects=False,
                       headers={"Authorization": f"Bearer {access_token}",
                                "Accept": "application/json"})
        body = r.json() if r.status_code == 200 else {}
    except (requests.RequestException, ValueError):
        return [], None
    if not isinstance(body, dict):
        return [], None
    equipes = body.get("scoped_teams")
    courant = body.get("current_team_id")
    return ([int(t) for t in equipes if isinstance(t, int)] if isinstance(equipes, list)
            else [], courant if isinstance(courant, int) else None)


def projet_par_defaut(projets: list[int], courant: Optional[int]) -> Optional[int]:
    """The project to pin. A token narrowed to projects (`scoped_teams`) is refused on
    any other one, and the lib's own default (the first project of the person's
    organization) may be outside the consent: pin the current project when it was
    consented, else the first consented. Not narrowed: pin nothing."""
    if not projets:
        return None
    return courant if courant in projets else projets[0]


# --- the vault ----------------------------------------------------------------

def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _region_de(host: str) -> Optional[str]:
    return next((r for r, h in REGIONS.items() if h == (host or "").rstrip("/")), None)


def _cle(ligne: tuple, refresh_token: str) -> str:
    """Cache key: the row and its refresh token, hashed (never a clear-text secret)."""
    return hashlib.sha256("|".join((*ligne, refresh_token)).encode()).hexdigest()


def _garder(ligne: tuple, refresh_token: str, access_token: str, expires_in) -> None:
    try:
        ttl = int(expires_in)
    except (TypeError, ValueError):
        ttl = 300
    with _VERROU:
        _JETONS[_cle(ligne, refresh_token)] = (access_token, time.time() + ttl)


def _en_cache(ligne: tuple, refresh_token: str) -> Optional[str]:
    with _VERROU:
        cached = _JETONS.get(_cle(ligne, refresh_token))
    return cached[0] if cached and cached[1] > time.time() + 60 else None


def oublier(ligne: tuple, refresh_token: str) -> None:
    """Drops a cached access token PostHog refused (401): the next call renews."""
    with _VERROU:
        _JETONS.pop(_cle(ligne, refresh_token), None)


@contextmanager
def _verrou_ligne(ligne: tuple) -> Iterator[object]:
    """A transaction holding the renewal lock of ONE vault row (advisory lock in the
    shared base: across processes and instances). Yields the connection."""
    from ..db import _connect
    from . import ligne_relue

    with ligne_relue.un_a_la_fois("PostHog", ligne), _connect() as conn:
        conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))",
                     ("posthog-refresh|" + "|".join(ligne),))
        yield conn


def _pack(fields: dict) -> str:
    # Packed as is (JSON): `refresh_token` is not a declared field, so the form never
    # shows it, and an undeclared field is treated as secret on every read
    # (`credentials_store.split_secret_config`).
    return json.dumps({k: v for k, v in fields.items() if v not in (None, "")})


def exchange_and_persist(d: dict, code: str) -> dict:
    """The code brought back by the browser → a grant → the vault row of the level."""
    sub, org_id, region = d["sub"], d["org"], d["region"]
    scope = d.get("scope") or "member"
    ligne = (*credentials_store.entity_for_scope(scope, org_id, sub, d.get("group")), "")
    titulaire = egress.titulaire_de(ligne[0], ligne[1])
    grant = _token_request(region, {
        "grant_type": "authorization_code", "code": code, "redirect_uri": redirect(),
        "client_id": d["cid"], "code_verifier": d["v"]}, titulaire=titulaire)
    if not grant.get("refresh_token"):
        raise RuntimeError("PostHog did not issue a refresh token: nothing was saved.")
    projets, courant = _projets_consentis(region, grant["access_token"],
                                          titulaire=titulaire)
    fields = {"refresh_token": grant["refresh_token"], "host": REGIONS[region],
              "client_id": d["cid"]}
    if (projet := projet_par_defaut(projets, courant)) is not None:
        fields["project_id"] = str(projet)
    meta = {"auth": "oauth", "region": region, "scopes": grant.get("scope") or "",
            "scoped_teams": projets, "connected_at": _iso(datetime.now(timezone.utc))}
    with _verrou_ligne(ligne) as conn:
        credentials_store.set_credential(ligne[0], ligne[1], CONNECTOR, _pack(fields),
                                         set_by=sub, meta=meta, conn=conn)
    _garder(ligne, grant["refresh_token"], grant["access_token"], grant.get("expires_in"))
    logger.info("posthog: account connected (scope=%s, org=%s, region=%s, projects=%s)",
                scope, org_id, region, len(projets))
    return {"account": None, "scope": scope}


def _lire(ligne: tuple) -> dict:
    entity_type, entity_id, account = ligne
    row = credentials_store.get_credential_with_meta(entity_type, entity_id, CONNECTOR,
                                                     account=account)
    if not row:
        raise PostHogReauthRequired(
            f"No PostHog connection any more for this account: {_RECONNECTER}.")
    return row


def _champs(row: dict) -> dict:
    return credentials_store.unpack_secret(CONNECTOR, row["secret"])


def _renouveler(ligne: tuple, resolu: str, *, depart: Optional[dict] = None,
                reprise: bool = False) -> str:
    """Under the row's lock: re-read, reuse a token a concurrent caller just got,
    otherwise renew. PostHog's answer is written or marked only if the row still holds
    the secret that was sent. The connection is identified by `connected_at`: a rotation
    keeps it, a reconnection changes it, and the call is then refused."""
    from . import ligne_relue

    changee = ligne_relue.changee("PostHog")
    if depart is None:  # the call's connection, read before any wait
        lue = _lire(ligne)
        if _champs(lue).get("refresh_token") == resolu:
            depart = lue.get("meta") or {}
    refus = None
    with _verrou_ligne(ligne) as conn:
        row = _lire(ligne)
        if (deja := _en_cache(ligne, resolu)):
            return deja  # renewed by the call we waited for
        fields = _champs(row)
        refresh_token = fields.get("refresh_token") or ""
        if not refresh_token:
            raise PostHogReauthRequired(
                "This PostHog credential is a pasted key now, not a sign-in: retry.")
        meta = row.get("meta") or {}
        if refresh_token != resolu and not (depart is not None and ligne_relue.meme_compte(
                depart, meta, "connected_at", inconnu=False)):
            raise PostHogRenewalRefused(changee)
        if (deja := _en_cache(ligne, refresh_token)):
            return deja
        region = _region_de(fields.get("host") or "")
        if region is None:
            raise PostHogRenewalRefused("This PostHog sign-in names no known region: "
                                        f"{_RECONNECTER}.")
        message = ("PostHog no longer accepts this sign-in (expired or revoked): "
                   f"{_RECONNECTER}.")
        try:
            grant = _token_request(region, {
                "grant_type": "refresh_token", "refresh_token": refresh_token,
                "client_id": fields.get("client_id") or client_id()},
                titulaire=egress.titulaire_de(ligne[0], ligne[1]))
        except oauth_flow.OAuthExchangeRefused as e:
            if not oauth_flow.grant_is_dead(getattr(e, "status_code", 0),
                                            getattr(e, "body_text", "")):
                raise PostHogRenewalRefused(
                    f"{e} — the access could not be renewed; retry later.") from e
            refus = e
            same = connector_health.mark_rejected_if_unchanged(
                conn, ligne[0], ligne[1], CONNECTOR, ligne[2], message, sent=row["secret"])
        else:
            nouveau = grant.get("refresh_token") or refresh_token
            same = credentials_store.remplacer_secret(
                conn, ligne[0], ligne[1], CONNECTOR, ligne[2], attendu=row["secret"],
                nouveau=(row["secret"] if nouveau == refresh_token
                         else _pack({**fields, "refresh_token": nouveau})))
            if same:
                _garder(ligne, nouveau, grant["access_token"], grant.get("expires_in"))
                ligne_relue.suivre_la_rotation(_JETONS, _VERROU, _cle(ligne, resolu),
                                               _cle(ligne, nouveau))
    # Out of the transaction: the write, or the mark, is committed.
    if same:
        if refus is not None:
            raise PostHogReauthRequired(message) from refus
        connector_health.record_health(CONNECTOR, ligne, True, None)
        return grant["access_token"]
    maintenant = _lire(ligne).get("meta") or {}
    if reprise or not ligne_relue.meme_compte(meta, maintenant, "connected_at",
                                              inconnu=False):
        raise PostHogRenewalRefused(changee) from refus
    return _renouveler(ligne, resolu, depart=meta, reprise=True)


def ligne_courante(account: Optional[str] = None) -> tuple:
    """The vault row the current call resolves to (member > group > org)."""
    from .. import access  # lazy

    rc = access.resolve_credential(CONNECTOR, want="byo", account=account)
    return (rc.entity_type, rc.entity_id, rc.account or "")


def access_token_for(ligne: tuple, fields: dict) -> str:
    """A valid access token for this row, renewed if it expires within a minute.
    Raises `PostHogRenewalRefused` or `PostHogReauthRequired` (row marked)."""
    rt = (fields.get("refresh_token") or "").strip()
    return (_en_cache(ligne, rt) if rt else None) or _renouveler(ligne, rt)


# --- the return: the callback hands over, the front completes (`auth/flow.py`) --

def _return_state(state: Optional[str]) -> Optional[oauth_flow.ReturnState]:
    d = verify_state(state) if state and ouvert() else None
    if d is None:
        return None
    return oauth_flow.ReturnState(d["sub"], d["org"],
                                  oauth_flow.resolve_return_app(d["app"]), CONNECTOR,
                                  d["jti"], d)


def _finish_return(d: dict, code: str) -> dict:
    if not still_allowed(d):
        oauth_flow.not_allowed(
            "You are no longer a member of this organization, no longer have the right "
            "to connect PostHog at this level, or PostHog is now turned off there.")
    return exchange_and_persist(d, code)


RETURN = oauth_flow.OAuthReturn(
    audience=_AUD, callback_path=CALLBACK_PATH, label="PostHog", default_card=CONNECTOR,
    read=_return_state, finish=_finish_return, cards=lambda: (CONNECTOR,))
oauth_flow.declare_return(RETURN)
