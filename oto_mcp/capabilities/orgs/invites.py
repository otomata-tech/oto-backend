"""Capacités d'invitation d'org (onboarding SaaS, ADR 0009).

Émission : une invitation part par mail avec un lien `/invitation/<token>`
(jeton long, 256 bits, seul son hash est persisté) ; sans envoi, l'émetteur
partage ce même lien lui-même. Le code court partageable a existé et a été
RETIRÉ le 15/09/2026 (oto-backend#560 : 7 caractères, ~34 bits, brute-forçable) —
le token long est désormais l'UNIQUE façon d'entrer.

create/list/revoke gatés `ORG_ADMIN_OF` (platform-admin par escalade) ; accept en
`SUB_ONLY` (modèle bearer : le token suffit, cf. `org_store.accept_invitation`, sauf au
rang d'admin : le compte doit avoir l'adresse invitée, vérifiée) ;
claim en `SUB_ONLY` sans token — l'adresse VÉRIFIÉE du compte désigne l'invitation,
pour l'invité déjà inscrit qui ouvre un lien vers l'org plutôt que le mail.

Deux gestes NÉGATIFS, à ne pas confondre — c'est la distinction que #654 a fait
naître : la **révocation** (`ORG_ADMIN_OF`) est l'émetteur qui retire ce qu'il a
émis, le **refus** (`SUB_ONLY` + adresse confrontée) est l'invité qui dit non.
Jusqu'au 2026-09-01 seul le premier existait : une personne qui ne voulait pas
rejoindre n'avait aucun moyen de le dire, et son invitation restait en attente.
"""
from __future__ import annotations

import logging

from typing import Literal, Optional

from pydantic import BaseModel

from ... import config, db, org_store, org_suspension, tenancy
from ...auth import annuaire
from ... import email as email_mod  # alias : le param `email` d'emit_invitation masquerait le module
from .._authz import ORG_ADMIN_OF, SUB_ONLY
from .._session_exigee import exiger_session
from .._types import AuthzDenied, Capability, DeclaredError, ResolvedCtx, RestBinding
from ..registry import CAPABILITIES

logger = logging.getLogger(__name__)

_ID = {"id": "org_id"}


def _invite_base(front_base: str | None = None) -> str:
    """Base PUBLIQUE des liens d'invitation partagés (court, marketing).
    `front_base` = le front qui héberge l'org (`orgs.front_base_url`, ex. un tenant tiers) ;
    absent = la base que l'instance DÉCLARE (`config.invite_base_url`, sans défaut)."""
    return front_base.rstrip("/") if front_base else config.invite_base_url()


def _nominal_url(token: str, email_addr: str | None = None, *,
                 front_base: str | None = None) -> str:
    """Lien d'une invitation nominative : `/invitation/<token>`. Augmenté d'un
    magic-link Logto (OTT) quand on connaît l'email invité → connexion sans saisie
    de jeton. Sans email = lien nu, partageable à la main.

    ⚠️ L'OTT est minté sur NOTRE Logto (`LOGTO_ENDPOINT`, un seul global) et
    n'authentifie que contre lui. Une org sous front tiers a son propre émetteur
    (ex. `auth.<tenant>.ai` depuis le 2026-08-03) — un OTT oto y serait inerte,
    soit un échec de connexion silencieux pour l'invité. Donc pas de magic-link dès
    que l'org porte un `front_base_url` : le jeton nu suffit (modèle bearer).
    Le jour de l'étage tenant (ADR 0052), la condition devient « l'émetteur du tenant
    est le nôtre » — dont la présence d'un front tiers n'est ici qu'un proxy."""
    url = f"{_invite_base(front_base)}/invitation/{token}"
    if email_addr and not front_base:
        return annuaire.magic_url(url, email_addr.strip())
    return url


def _same_address(a: str | None, b: str | None) -> bool:
    """Les deux adresses désignent-elles la même boîte (strip + casse) ?

    Comparaison SEULE, jamais de validation : on décide ici d'un droit à partir de
    deux valeurs déjà stockées (l'email de l'invitation, celui du compte), pas de la
    forme d'une saisie — lever un `invalid_email` sur une donnée en base rendrait un
    400 incompréhensible à qui ne fait que cliquer « refuser ». Une adresse absente
    n'égale RIEN, pas même une autre absence : une invitation anonyme n'est adressée
    à personne, donc à personne en particulier."""
    a, b = (a or "").strip().lower(), (b or "").strip().lower()
    return bool(a) and a == b


def _norm_email(raw: str | None, *, required: bool) -> str | None:
    e = (raw or "").strip().lower() or None
    if required and not e:
        raise AuthzDenied(400, "invalid_email", "Email requis pour un envoi par mail.")
    if e is not None and "@" not in e:
        raise AuthzDenied(400, "invalid_email", "Email invalide.")
    return e


# --- Sorties ----------------------------------------------------------------

