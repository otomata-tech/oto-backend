"""Microsoft 365 — a person's connection, or the org's or a team's (OAuth 2.0, delegated
permissions).

The ACCOUNT carrier `microsoft` (`providers/microsoft.py`) holds the vault, the
callback and the application's coordinates; each SERVICE (`SERVICE_SCOPES`: `sharepoint`,
`outlook`, `outlook_calendar`, `teams`, `onenote`, `entra`) is a connector that borrows
it (`credential_of="microsoft"`) and asks for ITS scopes only — the Google pattern
(`auth/google.py`), written for Entra.

Flow hosted by oto, on the common pattern (`connectors/flow` + `auth/flow`):

1. "Sign in" on a card → `_start_flow_for(card)` returns the Microsoft dialog URL,
   asking for the identity plus the card's scopes (`scopes_for`), with a signed
   `state` that carries the identity, the card (`c`), the directory (`t`) and the tier
   (`s`, `g`: member, org or team);
2. Microsoft sends the browser back to `/api/microsoft/oauth/callback`
   (`api/oauth_returns.py`); the callback hands the code to the front, which
   completes with its own token (`auth/flow.py`); the code then becomes a refresh token;
3. the refresh token goes to the vault under `microsoft`, MEMBER tier by default: the
   person acts with THEIR Microsoft 365 rights, no more and no less.

**An account of the org or of a team** (decision of 15/10/2026,
`docs/partage-de-compte.md` concept 1): an org admin (`scope=org`) or the lead of the
ACTIVE team (`scope=group`) connects an account ON BEHALF of it (`scope_target`, checked at
the start and again at the return). The row lives at the org or team tier, survives the
departure of whoever connected it, and serves the members WITHOUT being named, after their
own accounts: the cascade's team then org rungs (`byo_org`), where an account is never a
loan (no `lent_by`). Two accounts at the same tier and no `_account` = the cascade's named
ambiguity — no default is set by itself there, an admin picks one
(`oto_identity op=set scope=org|group`). The token carries every consent this Microsoft
account gave oto, the holder's personal ones included: the row keeps only what ITS
consents asked for, plus the administrator tier of those services (`_borne_partagee`),
and so does every renewal. Removed by its admin:
`DELETE /api/settings/api-keys/microsoft?scope=org|group&account=…`.

**Incremental consent.** Entra ACCUMULATES the consents of one account for one
application: authorizing Outlook after SharePoint yields ONE refresh token that
knows both, on the same vault row (recognized by its `microsoft_id`). `meta.scopes`
is the normalized union of what was granted (`scopes.normalize`); it is refreshed
from `grant.scope` at every renewal — an administrator's consent given later is seen
there without reconnecting. `services_granted(meta.scopes)` says which services an
account has authorized; a service tool refuses an account that has not authorized
ITS service, naming the card to open — never a mute 403 from Graph.

**Renewal.** An access token lives one hour; `access_token_for` requests it again
with `scopes.REFRESH` (`.default`: everything already consented) — never a list,
which would fail with AADSTS65001 as soon as it names a scope that was not
consented, and be taken for a dead grant. ⚠️ Entra ROTATES the refresh token: the new
one replaces the old one in the vault at every renewal, on THIS account's row. The
access token never goes to the database: it lives in a process cache, keyed by the
hash of the row and of its refresh token (a reconnection invalidates it by itself).
A dead authorization marks THIS account's row, not the others.

**The directory (`tenant`).** By default, the dialog signs in on `organizations`: any
work or school account, in its home directory. A person who is a GUEST of a client's
directory (a personal Microsoft account, or another company's account) must sign in
on THAT directory: the flow takes an optional `tenant` value (the client's domain, its
directory ID, or the address of one of its SharePoint sites, `normalize_tenant`),
carried by the signed state, used for the dialog and the code exchange, and kept in
`meta.tenant` — the renewal goes back to that same directory.

**Multiple accounts** (oto-backend#23): one vault row PER ACCOUNT, `account` = its
lowercase address (followed by the directory in brackets for a connection on a
client's directory), the Microsoft account (`id` from `/me`) in meta. The rest is the
GENERIC mechanics of multi-account connectors (`cardinality="multi"`): choice via
`_account=`, default via `oto_identity(op='set')`, refusal that otherwise names the
accounts (`access.resolve_credential`), removal via
`DELETE /api/settings/api-keys/microsoft?account=…`.

**A LENT account serves only when the call names it** (`_account=`, or an explicit
`_instance=`): never implicitly. A borrower with no account of her own was served a
colleague's mailbox without knowing it, then switched to her own the moment she linked
one, in the same conversation, with no signal. Without a name and without an own
account, the call is refused (`account_required`) and names the lent accounts with
their owner; every response says which account served and, for a loan, whose it is
(`_account` + `lent_by`, `middleware/call_context._echo_account`). The rule is the
COMMON one (`access/prets.py`), Microsoft its first user.

**Administrator approval.** Many organizations forbid a person to consent alone:
`admin_consent_url` builds the link that a client's administrator opens to approve
oto's permissions for their whole directory (state of a dedicated audience, valid
seven days), served by the capability `me.microsoft_admin_consent`
(`POST /api/me/connectors/microsoft/admin-consent`, tool `microsoft_admin_consent`). Its
return writes nothing (`api/microsoft._retour_approbation`). The link also carries each
service's TIER that no card requests (`admin_scopes`: Teams' channel reading, said on
its card; Outlook's shared mailboxes, on demand only), seen in `meta.scopes` at the next
renewal.

⚠️ The coordinates of oto's Microsoft application (multi-tenant, registered in the
operator's directory) are set by the operator under the connector `microsoft`:
`client_id` at the PLATFORM scope of `connector_settings`, `client_secret` in the vault,
encrypted (`auth/app_instance`).
"""
from __future__ import annotations

import dataclasses
import hashlib
import logging
import re
import threading
import time
from datetime import datetime, timezone
from typing import NamedTuple, Optional
from urllib.parse import urlsplit

from .. import credentials_store, status_hints
from ..connectors import flow as connector_flow
from ..connectors import health as connector_health
from ..connectors import link as connector_link
from . import flow as oauth_flow
from .app_instance import commande

logger = logging.getLogger("oto_mcp.auth.microsoft")

#: The ACCOUNT carrier: vault, callback, application coordinates.
CONNECTOR = "microsoft"

#: Each service → the name of its scopes in the lib (`oto.tools.microsoft.scopes`).
#: Its flow, link state and identity backend are derived from the REGISTRY
#: (`credential_of`): a service whose card is not declared (`providers/`) has none.
SERVICE_SCOPES: dict[str, str] = {
    "sharepoint": "FILES",
    "outlook": "MAIL",
    "outlook_calendar": "CALENDAR",
    "teams": "TEAMS",
    "onenote": "NOTES",
    "entra": "DIRECTORY",
    "powerbi": "POWERBI",
}
SERVICES: tuple[str, ...] = tuple(SERVICE_SCOPES)
SERVICE_LABELS = {"sharepoint": "SharePoint & OneDrive", "outlook": "Outlook",
                  "outlook_calendar": "Outlook Calendar", "teams": "Teams",
                  "onenote": "OneNote", "entra": "Microsoft 365 directory",
                  "powerbi": "Power BI"}
