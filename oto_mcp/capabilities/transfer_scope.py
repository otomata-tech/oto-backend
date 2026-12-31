"""`GET /api/orgs/{id}/transfer-scope` : ce qu'un jeton de lecture d'org est, et ce qu'il
laisse (`docs/jeton-lecture-organisation.md`).

Des nombres par genre, jamais un titre ni un nom. Dans une org de trois membres ou moins,
le nombre d'objets personnels désignerait quelqu'un : `any` dit seulement s'il en reste, et
`count` est nul. Lue par le jeton lui-même, ou par un admin de l'org avant de le créer.
"""
from __future__ import annotations

from collections import Counter
from datetime import datetime, timezone
from typing import Optional

from pydantic import BaseModel, Field

from .. import db, org_store, verrou_org
from ..auth import lecture_d_org, token_scopes
from ..db import transfer_scope as comptes
from . import _acces_agent, _lecture_d_org_sorties as sorties
from ._authz import ORG_ADMIN_OF
from ._types import AuthzDenied, Capability, ResolvedCtx, RestBinding
from .registry import CAPABILITIES

#: Jusqu'à ce nombre de membres, un total d'objets personnels ne se dit pas.
PETITE_ORG = 3


class TransferScopeInput(BaseModel):
    org_id: int


class PersonalCount(BaseModel):
    any: bool
    count: Optional[int] = Field(None, description=(
        "`null` dans une org de trois membres ou moins : seul `any` est dit."))


class PersonalLeft(BaseModel):
    """Ce qui appartient à des membres, tous confondus, l'appelant compris."""
    projects: PersonalCount
    datastores: PersonalCount
    procedures: PersonalCount
    apps: PersonalCount
    agents: PersonalCount = Field(description="Les agents que leur auteur n'a partagés avec personne.")
    connections: PersonalCount


class ReceivedLeft(BaseModel):
    """Ce qu'un autre propriétaire a partagé à l'org ou à ses équipes."""
    projects: int
    datastores: int
    procedures: int
    apps: int
    pages: int


class Connection(BaseModel):
    connector: str
    level: str = Field(description="`org` ou `group` ; celles des membres sont dans `personal`.")
    count: int


class TransferScope(BaseModel):
    org_id: int
    sub: str
    scopes: Optional[dict] = Field(None, description=(
        "La portée du jeton présenté ; `null` pour une session."))
    expires_at: Optional[str] = Field(None, description=(
        "L'échéance du jeton présenté, ISO 8601 en UTC ; `null` pour une session."))
    personal: PersonalLeft
    received: ReceivedLeft
    native_nodes: int
    connections: list[Connection]


def exiger_admin_reel(org_id: int, sub: str) -> None:
    """Le rôle écrit en base, sans escalade de plateforme : ce qui concerne ce jeton ne
    s'ouvre qu'aux admins de l'org elle-même."""
    if not lecture_d_org.administre(org_id, sub):
        raise AuthzDenied(403, "org_admin_required",
                          f"Réservé à un administrateur de l'org #{org_id}, par son rôle dans "
                          "l'org ; l'org ne doit pas être archivée.")


def _transfer_scope(ctx: ResolvedCtx, inp: TransferScopeInput) -> dict:
    org = inp.org_id
    exiger_admin_reel(org, ctx.sub)
    petite = len(org_store.list_org_members(org)) <= PETITE_ORG

    def personnel(n: int) -> dict:
        return {"any": n > 0, "count": None if petite else n}

    agents = _acces_agent.avec_visibilites(org, db.list_triggers(org))
    connexions = comptes.connexions(org)
    par_niveau = Counter()
    for c in connexions:
        par_niveau[c["level"]] += c["count"]
    jeton = verrou_org.lecture_de_la_requete()
    return {
        "org_id": org, "sub": ctx.sub,
        "scopes": token_scopes.current() if jeton else None,
        "expires_at": (datetime.fromtimestamp(jeton.expire_le, timezone.utc)
                       .strftime("%Y-%m-%dT%H:%M:%SZ") if jeton else None),
        "personal": {**{g: personnel(n) for g, n in comptes.personnels(org).items()},
                     "agents": personnel(sum(map(sorties.garde_pour_lui, agents))),
                     "connections": personnel(par_niveau["member"])},
        "received": comptes.recus(org),
        "native_nodes": comptes.noeuds_natifs(org),
        "connections": [c for c in connexions if c["level"] != "member"],
    }


CAPABILITIES += [
    Capability(
        key="org.transfer_scope", handler=_transfer_scope, Input=TransferScopeInput,
        authz=ORG_ADMIN_OF("org_id"), Output=TransferScope, mcp=None,
        description=("[admin d'org] Ce qu'un jeton de lecture d'organisation est (portée, "
                     "échéance) et ce qu'il ne lit pas, en nombres par genre : objets "
                     "personnels des membres, objets reçus par partage, nœuds natifs, "
                     "connexions. Jamais un titre ni un nom. Lu par ce jeton, ou par une "
                     "session interactive."),
        # Fermée aux autres jetons ; celui de lecture d'org l'ouvre par `LECTURES`.
        rest=RestBinding("GET", "/api/orgs/{id}/transfer-scope", {"id": "org_id"},
                         allow_api_token=False),
    ),
]
