"""Call guard for a connector's activation — named refusal `connector_disabled`.

Session visibility hides the tools of a disabled connector, but it is
**fail-open** (display governance, ADR 0031) and `oto_call` crosses it by
construction (ADR 0036): measured on 24/09/2026 (oto-backend#1064), a tool of a
disabled connector — platform master OFF, or org override OFF — was SERVED by
`oto_call`, handler executed. This guard is the call-time control that was missing.

**A single passage point for both paths**: it plays once the call context
is set (axes `_org=`/`_group=`/`_project=`, the run's org), hence
against the org and team under which the target will RESOLVE — not the home org.
The context middleware (`CallContextMiddleware`, direct call) and `oto_call`
(which replays that context outside the chain) call it at the same place: right after
`run_org.pin_for_call`, right before the handler.

**Fail-closed**: an activation read that fails makes the call fail, it
does not let it through. Without a sub (local stdio), nothing is guarded: only the
multi-user surface is targeted.
Platform tools (`oto_*`, `data_*`, `run_*`…) have no connector in the
registry: activation never guards them.

**The SUSPENDED org** (`org_suspension`) goes through here too, and BEFORE activation:
it is the same seam (the org under which the call resolves, `_org` and run included), for
both paths. Named refusal `org_suspended`. It ALSO guards hand-written platform
tools (`org_suspension.outil_garde`): without that, `data_write` or
`run_start` kept going in a suspended org, directly as well as through `oto_call`.
Capabilities, for their part, are guarded in their adapter.
"""
from __future__ import annotations

from typing import Optional

from mcp.types import INVALID_PARAMS, ErrorData
from starlette.concurrency import run_in_threadpool

from .. import access, call_axes, org_suspension, providers
from ..mcp_errors import McpError
from ..tool_visibility import namespace_of
from . import activation, cle_perso, connect_link

CODE = "connector_disabled"


def _refus_suspendue(org: Optional[int], **cible) -> Optional[ErrorData]:
    """The error to return if the org under which the call resolves is suspended."""
    if (texte := org_suspension.refus(org)):
        return ErrorData(code=INVALID_PARAMS, message=f"Refusal `{org_suspension.CODE}`: {texte}",
                         data={"code": org_suspension.CODE, "retryable": False,
                               "org_id": org, **cible})
    return None


def _refus_outil_plateforme(tool_name: str) -> Optional[ErrorData]:
    """Sync (threadpool): the suspension alone, for a tool without a connector."""
    sub = call_axes.current_user_sub_from_token()
    if not sub:
        return None
    return _refus_suspendue(access.current_org(sub), tool=tool_name)


def _coupure(connector: str, org: Optional[int],
             group: Optional[int]) -> Optional[tuple[str, str, str]]:
    """`(tier, why, who reopens)` if `connector` is cut for (org, team), otherwise
    `None`. The ONE reading of the cut, shared by the call guard and the connection
    guard (`exiger_connectable`): two readings would drift at the first new tier."""
    cran = activation.cran_qui_coupe(connector, org, group)
    if cran is None:
        return None
    ou = f"organization {org}" if org is not None else "your account (no active organization)"
    if cran == "org":
        pourquoi = f"disabled for {ou} by an organization setting"
        geste = (f"an org admin enables it: oto_connector_activation(op='set', "
                 f"scope='org', org_id={org}, name='{connector}', enabled=true).")
    elif cran == "tenant":
        pourquoi = "disabled by your organization's host, for its entire offering"
        geste = ("only an admin of that host (the tenant) reopens it, from their "
                 "dashboard; no organization or team can.")
    elif cran == "group":
        pourquoi = f"disabled by your team {group}"
        geste = (f"a team lead removes the cut: oto_connector_activation("
                 f"op='clear', scope='group', group_id={group}, name='{connector}').")
    else:
        pourquoi = f"disabled by the platform for {ou}"
        geste = ("only a platform admin can open it: an organization cannot, "
                 "the platform ceiling is never relaxed.")
    return cran, pourquoi, geste


def _refus(connector: str) -> Optional[ErrorData]:
    """Sync (threadpool): the error to return if `connector` is disabled for the org and
    team under which the call resolves, otherwise `None`. The identity is read here, not
    in the loop: canonicalizing it may touch the database (alias drain)."""
    sub = call_axes.current_user_sub_from_token()
    if not sub:
        return None
    org = access.current_org(sub)
    if (suspendue := _refus_suspendue(org, connector=connector)) is not None:
        return suspendue
    group = access.current_group(sub)
    coupure = _coupure(connector, org, group)
    if coupure is None:
        return None
    cran, pourquoi, geste = coupure
    contrat = _contrat_coupure(connector, sub, org, group, cran)
    return ErrorData(
        code=INVALID_PARAMS,
        message=(f"Refusal `{CODE}`: the connector `{connector}` is {pourquoi}. The call "
                 f"is served neither directly nor through oto_call. To enable it, {geste}"
                 + connect_link.phrase(contrat)),
        # `oto` = the uniform envelope (`data.oto`, `middleware/error_envelope`), with the
        # fields of the connection-refusal contract (`connectors/connect_link`): this
        # refusal leaves the chain OUTSIDE the envelope (CallContext is outer), so it
        # carries its own. The flat keys stay as they were served.
        data={"code": CODE, "retryable": False, "connector": connector,
              "org_id": org, "group_id": group, "scope": cran,
              "oto": {"code": CODE, "retryable": False, **contrat}},
    )