#: The services whose scopes belong to ANOTHER Entra resource than Graph (each named by
#: the lib's scopes that ask a token for it). Entra gives one token per resource: a
#: consent may name several, a token request only one — so such a service's token is
#: asked apart, from the same refresh token, and never mixed with Graph scopes.
SERVICE_RESOURCE: dict[str, str] = {"powerbi": "POWERBI_REFRESH"}
#: The services whose OWN scopes need a tenant administrator (the organization's
#: directory): an approval link covers them only when asked for by name, or from their
#: card — never in the default « approve oto for the whole organization », which would
#: otherwise open the directory to every member who connects a card.
ADMIN_ONLY_SERVICES: frozenset[str] = frozenset({"entra"})
#: A service's ADMINISTRATOR tier: the lib's scopes that no card requests at connection
#: (only a tenant administrator can grant them, `admin_consent_url`), what they open,
#: checked at use by the service's tools (`has_scopes`). Teams: reading channel messages.
#: The card SAYS when it is missing (`_etape_manquante_for`): the gesture is part of the
#: service's ordinary use.
SERVICE_ADMIN_TIER: dict[str, tuple[str, str]] = {
    "teams": ("TEAMS_ADMIN", "reading channel messages"),
}
#: A service's ON-DEMAND tier: the same mechanics as `SERVICE_ADMIN_TIER` (in the approval
#: link, kept by every renewal, checked at use), but the card NEVER mentions it — a
#: gesture few accounts need, which would otherwise be a standing "approval required"
#: on every card. Never in `scopes_for` either: a directory that has already approved
#: the service would send every person back to their administrator at the next
#: connection, and `services_granted` would stop recognizing the accounts already
#: connected. Outlook: reading a shared or delegated mailbox (`MAIL_SHARED`).
SERVICE_ON_DEMAND_TIER: dict[str, tuple[str, str]] = {
    "outlook": ("MAIL_SHARED", "reading a shared or delegated mailbox"),
}
_TIERS: dict[str, tuple[str, str]] = {**SERVICE_ADMIN_TIER, **SERVICE_ON_DEMAND_TIER}
#: What a service adds to the refusal of an account the call NAMES and that is none of
#: the person's (`access.CompteIntrouvable`, `resolve_account`), `{account}` the name
#: given. Outlook: an address that is not a connected account is often a shared or
#: delegated mailbox — read with `mailbox`, never connected as an account.
SERVICE_UNKNOWN_ACCOUNT_HINT: dict[str, str] = {
    "outlook": ("If `{account}` is a shared or delegated mailbox the person was given "
                "access to in Exchange, read it with `mailbox=\"{account}\"` (read "
                "only) instead of `_account`."),
}

_AUD = "microsoft"
#: The administrator's approval: its own audience — a person's state is never worth an
#: approval, nor the reverse — and seven days of validity, the time for the link to
#: reach the client's administrator and be opened.
_AUD_ADMIN = "microsoft_admin"
ADMIN_LINK_TTL = 7 * 24 * 3600
_CALLBACK_PATH = "/api/microsoft/oauth/callback"

#: The default directory: any work or school account, in its home directory.
_ANNUAIRE_PAR_DEFAUT = "organizations"

#: `client_id` is a public setting, `client_secret` lives in the vault (`auth/app_instance`).
_REGLAGES = ("client_id", "client_secret")


# {opaque key: (access_token, epoch expiry)} — never in the database.
_JETONS: dict[str, tuple[str, float]] = {}
_VERROU = threading.Lock()


class MicrosoftReauthRequired(RuntimeError):
    """The person's authorization is dead: they must reconnect."""


def _coeur():
    """oto-core's `oto.tools.microsoft`, imported AT CALL TIME — the connector stays
    mounted (and refuses, saying so) when the pinned tag does not carry it."""
    import importlib

    try:
        return importlib.import_module("oto.tools.microsoft")
    except ImportError as e:
        raise RuntimeError(
            "The Microsoft 365 connectors are not installed on this instance: their "
            "core lives in oto-core and the pinned tag does not ship it. This is an "
            "instance configuration issue, not your account — tell the operator. "
            f"Detail: {e}") from e


def graph_session(service: str):
    """The guarded `requests.Session` (`egress_transport`) every request of a Microsoft
    client goes out through — Graph and Power BI, the token travelling with each request,
    never on the session (oto-core v1.255.0). The destination is the library's own,
    fixed in its code and public: no exception of `OTO_EGRESS_ALLOW` can serve it, so
    the holder is `egress.AUCUN` — none is granted, whatever the account's row
    (`docs/connector-vault.md` §Egress). One new session per client."""
    from .. import egress, egress_transport

    return egress_transport.session(connector=service, field="base_url",
                                    titulaire=egress.AUCUN)


# --- scopes, per service -------------------------------------------------------

def _scopes():
    return _coeur().scopes


def service_scopes(service: str) -> tuple[str, ...]:
    """The lib's scopes of ONE service (full Graph URIs). An unknown service is
    refused: nothing here guesses a scope."""
    if service not in SERVICE_SCOPES:
        raise RuntimeError(f"\"{service}\" is not a known Microsoft service.")
    return tuple(getattr(_scopes(), SERVICE_SCOPES[service]))


def scopes_for(connector: str) -> tuple[str, ...]:
    """The scopes THIS consent requests: the identity, then the card's own —
    nothing more for the account (`microsoft`), whose services add theirs one by one."""
    identite = tuple(_scopes().IDENTITY)
    if connector == CONNECTOR:
        return identite
    return identite + service_scopes(connector)


def _normalises(scopes) -> frozenset:
    """A `scope` string (Entra's, or the one stored in `meta.scopes`) as short names."""
    if not scopes:
        return frozenset()
    return _scopes().normalize(scopes if isinstance(scopes, str) else " ".join(scopes))


def services_granted(scopes) -> list[str]:
    """The services whose scopes ALL appear in `scopes` (string or list) — what an
    account has actually authorized, in service order."""
    have = _normalises(scopes)
    if not have:
        return []
    short = _scopes().short
    return [svc for svc in SERVICES if short(service_scopes(svc)) <= have]


def has_scopes(meta: dict, scopes: tuple[str, ...]) -> bool:
    """Does this account (its vault `meta`) hold ALL these scopes? For a permission
    that no card requests at connection — a service's administrator tier
    (`admin_scopes`), granted by a tenant administrator (`admin_consent_url`) and
    checked at use by the service's tools."""
    return _scopes().short(tuple(scopes)) <= _normalises((meta or {}).get("scopes"))


def admin_scopes(service: str) -> tuple[str, ...]:
    """The lib's scopes of `service`'s administrator tier, signalled
    (`SERVICE_ADMIN_TIER`) or on demand (`SERVICE_ON_DEMAND_TIER`) — none for a
    service that has no such tier."""
    if service not in _TIERS:
        return ()
    return tuple(getattr(_scopes(), _TIERS[service][0]))


def admin_tier_gesture(service: str) -> str:
    """What `service`'s administrator tier opens (« reading channel messages ») — the
    words of a refusal at use. Raises `KeyError` for a service without a tier."""
    return _TIERS[service][1]


def _union(ancien, nouveau) -> str:
    """The normalized union of two `scope` strings, sorted — what `meta.scopes` stores."""
    return " ".join(sorted(_normalises(ancien) | _normalises(nouveau)))


def _ressource(scope: str) -> Optional[str]:
    """The Entra resource of a short scope name: `graph` for a Graph one (short),
    its URI root for another resource's (`https://analysis.windows.net/powerbi/api`),
    None for an OpenID Connect scope, which belongs to none."""
    if scope in _scopes().OIDC:
        return None
    return scope.rsplit("/", 1)[0] if "://" in scope else "graph"


def _par_ressource(ancien, nouveau) -> frozenset:
    """What a renewal says replaces what was known FOR THE RESOURCES IT SPEAKS OF, and
    only those: a Graph token lists Graph scopes only, a Power BI one Power BI scopes
    only — replacing the whole set would forget the other resource at each renewal."""
    neuf = _normalises(nouveau)
    touchees = {_ressource(s) for s in neuf} - {None}
    # An OpenID Connect scope follows the renewal, as before: only another RESOURCE's
    # scopes are kept — an account on Graph alone is stored exactly as it always was.
    return neuf | {s for s in _normalises(ancien)
                   if _ressource(s) is not None and _ressource(s) not in touchees}


