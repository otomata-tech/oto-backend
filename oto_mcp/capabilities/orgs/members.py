"""Capacités d'écriture sur les membres d'org (ADR 0009, barreau 2).

Réconcilie la divergence d'autz : la MÊME opération était platform-admin-only
en MCP et org_admin self-service en REST. Unifiée sur **`ORG_ADMIN_OF`**
(org_admin de l'org, platform-admin par escalade) — décision utilisateur. Les
deux chemins REST historiques (self `/api/orgs/{id}/…` + admin
`/api/admin/orgs/{id}/…`) sont conservés via le multi-binding (même
handler+autz) pour ne casser aucune vue du dashboard.

Contrat MCP : `org_id` (entier) remplace l'ancien `org` (id-ou-nom).
"""
from __future__ import annotations

from typing import Literal, Optional

from pydantic import BaseModel

from ... import db, org_store
from .._authz import ORG_ADMIN_OF, ORG_ADMIN_OF_OR_OPERATOR, SUB_ONLY
from .._types import (AuthzDenied, Capability, DeclaredError, ResolvedCtx, RestBinding,
                      cap_limit)
from ..registry import CAPABILITIES
from .._session_exigee import exiger_session
from . import _depart
from .core import refuser_maison_sous_verrou

_ID = {"id": "org_id"}  # placeholder de route {id} → champ Input org_id


def _resolve_target(target: str) -> str:
    """Email (d'un user déjà connecté) ou sub direct → sub. Lève AuthzDenied neutre."""
    target = (target or "").strip()
    if not target:
        raise AuthzDenied(400, "missing_target", "Cible (email ou sub) requise.")
    if "@" in target:
        # ⚠️ Une adresse ne désigne PAS un compte. Le même email peut porter
        # plusieurs comptes — le nôtre et celui d'un tenant tiers, qualifiés par
        # émetteur (ADR 0052). Jusqu'au 05/09/2026 on en prenait UN, celui que la
        # base rendait en premier, sans ordre fixé et sans le dire.
        #
        # Ce que ça coûtait, mesuré : une même adresse personnelle porte deux
        # comptes, 91 et 98 appels sur trente jours. Filtrer le monitoring par
        # cette adresse rendait 91 et taisait 98 — un chiffre PLAUSIBLE, jamais un
        # zéro, donc rien pour alerter. Et la même résolution sert à suspendre un
        # compte et à changer un rôle : on y jouait à pile ou face entre deux
        # homonymes.
        #
        # On refuse donc, en NOMMANT les candidats : l'appelant repasse avec un
        # sub, qui est sans ambiguïté. Deviner à sa place serait pire que refuser.
        users = db.get_users_by_email(target)
        if not users:
            raise AuthzDenied(400, "unknown_user",
                              f"Aucun user connu avec l'email `{target}` (doit s'être connecté une fois).")
        if len(users) > 1:
            subs = ", ".join(f"`{u['sub']}`" for u in users)
            raise AuthzDenied(
                400, "ambiguous_email",
                f"L'email `{target}` désigne {len(users)} comptes : {subs}. "
                "Une adresse n'identifie pas un compte — deux émetteurs peuvent la "
                "porter. Reprends avec le `sub` de celui que tu vises.")
        return users[0]["sub"]
    return target


def _count_org_admins(org_id: int) -> int:
    return sum(1 for m in org_store.list_org_members(org_id) if m["org_role"] == "org_admin")


def _check_role(role: str) -> str:
    if role not in org_store.ORG_ROLES:
        raise AuthzDenied(400, "invalid_role", f"Rôle invalide : {role!r}.")
    return role


def _require_org_exists(org_id: int) -> None:
    if not org_store.get_org(org_id):
        raise AuthzDenied(404, "unknown_org", f"Org #{org_id} inconnue.")


