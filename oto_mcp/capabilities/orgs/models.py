"""Capacité : les modèles qu'une org ÉTEINT pour ses agents (`orgs.disabled_models`).

Un interrupteur par modèle du catalogue (`runner_models.MODELES`), hors abonnements
personnels (`sub:*` : chacun le sien, rien à éteindre pour l'org). Tous allumés par
défaut. Éteint par un admin de l'org : plus proposé (`allowed: false, disabled: true` au
catalogue, jamais par défaut), plus posable (`model_disabled`). Un agent déjà dessus ne
tourne plus, sans repli sur un autre modèle : ses occurrences sont refusées et nommées
(`refused_model_disabled` sur sa page, 409 `model_disabled` au webhook), un lancement à la
main est refusé (`model_disabled`), une campagne s'arrête (`stop_reason`), et un travail
déjà en file est arrêté à la réservation, raison écrite (`runner_jobs._avec_cle`). La
bascule rend les agents de l'org posés sur ce modèle (`agents_on_model`), en pause
compris : rallumés, ils buteraient sur le même arrêt.

⚠️ Le modèle par DÉFAUT ne s'éteint pas (`model_is_default`) : c'est celui que l'écran
propose à une nouvelle pose. Le défaut jugé est celui PROPOSÉ à l'admin qui bascule
(`_modele.etat_servi` avec son `sub`, la lecture du catalogue qu'il a sous les yeux). En
POOL, avec au moins un prêteur, ce défaut est un abonnement (`sub:*`) : aucun modèle payé
à l'usage n'est alors verrouillé, le dernier compris — c'est ce qui permet à une org
servie par ses abonnements d'interdire la voie payante. Hors pool, pool vide, ou chemin
d'abonnement fermé à cet admin : le défaut est un modèle de clé, et il reste verrouillé.

⚠️ Rien ne RALLUME un modèle éteint, sauf un admin : si le pool se vide ou si l'org le
quitte ensuite, les modèles éteints le restent, et le défaut proposé devient le premier
modèle encore allumé — aucun s'il n'en reste pas. Jamais un modèle éteint.

**Claude sur les comptes des membres seulement** (`claude_plans_only`, 22/12/2026) : un seul
interrupteur ferme TOUT Claude payé à l'usage, les modèles ajoutés plus tard compris, et
l'agent intégré à l'application avec (`copilot/cle.resoudre` : il refuse et le dit).
`disabled` n'est pas touché : éteindre l'interrupteur rend à chaque modèle sa position.
Même effet que les éteindre un par un (`db.modeles_eteints.est_eteint`), même garde : il est
refusé (`model_is_default`) tant que le défaut proposé à cet admin est un Claude payant,
donc tant qu'aucun membre ne prête son compte au pool.

Lecture = membre ; écriture = org_admin. Une déclaration → deux surfaces : REST
`/api/orgs/{id}/models` ici, MCP par la console `oto_org_settings domain=models`
(`org_console.py`).
"""
from __future__ import annotations

from typing import Optional

from pydantic import BaseModel

from ... import db, runner_models
from .. import _modele
from .._authz import ORG_ADMIN_OF, ORG_MEMBER_OF
from .._types import AuthzDenied, Capability, DeclaredError, ResolvedCtx, RestBinding
from ..registry import CAPABILITIES

_ID = {"id": "org_id"}
_PATH = "/api/orgs/{id}/models"


class SetComptesSeulsInput(BaseModel):
    org_id: int
    enabled: bool


class GetModelsInput(BaseModel):
    org_id: int


class SetModelInput(BaseModel):
    org_id: int
    model: str
    enabled: bool


class ModelesDeLOrg(BaseModel):
    org_id: int
    #: Les ids des modèles éteints par un admin de l'org, triés. Vide = tous allumés.
    disabled: list[str]
    #: Claude ne tourne que sur les comptes des membres : tout Claude payé à l'usage est
    #: éteint, quoi que dise `disabled`.
    claude_plans_only: bool
    #: Les modèles qu'un admin de l'org doit choisir avant qu'ils ne servent (org sur sa
    #: propre clé) : éteints tant qu'il ne les a pas allumés.
    awaiting_choice: list[str] = []
    #: `{modèle: avertissement}` à montrer là où le modèle se choisit.
    notices: dict[str, str] = {}


