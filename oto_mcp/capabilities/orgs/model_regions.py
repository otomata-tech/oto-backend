"""Capacité : OÙ OpenRouter route les modèles ouverts de l'org (`orgs.openrouter_region`).

`global` (défaut, compte classique, hôtes épinglés), `eu` ou `us` (routage dans la région,
offre Business, `db/regions_de_modeles.py`). Un modèle qu'OpenRouter ne sert pas dans la
région n'est plus proposé (`allowed: false`), plus posable (`model_region_blocked`), et
un travail déjà en file sur lui est arrêté à la réservation, raison écrite
(`runner_jobs._avec_cle`). Remplace l'interrupteur Chine (`allow_cn`, retiré le
30/11/2026) : une org qui ne veut aucun hôte en Chine route en `eu` ou `us`.

Lecture = membre ; écriture = org_admin. Une déclaration → deux surfaces : REST
`/api/orgs/{id}/model-regions` ici, MCP par la console
`oto_org_settings domain=model_regions` (`org_console.py`).
"""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel

from ... import db
from .._authz import ORG_ADMIN_OF, ORG_MEMBER_OF
from .._types import AuthzDenied, Capability, DeclaredError, ResolvedCtx, RestBinding
from ..registry import CAPABILITIES

_ID = {"id": "org_id"}
_PATH = "/api/orgs/{id}/model-regions"

Route = Literal["global", "eu", "us"]


class GetRegionsInput(BaseModel):
    org_id: int


class SetRegionsInput(BaseModel):
    org_id: int
    openrouter_region: Route


class RegionsDeModeles(BaseModel):
    org_id: int
    #: Où OpenRouter route les modèles ouverts : `global`, `eu`, `us`.
    openrouter_region: Route


def lire(org_id: int) -> dict:
    """La route de l'org, 404 si elle n'existe pas."""
    route = db.regions_de_modeles.route_openrouter(org_id)
    if route is None:
        raise AuthzDenied(404, "unknown_org", f"Org #{org_id} inconnue.")
    return {"org_id": org_id, "openrouter_region": route}


def poser(org_id: int, route: str) -> dict:
    if not db.regions_de_modeles.poser_route_openrouter(org_id, route):
        raise AuthzDenied(404, "unknown_org", f"Org #{org_id} inconnue.")
    return lire(org_id)


def _get(ctx: ResolvedCtx, inp: GetRegionsInput) -> dict:
    return lire(inp.org_id)


def _set(ctx: ResolvedCtx, inp: SetRegionsInput) -> dict:
    return poser(inp.org_id, inp.openrouter_region)


_ERREURS = (DeclaredError(404, "unknown_org", "l'org n'existe pas"),)

CAPABILITIES += [
    Capability(
        key="org.model_regions.get", handler=_get, Input=GetRegionsInput,
        authz=ORG_MEMBER_OF("org_id"), Output=RegionsDeModeles, errors=_ERREURS,
        description=("Read where OpenRouter routes the org's open models: "
                     "`openrouter_region` = `global` (default: classic routing, pinned "
                     "hosts, some in China), `eu` or `us` (in-region routing: processed "
                     "only by providers in that region)."),
        rest=RestBinding("GET", _PATH, _ID),
    ),
    Capability(
        key="org.model_regions.set", handler=_set, Input=SetRegionsInput,
        authz=ORG_ADMIN_OF("org_id"), Output=RegionsDeModeles, errors=_ERREURS,
        description=("Set where OpenRouter routes the org's open models: "
                     "`openrouter_region` = `global`, `eu` or `us`; applies from the next "
                     "claim, queued jobs included. In `eu`/`us`, a model OpenRouter does "
                     "not serve in that region is no longer offered (`allowed: false`), "
                     "cannot be set on an agent (`model_region_blocked`), and a job already "
                     "queued on one is stopped at the claim with the reason written. Org "
                     "admin."),
        rest=RestBinding("PUT", _PATH, _ID),
    ),
]