def _jeton_scopes(service: Optional[str]) -> tuple[str, ...]:
    """The scopes of a TOKEN request for `service`: its own resource's `.default` for a
    service outside Graph, Graph's otherwise (everything already consented)."""
    nom = SERVICE_RESOURCE.get(service or "", "REFRESH")
    return tuple(getattr(_scopes(), nom))


def _graph_seul(scopes: tuple[str, ...]) -> tuple[str, ...]:
    """The scopes of a consent that a GRAPH token request may name (the code exchange):
    the others' resource is asked apart (`_jeton_scopes`)."""
    return tuple(s for s in scopes
                 if _ressource(next(iter(_scopes().short((s,))))) in ("graph", None))


# --- the directory -------------------------------------------------------------

_GUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
_DOMAINE = re.compile(r"^(?=.{4,253}$)[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
                      r"(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+$")
# `<x>.sharepoint.com`, `<x>-my.sharepoint.com` (OneDrive), `<x>-admin.sharepoint.com`.
_SHAREPOINT = re.compile(r"^([a-z0-9][a-z0-9-]*?)(?:-my|-admin)?\.sharepoint\.com$")
_ATTENDU = ("expected the client's Microsoft domain (contoso.onmicrosoft.com or "
            "contoso.com), its directory ID, or the address of one of its SharePoint sites")


def normalize_tenant(valeur: Optional[str]) -> Optional[str]:
    """The directory a connection signs in to, from what the person typed — `None` for
    the default directory (`organizations`). Raises `ValueError` (message to show).

    A SharePoint address (`https://contoso.sharepoint.com/sites/…`) gives
    `contoso.onmicrosoft.com`: a CONVENTION — the initial domain of a Microsoft 365
    directory is named like its SharePoint host — true almost always, not always (a
    renamed tenant keeps its old host). If Entra does not know the domain, its
    dialog says so; the client's administrator gives the right domain or the directory
    ID (Entra admin center, Overview)."""
    v = (valeur or "").strip().lower()
    if not v:
        return None
    if "/" in v:
        hote = urlsplit(v if "://" in v else f"https://{v}").hostname or ""
        m = _SHAREPOINT.match(hote)
        if not m:
            raise ValueError(f"Client directory {valeur!r} not understood: {_ATTENDU}.")
        return f"{m.group(1)}.onmicrosoft.com"
    m = _SHAREPOINT.match(v)
    if m:
        return f"{m.group(1)}.onmicrosoft.com"
    if v == _ANNUAIRE_PAR_DEFAUT:
        return None
    if v in ("common", "consumers"):
        raise ValueError(
            f"Client directory {valeur!r} is not accepted: SharePoint, Outlook and Teams "
            f"need an organization's directory — {_ATTENDU}.")
    if _GUID.match(v) or _DOMAINE.match(v):
        return v
    raise ValueError(f"Client directory {valeur!r} not understood: {_ATTENDU}.")


def annuaire(tenant: Optional[str]) -> str:
    """The `tenant` the lib receives: the connection's directory, or `organizations`."""
    return tenant or _ANNUAIRE_PAR_DEFAUT


# --- the application's coordinates -------------------------------------------

def _reglages() -> dict:
    """Read at the start of a flow, on return from a consent, and at the RENEWAL of an
    access token (once per hour per person) — `auth/app_instance`."""
    from . import app_instance

    return app_instance.reglages(CONNECTOR, _REGLAGES)


def coordonnees_manquantes() -> list[str]:
    from . import app_instance

    return app_instance.manquantes(CONNECTOR, _REGLAGES)


def app() -> dict:
    """The instance's `{client_id, client_secret}`, or a refusal that NAMES what is missing."""
    manquantes = coordonnees_manquantes()
    if manquantes:
        # The operator's command goes to the logs, never to the person: this text is
        # shown as is on the card of a client who can do nothing with it.
        logger.warning("microsoft: application not configured, missing %s — set with %s",
                       ", ".join(manquantes), commande("microsoft"))
        raise RuntimeError(
            f"Microsoft 365 is not available on this instance yet: its Microsoft "
            f"application is not registered (missing {', '.join(manquantes)}). Nothing "
            f"to do on your account — contact support, the instance operator has to set "
            f"it up.")
    poses = _reglages()
    return {"client_id": poses["client_id"], "client_secret": poses["client_secret"]}


def app_disponible(sub: str) -> bool:
    del sub
    return not coordonnees_manquantes()


# --- the signed state --------------------------------------------------------

class EtatConnexion(NamedTuple):
    """What a person's state carries to the callback; `scope`/`group` = the tier written."""
    sub: str
    org: int
    app: str
    connector: str
    tenant: Optional[str]
    scope: str = "member"
    group: Optional[int] = None
    jti: str = ""


class EtatApprobation(NamedTuple):
    """What an administrator's approval state carries to the callback."""
    sub: str
    org: int
    app: str
    connector: str
    services: tuple[str, ...]
    jti: str = ""


def _cartes() -> tuple[str, ...]:
    return (CONNECTOR, *SERVICES)


def _ctx_org(sub: str) -> int:
    from .. import access  # lazy: avoids any import cycle at boot

    org = access.current_org(sub)
    if org is None:
        raise RuntimeError(
            "No org in context — cannot scope the Microsoft connection. Sign in "
            "again and retry.")
    return org


def make_state(sub: str, org_id: int, return_app: str = "", connector: str = CONNECTOR,
               tenant: Optional[str] = None, scope: str = "member",
               group: Optional[int] = None) -> str:
    """`connector` (`c`): WHICH card requested the consent — the callback returns
    there. `tenant` (`t`): the directory the dialog signed in to — the code is
    exchanged there, and the vault keeps it for the renewal. `scope` (`s`) and `group`
    (`g`): the tier the account is written at."""
    return oauth_flow.sign_state(_AUD, {"sub": sub, "org": org_id, "app": return_app,
                                        "c": connector, "t": tenant, "s": scope,
                                        "g": group, "jti": oauth_flow.new_jti()})


def verify_state(state: Optional[str]) -> Optional[EtatConnexion]:
    """The state's content if it is valid and issued FOR this flow, otherwise None."""
    data = oauth_flow.read_state(_AUD, state)
    if not data:
        return None
    sub, org, return_app = data.get("sub"), data.get("org"), data.get("app")
    connector, tenant = data.get("c"), data.get("t")
    if not isinstance(sub, str) or not isinstance(org, int) or connector not in _cartes():
        return None
    if tenant is not None and not isinstance(tenant, str):
        return None
    scope, group = data.get("s") or "member", data.get("g")
    if scope not in _PALIERS or (scope == "group" and not isinstance(group, int)):
        return None
    jti = data.get("jti")
    if not isinstance(jti, str) or not jti:
        return None
    return EtatConnexion(sub, org, oauth_flow.resolve_return_app(
        return_app if isinstance(return_app, str) else ""), connector, tenant, scope,
        group if scope == "group" else None, jti)


def verify_admin_state(state: Optional[str]) -> Optional[EtatApprobation]:
    """An administrator's approval state (its own audience, seven days, single-use
    `jti`), or None."""
    data = oauth_flow.read_state(_AUD_ADMIN, state, ttl=ADMIN_LINK_TTL)
    if not data:
        return None
    sub, org, return_app = data.get("sub"), data.get("org"), data.get("app")
    connector, services = data.get("c"), data.get("s")
    if (not isinstance(sub, str) or not isinstance(org, int) or connector not in _cartes()
            or not isinstance(services, list) or not services
            or any(s not in SERVICES for s in services)):
        return None
    jti = data.get("jti")
    if not isinstance(jti, str) or not jti:
        return None
    return EtatApprobation(sub, org, oauth_flow.resolve_return_app(
        return_app if isinstance(return_app, str) else ""), connector, tuple(services), jti)


