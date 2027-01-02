"""Capacité : le réglage Slack de l'org, « mention seule » (`orgs.slack_mention_only`,
`db/slack_reglage.py`).

Hors d'un DM, l'app Slack ne répond-elle qu'à qui la tague (`@<app>`) ? Sinon, une réponse
dans le fil d'un message d'agent le relance sans mention (`slack_events.py`).

Lecture = membre ; écriture = org_admin. REST `/api/orgs/{id}/slack-settings` ici ; MCP
par la console `oto_org_settings domain=slack` (`org_console.py`).
"""
from __future__ import annotations

from pydantic import BaseModel

from ... import db
from .._authz import ORG_ADMIN_OF, ORG_MEMBER_OF
from .._types import AuthzDenied, Capability, DeclaredError, ResolvedCtx, RestBinding
from ..registry import CAPABILITIES

_ID = {"id": "org_id"}
_PATH = "/api/orgs/{id}/slack-settings"


class GetSlackInput(BaseModel):
    org_id: int


class SetSlackInput(BaseModel):
    org_id: int
    mention_only: bool


class ReglageSlack(BaseModel):
    org_id: int
    #: Hors d'un DM, l'app ne répond-elle qu'à un message qui la tague.
    mention_only: bool


def _lire(org_id: int) -> dict:
    seule = db.slack_reglage.mention_seule(org_id)
    if seule is None:
        raise AuthzDenied(404, "unknown_org", f"Org #{org_id} inconnue.")
    return {"org_id": org_id, "mention_only": seule}


def _get(ctx: ResolvedCtx, inp: GetSlackInput) -> dict:
    return _lire(inp.org_id)


def _set(ctx: ResolvedCtx, inp: SetSlackInput) -> dict:
    if not db.slack_reglage.poser_mention_seule(inp.org_id, inp.mention_only):
        raise AuthzDenied(404, "unknown_org", f"Org #{inp.org_id} inconnue.")
    return _lire(inp.org_id)


_ERREURS = (DeclaredError(404, "unknown_org", "l'org n'existe pas"),)

CAPABILITIES += [
    Capability(
        key="org.slack.get", handler=_get, Input=GetSlackInput,
        authz=ORG_MEMBER_OF("org_id"), Output=ReglageSlack, errors=_ERREURS,
        description=("Read the org's Slack setting: `mention_only` = whether, outside a "
                     "direct message, the app answers only a message that tags it — the value "
                     "in force: the org's choice, else the platform's default."),
        rest=RestBinding("GET", _PATH, _ID),
    ),
    Capability(
        key="org.slack.set", handler=_set, Input=SetSlackInput,
        authz=ORG_ADMIN_OF("org_id"), Output=ReglageSlack, errors=_ERREURS,
        description=("Set whether, outside a direct message, the org's Slack app answers "
                     "only a message that tags it (`mention_only`), replies included. "
                     "False: a reply in the thread of a message an agent posted as the app "
                     "restarts that agent (within a daily limit, and never in a channel "
                     "shared with another company), and a reply in a conversation with the in-app "
                     "agent continues it, without tagging the app. Direct messages are "
                     "never affected. Org admin."),
        rest=RestBinding("PUT", _PATH, _ID),
    ),
]