class InvitationEmitted(BaseModel):
    """Invitation créée. Forme commune aux TROIS niveaux de la cascade
    (plateforme / org / équipe) — d'où le champ `role` unique, qui porte le rôle
    d'équipe quand il y en a un, sinon le rôle d'org.

    ⚠️ **`emailed: false` confond deux causes** : « tu n'as pas demandé d'envoi »
    (`send_email=false`, cas nominal du partage manuel) et « l'envoi a échoué ». Rien
    dans la réponse ne les distingue — un front qui affiche « mail envoyé » sur
    `ok: true` peut mentir. Traiter `emailed: false` comme « à partager soi-même ».

    ⚠️ `invite_url` est le lien **NU** (`/invitation/<token>`) : le token qu'il porte
    EST le secret porteur — le détenir suffit à rejoindre l'org comme membre (seule une
    invitation au rang d'admin vérifie que l'accepteur est bien `email`). À traiter comme
    un jeton, pas comme un identifiant. Le magic-link Logto, quand il est minté, ne part que dans
    le MAIL — le partager depuis cette réponse ne transporte donc jamais la
    connexion sans saisie. Et une org rattachée à un front tiers n'en obtient aucun
    (l'OTT serait inerte sur son émetteur).

    Une adresse déjà membre, ou déjà invitée (invitation encore valide), est refusée
    en 409 — `already_member` / `already_invited`, l'invitation existante dans
    `details` (depuis le 29/08/2026, #622 ; avant, un 200 et un code de plus). Une
    invitation expirée, consommée ou révoquée ne bloque pas."""
    ok: bool
    # Email NORMALISÉ (strip + minuscules), ou None quand l'invitation est un simple
    # lien à partager.
    email: Optional[str] = None
    role: str
    invite_url: str
    emailed: bool


# Le palier d'une invitation, DÉRIVÉ par `org_store.invitations._scope_of` (seul
# émetteur, quatre branches) — pas une colonne (#437).
InvitationScope = Literal["platform", "org", "team", "resource"]


class InvitationEntry(BaseModel):
    """Une invitation en attente."""
    id: int
    email: Optional[str] = None
    # NOT NULL en base (défaut `org_member`), lu tel quel par les deux listes (#437) —
    # même sur une invitation d'équipe, où c'est le rôle d'org qu'elle donnera.
    org_role: str
    group_role: Optional[str] = None
    org_id: Optional[int] = None
    group_id: Optional[int] = None
    invited_by: Optional[str] = None
    source: Optional[str] = None
    created_at: Optional[str] = None
    expires_at: Optional[str] = None
    org_name: Optional[str] = None
    group_name: Optional[str] = None
    # Dérivé (team si group_id, sinon org si org_id, sinon platform). Sur CETTE
    # capacité il vaut toujours "org" — les invitations d'équipe en sont exclues.
    scope: InvitationScope


class Invitations(BaseModel):
    """Invitations d'ORG en attente. ⚠️ **Une liste vide ne veut pas dire « personne
    n'a été invité »** : trois populations en sont absentes — les invitations
    d'ÉQUIPE (`group_id` non nul, servies par l'écran équipe), les **acceptées** et
    les **expirées**. Cette vue est une file d'attente, pas un historique."""
    invitations: list[InvitationEntry]


class InvitationRevoked(BaseModel):
    """Révocation. Non idempotente : une invitation inconnue **ou déjà acceptée** rend
    un 404 (`unknown_invitation`) — accepter puis révoquer est impossible, il faut
    retirer le membre. `revoked` réécho l'id demandé."""
    ok: bool
    revoked: int


class InvitationDeclined(BaseModel):
    """Invitation REFUSÉE (oto-backend#654). L'invitation est fermée : elle quitte
    la file de l'émetteur, et plus aucun chemin ne peut la consommer (ni `accept`, ni la reprise automatique au
    signup par l'email).

    ⚠️ **Refuser n'est pas quitter.** Aucune appartenance n'est créée ni retirée : si
    la personne était déjà membre de l'org par ailleurs, elle l'est toujours. Pour
    partir, c'est `DELETE /api/me/orgs/{id}/membership`.

    ⚠️ **`org_id: null` avec `ok: true`** = invitation de PLATEFORME refusée (il n'y
    avait pas d'org à rejoindre) — même piège que sur l'acceptation.

    Le refus n'est **pas définitif pour la personne, seulement pour CETTE
    invitation** : l'émetteur peut en émettre une nouvelle immédiatement (une
    invitation refusée ne déclenche plus le 409 `already_invited` de #622). Il n'est
    en revanche **pas notifié** — la plateforme n'a pas encore de préférences de
    notification ; il voit seulement l'invitation quitter sa file, comme s'il l'avait
    révoquée.

    Re-refuser la même invitation est idempotent (même réponse)."""
    ok: bool
    declined: bool
    scope: InvitationScope
    org_id: Optional[int] = None
    group_id: Optional[int] = None
    name: Optional[str] = None                  # nom de l'org qu'on ne rejoindra pas