# --- starting the flow -------------------------------------------------------

def build_auth_url(sub: str, return_app: str = "", connector: str = CONNECTOR,
                   tenant: Optional[str] = None, scope: str = "member",
                   login_hint: Optional[str] = None) -> str:
    """The Microsoft dialog URL — for the account, or for ONE service (identity +
    its scopes, `scopes_for`), on the directory `tenant` (already normalized), for the
    tier `scope` (`scope_target`: raises `PermissionError`/`ValueError`). `login_hint`
    pre-fills the address (a reconnection: `reconnection_target`)."""
    group = scope_target(sub, scope)
    org_id = _ctx_org(sub)
    return _coeur().auth.authorize_url(
        app()["client_id"], oauth_flow.redirect_uri(_CALLBACK_PATH),
        make_state(sub, org_id, oauth_flow.resolve_return_app(return_app), connector,
                   tenant, scope, group),
        scopes=scopes_for(connector), tenant=annuaire(tenant), login_hint=login_hint)


def reconnection_target(sub: str, account: str) -> tuple[str, Optional[str]]:
    """The address and directory to reconnect the person's linked account `account`
    with: the dialog is pre-filled with ITS address, on ITS directory (a guest connected
    on a client's directory must come back there, or Entra serves another account). The
    callback recognizes the account by its Microsoft `id` (`persist_grant`): its row,
    default status and loans stay. Raises `LookupError` for an account she has not linked."""
    meta = next((c.get("meta") or {} for c in _comptes(_ctx_org(sub), sub)
                 if c["account"] == account), None)
    if meta is None:
        raise LookupError(f"No linked Microsoft account named `{account}` to reconnect.")
    return meta.get("email") or "", meta.get("tenant")


_PALIERS = ("member", "org", "group")


def scope_target(sub: str, scope: str) -> Optional[int]:
    """The team a connection at `scope` is written for (None for the person or the org).
    Raises `ValueError` for an unknown tier, `PermissionError` unless `sub` administers
    it: org admin for the org, lead of the ACTIVE team for the team (Google's rule)."""
    from .. import access
    if scope not in _PALIERS:
        raise ValueError(f"invalid scope: {scope!r} (expected 'member', 'org' or 'group')")
    if scope == "member":
        return None
    group = access.current_group(sub) if scope == "group" else None
    if scope == "group" and group is None:
        raise PermissionError("No active team: choose the team before connecting a "
                              "Microsoft account on its behalf.")
    _exiger_admin(sub, _ctx_org(sub), scope, group)
    return group


def _exiger_admin(sub: str, org_id: int, scope: str, group: Optional[int]) -> None:
    from .. import roles
    if scope == "org" and not roles.is_org_admin(sub, org_id):
        raise PermissionError("Only an organization admin connects a Microsoft account "
                              "on behalf of the whole organization.")
    if scope == "group" and not roles.can_admin_group(sub, int(group)):
        raise PermissionError("Only a team lead connects a Microsoft account on behalf "
                              "of the team.")


def admin_consent_url(sub: str, services: tuple[str, ...], tenant: Optional[str] = None,
                      return_app: str = "", connector: Optional[str] = None) -> str:
    """The link a client's ADMINISTRATOR opens to approve, for their whole directory,
    the permissions of `services`, their administrator tier included (`admin_scopes`:
    Teams' `TEAMS_ADMIN`, which reading channel messages needs; Outlook's `MAIL_SHARED`,
    which reading a shared or delegated mailbox needs). Nobody's token comes
    out of it: each person still connects from the card afterwards. `tenant` (normalized): the client's directory;
    without it, the administrator's own. `connector`: the card the answer returns to
    (default: the first service). Valid seven days (`ADMIN_LINK_TTL`)."""
    services = tuple(dict.fromkeys(services))
    inconnus = [s for s in services if s not in SERVICES]
    if not services or inconnus:
        raise ValueError(f"Unknown Microsoft service(s): {', '.join(inconnus) or '(none)'}"
                         f" — expected among {', '.join(SERVICES)}.")
    connector = connector or services[0]
    if connector not in _cartes():
        raise ValueError(f"\"{connector}\" is not a Microsoft card.")
    org_id = _ctx_org(sub)
    demandes = list(_scopes().IDENTITY)
    for svc in services:
        demandes += service_scopes(svc) + admin_scopes(svc)
    state = oauth_flow.sign_state(_AUD_ADMIN, {
        "sub": sub, "org": org_id, "app": oauth_flow.resolve_return_app(return_app),
        "c": connector, "s": list(services), "jti": oauth_flow.new_jti()})
    return _coeur().auth.admin_consent_url(
        app()["client_id"], oauth_flow.redirect_uri(_CALLBACK_PATH), state,
        scopes=tuple(dict.fromkeys(demandes)), tenant=annuaire(tenant))


def _services_par_defaut(connector: Optional[str]) -> tuple[str, ...]:
    """What an approval link covers when nobody named `services`: the SERVICE of the
    card that asked for it, alone — an approval asked from the SharePoint card never
    makes the administrator approve OneNote, which their directory may never have
    approved, and which would block the person for a service she did not ask for. From
    the account's card (`microsoft`) or from no card: every Microsoft service but those
    of `ADMIN_ONLY_SERVICES` (the directory) and `SERVICE_RESOURCE` (Power BI: in a
    directory that has no subscription to it, Entra could refuse the whole approval)."""
    if connector in SERVICES:
        return (connector,)
    return tuple(s for s in SERVICES
                 if s not in ADMIN_ONLY_SERVICES and s not in SERVICE_RESOURCE)


def admin_approval(sub: str, services: Optional[list[str]] = None,
                   tenant: Optional[str] = None, return_app: str = "",
                   connector: Optional[str] = None) -> dict:
    """The administrator's approval link, as the card serves it: `{url, services,
    tenant, expires_at}`. `services` defaults to the service of the card `connector`
    (`_services_par_defaut`), its administrator tier included (`admin_scopes`: asked from
    the Outlook card, the link also approves reading shared or delegated mailboxes);
    `connector` is the card the answer returns to (when none is named: the card of the
    first of `services`, the SharePoint card when no service is named either); `tenant` is
    what the person typed (domain, directory ID, SharePoint address — `normalize_tenant`),
    `organizations` when empty. Raises `ValueError` (unknown service, card or directory),
    `RuntimeError` (application not configured)."""
    choisis = tuple(services) if services else _services_par_defaut(connector)
    annuaire_choisi = normalize_tenant(tenant)
    # Without a card, the answer returns to the card of the first service approved
    # (an approval of Outlook lands on Outlook, not on SharePoint); SharePoint only
    # when nothing names a service.
    carte = connector or (choisis[0] if services and choisis[0] in SERVICES
                          else "sharepoint")
    url = admin_consent_url(sub, choisis, annuaire_choisi, return_app, carte)
    expire = datetime.fromtimestamp(time.time() + ADMIN_LINK_TTL, tz=timezone.utc)
    return {"url": url, "services": list(dict.fromkeys(choisis)),
            "tenant": annuaire(annuaire_choisi), "expires_at": _iso(expire)}


_PARAM_TENANT = connector_flow.FlowParam(
    name="tenant", label="Client directory (optional)", required=False,
    help="for a guest account: the client's Microsoft domain (contoso.onmicrosoft.com "
         "or contoso.com), its directory ID, or the address of one of its SharePoint sites")