class MemberWritten(BaseModel):
    """Écho d'un changement de rôle.

    ⚠️ `sub` est le sub **RÉSOLU** : l'entrée accepte un email, la réponse ne le
    renvoie jamais — un client qui a envoyé un email doit garder sa propre trace
    pour rapprocher requête et réponse."""
    ok: bool
    org_id: int
    sub: str
    # Le rôle EFFECTIF après écriture (validé contre `org_store.ORG_ROLES`).
    role: str


class MemberAdded(BaseModel):
    """Réponse de l'ajout d'un membre. **Lire `status` avant tout** : il dit si une
    personne est membre, ou seulement invitée.

    - `status: "member"` — la cible était DÉJÀ membre (ou c'est l'appelant lui-même) :
      son rôle est écrit tout de suite, avec le MÊME anti-lockout que
      `POST /members/{sub}` (409 `last_org_admin` sur le dernier org_admin). `sub` =
      le sub résolu.
    - `status: "invited"` — la cible n'était pas membre : on n'entre dans une org que
      par une invitation qu'on accepte. Une invitation est émise à l'adresse donnée
      (même geste que `org.invite.create` : `email`, `invite_url`, `emailed`, mêmes 409
      `already_invited`) ; la personne n'est PAS membre tant qu'elle ne l'a pas
      acceptée, et son org active ne bouge pas. `sub` vaut null.

    Un non-membre désigné par un `sub` (sans adresse) est refusé en 400
    `invite_by_email` : une invitation vise une adresse."""
    ok: bool
    org_id: int
    status: Literal["member", "invited"]
    # Rôle écrit (`member`) ou rôle que l'invitation donnera (`invited`).
    role: str
    sub: Optional[str] = None
    # `invited` seulement — voir `InvitationEmitted` (`invite_url` est un secret porteur).
    email: Optional[str] = None
    invite_url: Optional[str] = None
    emailed: Optional[bool] = None


class MemberRemoved(BaseModel):
    """Retrait d'un membre par un org_admin. ⚠️ `removed` ne vaut **jamais** `false` :
    l'absence d'appartenance lève un 404 et le dernier org_admin un 409. C'est une
    constante d'écho, pas un verdict à tester.

    `sub` est le sub RÉSOLU (l'entrée acceptait un email)."""
    ok: bool
    org_id: int
    sub: str
    removed: bool


class AddMemberInput(BaseModel):
    org_id: int
    target: str                       # email ou sub
    role: str = "org_member"


class SetMemberRoleInput(BaseModel):
    org_id: int
    sub: str                          # membre cible (sub)
    role: str


class RemoveMemberInput(BaseModel):
    org_id: int
    target: str                       # email ou sub (route {sub} → target)


class LeaveOrgInput(BaseModel):
    org_id: int


def _write_member_role(org_id: int, sub: str, role: str, *, require_member: bool,
                       actor: str) -> dict:
    """Écrit le rôle d'un membre — le geste métier commun aux DEUX capacités d'écriture.

    `org_store.add_org_member` est un **upsert** : « ajouter » et « changer le rôle »
    touchent la même ligne, donc c'est la même opération et elle doit porter les mêmes
    gardes. Tant que l'anti-lockout vivait dans le seul `_set_member_role`, `POST /members`
    rétrogradait le dernier org_admin que `POST /members/{sub}` refusait de toucher (#273) —
    une règle tenue à deux endroits n'est tenue qu'au premier qu'on relit. D'où ce point
    de passage unique : toute nouvelle surface d'écriture de rôle passe par ici.

    `require_member` = la SEULE divergence légitime entre les deux : `set_role` exige une
    appartenance préexistante (404 sinon) ; `add` ne l'accepte absente que pour
    l'appelant lui-même (`_add_member` : un tiers non-membre reçoit une invitation).
    """
    current = org_store.get_org_role(org_id, sub)
    if current is None and require_member:
        raise AuthzDenied(404, "not_a_member", "Cible non-membre de l'org.")
    # `_session_exigee` : CHANGER un rôle, ou donner le rang d'admin, demande
    # une session — jamais un jeton. Ajouter un simple membre reste ouvert au jeton.
    if role == "org_admin" or (current is not None and current != role):
        exiger_session("Changer le rôle d'un membre ou nommer un admin")
    # Anti-lockout : ne pas rétrograder le dernier org_admin, par quelque route que ce soit.
    if current == "org_admin" and role != "org_admin" and _count_org_admins(org_id) <= 1:
        raise AuthzDenied(409, "last_org_admin", "Impossible de rétrograder le dernier org_admin.")
    org_store.add_org_member(org_id, sub, role, actor=actor)
    return {"ok": True, "org_id": org_id, "sub": sub, "role": role}