def _contrat_coupure(connector: str, sub: str, org: Optional[int], group: Optional[int],
                     cran: str) -> dict:
    """The contract fields of a cut (`reason: connector_off`, `gesture: admin_activation`):
    the org's or the team's connectors page, where an administrator reopens it. A cut by
    the tenant or the platform has NO such page inside the org (nobody there can reopen
    it): no address, the message already says who can."""
    if cran == "org" and org is not None:
        space = "org"
    elif cran == "group" and group is not None:
        space = connect_link.espace_d_equipe(group)
    else:
        return {}
    return connect_link.details_du_refus("connector_off", connector, sub=sub, org=org,
                                         space=space)


def refus_de_la_carte_pretee(connector: str, carte: str, sub: Optional[str]) -> Optional[ErrorData]:
    """Sync: a connector described as a consent signs with the Google account under the service card it borrows
    (`Connector.google_service`), so it is served only while that card is active too for the org and team under
    which `sub` acts: an org that disables Drive disables every described connector borrowing `drive`. The refusal
    (`connector_disabled`, on the card) names the card to enable, by its displayed name; `None` when it is active,
    or without a sub."""
    if not sub:
        return None
    org = access.current_org(sub)
    group = access.current_group(sub)
    coupure = _coupure(carte, org, group)
    if coupure is None:
        return None
    cran, pourquoi, geste = coupure
    entree = providers.REGISTRY.get(carte)
    nom = entree.label if entree is not None else carte
    return ErrorData(
        code=INVALID_PARAMS,
        message=(f"Refusal `{CODE}`: `{connector}` works through the « {nom} » card (`{carte}`), which is "
                 f"{pourquoi}. Nothing was sent. To enable « {nom} », {geste}"),
        data={"code": CODE, "retryable": False, "connector": carte, "borrowed_by": connector,
              "org_id": org, "group_id": group, "scope": cran})


class ConnecteurCoupe(Exception):
    """A connection was asked for a connector cut for the caller (`connector_disabled`),
    or for a personal key the org forbids for it (`personal_key_forbidden`, #1239).

    Raised BEFORE any consent URL is built and before anything is written: a cut
    connector must not be connectable either — through the API, a card or its own
    OAuth start. Without this, the call guard refused to SERVE the connector while its
    connection flow still opened a consent: on an instance whose OAuth app is verified
    for a closed list of services, that consent asked for scopes outside the list.
    Each entry point translates it into its own refusal type, with the same code."""

    def __init__(self, connector: str, message: str, details: dict, code: str = CODE):
        super().__init__(message)
        self.connector = connector
        self.code = code
        self.message = message
        self.details = details


def exiger_connectable(connector: str, sub: Optional[str], *, perso: bool = True) -> None:
    """Sync: raises `ConnecteurCoupe` if `connector` is cut for the org and team under
    which `sub` acts — the SAME resolution as the call guard (`access.current_org` /
    `current_group`, view and call axes included). Without a sub, nothing is guarded.

    `perso`: the connection writes a PERSONAL key (member tier) — the default, true of
    every flow but a shared Google/Salesforce/WordPress account (`scope` org|group). The
    org may forbid personal keys for this connector (#1239): refused `personal_key_forbidden`
    before any consent, since resolution would never serve the key."""
    if not sub:
        return
    org = access.current_org(sub)
    group = access.current_group(sub)
    coupure = _coupure(connector, org, group)
    if coupure is None:
        if perso and cle_perso.interdite(org, connector):
            raise ConnecteurCoupe(
                connector, cle_perso.texte_refus(org, connector, cle_perso.A_LA_CONNEXION),
                {"connector": cle_perso.porteur(connector), "org_id": org},
                code=cle_perso.CODE)
        return
    cran, pourquoi, geste = coupure
    raise ConnecteurCoupe(
        connector,
        (f"Refusal `{CODE}`: the connector `{connector}` is {pourquoi}, so no connection "
         f"to it can be started — neither a consent nor a session. To enable it, {geste}"),
        {"connector": connector, "org_id": org, "group_id": group, "scope": cran},
    )


def exiger_connectable_capacite(connector: str, sub: Optional[str], *,
                                perso: bool = True) -> None:
    """`exiger_connectable` for a capability handler: the refusal is an `AuthzDenied`
    403 with the same code, its structure in `details`."""
    from ..capabilities._types import AuthzDenied
    try:
        exiger_connectable(connector, sub, perso=perso)
    except ConnecteurCoupe as e:
        raise AuthzDenied(403, e.code, e.message, details=e.details) from None


async def require_active(tool_name: str) -> None:
    """Raises `connector_disabled` if the tool `tool_name` belongs to a connector
    disabled for the current call. To be called AFTER the call context is set."""
    con = providers.connector_for_namespace(namespace_of(tool_name))
    if con is None:
        if org_suspension.outil_garde(tool_name):
            refus = await run_in_threadpool(_refus_outil_plateforme, tool_name)
            if refus is not None:
                raise McpError(refus)
        return
    refus = await run_in_threadpool(_refus, con.name)
    if refus is not None:
        # Through `oto_call`, this refusal is raised INSIDE a tool: the error envelope
        # rewrites it, and reads the contract fields from here (`connect_link.lu`).
        oto = (refus.data or {}).get("oto") or {}
        raise connect_link.poser(McpError(refus), {k: v for k, v in oto.items()
                                                   if k not in ("code", "retryable")})