def _start_flow_for(connector: str):
    """The "connect" action of ONE card: the account, or a service bounded to its
    scopes, on the directory the person may name."""
    def start(ctx, values: dict) -> "connector_flow.FlowStart":
        from ..capabilities._types import AuthzDenied

        values = values or {}
        try:
            tenant = normalize_tenant(values.get("tenant"))
        except ValueError as e:
            raise AuthzDenied(400, "invalid_tenant", str(e))
        # `account` (hidden, like `scope`): « Reconnect » on the line of an account of
        # hers — the dialog targets that account, on its directory.
        login_hint = None
        if values.get("account"):
            if (values.get("scope") or "member") != "member":
                raise AuthzDenied(400, "invalid_scope",
                                  "Only an account of your own is reconnected by name.")
            try:
                login_hint, tenant = reconnection_target(ctx.sub, values["account"])
            except LookupError as e:
                raise AuthzDenied(404, "account_not_found", str(e))
        try:
            # `scope` is a HIDDEN key like `app` (Google, Salesforce): never a form field.
            return connector_flow.FlowStart(auth_url=build_auth_url(
                ctx.sub, values.get("app") or "", connector, tenant,
                values.get("scope") or "member", login_hint=login_hint))
        except PermissionError as e:
            raise AuthzDenied(403, "scope_forbidden", str(e))
        except ValueError as e:
            raise AuthzDenied(400, "invalid_scope", str(e))
        except RuntimeError as e:
            raise AuthzDenied(503, "oauth_misconfigured", str(e))
    return start


def declared_services() -> list[str]:
    """The services whose card the REGISTRY declares (`credential_of="microsoft"`)."""
    from .. import providers

    return [c.name for c in providers._REGISTRY_LIST
            if c.credential_of == CONNECTOR and c.name in SERVICE_SCOPES]


connector_flow.declare(
    CONNECTOR,
    start=_start_flow_for(CONNECTOR),
    params=(_PARAM_TENANT,),
    label="Link a Microsoft 365 account",
    callback_path=_CALLBACK_PATH,
    app_ready=app_disponible,
)
for _svc in declared_services():
    connector_flow.declare(
        _svc,
        start=_start_flow_for(_svc),
        params=(_PARAM_TENANT,),
        label=f"Authorize {SERVICE_LABELS[_svc]}",
        callback_path=_CALLBACK_PATH,
        app_ready=app_disponible,
    )


# --- the vault ---------------------------------------------------------------

def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _scope(org_id: int, sub: str, scope: str = "member",
           group: Optional[int] = None) -> tuple[str, str]:
    return credentials_store.entity_for_scope(scope, org_id, sub, group)


def _cause_entra(e: Exception) -> str:
    """Entra's reason for a refused refresh, as the lib reads it (`AADSTS…: <first line>`),
    bounded: `code` alone when the text says nothing more, a generic phrase without either."""
    texte = str(e).split("): ", 1)[-1].strip()
    code = getattr(e, "code", None)
    if code and code not in texte:
        texte = f"{code}: {texte}" if texte else code
    return texte[:300] or "expired, revoked, or the password changed"


def _cle(ligne: tuple, refresh_token: str) -> str:
    """Cache key: the row (entity AND account) and its refresh token, hashed
    (never a clear-text secret as a key). A reconnection changes the refresh token,
    hence the key."""
    return hashlib.sha256("|".join((*ligne, refresh_token)).encode()).hexdigest()


def _garder(ligne: tuple, grant) -> None:
    with _VERROU:
        _JETONS[_cle(ligne, grant.refresh_token)] = (
            grant.access_token, time.time() + int(grant.expires_in))


def _comptes(org_id: int, sub: str) -> list[dict]:
    """The Microsoft accounts linked by the person in this org (no secret)."""
    entity_type, entity_id = _scope(org_id, sub)
    return credentials_store.list_accounts(entity_type, entity_id, CONNECTOR)


def finish_connection(etat: EtatConnexion, code: str) -> dict:
    """The callback's work: the code against a grant, on the state's directory and
    with the card's scopes, then the vault at the state's tier. Synchronous (DB + HTTP).
    A shared tier is re-checked here: a right lost since the start writes nothing."""
    if etat.scope != "member":
        _exiger_admin(etat.sub, etat.org, etat.scope, etat.group)
    coordonnees = app()
    coeur = _coeur()
    grant = coeur.auth.exchange_code(
        coordonnees["client_id"], coordonnees["client_secret"], code,
        oauth_flow.redirect_uri(_CALLBACK_PATH),
        scopes=_graph_seul(scopes_for(etat.connector)), tenant=annuaire(etat.tenant))
    if etat.connector in SERVICE_RESOURCE:
        # The consent named the other resource; the exchange could only ask Graph. Its
        # own token, from the refresh token just obtained, says what was granted there.
        autre = coeur.auth.refresh(
            coordonnees["client_id"], coordonnees["client_secret"], grant.refresh_token,
            scopes=_jeton_scopes(etat.connector), tenant=annuaire(etat.tenant))
        grant = dataclasses.replace(grant, refresh_token=autre.refresh_token,
                                    scope=f"{grant.scope} {autre.scope}")
    return persist_grant(etat.sub, etat.org, grant, tenant=etat.tenant, scope=etat.scope,
                         group=etat.group, connector=etat.connector)


def _borne_partagee(scopes, connector: Optional[str] = None) -> frozenset:
    """What a row of the org or a team may hold: its scopes, what THIS consent asks
    (`connector`), and the administrator tier of those services — never the holder's
    other consents, which the Entra token carries too."""
    permis = _normalises(scopes) | (_scopes().short(scopes_for(connector))
                                    if connector else frozenset())
    tiers = tuple(s for svc in services_granted(" ".join(permis)) for s in admin_scopes(svc))
    return permis | _scopes().short(tiers)


def persist_grant(sub: str, org_id: int, grant, tenant: Optional[str] = None,
                  scope: str = "member", group: Optional[int] = None,
                  connector: str = CONNECTOR) -> dict:
    """Stores the account that has just connected, ALONGSIDE the others: the refresh
    token is the secret (`secret_kind="oauth"`), the identity read from `/me` goes into
    `meta`, with the union of the granted scopes and the directory (`tenant`).

    The account is recognized by its Microsoft `id`, not by its row name: a
    reconnection of the same account replaces ITS row, even if renamed
    (`oto_identity(op='rename')`); another account creates one, named by its
    lowercase address — followed by the directory in brackets on a client's directory
    (a guest's address is often the one of their own linked account). The first
    linked account is the default (Google rule) — not at the org or team tier, where an
    admin picks it; a reconnection keeps the row's default status and clears its health
    mark. `scope`/`group`: the tier written (`connector` bounds a shared row's scopes)."""
    me = _coeur().FilesClient(grant.access_token,
                              session=graph_session(connector)).get_me() or {}
    microsoft_id = me.get("id")
    adresse = (me.get("mail") or me.get("userPrincipalName") or "").strip()
    if not microsoft_id or not adresse:
        raise RuntimeError(
            "Microsoft did not say which account just connected (`/me` without `id` "
            "or without address): nothing was saved.")
    entity_type, entity_id = _scope(org_id, sub, scope, group)
    comptes = credentials_store.list_accounts(entity_type, entity_id, CONNECTOR)
    deja = next((c for c in comptes
                 if (c.get("meta") or {}).get("microsoft_id") == microsoft_id), None)
    if deja is not None:
        account = deja["account"]
    else:
        account = adresse.lower() + (f" ({tenant})" if tenant else "")
        if any(c["account"] == account for c in comptes):
            # Another Microsoft account was renamed to this name: overwriting it
            # would lose its connection.
            raise RuntimeError(
                f"Another linked Microsoft account already has the name `{account}`: "
                "rename it (oto_identity op='rename', connector='microsoft') then "
                "reconnect this one. Nothing was saved.")
    ancien = (deja or {}).get("meta") or {}
    partage = scope != "member"
    # Entra accumulates the consents: what this grant says, plus what was known.
    scopes = _union(ancien.get("scopes"), grant.scope)
    if partage:
        scopes = " ".join(sorted(_normalises(scopes)
                                 & _borne_partagee(ancien.get("scopes"), connector)))
    # The previous row's satellites follow, never its secret keys
    # (`credentials_store.public_meta`: a token stays in memory, a sealed satellite
    # stays with its row).
    meta = {**{k: v for k, v in credentials_store.public_meta(ancien).items()
               if not k.startswith("health_") and k != "tenant"},
            "email": adresse,
            "name": me.get("displayName"),
            "microsoft_id": microsoft_id,
            "scopes": scopes,
            "connected_at": _iso(datetime.now(timezone.utc)),
            "is_default": (bool(ancien.get("is_default")) if deja
                           else not comptes and not partage)}
    if tenant:
        meta["tenant"] = tenant
    credentials_store.set_credential(entity_type, entity_id, CONNECTOR,
                                     grant.refresh_token, set_by=sub, meta=meta,
                                     account=account)
    _garder((entity_type, entity_id, account), grant)
    logger.info("microsoft: account %s (org=%s, tier=%s)",
                "reconnected" if deja else "added", org_id, scope)
    return {"account": account, "email": adresse, "name": meta["name"]}