def _membre_vise(org_id: int, target: str) -> Optional[str]:
    """Le sub du MEMBRE de l'org que `target` (email ou sub) désigne, None si la cible
    n'en est pas membre. Une adresse portée par deux membres se refuse, comme
    `_resolve_target`."""
    if "@" not in target:
        return target if org_store.get_org_role(org_id, target) is not None else None
    subs = org_store.membres_par_email(org_id, target)
    if len(subs) > 1:
        raise AuthzDenied(
            400, "ambiguous_email",
            f"L'email `{target}` désigne {len(subs)} membres : "
            f"{', '.join(f'`{s}`' for s in subs)}. Reprends avec le `sub` de celui que tu vises.")
    return subs[0] if subs else None


def _add_member(ctx: ResolvedCtx, inp: AddMemberInput) -> dict:
    """Ajouter quelqu'un à une org, c'est l'INVITER : on n'entre dans une org que par
    une invitation qu'on accepte (`orgs/invites.py`). Seuls deux cas s'écrivent tout de
    suite : un membre existant (changement de rôle) et l'appelant lui-même (un
    opérateur plateforme qui rejoint une org par escalade `ORG_ADMIN_OF`)."""
    _require_org_exists(inp.org_id)
    role = _check_role(inp.role)
    target = (inp.target or "").strip()
    if not target:
        raise AuthzDenied(400, "missing_target", "Cible (email ou sub) requise.")
    sub = _membre_vise(inp.org_id, target)
    if sub is None and target == ctx.sub:
        sub = ctx.sub
    if sub is not None:
        return {**_write_member_role(inp.org_id, sub, role, require_member=False,
                                     actor=ctx.sub), "status": "member"}
    if "@" not in target:
        raise AuthzDenied(
            400, "invite_by_email",
            "Ce compte n'est pas membre de l'org : on y entre par une invitation qu'on "
            "accepte. Reprends avec son adresse email pour l'inviter.")
    # Import paresseux : l'ordre d'import des modules fixe celui de la table de routes.
    from . import invites
    emise = invites._invite_create(ctx, invites.InviteCreateInput(
        org_id=inp.org_id, email=target, role=role, send_email=True))
    return {"ok": True, "org_id": inp.org_id, "status": "invited", "role": emise["role"],
            "sub": None, "email": emise["email"], "invite_url": emise["invite_url"],
            "emailed": emise["emailed"]}


def _set_member_role(ctx: ResolvedCtx, inp: SetMemberRoleInput) -> dict:
    _require_org_exists(inp.org_id)
    role = _check_role(inp.role)
    return _write_member_role(inp.org_id, inp.sub, role, require_member=True,
                              actor=ctx.sub)


def _rendre_un_espace(sub: str) -> None:
    """Sorti de sa dernière org, un compte retrouve tout de suite une org
    (`ensure_home_org`, une org ordinaire) (même geste que l'archivage, `update._archive_org`) au lieu de
    traverser le système sans org. Un échec LÈVE : le retrait est déjà fait, mais
    l'appelant doit l'apprendre plutôt que de croire le compte servi — le backfill du
    boot n'est pas une excuse pour taire la panne."""
    if org_store.list_orgs_for_user(sub):
        return
    u = db.get_user(sub) or {}
    org_store.ensure_home_org(sub, email=u.get("email"), name=u.get("name"))


