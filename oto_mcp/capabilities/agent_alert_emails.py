"""Recevoir ou non, par courriel, les alertes de ses agents — une préférence de la PERSONNE.

Deux courriels la respectent : l'agent bloqué (`alerte_agents_bloques`) et la clé en panne
sous des agents (`maintenance.alertes_credential`). Elle ne touche ni les alertes Slack de
l'espace (réglage d'org, `agent_alert_settings`), ni le courriel d'équipe de la plateforme.
Le refus suit la personne dans toutes ses orgs (`agent_alert_email_optouts`).

REST seule, `authz=SUB_ONLY` (chacun lit et écrit la sienne) : c'est un réglage d'écran,
pas un canal d'agent. Le pied de chaque alerte porte aussi un lien signé qui pose le refus
sans session (`/o/a/<token>`, `api/public.agent_alerts_unsubscribe`) ; seul ce réglage-ci
le lève.
"""
from __future__ import annotations

from pydantic import BaseModel

from ..db import refus_alertes_agents
from ._authz import SUB_ONLY
from ._types import Capability, ResolvedCtx, RestBinding
from .registry import CAPABILITIES


class AgentAlertEmailsGetInput(BaseModel):
    pass


class SetAgentAlertEmailsInput(BaseModel):
    enabled: bool


class AgentAlertEmailsView(BaseModel):
    """`enabled` = la personne reçoit les alertes de ses agents par courriel (le défaut)."""
    enabled: bool


def _get(ctx: ResolvedCtx, inp: AgentAlertEmailsGetInput) -> dict:
    return {"enabled": not refus_alertes_agents.refuse(ctx.sub)}


def _set(ctx: ResolvedCtx, inp: SetAgentAlertEmailsInput) -> dict:
    if inp.enabled:
        refus_alertes_agents.accepter(ctx.sub)
    else:
        refus_alertes_agents.refuser(ctx.sub, source="settings")
    return {"enabled": inp.enabled}


CAPABILITIES += [
    Capability(
        key="me.agent_alert_emails.get", handler=_get, Input=AgentAlertEmailsGetInput,
        authz=SUB_ONLY, Output=AgentAlertEmailsView,
        description="Whether I receive my agents' alerts by email (blocked agent, failing key).",
        rest=RestBinding("GET", "/api/me/agent-alert-emails"),
    ),
    Capability(
        key="me.agent_alert_emails.set", handler=_set, Input=SetAgentAlertEmailsInput,
        authz=SUB_ONLY, Output=AgentAlertEmailsView,
        description="Turn my agents' alert emails on or off (blocked agent, failing key). "
                    "Slack alerts and the platform team's copy are unchanged.",
        rest=RestBinding("PUT", "/api/me/agent-alert-emails"),
    ),
]