def lent_accounts(sub: str) -> list[dict]:
    """The Microsoft accounts a PEER lent to `sub` (`oto_instance op=lend`, ADR 0044):
    the common reach of a loan (`access.prets_de`) — lent to the person (`user:<sub>`,
    any org: the named loan is the consent), to a TEAM she belongs to or to the whole of
    her context org (`group:<id>`/`org:<id>`: same org, lender still a member and awake).
    Same shape as `_comptes` (no secret), plus `lent_by` (the lender's sub),
    `lender_org` and `via_group`/`via_org` (`{id, name}`); never the person's default.
    One entry per row: lent to her prevails over her team, her team over the org.

    The cascade's team and org rungs leave this carrier's loans alone
    (`prets.RESOLVEUR_PROPRE`): a loan to a team or to the org is served here, like a
    personal loan — only when the call names it."""
    from .. import access  # lazy
    return [{**c, "meta": {**c["meta"], "is_default": False}, "set_at": c.get("set_at")}
            for c in access.prets_de(sub, CONNECTOR)]


def _lent_for_call(sub: str, service: str, account: Optional[str]):
    """The resolution of a LENT account, when the person's own accounts resolve nothing
    for this call — under the COMMON rule (`access.pret_a_servir`): a loan serves ONLY
    when the call NAMES it (`account`, `_account=`), never the only loan by default;
    no name and a loan that covers `service` = a refusal (`account_required`) that names
    the lent accounts, their lender and team. The loan is re-guarded
    (`guard_instance_access`: still lent, lender not paused) and the row read by the
    instance path (`_instance=`), the one an explicit pin takes."""
    from .. import access, instance_refs, session_org
    nom = account or session_org.current_call_account()
    pretes = lent_accounts(sub)
    if not nom:   # the refusal only lists the loans that would serve THIS service
        pretes = [c for c in pretes
                  if service in services_granted((c.get("meta") or {}).get("scopes"))]
    c = access.pret_a_servir(pretes, nom, quoi=SERVICE_LABELS[service])
    if c is None:
        return None
    ref = instance_refs.parse_ref(instance_refs.make_member_ref(
        c["lender_org"], c["lent_by"], CONNECTOR, c["account"]))
    access.guard_instance_access(sub, ref)
    jeton = session_org.set_call_instance(ref)
    try:
        return access.resolve_credential(service, want="byo", sub=sub)
    finally:
        session_org.reset_call_instance(jeton)


def _with_unknown_account_hint(e: Exception, service: str) -> Exception:
    """`e`, or — an unknown NAMED account (`access.CompteIntrouvable`) on a service that
    declares a hint (`SERVICE_UNKNOWN_ACCOUNT_HINT`) — the same refusal, same class and
    same account, its message followed by that hint. The common resolution words the
    refusal for every connector; the service adds what only it knows."""
    from mcp.types import ErrorData

    from .. import access

    indice = SERVICE_UNKNOWN_ACCOUNT_HINT.get(service)
    if indice is None or not isinstance(e, access.CompteIntrouvable):
        return e
    return access.CompteIntrouvable(ErrorData(
        code=e.error.code, message=f"{e.error.message} {indice.format(account=e.account)}",
        data=e.error.data), e.account)


def resolve_account(sub: str, service: str, account: Optional[str] = None):
    """`(ResolvedCredential, meta)` of the account a call to `service` designates.

    The account is chosen by the COMMON resolution of multi-account connectors
    (`access.resolve_credential`, under the SERVICE called): `account` or the call's
    `_account=`, otherwise the account pinned by the project (on the service's card,
    otherwise on the account's), otherwise the only linked account, otherwise the
    default account, otherwise a refusal that names the accounts (`McpError`).
    The person's OWN accounts first, then those of her active team, then of her org (the
    cascade's rungs, unnamed); when they resolve nothing (none, or the named account is
    none of theirs), an account LENT by a peer — only the one the call NAMES
    (`_lent_for_call`), the single judge of Microsoft loans (`prets.RESOLVEUR_PROPRE`).
    A named account found nowhere is refused with the service's hint, if it has one
    (`_with_unknown_account_hint`)."""
    from .. import access  # lazy: avoids any import cycle at boot

    if service not in SERVICE_SCOPES:
        raise RuntimeError(f"\"{service}\" is not a known Microsoft service.")
    try:
        rc = access.resolve_credential(service, want="byo", sub=sub,
                                       account=account or None)
    except (access.CredentialUnavailable, access.CompteIntrouvable) as e:
        rc = _lent_for_call(sub, service, account)
        if rc is None:
            raise _with_unknown_account_hint(e, service)
    meta = next((a.get("meta") or {} for a in credentials_store.list_accounts(
        rc.entity_type, rc.entity_id, CONNECTOR) if a["account"] == (rc.account or "")),
        None)
    if meta is None:   # removed between the resolution and this read
        raise RuntimeError(f"The Microsoft account `{rc.account}` is no longer linked: "
                           "reconnect it from your connectors page.")
    return rc, meta


def access_token_for(sub: str, service: str, account: Optional[str] = None, *,
                     renew: bool = False) -> str:
    """A valid access token for the person, on the account the call designates
    (`resolve_account`), renewed if it expires in less than a minute.

    `renew=True` renews it whatever the cache holds: an administrator's approval given
    after the cached token was issued is only carried by a new one (and `meta.scopes`
    only learns it at a renewal). For a tool that has a reason to believe so — once per
    call, never in a loop.

    Refuses BEFORE any network call an account that has not authorized `service`,
    naming the card to open. Raises a `McpError` (no account, unknown account,
    ambiguity), `RuntimeError` (application not configured, service not authorized)
    or `MicrosoftReauthRequired` (dead authorization: THIS account's row is
    marked, the card says "needs reconnecting")."""
    rc, meta = resolve_account(sub, service, account)
    label = SERVICE_LABELS[service]
    if service not in services_granted(meta.get("scopes")):
        # The account exists but has not authorized THIS service: name the card to
        # open, not "reconnect" — Graph would answer a 403 without saying which.
        raise RuntimeError(
            f"The Microsoft account {rc.account} has not yet authorized {label}: "
            f"connect {label} from its card on your connectors page. Nothing was done.")
    ligne = (rc.entity_type, rc.entity_id, rc.account)
    # One cached token per row AND resource: a Graph token is refused by Power BI.
    ligne_jeton = ligne + ((SERVICE_RESOURCE[service],) if service in SERVICE_RESOURCE
                           else ())
    refresh_token = rc.key
    with _VERROU:
        cached = _JETONS.get(_cle(ligne_jeton, refresh_token))
    if cached and cached[1] > time.time() + 60 and not renew:
        return cached[0]

    return _renouveler(ligne, ligne_jeton, service, refresh_token, meta)