class InvitationAccepted(BaseModel):
    """Invitation consommée (modèle bearer : le token SUFFIT, l'identité de
    l'accepteur n'est pas confrontée à l'email invité ; sauf au rang d'admin, d'org ou
    d'équipe, qui demande l'adresse invitée, vérifiée).

    ⚠️ **`org_id: null` avec `ok: true` est un succès qui ne rejoint rien** : c'est une
    invitation de PLATEFORME (attribution d'onboarding), consommée sans adhésion. Un
    front qui redirige vers `/orgs/{org_id}` construira une URL invalide.

    Quand `org_id` est présent, l'org rejointe devient bien l'org MAISON — `active_org`
    en est l'écho fidèle (`set_active_org` est appelé explicitement), pas une supposition.

    Ré-accepter par le MÊME sub est idempotent (même réponse) ; par un autre, c'est un
    410 `invalid_or_expired`."""
    ok: bool
    org_id: Optional[int] = None
    org_role: Optional[str] = None
    group_id: Optional[int] = None
    group_role: Optional[str] = None
    active_org: Optional[int] = None
    name: Optional[str] = None
    # Partage EN ATTENTE d'UN objet (29/09/2026) : `org_id` null, l'accès à cet
    # objet est donné (`resource_role`), aucune org n'est rejointe ; `name` = le nom
    # de l'objet.
    resource_type: Optional[str] = None
    resource_id: Optional[str] = None
    resource_role: Optional[str] = None
    # L'org d'où l'invité OUVRE cet objet, pour que le front y mène —
    # `/org/<resource_org_id>/apps/<resource_id>` : celle où l'objet vit s'il en est
    # membre, sinon son org active (un objet partagé à une personne se lit par son
    # numéro, d'où qu'elle soit). Null quand aucune n'est connue.
    resource_org_id: Optional[int] = None
    # Partage d'app qui REPREND un partage échu de ce compte (22/12/2026) : `reopened`,
    # le rôle d'app qu'il garde (null = celui par défaut) et les tableaux de l'app où un
    # périmètre borne ses lignes (null = aucun : pas de périmètre, ou il modifie l'app).
    # Absents de toute autre acceptation, et de la répétition d'une acceptation déjà faite.
    reopened: Optional[Literal[True]] = None
    app_role: Optional[str] = None
    scoped_tables: Optional[list[str]] = None


# --- Inputs -----------------------------------------------------------------

class InviteCreateInput(BaseModel):
    org_id: int
    email: str | None = None
    role: str = "org_member"
    send_email: bool = True


class InviteListInput(BaseModel):
    org_id: int


class InviteRevokeInput(BaseModel):
    org_id: int
    invite_id: int


class InviteAcceptInput(BaseModel):
    token: str | None = None


class InviteClaimInput(BaseModel):
    org_id: int


class InviteRejectInput(BaseModel):
    """Même façon de désigner l'invitation que l'acceptation — c'est la symétrie
    que le front tiers demandait (#654). Rien de plus : le refus ne prend pas
    d'org_id, l'invitation porte déjà sa cible."""
    token: str | None = None


# --- Émission partagée (cascade plateforme/org/équipe) ----------------------

def emit_invitation(ctx: ResolvedCtx, *, org_id: int | None, email: str | None,
                    send_email: bool, source: str, role: str,
                    target_name: str | None,
                    group_id: int | None = None,
                    group_role: str | None = None) -> dict:
    """Cœur partagé d'émission d'une invitation, commun aux 3 niveaux de la cascade
    (plateforme/org/équipe). Crée la ligne (scope dérivé des cibles), forge le lien
    `/invitation/<token>` et, si demandé, envoie le mail (`target_name` = ce qu'on
    rejoint, None = plateforme → « rejoindre <marque de l'instance> »).

    Le front destinataire (base du lien, marque du mail) est **dérivé de l'org cible**
    (`orgs.front_*`), jamais déclaré par l'appelant : une invitation ne peut pas
    prétendre venir d'un front auquel l'org n'appartient pas, et les 3 niveaux en
    héritent sans rien porter. Sans org (invitation plateforme pure) = la marque
    que l'instance déclare (`email_brand.marque_instance`).

    Une invitation qui donne le rang d'ADMIN (d'org ou d'équipe) demande une session,
    jamais un jeton (`_session_exigee`) — les trois niveaux passent ici,
    les deux faces aussi. Inviter un simple membre reste ouvert au jeton. Elle se fait
    toujours à une adresse : seul le compte qui l'a peut l'accepter
    (`_garde_rang_d_admin`)."""
    admin = role == "org_admin" or group_role == "group_admin"
    if admin:
        exiger_session("Inviter quelqu'un comme admin")
    email_addr = _norm_email(email, required=send_email)
    if admin and not email_addr:
        raise AuthzDenied(400, "invalid_email",
                          "Une invitation à un rôle d'administrateur se fait à une adresse : "
                          "seul le compte qui l'a peut l'accepter. Indique son email.")
    front_base, brand = org_store.org_front(org_id)
    _, token = org_store.create_invitation(
        org_id, email_addr, role, invited_by=ctx.sub, source=source,
        group_id=group_id, group_role=group_role)
    share_url = _nominal_url(token, front_base=front_base)
    emailed = False
    if send_email and email_addr:
        hote = db.get_user(ctx.sub) or {}
        inviter = hote.get("email")
        # Locale du DESTINATAIRE, si connue (oto-backend#700) : un invité qui a
        # déjà un compte oto (ré-invitation, autre org) a peut-être déjà posé sa
        # préférence via `me.locale.set`. Une adresse jamais vue n'a pas encore
        # de ligne `users` ⟹ locale=None ⟹ le gabarit sert la langue que la marque
        # déclare (`OTO_BRAND_LANGUE`, `tenants.brand.langue`), FR à défaut — la
        # détection de langue pour un contact jamais loggé reste hors scope.
        locale = (db.get_user_by_email(email_addr) or {}).get("locale")
        emailed = email_mod.send_invite_email(
            email_addr, target_name, _nominal_url(token, email_addr, front_base=front_base),
            inviter, brand=brand, locale=locale, inviter_name=hote.get("name"))
    return {"ok": True, "email": email_addr, "role": group_role or role,
            "invite_url": share_url, "emailed": emailed}


