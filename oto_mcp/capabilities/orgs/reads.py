"""Capacités de lecture du domaine orgs (ADR 0009, barreau 2d).

Pas de divergence d'autz — mais des formes de réponse divergentes (MCP éclaté
vs REST agrégé). On unifie en **superset** : le handler renvoie toutes les clés
que chaque face consommait → ni le dashboard ni les agents MCP ne cassent.

Surfaces asymétriques préservées : `org.get` est REST-only (le MCP n'avait pas
d'agrégat, mais des tools list séparés, conservés MCP-only). `org.get` (membre)
et `org.admin.get` (platform) partagent la fiche, diffèrent par autz+path — et la
fiche admin y ajoute les droits déclarés de l'org (`_org_admin_detail`).
"""
from __future__ import annotations

from typing import Literal, Optional

from pydantic import BaseModel, Field

import logging

from ... import access, db, entitlements_catalogue as catalogue, org_store, session_org
from ...db import etat_abonnement
from ...org_store import ORG_ROLES
from ...tool_visibility import BETA_OPTION
from .. import droits_admin
from .._authz import ORG_MEMBER_OF, PLATFORM_ADMIN, SERVICE_OU, SUB_ONLY, est_service
from ...auth.service_identity import COMMERCE
# Le quota de création vit avec la capacité qui REFUSE (`org.create`) : le lire ici
# plutôt que le recalculer est ce qui garantit que la liste et le refus ne pourront
# jamais annoncer deux nombres différents (#464).
from .core import org_quota
from .._types import Capability, ResolvedCtx, RestBinding

from ..registry import CAPABILITIES

_ID = {"id": "org_id"}


class NoInput(BaseModel):
    pass


class OrgIdInput(BaseModel):
    org_id: int


# Le domaine FERMÉ d'un rôle d'org (validé à l'écriture par `ORG_ROLES`) :
# le contrat le dit, pour qu'un client ne recopie pas l'énuméré à la main (#437).
OrgRole = Literal[ORG_ROLES]

# ── Formes de réponse ────────────────────────────────────────────────────────
# Rappel transverse : tous les horodatages de ces réponses sortent du row factory
# `db/_conn._str_dict_row` en `"YYYY-MM-DD HH:MM:SS"` — **pas** de l'ISO-8601 : ni
# `T`, ni offset (le `tzinfo` est RETIRÉ, pas converti). Ne pas les passer à un
# `Date.parse` qui suppose UTC.

class MyOrgEntry(BaseModel):
    """Une org dont tu es membre. **Superset assumé de deux contrats historiques** :
    `id` == `org_id` et `my_role` == `role` — même valeur, deux noms, aucun second
    concept derrière. Les orgs ARCHIVÉES n'apparaissent jamais ici."""
    id: int
    org_id: int
    name: str
    # Logo EFFECTIF : l'upload s'il existe, SINON une URL logo.dev dérivée du domaine
    # de marque déclaré. Une valeur non-nulle ne prouve donc pas qu'un logo a été
    # téléversé (c'est `logo_custom` de `org.get` qui le dit). None ⟹ monogramme.
    logo_url: Optional[str] = None
    member_count: int
    my_role: OrgRole
    role: OrgRole
    # `true` sur l'org MAISON (le défaut persistant), jamais sur une org « de
    # session » — ADR 0038 a retiré tout état de session côté serveur.
    active: bool
    # Le compte est-il BÊTA dans cette org (option `beta`, seam `access.has_option` :
    # comp user OU comp org OU plan) ? Par ORG et non sur /api/me : le front consulte
    # l'org de l'URL, pas l'org maison. C'est ce qui décide si une surface bêta
    # (`BETA_TOOLS` : le nouvel univers de contenu, `oto_resource_v2`, `oto_function`)
    # se MONTRE — la visibilité MCP masque la liste d'outils, mais un front ne lit pas
    # cette liste ; sans ce champ il ne peut que tout montrer ou rien. ⚠️ Il ne décide
    # PLUS des Agents (flottes, déclencheurs) : ouverts à toute org depuis le 24/09/2026.
    beta: bool = False
    # `true` = l'espace PERSONNEL posé d'office à l'inscription d'un compte
    # (`orgs.personal_of`, même source que `OrgBrief.personal` de la fiche), QUEL QUE
    # SOIT son nom : une org créée à la main et nommée « Perso » reste `false` (#1216).
    # ⚠️ L'étiquette est celle de l'org, pas « la mienne » : si un collègue t'a invité
    # dans son espace personnel, il figure ici avec `true` lui aussi.
    personal: bool