def _remove_member(ctx: ResolvedCtx, inp: RemoveMemberInput) -> dict:
    exiger_session("Retirer un membre d'une org")  # `_session_exigee`
    target_sub = _resolve_target(inp.target)
    # Anti-lockout : ne pas retirer le dernier org_admin.
    if org_store.get_org_role(inp.org_id, target_sub) == "org_admin" and _count_org_admins(inp.org_id) <= 1:
        raise AuthzDenied(409, "last_org_admin", "Impossible de retirer le dernier org_admin.")
    if not _depart.retirer(inp.org_id, target_sub, actor=ctx.sub):
        raise AuthzDenied(404, "not_a_member", "Cible non-membre de l'org.")
    _rendre_un_espace(target_sub)
    return {"ok": True, "org_id": inp.org_id, "sub": target_sub, "removed": True}


def _leave_org(ctx: ResolvedCtx, inp: LeaveOrgInput) -> dict:
    """Auto-retrait : l'appelant quitte une org dont il est membre (SUB_ONLY). Distinct
    de `org.member.remove` (org_admin retire un TIERS). L'org active bascule côté store
    (`remove_org_member` promeut la plus ancienne restante). On ne quitte pas sa
    dernière org (409 `last_org`).

    Sous le jeton d'un agent hébergé, refusé d'emblée (`verrou_org.py`) : quitter une
    org déplace la maison de la personne, et le jeton ne porte que l'org de son travail."""
    refuser_maison_sous_verrou(ctx, "me.leave_org")
    _require_org_exists(inp.org_id)
    role = org_store.get_org_role(inp.org_id, ctx.sub)
    if role is None:
        raise AuthzDenied(404, "not_a_member", "Tu n'es pas membre de cette org.")
    # Plus d'org perso (05/11/2026) : on ne quitte pas sa DERNIÈRE org — tout compte a
    # une org active, et l'en sortir lui en ferait poser une neuve aussitôt.
    if not [o for o in org_store.list_orgs_for_user(ctx.sub)
            if int(o["org_id"]) != int(inp.org_id)]:
        raise AuthzDenied(409, "last_org",
                          "C'est ta seule org — rejoins-en ou crée-en une autre avant de la quitter.")
    # Anti-lockout : le dernier org_admin doit nommer un successeur avant de partir.
    if role == "org_admin" and _count_org_admins(inp.org_id) <= 1:
        raise AuthzDenied(409, "last_org_admin",
                          "Tu es le dernier admin — nomme un autre admin avant de quitter l'org.")
    if not _depart.retirer(inp.org_id, ctx.sub, actor=ctx.sub):
        raise AuthzDenied(404, "not_a_member", "Tu n'es pas membre de cette org.")
    _rendre_un_espace(ctx.sub)
    return {"ok": True, "org_id": inp.org_id, "left": True}


def _my_departure(ctx: ResolvedCtx, inp: LeaveOrgInput) -> dict:
    refuser_maison_sous_verrou(ctx, "me.departure")
    _require_org_exists(inp.org_id)
    return _depart.apercu(inp.org_id, ctx.sub)


def _member_departure(ctx: ResolvedCtx, inp: RemoveMemberInput) -> dict:
    exiger_session("Voir ce qu'emporte le départ d'un membre")  # `_session_exigee`
    return _depart.apercu(inp.org_id, _resolve_target(inp.target))


class LeftOrg(BaseModel):
    """Auto-retrait réussi. `ok`/`left` sont redondants par HISTOIRE (le dashboard lit
    `ok`), pas par design — ne pas en déduire un motif d'enveloppe."""
    ok: bool
    org_id: int
    left: bool


# ── le journal des entrées et sorties (otomata-tech/oto#145) ─────────────────
#
# Lecture réservée aux admins de l'org et à l'opérateur plateforme
# (`ORG_ADMIN_OF_OR_OPERATOR`). Un ex-membre n'a plus de rôle dans l'org : il est refusé comme
# n'importe quel tiers, et rien ici ne lui est adressé — ni notification, ni lecture.

EVENTS_MAX = 200
EVENTS_DEFAUT = 50