# --- Handlers ---------------------------------------------------------------

def _refuse_member_or_invited(org_id: int, email_addr: str | None) -> None:
    """Le refus #622 (29/08/2026), sur l'adresse NORMALISÉE : inviter un membre actuel
    n'a pas de sens, et une deuxième invitation vivante pour la même adresse est un
    deuxième secret porteur. Sans adresse (lien à partager), rien à comparer.
    Membre d'abord : il n'y a rien à renvoyer, la personne est déjà là. Invitée
    ensuite, avec de quoi RENVOYER l'existante — jamais son token, qui suffit à
    rejoindre l'org. Expirée, consommée ou révoquée = plus dans la file = pas un
    doublon."""
    if not email_addr:
        return
    if org_store.get_org_member_by_email(org_id, email_addr):
        raise AuthzDenied(409, "already_member",
                          f"{email_addr} est déjà membre de cette org : rien à inviter.")
    inv = org_store.find_pending_invitation(org_id, email_addr)
    if inv:
        raise AuthzDenied(
            409, "already_invited",
            f"{email_addr} a déjà une invitation en attente (#{inv['id']}, expire le "
            f"{inv['expires_at']}) : la renvoyer ou la révoquer plutôt qu'en émettre "
            "une deuxième.",
            details={"invitation": {"id": inv["id"], "created_at": inv["created_at"],
                                    "expires_at": inv["expires_at"]}})


def _invite_create(ctx: ResolvedCtx, inp: InviteCreateInput) -> dict:
    if inp.role not in org_store.ORG_ROLES:
        raise AuthzDenied(400, "invalid_role", f"Rôle invalide : {inp.role!r}.")
    org = org_store.get_org(inp.org_id)
    if not org:
        raise AuthzDenied(404, "unknown_org", f"Org #{inp.org_id} inconnue.")
    _refuse_member_or_invited(inp.org_id, _norm_email(inp.email, required=inp.send_email))
    return emit_invitation(ctx, org_id=inp.org_id, email=inp.email,
                           send_email=inp.send_email, source="org_admin",
                           role=inp.role, target_name=org["name"])


def _invite_list(ctx: ResolvedCtx, inp: InviteListInput) -> dict:
    return {"invitations": org_store.list_invitations(inp.org_id)}


def _invite_revoke(ctx: ResolvedCtx, inp: InviteRevokeInput) -> dict:
    if not org_store.revoke_invitation(inp.org_id, inp.invite_id):
        raise AuthzDenied(404, "unknown_invitation", "Invitation introuvable ou déjà acceptée.")
    return {"ok": True, "revoked": inp.invite_id}


def _invite_accept(ctx: ResolvedCtx, inp: InviteAcceptInput) -> dict:
    """Accepte une invitation d'org par token mail. Modèle bearer : le secret suffit,
    sauf au rang d'admin (`_garde_rang_d_admin`).

    `active_org` est **lu après l'écriture**, jamais recopié de l'invitation : depuis
    oto#161 accepter ne déplace plus une maison réelle établie, et annoncer l'org
    rejointe comme maison serait un accusé de réception faux — le front s'y fierait
    pour router, l'agent pour supposer où tombent ses appels sans axe."""
    if not inp.token:
        raise AuthzDenied(400, "missing_token", "Aucun token d'invitation fourni.")
    _garde_org_suspendue(inp.token)
    _garde_invitation_plateforme(inp.token)
    _garde_rang_d_admin(ctx, inp.token)
    _garde_partage_d_app(ctx, inp.token)
    _garde_partage_d_app_retenu(ctx, inp.token)
    res = org_store.accept_invitation(inp.token, ctx.sub)
    if not res:
        raise AuthzDenied(410, "invalid_or_expired", "Invitation invalide, expirée ou déjà utilisée.")
    return _accepted(ctx, res)


def _garde_org_suspendue(token: str) -> None:
    """L'org jugée est celle de l'INVITATION, pas celle sous laquelle l'appel résout
    (la maison du compte, exemptée dans `org_suspension.OUVERTES` : sans ça un espace
    perso suspendu interdisait de rejoindre l'org qui paie). Une invitation inconnue
    ou consommée passe : c'est l'acceptation qui la juge (idempotence, 410)."""
    inv = org_store.get_invitation_by_token(token)
    if inv and inv.get("org_id") and (texte := org_suspension.refus(inv["org_id"])):
        raise AuthzDenied(403, "org_suspended", texte)