class OrgQuota(BaseModel):
    """Où tu en es du plafond d'espaces CRÉÉS, lisible **avant** de s'y cogner (#464).

    `created` ne compte que ce qui occupe encore une place : ni les espaces archivés
    (l'archivage rend sa place), ni ton espace personnel (posé d'office, non
    supprimable en tant que tel). `created` peut donc être plus petit que le nombre
    d'entrées d'`orgs` ci-dessus — l'espace perso y figure, il est bien à toi.
    ⚠️ Le plafond porte sur les espaces que TU as créés : rejoindre celui d'autrui
    n'en consomme aucun, et une org dont tu es membre sans l'avoir créée n'y entre pas.
    `remaining == 0` ⟹ la prochaine création sera refusée (429 `org_quota`).
    Super_admin, ou admin de ton propre tenant : pas de plafond réel — `cap` vaut
    alors une borne haute fixe (1 000 000), toujours un entier."""
    created: int
    cap: int
    remaining: int


class MyOrgs(BaseModel):
    orgs: list[MyOrgEntry]
    quota: OrgQuota
    # Id de l'org maison. **None est un état atteignable** (aucune ligne
    # d'appartenance active), pas une erreur : le repli est l'espace personnel.
    active_org: Optional[int] = None


class OrgMemberEntry(BaseModel):
    """Un membre de l'org.

    ⚠️ **`active` et `suspended` ne parlent pas de la même chose**, et le premier est
    un faux ami de longue date : `active` dit que CETTE org est l'org MAISON de cette
    personne — un membre parfaitement en état y est `false` dès qu'il travaille par
    défaut ailleurs. C'est `suspended` qui dit que le compte est neutralisé.

    Un membre en pause **reste dans la liste**, marqué. Le retirer serait détruire une
    appartenance qu'on a justement choisi de ne pas détruire, et laisserait un
    administrateur devant des documents signés par quelqu'un qui n'apparaît plus nulle
    part. Il ne compte en revanche dans aucune facture — non pas par décision de ce
    lot, mais parce qu'aucune facture ne compte les membres : l'abonnement est un
    forfait par org, et le seul compteur de « sièges » du dépôt
    (`db.count_unipile_accounts_for_org`) porte sur des comptes de messagerie."""
    sub: str
    # None quand aucune ligne `users` ne correspond (invité jamais connecté, compte
    # machine) — le membre existe quand même.
    email: Optional[str] = None
    name: Optional[str] = None
    avatar_url: Optional[str] = None
    role: OrgRole
    active: bool
    # Compte mis en pause (`users.suspended_at`). Faux pour tout le monde tant qu'un
    # administrateur n'a pas posé le geste.
    suspended: bool = False
    # Opérateur PLATEFORME (`admin`/`super_admin`, `access.is_operator_role` — même
    # prédicat que celui qui fait refuser une cible opératrice en vue bornée,
    # `api.routes._juger_vue_bornee`, oto#270) : le front s'en sert pour ne PAS
    # proposer « voir en tant que » sur ce membre, un geste que le backend refuserait
    # de toute façon (403 `view_as_hors_org`, ses droits débordant toute org).
    # ⚠️ **Servi au seul org_admin de CETTE org** (et à un opérateur plateforme, déjà
    # au courant) — `None` pour un membre ordinaire : le statut « opérateur » d'un
    # tiers n'est pas une donnée que la fiche org doit annoncer à tout le monde, et
    # seul l'org_admin en a l'usage (le bouton « voir en tant que » qu'il pilote).
    is_platform_operator: Optional[bool] = None


class OrgSecretEntry(BaseModel):
    """Un credential d'org POSÉ — jamais sa valeur : le coffre ne rend aucun secret
    par API. `base_url` est **absent de l'objet** (pas nul) hors connecteur remote."""
    provider: str
    set_by: Optional[str] = None
    set_at: Optional[str] = None
    base_url: Optional[str] = None