def _renouveler(ligne: tuple, ligne_jeton: tuple, service: str, refresh_token: str,
                meta: dict, *, reprise: bool = False) -> str:
    """Renews and applies the answer to the row only if it still carries the token that was
    sent. Replaced meanwhile by the SAME Microsoft account (`meta.microsoft_id`: a
    concurrent call rotated it, or the person reconnected): a renewed token serves this
    call and is not stored; a refusal is tried again once, with the row's token. Removed,
    another account, or unknown: refused."""
    from . import ligne_relue
    from ..db import _connect

    entity_type, entity_id, account = ligne
    cle = (entity_type, entity_id, CONNECTOR, account)
    label = SERVICE_LABELS[service]
    coeur = _coeur()
    coordonnees = app()
    refus = message = None
    try:
        grant = coeur.auth.refresh(coordonnees["client_id"], coordonnees["client_secret"],
                                   refresh_token, scopes=_jeton_scopes(service),
                                   tenant=annuaire(meta.get("tenant")))
    except coeur.MicrosoftGrantExpired as e:
        # Entra's own words name the cause (AADSTS50173 password changed or sessions
        # revoked, AADSTS700082 inactivity…): without them, nobody can say afterwards
        # why an account was cut. First line only (the lib drops Trace ID and timestamp).
        cause = _cause_entra(e)
        logger.warning("microsoft: refresh refused for %s (%s)", account, cause)
        refus = e
        message = (f"Microsoft no longer accepts the sign-in of `{account}` "
                   f"(Entra: {cause}). Reconnect it with the « Reconnect » "
                   f"button on its line, card « {label} » of the connectors page: its "
                   "default setting and its loans are kept.")
    with _connect() as conn:
        relue = credentials_store.get_credential_for_update(conn, *cle)
        meme = relue is not None and relue["secret"] == refresh_token
        if meme and refus is not None:
            connector_health.mark_rejected(*cle, message, conn=conn)
        elif meme:
            credentials_store.remplacer_secret(conn, *cle, attendu=refresh_token,
                                               nouveau=grant.refresh_token)
            # `.default` returns everything consented TODAY: an administrator's approval
            # given since the connection appears here, with no reconnection.
            if grant.scope:
                connus = _par_ressource(relue["meta"].get("scopes"), grant.scope)
                if entity_type != credentials_store.MEMBER:
                    connus &= _borne_partagee(relue["meta"].get("scopes"))
                connus = " ".join(sorted(connus))
                if connus != relue["meta"].get("scopes"):
                    credentials_store.update_meta(*cle, {"scopes": connus}, conn=conn)
    if meme:
        if refus is not None:  # raised once the transaction is committed: the mark stays
            raise MicrosoftReauthRequired(message) from refus
        # A successful renewal clears THIS account's "needs reconnecting" mark.
        connector_health.record_health(CONNECTOR, ligne, True, None)
        _garder(ligne_jeton, grant)
        return grant.access_token
    # An authorization the reconnection no longer carries is not served either.
    if (relue is None
            or not ligne_relue.meme_compte(meta, relue["meta"], "microsoft_id", inconnu=False)
            or service not in services_granted(relue["meta"].get("scopes"))
            or (refus is not None and reprise)):
        raise RuntimeError(ligne_relue.changee("Microsoft")) from refus
    if refus is None:
        return grant.access_token
    return _renouveler(ligne, ligne_jeton, service, relue["secret"], relue["meta"],
                       reprise=True)


# --- what the cards display --------------------------------------------------

def shared_accounts(sub: str, org: Optional[int]) -> list[dict]:
    """The accounts of the person's active team, of a team a shared project lends, then
    of her org — the cascade's order (`heritage.paliers_partages`) — with `shared`
    (`group`/`org`) and `shared_owner` (`{id}`, named by `avec_noms` where shown);
    never her default."""
    from .. import access  # lazy
    from ..access import heritage
    if org is None:
        return []
    out = []
    for palier, cible in heritage.paliers_partages(org, access.current_group(sub),
                                                   heritage.du_contexte(sub, org)):
        out += [{**c, "meta": {**(c.get("meta") or {}), "is_default": False},
                 "shared": palier, "shared_owner": {"id": cible}}
                for c in credentials_store.comptes_du_palier(palier, str(cible), CONNECTOR)]
    return out


def avec_noms(comptes: list[dict]) -> list[dict]:
    """`shared_owner` named (`{id, name}`) — only on the surfaces that show it, so that
    resolution and presence read no team or org name (#1148)."""
    from .. import group_store, org_store  # lazy
    out = []
    for c in comptes:
        if c.get("shared"):
            cible = c["shared_owner"]["id"]
            nom = ((group_store.get_group(cible) or {}).get("name") if c["shared"] == "group"
                   else org_store.nom_d_org(cible))
            c = {**c, "shared_owner": {"id": cible, "name": nom}}
        out.append(c)
    return out


def accounts_for(sub: str, service: Optional[str] = None) -> list[dict]:
    """The Microsoft accounts of the person in their context org (her default first), then
    those of her team and org (`shared`, `shared_accounts`), then those LENT to her
    (`lent_by`, `lent_accounts`) — the order of `access.ordre_d_affichage`, whatever the
    vault's — ALL of them for the account, those that AUTHORIZED `service` for a
    service's card. Vault rows (`account`, `meta`, `set_at`), no secret. A name appears
    once, at the nearest level: the one a call naming it resolves."""
    from .. import access  # lazy

    org = access.current_org(sub)
    comptes = _comptes(org, sub) if org is not None else []
    vus = {c["account"] for c in comptes}
    for c in shared_accounts(sub, org) + lent_accounts(sub):
        if c["account"] not in vus:
            vus.add(c["account"])
            comptes.append(c)
    return _du_service(sorted(comptes, key=access.ordre_d_affichage), service)


def _du_service(comptes: list[dict], service: Optional[str]) -> list[dict]:
    """Those that AUTHORIZED `service` (all of them for the account, `None`)."""
    if service is None:
        return comptes
    return [c for c in comptes
            if service in services_granted((c.get("meta") or {}).get("scopes"))]


def _qui_servent(comptes: list[dict]) -> list[dict]:
    """Those that serve the person without being named: hers, her team's, her org's —
    never a loan (`access.sert_sans_nom`). The only ones a card's state and hint count:
    a loan alone does not link the card, a lapsed loan is its lender's to reconnect."""
    from .. import access  # lazy
    return [c for c in comptes if access.sert_sans_nom(c)]


def _morts(comptes: list[dict]) -> list[dict]:
    """Those whose authorization has lapsed (`health_ko`), to be reconnected one by one."""
    return [c for c in comptes if (c.get("meta") or {}).get("health_ko")]


def _link_state_for(service: Optional[str]):
    """Linked as soon as there is one account that serves the person without being named
    (that authorized the service, for a service's card); "needs reconnecting" if one of
    them does, naming it. A loan counts for neither (`_qui_servent`)."""
    def read(sub: str) -> connector_link.LinkState:
        comptes = _qui_servent(accounts_for(sub, service))
        if not comptes:
            return connector_link.LinkState(linked=False)
        morts = _morts(comptes)
        return connector_link.LinkState(
            linked=True, accounts=len(comptes),
            set_at=max((str(c.get("set_at") or "") for c in comptes), default="") or None,
            health_ko=True if morts else None,
            health_reason="; ".join(
                f"{c['account']}: {(c.get('meta') or {}).get('health_reason') or 'rejected'}"
                for c in morts) or None)
    return read