def _garde_invitation_plateforme(token: str) -> None:
    """Une invitation plateforme qui porte une org n'est honorée que si son émetteur
    est super admin (`org_store.invitation_hors_droit`, la règle de l'émission). Le
    store la refuse sur tous les chemins ; ici, le refus du lien se dit avec son code
    plutôt qu'en « invalide ou expirée »."""
    inv = org_store.get_invitation_by_token(token)
    if inv and org_store.invitation_hors_droit(inv):
        raise AuthzDenied(403, "platform_invite_not_allowed",
                          "Cette invitation rattache à une org sans avoir été émise par "
                          "le super admin : elle ne peut pas être acceptée.")


def donne_le_rang_d_admin(inv: dict) -> bool:
    """L'invitation donne-t-elle le rang d'admin, d'org ou d'équipe ? Même définition
    qu'à l'émission (`emit_invitation`)."""
    return ((inv.get("org_id") is not None and inv.get("org_role") == "org_admin")
            or (inv.get("group_id") is not None and inv.get("group_role") == "group_admin"))


def _garde_rang_d_admin(ctx: ResolvedCtx, token: str) -> None:
    """Une invitation au rang d'admin ne s'accepte que par un compte dont l'adresse
    VÉRIFIÉE est l'adresse invitée. Sans adresse, elle ne s'accepte pas : l'émetteur la
    refait. Une invitation déjà consommée ou inconnue passe : c'est l'acceptation qui la
    juge (idempotence, 410)."""
    inv = org_store.get_invitation_by_token(token)
    if not inv or not donne_le_rang_d_admin(inv):
        return
    if not (inv.get("email") or "").strip():
        raise AuthzDenied(
            403, "not_the_invitee",
            "Cette invitation donne un rôle d'administrateur sans être adressée à "
            "personne : demande à l'émetteur de t'en envoyer une à l'adresse de ton compte.")
    adresse = _adresse_verifiee_pour(ctx.sub, inv["org_id"])
    if not adresse:
        raise AuthzDenied(
            403, "email_not_verified",
            "Cette invitation donne un rôle d'administrateur : elle s'accepte avec "
            "l'adresse invitée, et celle de ton compte n'a pas pu être vérifiée. Vérifie-la "
            "puis reconnecte-toi, et rouvre le lien.")
    if not _same_address(inv["email"], adresse):
        raise AuthzDenied(
            403, "not_the_invitee",
            "Cette invitation donne un rôle d'administrateur et elle est adressée à une "
            "autre adresse que celle de ton compte : connecte-toi avec l'adresse invitée, "
            "ou demande à l'émetteur d'inviter la tienne.")


def _adresse_verifiee_pour(sub: str, org_id: int | None) -> str | None:
    """L'adresse vérifiée du compte, pour rejoindre `org_id` ou un objet qui y vit : celle que garantit notre
    annuaire (`_adresse_verifiee`). Quand il ne répond pas, ou que le compte relève de
    l'annuaire du tenant de cette org, celle que le jeton de CETTE requête dit vérifiée
    (`email_verified`). L'annuaire d'un autre tenant ne garantit rien ici."""
    from ...api.base import email_verifie_de
    try:
        return annuaire.logto_user_primary_email(sub, strict=True)
    except annuaire.AnnuaireIndisponible:
        pass
    except tenancy.ForeignTenantDirectory:
        if org_id is None or tenancy.current().tenant_of(sub) != db.org_tenant_slug(org_id):
            return None
    if email_verifie_de(sub) is not True:
        return None
    return (db.get_user(sub) or {}).get("email")


def _invite_claim(ctx: ResolvedCtx, inp: InviteClaimInput) -> dict:
    """Rejoint une org par l'invitation qui y attend l'adresse du compte appelant,
    SANS token : c'est la porte d'un invité déjà inscrit qui ouvre un lien vers
    l'org au lieu du lien du mail (le front l'appelle avant de renvoyer un
    non-membre à l'accueil).

    **Pas bearer, comme le refus** : il n'y a pas de secret, c'est l'adresse du
    compte qui désigne l'invitation — donc une adresse que son annuaire GARANTIT,
    jamais le claim `email` d'un jeton ni la colonne `users.email` qui le recopie.
    Une invitation ANONYME (sans email) ne se réclame donc pas ainsi ; elle n'a que
    son lien.

    Les gardes sont dans l'ORDRE où elles s'appliquent (c'est un contrat). L'org
    jugée est `{id}`, celle qu'on rejoindrait — pas l'org sous laquelle l'appel
    résout, que garde déjà l'adaptateur. Déjà membre → succès idempotent (double
    clic, deux onglets) : l'org est rejointe, c'est ce que l'appelant demandait."""
    if (texte := org_suspension.refus(inp.org_id)):
        raise AuthzDenied(403, "org_suspended", texte)
    role = org_store.get_org_role(inp.org_id, ctx.sub)
    if role:
        return _accepted(ctx, {"org_id": inp.org_id, "org_role": role})
    if tenancy.current().tenant_of(ctx.sub) != db.org_tenant_slug(inp.org_id):
        raise AuthzDenied(403, "tenant_mismatch",
                          "Ton compte relève d'un autre annuaire que cette org : il ne "
                          "peut pas la rejoindre.")
    email = _adresse_verifiee(ctx.sub)
    if not email:
        raise AuthzDenied(
            403, "email_not_verified",
            "Ton annuaire ne garantit pas l'adresse de ton compte : elle ne peut pas "
            "désigner une invitation. Ouvre le lien du mail d'invitation.")
    res = org_store.claim_invitation_for_org(ctx.sub, email, inp.org_id)
    if not res:
        raise AuthzDenied(404, "no_pending_invitation",
                          "Aucune invitation en attente pour ton adresse dans cette org.")
    return _accepted(ctx, res)