class OrgBilling(BaseModel):
    """DÉPRÉCIÉ (#1104) : le bloc `billing` de la fiche d'un MEMBRE, hérité de la
    facturation du cœur, retirée. Même forme qu'avant, servi tant que des fronts
    l'épinglent (`docs/alias-deprecies.md`, « Champs de réponse de la facturation du
    cœur »). Ce qui reste servi vient de l'état POUSSÉ par le commerce : `subscribed`
    (`active` ou `past_due`), `status`, `current_period_end`, `grace_until`,
    `canceled_at` ; rien de poussé = `subscribed: false` seul. Les autres champs sont
    déclarés, jamais servis : le cœur ne connaît plus ni plan, ni montant, ni moyen."""
    subscribed: bool
    plans: Optional[list[dict]] = None
    plan: Optional[str] = None
    label: Optional[str] = None
    amount: Optional[int] = None
    currency: Optional[str] = None
    interval: Optional[str] = None
    status: Optional[str] = None
    method: Optional[str] = None
    provider: Optional[str] = None
    comp: Optional[bool] = None
    contract: Optional[dict] = None
    current_period_end: Optional[str] = None
    next_billing_at: Optional[str] = None
    grace_until: Optional[str] = None
    canceled_at: Optional[str] = None


class OrgAdminBilling(BaseModel):
    """Le bloc `billing` de la fiche d'ADMIN : l'état d'abonnement POUSSÉ par le commerce
    (`service.org.subscription_state`), jamais la table de facturation du cœur. Deux
    formes, distinguées par `state` :

    - `state: "pushed"`, `source: "commerce"` — l'état reçu : `subscribed` (`active` ou `past_due`), `status`
      (`none` = aucun abonnement au commerce | `incomplete` | `active` | `past_due` |
      `canceled`), `block_code` + `block_since` (l'échéance que le commerce ne peut pas
      débiter, et depuis quand ; l'abonnement reste `active` pendant ce temps),
      `current_period_end`, `grace_until`, `canceled_at`, `emitted_at` (quand le commerce
      a lu cet état), `received_at` ;
    - `state: "missing"`, `source: "commerce"` — le commerce n'a encore rien poussé pour
      l'org : `code: "subscription_state_missing"`, `subscribed: false`, et aucun autre
      champ — pas de `status` deviné.

    ⚠️ Compatibilité avec la console d'avant (son contrat épinglé lit l'ancien bloc de la
    facturation du cœur) : `subscribed` reste un booléen toujours présent, et les champs
    de l'ancien bloc (`plan`, `amount`, `provider`…) restent DÉCLARÉS, jamais servis — le cœur ne lit
    plus sa table de facturation. Sous `state: "missing"`, `subscribed: false` n'affirme
    rien : c'est `state` qui dit si un état a été reçu. Les champs hérités se retirent
    quand la console a ré-épinglé ce bloc."""
    state: Literal["pushed", "missing"]
    source: Literal["commerce"]
    code: Optional[str] = None
    subscribed: bool
    status: Optional[str] = None
    # Champs de l'ancien bloc, déclarés pour la console d'avant, jamais servis.
    plans: Optional[list[dict]] = None
    plan: Optional[str] = None
    label: Optional[str] = None
    amount: Optional[int] = None
    currency: Optional[str] = None
    interval: Optional[str] = None
    method: Optional[str] = None
    provider: Optional[str] = None
    comp: Optional[bool] = None
    contract: Optional[dict] = None
    next_billing_at: Optional[str] = None
    block_code: Optional[str] = None
    block_since: Optional[str] = None
    current_period_end: Optional[str] = None
    grace_until: Optional[str] = None
    canceled_at: Optional[str] = None
    emitted_at: Optional[str] = None
    received_at: Optional[str] = None


class OrgBrief(BaseModel):
    """Identité de l'org."""
    id: int
    name: str
    # Cf. `MyOrgEntry.logo_url` : EFFECTIF (upload > logo.dev du domaine).
    logo_url: Optional[str] = None
    # `true` = un logo a réellement été téléversé (gate du bouton « retirer le logo »).
    # C'est la seule clé qui distingue un logo posé d'un logo dérivé du domaine.
    logo_custom: bool
    # Chaîne VIDE quand non renseigné (pas `null`) : le store écrit `""`.
    description: str
    domain: Optional[str] = None
    industry: str
    location: str
    # `true` = espace personnel : non archivable, recréé au boot s'il manque.
    personal: bool
    member_count: int
    # ⚠️ Clé **ABSENTE** (pas nulle) quand l'appelant n'est pas membre — cas réel sur
    # la face `/api/admin/orgs/{id}`, où un admin plateforme lit une org étrangère.
    my_role: Optional[OrgRole] = None
    # Fin d'essai poussée par le commerce (`service.org.trial`), ISO 8601 en UTC
    # explicite, `null` = pas d'essai en cours. Lue seulement : le cœur n'agit pas
    # dessus.
    trial_ends_at: Optional[str] = None