class MemberEventsInput(BaseModel):
    org_id: int
    limit: Optional[int] = None       # défaut 50, écrêté à 200
    before_id: Optional[int] = None   # curseur : `next_before_id` de la page précédente


class MemberEvent(BaseModel):
    """Un geste sur l'appartenance. `old_role` vaut null pour `added`, `new_role` pour
    `removed`. `actor_sub` null = le système (espace personnel créé d'office, invitation
    honorée à l'inscription) ; égal à `sub` sur un `removed` = la personne est partie
    d'elle-même. `email`/`name`/`actor_email` viennent du compte, null s'il n'existe
    plus."""
    id: int
    sub: str
    email: Optional[str] = None
    name: Optional[str] = None
    action: Literal["added", "removed", "role_changed"]
    old_role: Optional[str] = None
    new_role: Optional[str] = None
    actor_sub: Optional[str] = None
    actor_email: Optional[str] = None
    # UTC, forme du store (« AAAA-MM-JJ HH:MM:SS »), comme les autres lentilles d'org.
    at: str


class MemberEvents(BaseModel):
    """Le journal, le plus récent d'abord. `next_before_id` null = dernière page ;
    sinon, le renvoyer tel quel en `before_id`. Commence au déploiement du journal : un
    membre arrivé avant n'a pas de ligne `added`."""
    org_id: int
    events: list[MemberEvent]
    next_before_id: Optional[int] = None


def _member_events(ctx: ResolvedCtx, inp: MemberEventsInput) -> dict:
    _require_org_exists(inp.org_id)
    limit = cap_limit(inp.limit, EVENTS_MAX, default=EVENTS_DEFAUT)
    rows = org_store.list_member_events(inp.org_id, limit=limit, before_id=inp.before_id)
    return {
        "org_id": inp.org_id,
        # Projection EXPLICITE : la réponse reste étroite si la requête s'élargit.
        "events": [{"id": r["id"], "sub": r["sub"], "email": r["email"],
                    "name": r["name"], "action": r["action"],
                    "old_role": r["old_role"], "new_role": r["new_role"],
                    "actor_sub": r["actor_sub"], "actor_email": r["actor_email"],
                    "at": r["at"]}
                   for r in rows],
        "next_before_id": rows[-1]["id"] if len(rows) == limit else None,
    }