def _adresse_verifiee(sub: str) -> str | None:
    """L'adresse que l'annuaire du compte GARANTIT, None sinon. Même juge que la
    fusion de comptes (`db.reconcile_tenant_migration`) : l'email primaire de notre
    annuaire, posé seulement après vérification. Un compte d'un tenant tiers n'a pas
    de juge chez nous (`ForeignTenantDirectory`) : son adresse n'est pas garantie."""
    try:
        return annuaire.logto_user_primary_email(sub)
    except tenancy.ForeignTenantDirectory:
        return None


def _accepted(ctx: ResolvedCtx, res: dict) -> dict:
    """La réponse `InvitationAccepted`, commune à l'acceptation par token et par
    adresse."""
    if res.get("resource_type"):  # partage en attente d'UN objet : aucune org rejointe
        return {"ok": True, "resource_type": res["resource_type"],
                "resource_id": res.get("resource_id"),
                "resource_role": res.get("resource_role"),
                "resource_org_id": _org_ou_l_ouvrir(ctx.sub, res["resource_type"],
                                                    res.get("resource_id")),
                "name": res.get("resource_name"),
                **{k: res[k] for k in ("reopened", "app_role", "scoped_tables")
                   if k in res},
                "active_org": org_store.get_active_org(ctx.sub)}
    org = org_store.get_org(res["org_id"]) if res.get("org_id") else None
    if res.get("org_id"):
        # L'invité par lien a reçu une org perso au premier appel, avant que le jeton
        # n'arrive : vierge, elle est relâchée (une org rejointe suffit de maison).
        # Un échec lève : l'adhésion est faite, mais taire la panne laisserait à
        # l'invité un second espace sans que personne ne l'apprenne.
        org_store.liberer_perso_vierge(ctx.sub, int(res["org_id"]))
    return {"ok": True, "org_id": res.get("org_id"), "org_role": res.get("org_role"),
            "group_id": res.get("group_id"), "group_role": res.get("group_role"),
            "active_org": org_store.get_active_org(ctx.sub),
            "name": org["name"] if org else None}


# Les partages en attente LIÉS à l'adresse invitée : les accepter n'est pas bearer. Une
# app agit au nom de son lecteur (elle écrit, lance des agents en son nom) : le lien
# d'invitation transféré, ou tombé dans une autre boîte, ne doit pas en ouvrir une à un
# autre compte que celui de l'adresse qui l'a reçu. Les invitations d'ORG et d'équipe,
# et les partages en attente des autres objets, restent bearer (inchangés).
_PARTAGES_LIES_A_L_ADRESSE = frozenset({"app"})


def _garde_partage_d_app(ctx: ResolvedCtx, token: str) -> None:
    """Refuse d'accepter le partage en attente d'une APP depuis un compte dont l'adresse
    VÉRIFIÉE n'est pas l'adresse invitée (`_adresse_verifiee_pour`, jugée sur l'org où
    vit l'app). Une invitation déjà consommée ou inconnue passe : c'est l'acceptation qui
    la juge (idempotence, 410)."""
    inv = org_store.get_invitation_by_token(token)
    if not inv or inv.get("resource_kind") not in _PARTAGES_LIES_A_L_ADRESSE:
        return
    adresse = _adresse_verifiee_pour(
        ctx.sub, _org_de_la_ressource(inv["resource_kind"], inv.get("resource_id")))
    if not adresse:
        raise AuthzDenied(
            403, "email_not_verified",
            "Ce partage d'app s'accepte avec l'adresse invitée, et celle de ton compte "
            "n'a pas pu être vérifiée. Vérifie-la puis reconnecte-toi, et rouvre le lien.")
    if not _same_address(inv.get("email"), adresse):
        raise AuthzDenied(
            403, "not_the_invitee",
            "Ce partage d'app est adressé à une autre adresse que celle de ton compte : "
            "connecte-toi avec l'adresse invitée, ou demande à l'émetteur de partager "
            "l'app avec la tienne.")