def _etape_manquante_for(service: Optional[str]):
    """What remains to be done — and by WHOM. Without application coordinates, it is
    not for the person to click "Sign in" in a loop. A dead account among several is
    named: the others keep serving. Only the accounts that serve the person without a
    name count (`_qui_servent`): with loans alone, she is to connect her own and told
    that the loans serve on request; a lapsed loan is its lender's to reconnect."""
    def hint(sub: str, org, group, entry: dict) -> Optional[str]:
        del org, group, entry
        if coordonnees_manquantes():
            return "Microsoft app to be configured by the operator"
        tous = accounts_for(sub)
        servants = _qui_servent(tous)
        if not servants:
            pretes = len(_du_service(tous, service))
            return "Sign in with Microsoft" + (
                f" — {pretes} account{'s' if pretes > 1 else ''} lent to you, used only "
                "when a call names it (`_account=`)" if pretes else "")
        comptes = _du_service(servants, service)
        if not comptes:
            return f"Authorize {SERVICE_LABELS[service]}"
        morts = _morts(comptes)
        if morts:
            return f"Sign-in expired for {', '.join(c['account'] for c in morts)} — reconnect"
        # The SIGNALLED tier only: an on-demand one (`SERVICE_ON_DEMAND_TIER`) is said
        # by the refusal of the read that needs it, never by the card.
        if service in SERVICE_ADMIN_TIER:
            tier = admin_scopes(service)
            sans = [c["account"] for c in comptes
                    if not has_scopes(c.get("meta") or {}, tier)]
            if sans:
                pour = f" for {', '.join(sans)}" if len(comptes) > 1 else ""
                return (f"{SERVICE_ADMIN_TIER[service][1].capitalize()} requires your "
                        f"Microsoft admin's approval{pour}")
        return None
    return hint


for _carte in (CONNECTOR, *declared_services()):
    _svc_ou_rien = None if _carte == CONNECTOR else _carte
    connector_link.register(_carte, _link_state_for(_svc_ou_rien))
    status_hints.register(_carte, _etape_manquante_for(_svc_ou_rien))


# --- moving the vault from the old card ---------------------------------------

#: Until the carrier existed, the vault rows and the application's coordinates lived
#: under the `sharepoint` card.
_ANCIENNE_CARTE = "sharepoint"


def copier_depuis_sharepoint() -> dict:
    """Boot step: COPIES the vault rows and the application's coordinates of
    `sharepoint` to the carrier. Additive — the old rows stay, for the code still
    served on the shared base (prod and preprod) until the tag; their removal is a
    later lot. Idempotent: a copied row is marked (`credentials_store.copy_connector_rows`),
    the coordinates are only copied to a carrier that has none.

    Only the PUBLIC coordinates go through `connector_settings`: the secret lives in the
    vault, under the carrier (`oto-mcp maintenance secrets-d-application` seals the old
    card's plain secret there)."""
    from ..db import connector_settings as store

    publics = tuple(k for k in _REGLAGES if not store.a_la_forme_d_un_secret(CONNECTOR, k))
    bilan = credentials_store.copy_connector_rows(_ANCIENNE_CARTE, CONNECTOR)
    # A carrier whose secret is in the vault is managed by the operator: never rewritten.
    gere = any(r["connector"] == CONNECTOR for r in credentials_store.app_secrets_set())
    bilan["settings"] = 0 if gere else store.copy_platform_settings(
        _ANCIENNE_CARTE, CONNECTOR, publics)
    if any(bilan.values()):
        logger.info("microsoft: vault copied from %s — %s", _ANCIENNE_CARTE, bilan)
    return bilan


def avertir_au_demarrage() -> None:
    """Says AT BOOT what will prevent the connectors from serving. Never raises."""
    try:
        manquantes = coordonnees_manquantes()
    except Exception as e:  # noqa: SILENT — at boot the database may not be ready
        logger.info("microsoft: configuration cannot be verified at startup (%s) — "
                    "the first flow will settle it.", type(e).__name__)
        return
    if manquantes:
        logger.warning(
            "microsoft: connectors mounted but NOT configured — %s missing. "
            "The \"Sign in\" button will refuse and say so. Set with: %s",
            ", ".join(manquantes), commande("microsoft"))


# --- the return: the callback hands over, the front completes (`auth/flow.py`) ------

_AADSTS = re.compile(r"AADSTS\d+")
#: The organization requires an administrator's approval (user consent disabled or
#: restricted; AADSTS65001 at exchange: consent missing for this application).
_ADMIN_REQUIS = ("AADSTS90094", "AADSTS90099", "AADSTS65001")


def _aadsts(texte: Optional[str]) -> Optional[str]:
    """The AADSTS code of an `error_description` — the only part we keep: the rest
    may name the organization."""
    m = _AADSTS.search(texte or "")
    return m.group(0) if m else None


def _refusal(query) -> str:
    """The return state of a connection that came back without a code. The
    organisation's approval requirement comes first (it may arrive as an
    `access_denied` too): `admin_required`, the card offers the administrator's
    approval; then the person's refusal is `denied`, anything else `error`."""
    description = query.get("error_description")
    if (_aadsts(description) in _ADMIN_REQUIS
            or "admin approval" in (description or "").lower()):
        return "admin_required"
    return oauth_flow.etat_sans_code(query.get("error"))


def _admin_return(query) -> Optional[str]:
    """An administrator's answer to an approval link (`admin_consent_url`), or None when
    the state is not one. NOTHING is exchanged nor stored — each person still connects
    from the card, the approval only lets them; the link is used once (`jti`).
    Synchronous (SQL)."""
    etat = verify_admin_state(query.get("state"))
    if etat is None:
        return None

    def _url(e: str) -> str:
        # The browser that comes back is the administrator's, not necessarily a member
        # of the org: never send it to an org page it would be refused.
        return oauth_flow.connector_return_url(etat.app, etat.connector, e, org=etat.org,
                                               org_in_path=False)

    if not oauth_flow.consume_state(_AUD_ADMIN, {"jti": etat.jti}):
        logger.warning("microsoft: approval link already used (sub=%s)", etat.sub)
        return _url("error")
    if query.get("error"):
        logger.info("microsoft: administrator approval not given (sub=%s, reason=%s)",
                    etat.sub, _aadsts(query.get("error_description")) or query.get("error"))
        return _url("admin_refused")
    if (query.get("admin_consent") or "").lower() == "true":
        logger.info("microsoft: administrator approval given (sub=%s, services=%s)",
                    etat.sub, ",".join(etat.services))
        return _url("admin_approved")
    return _url("error")


def _return_state(state: Optional[str]) -> Optional[oauth_flow.ReturnState]:
    e = verify_state(state)
    if e is None:
        return None
    return oauth_flow.ReturnState(e.sub, e.org, e.app, e.connector, e.jti, e)


def _finish_return(etat: EtatConnexion, code: str) -> dict:
    try:
        fin = finish_connection(etat, code)
    except PermissionError as e:
        oauth_flow.not_allowed(str(e))
    except Exception as e:
        aadsts = getattr(e, "code", None)
        if isinstance(aadsts, str) and aadsts in _ADMIN_REQUIS:
            logger.info("microsoft: connection needs an administrator's approval "
                        "(sub=%s, card=%s, code=%s)", etat.sub, etat.connector, aadsts)
            raise oauth_flow.CompletionRefused(
                403, "admin_required",
                "Your organization requires an administrator's approval for this "
                "application. Ask your administrator from the card.")
        raise
    return {"account": (fin or {}).get("account"), "scope": etat.scope}


RETURN = oauth_flow.OAuthReturn(
    audience=_AUD, callback_path=_CALLBACK_PATH, label="Microsoft",
    default_card=CONNECTOR, read=_return_state, finish=_finish_return,
    cards=_cartes, refusal=_refusal, side_return=_admin_return)
oauth_flow.declare_return(RETURN)