class OrgDetail(BaseModel):
    """Fiche d'org, servie à l'identique aux deux faces (membre et admin plateforme) :
    l'autz change, la forme non."""
    org: OrgBrief
    members: list[OrgMemberEntry]
    secrets: list[OrgSecretEntry]
    # Les drapeaux posés sur l'org (`beta`…), par nom d'option. Jamais une clé du
    # catalogue des droits : ce qui est ouvert se lit dans les droits déclarés.
    option_comps: list[str]
    billing: OrgBilling = Field(
        deprecated="Hérité de la facturation du cœur, retirée : l'état d'abonnement "
                   "vient du commerce.")


class OrgAdminDetail(OrgDetail):
    """La fiche d'org vue par un admin plateforme : celle des membres, plus les DROITS
    déclarés de l'org (oto-app#13), et son `billing`.

    `billing` = l'état poussé par le commerce (`OrgAdminBilling`, deux formes : reçu ou
    jamais reçu)."""
    billing: OrgAdminBilling
    # Toutes les lignes posées DANS l'org — portée org et personnes dans l'org — échues
    # et à venir comprises (une console doit voir un droit échu). Les dons faits à une
    # personne PARTOUT sont sur sa fiche, ou dans `GET /api/admin/entitlements`.
    entitlements: list[droits_admin.EntitlementRow]


def _members(org_id: int, *, exposer_operateur: bool) -> list[dict]:
    """`exposer_operateur` : servir `is_platform_operator` (org_admin ou opérateur
    plateforme qui lit cette fiche) ou le taire (`None`, simple membre — cf. le
    docstring d'`OrgMemberEntry`). ZÉRO requête ajoutée pour ce champ : le rôle
    plateforme (`users.role`) est DÉJÀ dans la ligne, lue pour email/name/avatar — une
    seule requête, `org_store.list_org_members_with_users` (jointure `users`), tient
    toute la liste, là où un `db.get_user` par membre la suivait ; et c'est cette ligne
    qui sert aussi ce verdict, via le MÊME prédicat qu'utilise
    `_juger_vue_bornee` pour refuser une cible opératrice (`access.is_operator_role`,
    équivalent d'`access.is_platform_operator` sur un rôle déjà en main)."""
    out = []
    for m in org_store.list_org_members_with_users(org_id):
        out.append({"sub": m["sub"], "email": m["email"], "name": m["name"],
                    "avatar_url": m["avatar_url"],
                    "role": m["org_role"], "active": m["is_active"],
                    # Gratuit : la ligne `users` vient de la même jointure.
                    "suspended": bool(m["suspended_at"]),
                    "is_platform_operator": (
                        access.is_operator_role(m["sub"], m["user_role"])
                        if exposer_operateur else None)})
    return out


logger = logging.getLogger(__name__)


def _beta_dans(sub: str, org_ids: list[int]) -> set[int]:
    """Les orgs où `sub` est `beta` — fail-CLOSED et TRACÉ. C'est l'appel d'amorçage
    du front : une panne du seam des options ne doit pas blanchir le sélecteur
    d'espaces, et une bêta qui s'ouvrirait sur un hoquet ne se verrait pas. Une
    lecture pour toutes les orgs (`access.orgs_with_option`), pas une par org."""
    try:
        return access.orgs_with_option(sub, BETA_OPTION, org_ids)
    except Exception:
        logger.warning("beta lookup fail-CLOSED for %s in orgs %s", sub, org_ids,
                       exc_info=True)
        return set()


def _list_my_orgs(ctx: ResolvedCtx, inp: NoInput) -> dict:
    # Vue bornée à O (oto#270) : la cible n'est vue que dans O — ses autres orgs n'y
    # figurent pas, et O n'est « active » que si c'est bien sa maison.
    borne = session_org.current_view_as_bound_org()
    # Lecture seule de bout en bout : UNE connexion pour l'appel, et le compte des
    # membres comme la bêta lus pour toutes les orgs d'un coup — jamais par org.
    with db.reuse_connection():
        return _list_my_orgs_lu(ctx, borne)