def _garde_partage_d_app_retenu(ctx: ResolvedCtx, token: str) -> None:
    """Le partage en attente d'une app que l'instance retient (`partage_en_attente.
    retenu`, standard de sécurité exigé et app hors standard, avec le périmètre que ce
    compte reprendrait) : il reste en attente, et
    l'invité l'apprend par un code à lui, sans détail sur l'app — pas par le 410 d'une
    invitation morte. Il s'honorera une fois l'app corrigée. Seule une invitation EN
    ATTENTE se juge (`get_invitation_by_token` ne rend qu'elle) : consommée, échue ou
    retirée, elle garde le 410 de l'acceptation."""
    from ... import partage_en_attente
    inv = org_store.get_invitation_by_token(token)
    if inv and inv.get("resource_kind") and partage_en_attente.retenu(inv, ctx.sub):
        raise AuthzDenied(409, "app_pending_security_fix",
                          "Ce partage d'app n'est pas encore disponible : réessaie plus tard.")


def _org_de_la_ressource(resource_type: Optional[str], rid) -> Optional[int]:
    """L'org où vit un objet partagé, pour y mener l'invité. Best-effort : None plutôt
    qu'un refus — l'accès est donné, seule l'adresse d'arrivée en dépend."""
    if not resource_type or rid is None:
        return None
    try:
        if resource_type == "app":
            from ..apps_manifeste import org_de_l_app
            row = db.apps.owner(int(rid))
            return org_de_l_app(row) if row else None
        from ... import ownership
        from ..resources_contract import KIND_OF
        org, connue = ownership.org_ou_vit(KIND_OF.get(resource_type, resource_type), str(rid))
        return int(org) if connue and org is not None else None
    except Exception:  # noqa: BLE001 — l'adresse d'arrivée ne casse jamais l'acceptation
        logger.warning("org d'un objet partagé illisible (%s %s)", resource_type, rid,
                       exc_info=True)
        return None


def _org_ou_l_ouvrir(sub: str, resource_type: Optional[str], rid) -> Optional[int]:
    """L'org d'où l'invité (l'appelant, `sub`) ouvre l'objet : celle où il vit s'il en
    est membre, sinon son org courante — par le seam (`access.current_org`), l'appelant
    étant l'acteur de cette requête."""
    from ... import access, roles
    org = _org_de_la_ressource(resource_type, rid)
    if org is not None and roles.is_org_member(sub, int(org)):
        return int(org)
    return access.current_org(sub)


def _invite_reject(ctx: ResolvedCtx, inp: InviteRejectInput) -> dict:
    """Refuse une invitation : elle est fermée sans que personne ne rejoigne rien.

    **Le refus n'est PAS bearer, contrairement à l'acceptation, et c'est délibéré.**
    Accepter avec un secret qu'on détient est un geste sur soi ; refuser avec le même
    secret DÉTRUIT l'invitation d'un tiers — un token partagé par erreur deviendrait
    une porte pour annuler l'onboarding de quelqu'un d'autre, sans appartenance créée
    donc sans trace visible. On exige donc que l'invitation soit ADRESSÉE à l'adresse
    du compte appelant. Ce n'est pas un rétrécissement du besoin : une invitation
    nominative est adressée à CETTE adresse (c'est elle que le mail vise), donc la
    personne invitée, connectée avec elle, passe cette garde.

    Corollaire assumé : une invitation ANONYME (émise sans email, lien à partager
    soi-même) ne se refuse pas — elle n'est adressée à personne, et la retirer est le
    geste de son émetteur (révocation).

    Les gardes sont dans l'ORDRE où elles s'appliquent — c'est un contrat, le premier
    refus qui mord est celui qui est rendu."""
    if not inp.token:
        raise AuthzDenied(400, "missing_token", "Aucun token d'invitation fourni.")
    inv = org_store.peek_invitation(token=inp.token)
    # Inconnue, expirée, déjà acceptée, ou refusée par QUELQU'UN D'AUTRE : même
    # réponse que l'acceptation dans les mêmes cas — il n'y a plus rien à refuser.
    if (inv is None or not inv.get("live") or inv.get("accepted_at") is not None
            or (inv.get("declined_at") is not None and inv.get("declined_sub") != ctx.sub)):
        raise AuthzDenied(410, "invalid_or_expired",
                          "Invitation invalide, expirée ou déjà traitée.")
    if not _same_address(inv.get("email"), (db.get_user(ctx.sub) or {}).get("email")):
        raise AuthzDenied(
            403, "not_the_invitee",
            "Cette invitation ne t'est pas adressée : seule la personne invitée peut "
            "la refuser. L'émetteur, lui, peut la révoquer.")
    # Déjà refusée par moi : idempotent, on ne réécrit pas la date du refus.
    if inv.get("declined_at") is None:
        org_store.mark_invitation_declined(inv["id"], ctx.sub)
    return {"ok": True, "declined": True, "scope": inv["scope"],
            "org_id": inv.get("org_id"), "group_id": inv.get("group_id"),
            "name": inv.get("org_name")}