class AgentsDuModele(BaseModel):
    #: Combien d'agents de l'org sont posés sur le modèle basculé, en pause compris.
    count: int
    #: Leurs ids (`runner_triggers.id`), triés.
    ids: list[int]


class ModeleBascule(ModelesDeLOrg):
    #: Le modèle basculé.
    model: str
    #: Les agents de l'org posés sur ce modèle : éteint, aucun ne tourne plus.
    agents_on_model: AgentsDuModele


class ComptesSeuls(ModelesDeLOrg):
    #: Les agents de l'org posés sur un Claude payé à l'usage : réservé, aucun ne tourne.
    agents_on_paid_claude: AgentsDuModele


def lire(org_id: int) -> dict:
    reglage = db.modeles_eteints.lire(org_id)
    if reglage is None:
        raise AuthzDenied(404, "unknown_org", f"Org #{org_id} inconnue.")
    m = db.modeles_eteints
    sur_sa_cle = m.cle_propre(org_id)
    return {"org_id": org_id, **reglage,
            "awaiting_choice": [m.A_CHOISIR] if m.a_choisir(org_id) else [],
            "notices": {m.A_CHOISIR: m.AVERTISSEMENT} if sur_sa_cle else {}}


def _defaut_propose(org_id: int, sub: str) -> Optional[str]:
    """Le modèle que l'écran propose à cet admin pour une nouvelle pose."""
    etat = _modele.etat_servi(db.runner_arme(org_id), org_id, sub)
    return next((x["id"] for x in etat.get("models") or [] if x.get("default")), None)


def basculer(org_id: int, model: str, allume: bool, sub: str) -> dict:
    """Allume ou éteint UN modèle pour l'org. Partagé par le REST et la console MCP.

    `sub` = l'admin qui bascule : la garde protège le défaut qui LUI est proposé, celui
    d'une org en pool étant un abonnement (en-tête). Obligatoire : l'oublier reverrouillerait
    un modèle payant dans une org en pool, sans une erreur."""
    m = next((x for x in runner_models.MODELES if x.id == model), None)
    if m is None or m.family in runner_models.FAMILLES_PERSONNELLES:
        connus = ", ".join(i for i in runner_models.IDS_PUBLICS
                           if runner_models.famille(i) not in runner_models.FAMILLES_PERSONNELLES)
        raise AuthzDenied(400, "unknown_model",
                          f"`{model}` n'est pas un modèle que l'org peut allumer ou éteindre "
                          f"(modèles : {connus}).")
    lire(org_id)   # 404 d'abord : une org inconnue n'a pas de défaut à protéger
    if not allume:
        if _defaut_propose(org_id, sub) == model:
            raise AuthzDenied(
                409, "model_is_default",
                f"`{model}` est le modèle par défaut de l'organisation : c'est celui que "
                "propose l'écran à une nouvelle pose. Il reste allumé. Une organisation "
                "qui fait tourner ses agents sur son pool d'abonnements, avec au moins un "
                "prêteur, peut éteindre tous ses modèles payés à l'usage : son défaut est "
                "alors un abonnement.")
    if not db.modeles_eteints.poser(org_id, model, allume):
        raise AuthzDenied(404, "unknown_org", f"Org #{org_id} inconnue.")
    agents = db.modeles_eteints.agents_sur(org_id, model)
    return {**lire(org_id), "model": model,
            "agents_on_model": {"count": len(agents), "ids": agents}}


def reserver_aux_comptes(org_id: int, actif: bool, sub: str) -> dict:
    """Réserve Claude aux comptes des membres, ou rouvre le Claude payé à l'usage. Partagé
    par le REST et la console MCP. `sub` : comme `basculer`."""
    avant = lire(org_id)
    if actif and not avant["claude_plans_only"]:
        if _defaut_propose(org_id, sub) in runner_models.claude_payants():
            raise AuthzDenied(
                409, "model_is_default",
                "Le modèle proposé par défaut est un Claude payé à l'usage : aucun compte "
                "Claude de membre ne peut prendre sa place. Mets les abonnements Claude en "
                "pool et fais-en prêter au moins un, puis recommence.")
    if not db.modeles_eteints.poser_comptes_seuls(org_id, actif):
        raise AuthzDenied(404, "unknown_org", f"Org #{org_id} inconnue.")
    agents = db.modeles_eteints.agents_sur(org_id, *runner_models.claude_payants())
    return {**lire(org_id), "agents_on_paid_claude": {"count": len(agents), "ids": agents}}