def _list_my_orgs_lu(ctx: ResolvedCtx, borne: Optional[int]) -> dict:
    orgs, active = [], None
    lignes = [o for o in org_store.list_orgs_for_user(ctx.sub)
              if borne is None or int(o["org_id"]) == borne]
    ids = [o["org_id"] for o in lignes]
    membres = org_store.count_org_members(ids)
    beta = _beta_dans(ctx.sub, ids)
    for o in lignes:
        if o["is_active"]:
            active = o["org_id"]
        orgs.append({  # superset REST(id/member_count/my_role) + MCP(org_id/role/active)
            "id": o["org_id"], "org_id": o["org_id"], "name": o["name"],
            # logo EFFECTIF : upload sinon dérivé logo.dev du domaine déclaré.
            "logo_url": org_store.effective_logo_url(o),
            "member_count": membres.get(o["org_id"], 0),
            "my_role": o["org_role"], "role": o["org_role"], "active": o["is_active"],
            # Calcul contre CETTE org (orgs explicites), jamais contre current_org.
            "beta": o["org_id"] in beta,
            # Lu dans la même requête que la liste (`list_orgs_for_user`), jamais
            # par org : même étiquette que la fiche (`is_personal_org`).
            "personal": o["personal"],
        })
    # Le quota voyage avec la liste : c'est l'outil par lequel un agent regarde ses
    # espaces, donc le seul endroit où il peut apprendre qu'il approche du mur sans
    # tenter une création pour le découvrir (#464, 2ᵉ demande).
    return {"orgs": orgs, "active_org": active, "quota": org_quota(ctx.sub)}


def _list_all_orgs(ctx: ResolvedCtx, inp: NoInput) -> dict:
    return {"orgs": [
        {**o, "logo_url": org_store.effective_logo_url(o),
         "member_count": len(org_store.list_org_members(o["id"]))}
        for o in org_store.list_all_orgs()
    ]}


def _fiche(ctx: ResolvedCtx, inp: OrgIdInput) -> dict:
    """La fiche d'org commune aux deux faces, SANS le bloc `billing` : chaque face
    pose le sien (`_org_detail`, `_org_admin_detail`)."""
    org = org_store.get_org(inp.org_id)
    if not org:
        from .._types import AuthzDenied
        raise AuthzDenied(404, "unknown_org", f"Org #{inp.org_id} inconnue.")
    my_role = org_store.get_org_role(inp.org_id, ctx.sub)
    # `is_platform_operator` par membre (ci-dessous) : servi à l'org_admin de CETTE
    # org (le seul à agir dessus, « voir en tant que ») et à un opérateur plateforme
    # (déjà au courant, `org.admin.get`) — pas à un simple membre. Une requête, pas
    # une par membre (cf. `_members`).
    # Le service (`org.admin.get` sous identité de service) lit la même fiche que
    # l'opérateur : même forme de réponse, quel que soit le porteur.
    exposer_operateur = (my_role == "org_admin" or est_service(ctx)
                         or access.is_platform_operator(ctx.sub))
    # La liste des membres est lue UNE fois : elle donne aussi `member_count`.
    membres = _members(inp.org_id, exposer_operateur=exposer_operateur)
    # `logo_url` = EFFECTIF (upload > logo.dev du domaine) ; `logo_custom` dit
    # au front si un upload existe (gate du bouton « remove logo »).
    brief = {"id": org["id"], "name": org["name"],
             "logo_url": org_store.effective_logo_url(org),
             "logo_custom": bool(org.get("logo_url")),
             "description": org.get("description") or "",
             "domain": org.get("domain"),
             "industry": org.get("industry") or "",
             "location": org.get("location") or "",
             # espace perso : non supprimable (gate du bouton « supprimer l'org »).
             "personal": org_store.is_personal_org(org["id"]),
             "member_count": len(membres),
             "trial_ends_at": org_store.get_trial_ends_at(org["id"])}
    if my_role is not None:
        brief["my_role"] = my_role
    return {
        "org": brief,
        "members": membres,
        "secrets": org_store.list_org_secrets(inp.org_id),
        # Les drapeaux de l'org, hors clés du catalogue (dons hérités inertes, #1104).
        "option_comps": catalogue.hors_catalogue(
            db.list_option_comps("org", str(inp.org_id))),
    }


_BILLING_MEMBRE = ("subscribed", "status", "current_period_end", "grace_until",
                   "canceled_at")