CAPABILITIES += [
    Capability(
        key="org.invite.create", handler=_invite_create, Input=InviteCreateInput,
        authz=ORG_ADMIN_OF("org_id"), Output=InvitationEmitted,
        description="Invite someone to an org you administer (role: org_member|org_admin). "
                    "send_email=true mails a link; false returns the link to share yourself.",
        rest=(RestBinding("POST", "/api/orgs/{id}/invitations", _ID),
              RestBinding("POST", "/api/admin/orgs/{id}/invitations", _ID)),
        errors=(DeclaredError(409, "already_member",
                              "l'adresse est déjà celle d'un membre de l'org"),
                DeclaredError(409, "already_invited",
                              "l'adresse a déjà une invitation valide (non expirée, non "
                              "consommée, non révoquée) — `details.invitation` = "
                              "{id, created_at, expires_at}, jamais le token")),
    ),
    Capability(
        key="org.invite.list", handler=_invite_list, Input=InviteListInput,
        authz=ORG_ADMIN_OF("org_id"), Output=Invitations,
        description="List pending invitations for an org you administer.",
        rest=RestBinding("GET", "/api/orgs/{id}/invitations", _ID),
    ),
    Capability(
        key="org.invite.revoke", handler=_invite_revoke, Input=InviteRevokeInput,
        authz=ORG_ADMIN_OF("org_id"), Output=InvitationRevoked,
        description="Revoke a pending invitation.",
        rest=RestBinding("DELETE", "/api/orgs/{id}/invitations/{inv}",
                         {"id": "org_id", "inv": "invite_id"}),
    ),
    Capability(
        key="org.invite.accept", handler=_invite_accept, Input=InviteAcceptInput,
        authz=SUB_ONLY, Output=InvitationAccepted,
        description=("Accept an invitation by its mail token. An org/team invitation "
                     "joins the org; a pending SHARE of one resource (`resource_type` "
                     "in the answer) gives access to that resource only, and joins "
                     "nothing. An invitation to an ADMIN role (org or team) is accepted "
                     "only by the account whose verified email it was sent to. "
                     "A pending share of an APP is accepted only by the "
                     "account whose verified email it was sent to; if that account's earlier "
                     "share of the app had expired, it is reopened (`reopened: true`) "
                     "with the `app_role` and row scope it had (`scoped_tables`: the "
                     "tables where only part of the rows is theirs)."),
        rest=RestBinding("POST", "/api/me/invitations/accept"),
        errors=(DeclaredError(403, "org_suspended",
                              "l'org de l'invitation est suspendue : on ne la rejoint pas"),
                DeclaredError(403, "platform_invite_not_allowed",
                              "invitation plateforme qui porte une org sans avoir été "
                              "émise par le super admin"),
                DeclaredError(403, "email_not_verified",
                              "invitation au rang d'admin, ou partage en attente d'une "
                              "app : l'adresse du compte n'est pas vérifiée"),
                DeclaredError(403, "not_the_invitee",
                              "invitation au rang d'admin, ou partage en attente d'une "
                              "app, accepté depuis un compte dont l'adresse n'est pas "
                              "l'adresse invitée (ou invitation d'admin sans adresse)"),
                DeclaredError(409, "app_pending_security_fix",
                              "partage en attente d'une app que l'instance retient : il "
                              "reste en attente et s'honorera plus tard"),),
    ),
    Capability(
        key="org.invite.claim", handler=_invite_claim, Input=InviteClaimInput,
        authz=SUB_ONLY, Output=InvitationAccepted,
        # Dans l'ORDRE des gardes du handler.
        errors=(DeclaredError(403, "org_suspended",
                              "l'org `{id}` est suspendue : on ne la rejoint pas"),
                DeclaredError(403, "tenant_mismatch",
                              "ton compte relève d'un autre tenant que l'org `{id}`"),
                DeclaredError(403, "email_not_verified",
                              "l'annuaire de ton compte ne garantit pas son adresse "
                              "(absente, non vérifiée, ou compte d'un tenant tiers)"),
                DeclaredError(404, "no_pending_invitation",
                              "aucune invitation en attente (ni expirée, ni refusée, ni "
                              "révoquée, ni déjà consommée) n'est adressée à l'adresse "
                              "vérifiée de ton compte dans cette org")),
        description=(
            "Join an org through the pending invitation addressed to YOUR account's "
            "verified email there — no token needed. For someone already signed up who "
            "opens a link to the org instead of the invitation email. Already a member "
            "= ok."),
        rest=RestBinding("POST", "/api/me/orgs/{id}/invitations/claim", _ID),
    ),
    Capability(
        key="org.invite.reject", handler=_invite_reject, Input=InviteRejectInput,
        authz=SUB_ONLY, Output=InvitationDeclined,
        # Dans l'ORDRE des gardes du handler.
        errors=(DeclaredError(400, "missing_token",
                              "`token` n'a pas été fourni"),
                DeclaredError(410, "invalid_or_expired",
                              "invitation inconnue, expirée, déjà acceptée, ou déjà "
                              "refusée par quelqu'un d'autre"),
                DeclaredError(403, "not_the_invitee",
                              "l'invitation n'est pas adressée à l'adresse de ton "
                              "compte — ou n'est adressée à personne (invitation "
                              "anonyme) : seule la personne invitée refuse, l'émetteur "
                              "révoque")),
        description=(
            "Decline an org invitation by its mail token — closes it WITHOUT "
            "joining anything. Only the invited address can decline (unlike accept, "
            "which is bearer). Declining never adds or removes a membership: to "
            "leave an org you already belong to, use leave_org."),
        rest=RestBinding("POST", "/api/me/invitations/reject"),
    ),
]
