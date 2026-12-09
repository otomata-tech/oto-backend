"""Capacité : OÙ OpenRouter PEUT router les modèles ouverts de l'org
(`orgs.openrouter_regions`, un ensemble de `eu`, `us`, `global`).

Chaque modèle ouvert tourne dans la PREMIÈRE région autorisée qui le sert, dans l'ordre
eu, us, global (`runner_models.region_du_modele`, `db/regions_de_modeles.py`). Un modèle
qu'aucune région autorisée ne sert — tous, quand l'ensemble est vide — n'est plus proposé
(`allowed: false`), plus posable (`model_region_blocked`), et un travail déjà en file sur
lui est arrêté à la réservation, raison écrite (`runner_jobs._avec_cle`). Remplace
l'interrupteur Chine (`allow_cn`, retiré le 30/11/2026) : une org qui ne veut aucun hôte
en Chine n'autorise que `eu` et/ou `us`.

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

Route = Literal["eu", "us", "global"]


class GetRegionsInput(BaseModel):
    org_id: int


class SetRegionsInput(BaseModel):
    org_id: int
    #: Les régions autorisées ; doublons ignorés, vide permis (aucun modèle ouvert).
    openrouter_regions: list[Route]


class RegionsDeModeles(BaseModel):
    org_id: int
    #: Les régions où OpenRouter peut router les modèles ouverts, dans l'ordre de
    #: préférence (`eu`, `us`, `global`) ; peut être vide.
    openrouter_regions: list[Route]


def lire(org_id: int) -> dict:
    """Les régions de l'org, 404 si elle n'existe pas."""
    regions = db.regions_de_modeles.regions_openrouter(org_id)
    if regions is None:
        raise AuthzDenied(404, "unknown_org", f"Org #{org_id} inconnue.")
    return {"org_id": org_id, "openrouter_regions": regions}


def poser(org_id: int, regions) -> dict:
    if not db.regions_de_modeles.poser_regions_openrouter(org_id, list(regions)):
        raise AuthzDenied(404, "unknown_org", f"Org #{org_id} inconnue.")
    return lire(org_id)


def _get(ctx: ResolvedCtx, inp: GetRegionsInput) -> dict:
    return lire(inp.org_id)


def _set(ctx: ResolvedCtx, inp: SetRegionsInput) -> dict:
    return poser(inp.org_id, inp.openrouter_regions)


_ERREURS = (DeclaredError(404, "unknown_org", "l'org n'existe pas"),)

CAPABILITIES += [
    Capability(
        key="org.model_regions.get", handler=_get, Input=GetRegionsInput,
        authz=ORG_MEMBER_OF("org_id"), Output=RegionsDeModeles, errors=_ERREURS,
        description=("Read where OpenRouter may route the org's open models: "
                     "`openrouter_regions`, a set among `eu`, `us` (in-region routing: "
                     "processed only by providers in that region) and `global` (classic "
                     "routing, pinned hosts, some in China), returned in the order of "
                     "preference; default [`global`]. Each open model runs in the first "
                     "allowed region that serves it."),
        rest=RestBinding("GET", _PATH, _ID),
    ),
    Capability(
        key="org.model_regions.set", handler=_set, Input=SetRegionsInput,
        authz=ORG_ADMIN_OF("org_id"), Output=RegionsDeModeles, errors=_ERREURS,
        description=("Set where OpenRouter may route the org's open models: "
                     "`openrouter_regions` = any of `eu`, `us`, `global` (duplicates "
                     "ignored; empty = no open model). Each open model runs in the FIRST "
                     "allowed region that serves it, in the order eu, us, global; applies "
                     "from the next claim, queued jobs included. A model no allowed region "
                     "serves is no longer offered (`allowed: false`), cannot be set on an "
                     "agent (`model_region_blocked`), and a job already queued on one is "
                     "stopped at the claim with the reason written. Org admin."),
        rest=RestBinding("PUT", _PATH, _ID),
    ),
]