def _get(ctx: ResolvedCtx, inp: GetModelsInput) -> dict:
    return lire(inp.org_id)


def _set(ctx: ResolvedCtx, inp: SetModelInput) -> dict:
    return basculer(inp.org_id, inp.model, inp.enabled, ctx.sub)


def _set_comptes_seuls(ctx: ResolvedCtx, inp: SetComptesSeulsInput) -> dict:
    return reserver_aux_comptes(inp.org_id, inp.enabled, ctx.sub)


_ERREURS_GET = (DeclaredError(404, "unknown_org", "l'org n'existe pas"),)
_ERREURS_SET = (
    DeclaredError(404, "unknown_org", "l'org n'existe pas"),
    DeclaredError(400, "unknown_model", "le modèle n'est pas au catalogue, ou c'est un "
                  "abonnement personnel"),
    DeclaredError(409, "model_is_default", "le modèle par défaut de l'org ne s'éteint pas "
                  "(en pool, avec un prêteur, le défaut est un abonnement : tout modèle de "
                  "clé s'éteint)"),
)

CAPABILITIES += [
    Capability(
        key="org.models.get", handler=_get, Input=GetModelsInput,
        authz=ORG_MEMBER_OF("org_id"), Output=ModelesDeLOrg, errors=_ERREURS_GET,
        description=("Read the models the org turned off for its agents: `disabled` = their "
                     "ids (`runner.models[].id`), empty by default: every model is on. "
                     "`claude_plans_only` = Claude runs on members' Claude accounts only: "
                     "every pay-per-use Claude model is off, whatever `disabled` says. "
                     "`awaiting_choice` = models off until an admin turns them on (an org "
                     "on its own Anthropic key); `notices` = what to show the admin "
                     "where the model is chosen."),
        rest=RestBinding("GET", _PATH, _ID),
    ),
    Capability(
        key="org.models.set", handler=_set, Input=SetModelInput,
        authz=ORG_ADMIN_OF("org_id"), Output=ModeleBascule, errors=_ERREURS_SET,
        description=("Turn one model on or off for this org's agents (`model`, `enabled`). "
                     "Off: no longer offered (`allowed: false, disabled: true`), an agent "
                     "cannot be set on it (`model_disabled`), an agent already on it stops "
                     "running, with no fallback model (each occurrence refused as "
                     "`model_disabled`, a fleet stopped), and a job already queued on it "
                     "is stopped at the claim with the reason written. Returns "
                     "`agents_on_model` (`count`, `ids`): the org's agents set on this "
                     "model, paused ones included. The default model cannot be turned "
                     "off (`model_is_default`); in an org whose agents run on its pool of "
                     "lent subscriptions, the default is a subscription model, so every "
                     "API model can be turned off, the last one included. In an org on "
                     "its own Anthropic key, Claude Opus 5.6 is off until an admin turns "
                     "it on here: show them its `notices` entry. Personal "
                     "subscription models are not switchable. Org admin."),
        rest=RestBinding("PUT", _PATH, _ID),
    ),
    Capability(
        key="org.models.claude_plans_only", handler=_set_comptes_seuls,
        Input=SetComptesSeulsInput, authz=ORG_ADMIN_OF("org_id"), Output=ComptesSeuls,
        errors=(
            DeclaredError(404, "unknown_org", "l'org n'existe pas"),
            DeclaredError(409, "model_is_default", "le défaut proposé est un Claude payé à "
                          "l'usage : aucun membre ne prête son compte au pool"),
        ),
        description=("Run Claude on members' Claude accounts only (`enabled`). On: every "
                     "pay-per-use Claude model is off, those added later included, with "
                     "the same effects as turning each one off (`org.models.set`). The "
                     "in-app agent, which needs pay-per-use Claude, refuses and says so. "
                     "`disabled` is kept as it was, so turning this off gives each model "
                     "its position back. Refused (`model_is_default`) while no member "
                     "lends a Claude account to the org's pool. Returns "
                     "`agents_on_paid_claude` (`count`, `ids`), paused ones included. "
                     "Org admin."),
        rest=RestBinding("PUT", _PATH + "/claude-plans-only", _ID),
    ),
]