def _org_detail(ctx: ResolvedCtx, inp: OrgIdInput) -> dict:
    """La fiche d'un membre, avec le bloc `billing` DÉPRÉCIÉ (`OrgBilling`), réduit à
    ce que le commerce a poussé."""
    etat = _billing_du_commerce(inp.org_id)
    billing = {k: etat[k] for k in _BILLING_MEMBRE if k in etat}
    return {**_fiche(ctx, inp), "billing": billing}


def _billing_du_commerce(org_id: int) -> dict:
    """Le bloc `billing` de la fiche d'admin : l'état POUSSÉ par le commerce, qui
    facture — jamais la table de facturation du cœur, figée depuis la bascule. Rien de
    poussé pour l'org : aucun repli (une org bloquée se lirait « active »).
    Rien de poussé : la fiche reste servie ENTIÈRE, et le bloc NOMME l'absence
    (`state: "missing"`) sans rien deviner — des services lisent cette fiche, un refus
    les casserait pour un fait qu'ils savent lire."""
    try:
        with db._connect() as conn:
            etat = etat_abonnement.lire_etat(conn, org_id)
    except etat_abonnement.EtatJamaisPousse as e:
        # `subscribed: false` pour les lecteurs d'avant ; `state` dit l'absence.
        return {"source": "commerce", "state": "missing", "code": e.code,
                "subscribed": False}
    return {"source": "commerce", "state": "pushed",
            "subscribed": etat["status"] in ("active", "past_due"),
            **{k: etat[k] for k in ("status", "block_code", "block_since",
                                    "current_period_end", "grace_until", "canceled_at",
                                    "emitted_at", "received_at")}}


def _org_admin_detail(ctx: ResolvedCtx, inp: OrgIdInput) -> dict:
    """La fiche d'org, plus ses droits déclarés : servie au SEUL admin plateforme
    (`org.admin.get`, `oto_admin_org op=get`) — la fiche d'un membre n'en dit rien.
    Son `billing` est l'état poussé par le commerce (`_billing_du_commerce`)."""
    fiche = _fiche(ctx, inp)
    return {**fiche, "billing": _billing_du_commerce(inp.org_id),
            "entitlements": droits_admin.droits_de_l_org(inp.org_id)}


CAPABILITIES += [
    Capability(key="org.list", handler=_list_my_orgs, Input=NoInput, authz=SUB_ONLY,
               Output=MyOrgs,
               description=(
                   "List the organizations you belong to and which one is active. "
                   "`personal: true` marks an automatic personal space, created at "
                   "sign-up for one account, whatever its name: an org someone named "
                   "\"Perso\" by hand stays `personal: false`. It is normally yours; a "
                   "teammate's personal space you were invited into is `true` too."),
               mcp="oto_list_orgs", rest=RestBinding("GET", "/api/me/orgs")),
    # MCP fusionné dans oto_admin_org(op=list). REST conservé (dashboard).
    Capability(key="org.admin.list", handler=_list_all_orgs, Input=NoInput,
               authz=SERVICE_OU(COMMERCE, PLATFORM_ADMIN),
               description="[platform admin] List all organizations.",
               rest=RestBinding("GET", "/api/admin/orgs")),
    # org.get : REST-only, deux faces (membre vs platform), handler partagé.
    Capability(key="org.get", handler=_org_detail, Input=OrgIdInput, authz=ORG_MEMBER_OF("org_id"),
               Output=OrgDetail,
               rest=RestBinding("GET", "/api/orgs/{id}", _ID)),
    Capability(key="org.admin.get", handler=_org_admin_detail, Input=OrgIdInput,
               authz=SERVICE_OU(COMMERCE, PLATFORM_ADMIN), Output=OrgAdminDetail,
               rest=RestBinding("GET", "/api/admin/orgs/{id}", _ID)),
    # org.member.list (MCP-only) fusionné dans oto_admin_org_member(op=list).
    # org.secret.list (MCP-only) retiré du MCP (2026-06-25) : le dashboard lit les
    # secrets via la fiche org (org.admin.get → _org_detail). Pose = dashboard-only.
    # org.entitlement.list (MCP-only) fusionné dans oto_admin_namespace_access(op=list, scope=org).
    # La fiche org d'un MEMBRE (`_org_detail`) ne porte PAS de droits : org, members,
    # secrets, option_comps (#437), et le `billing` DÉPRÉCIÉ (`OrgBilling`). La fiche
    # ADMIN porte son propre `billing` et les droits (`_org_admin_detail`, oto-app#13).
]