CAPABILITIES += [
    Capability(
        key="org.member.add", handler=_add_member, Input=AddMemberInput,
        authz=ORG_ADMIN_OF("org_id"), Output=MemberAdded,
        description=("Add someone to an org you administer (role: org_member|org_admin). "
                     "A person who is not yet a member is INVITED (by email): they join "
                     "only once they accept, and the answer says `status: invited`. An "
                     "existing member gets the role right away (`status: member`)."),
        # MCP fusionné dans oto_admin_org_member(op=add). REST conservé (dashboard).
        rest=(RestBinding("POST", "/api/orgs/{id}/members", _ID),
              RestBinding("POST", "/api/admin/orgs/{id}/members", _ID)),
    ),
    Capability(
        key="org.member.set_role", handler=_set_member_role, Input=SetMemberRoleInput,
        authz=ORG_ADMIN_OF("org_id"), Output=MemberWritten,
        description="Change a member's role in an org you administer (org_member|org_admin).",
        # Session interactive seule (`_session_exigee`) sur les DEUX paliers.
        # `org.member.add` reste ouvert au jeton : sa garde de handler ne refuse que le
        # rang d'admin et le changement de rôle d'un membre existant.
        rest=(RestBinding("POST", "/api/orgs/{id}/members/{sub}", _ID, allow_api_token=False),
              RestBinding("POST", "/api/admin/orgs/{id}/members/{sub}", _ID,
                          allow_api_token=False)),
    ),
    Capability(
        key="org.member.remove", handler=_remove_member, Input=RemoveMemberInput,
        authz=ORG_ADMIN_OF("org_id"), Output=MemberRemoved,
        description=("Remove a member (by email or sub) from an org you administer. Their "
                     "connections and hosted messaging accounts in this org are deleted for "
                     "good, and their agents here are switched off (`org.member.departure` "
                     "lists them first)."),
        # MCP fusionné dans oto_admin_org_member(op=remove). REST conservé (dashboard).
        # Session interactive seule (`_session_exigee`) sur les DEUX paliers.
        rest=(RestBinding("DELETE", "/api/orgs/{id}/members/{sub}",
                          {"id": "org_id", "sub": "target"}, allow_api_token=False),
              RestBinding("DELETE", "/api/admin/orgs/{id}/members/{sub}",
                          {"id": "org_id", "sub": "target"}, allow_api_token=False)),
    ),
    Capability(
        key="me.leave_org", handler=_leave_org, Input=LeaveOrgInput,
        authz=SUB_ONLY, Output=LeftOrg,
        # Dans l'ORDRE des gardes du handler : c'est un contrat (le premier refus qui
        # s'applique est rendu, les suivants ne sont pas évalués).
        errors=(DeclaredError(403, "org_out_of_job",
                              "sous le jeton d'un agent hébergé : il ne fait pas quitter "
                              "une org à la personne"),
                DeclaredError(404, "unknown_org", "l'org n'existe pas"),
                DeclaredError(404, "not_a_member", "tu n'es pas membre de cette org"),
                DeclaredError(409, "last_org",
                              "c'est ta seule org — rejoins-en ou crée-en une autre avant"),
                DeclaredError(409, "last_org_admin",
                              "tu es le dernier admin — nomme un successeur avant")),
        description=("Leave an org you belong to (self-removal). Refused for your last org or if "
                     "you are its last admin. Your connections and hosted messaging accounts in "
                     "this org are deleted for good, and your agents here are switched off "
                     "(`me.departure` lists them first)."),
        # Self-service dashboard (REST-only) : quitter depuis « paramètres » de l'org.
        rest=RestBinding("DELETE", "/api/me/orgs/{id}/membership", {"id": "org_id"}),
    ),
    Capability(
        key="me.departure", handler=_my_departure, Input=LeaveOrgInput,
        authz=SUB_ONLY, Output=_depart.DeparturePreview,
        errors=(DeclaredError(403, "org_out_of_job",
                              "sous le jeton d'un agent hébergé"),
                DeclaredError(404, "unknown_org", "l'org n'existe pas"),
                DeclaredError(404, "not_a_member", "tu n'es pas membre de cette org")),
        description=("What leaving this org removes: my plan here, my connections, my "
                     "messaging accounts, the accounts I borrow, and the agents it "
                     "switches off. Read only, no secret."),
        rest=RestBinding("GET", "/api/me/orgs/{id}/departure", {"id": "org_id"}),
    ),
    Capability(
        key="org.member.departure", handler=_member_departure, Input=RemoveMemberInput,
        authz=ORG_ADMIN_OF("org_id"), Output=_depart.DeparturePreview,
        errors=(DeclaredError(404, "not_a_member", "cible non-membre de l'org"),),
        description=("What removing this member takes away, before doing it: same body "
                     "as `me.departure`. Read only, no secret."),
        rest=RestBinding("GET", "/api/orgs/{id}/members/{sub}/departure",
                         {"id": "org_id", "sub": "target"}, allow_api_token=False),
    ),
    Capability(
        key="org.member.events", handler=_member_events, Input=MemberEventsInput,
        authz=ORG_ADMIN_OF_OR_OPERATOR("org_id"), Output=MemberEvents,
        errors=(DeclaredError(404, "unknown_org", "l'org n'existe pas"),),
        description=("Membership log of an org you administer: who joined, left or "
                     "changed role, when, and who did it. Newest first, paginated "
                     "(`limit`, `before_id`)."),
        # MCP fusionné dans oto_admin_org_member(op=events).
        rest=RestBinding("GET", "/api/orgs/{id}/members/events", _ID),
    ),
]
