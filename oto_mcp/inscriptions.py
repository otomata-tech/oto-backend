"""Un compte peut-il naître ici : un réglage d'installation.

`OTO_SIGNUPS_INVITE_ONLY`, absente ou `0` : l'inscription est libre. `1` : un jeton de
l'annuaire de l'installation n'ouvre un compte qu'en ACCEPTANT une invitation, d'une
organisation, de la plateforme ou d'un partage. Deux façons de la désigner :

- le lien reçu : la page d'invitation présente son jeton en en-tête (`EN_TETE`), l'adresse
  ne compte pas, sauf pour un partage d'app et pour un rang d'admin (comme à
  `org.invite.accept`) ;
- l'adresse que le jeton dit VÉRIFIÉE est celle d'une invitation en attente.

L'acceptation est dans la transaction de la naissance (`db.users.upsert_user`,
`par_jeton`), et passe par elle seule : une invitation déjà servie, expirée, retirée, ou
d'une organisation archivée ou suspendue n'ouvre rien, et un lien n'ouvre qu'un compte. La
page qui accepte ensuite explicitement trouve son invitation acceptée par ce compte, et le
dit réussi (`org_store.accept_invitation`, idempotent).

Un compte existant n'est jamais concerné, ni celui d'un annuaire tiers (`<tenant>:…`), dont
les inscriptions reviennent à son partenaire. Retirer le réglage rouvre les inscriptions.
"""
from __future__ import annotations

import os
from typing import Iterator, Optional

EN_TETE = "X-Oto-Invitation"


class InscriptionsFermees(RuntimeError):
    """Levée par `upsert_user` au moment où le compte naîtrait : la ligne ne reste pas."""

    code = "signups_closed"

    def __init__(self, sub: str):
        self.sub = sub
        super().__init__(
            "Les inscriptions sont fermées ici : aucun compte n'a été créé. Avec une "
            "invitation, ouvrir le lien reçu et s'y connecter avec l'adresse invitée ; un "
            "lien déjà utilisé, expiré ou retiré n'ouvre plus de compte. Sinon, demander une "
            "invitation à un administrateur de l'organisation. Ne pas réessayer sans "
            "invitation.")


def sur_invitation() -> bool:
    valeur = os.environ.get("OTO_SIGNUPS_INVITE_ONLY", "0").strip()
    if valeur not in ("0", "1"):
        raise RuntimeError(f"OTO_SIGNUPS_INVITE_ONLY vaut {valeur!r} : attendu `0` ou `1`")
    return valeur == "1"


def verifier_reglages() -> None:
    """Garde de démarrage : un réglage illisible refuse de démarrer."""
    sur_invitation()


def fermees_pour(sub: str) -> bool:
    """La naissance du compte `sub` par un jeton demande-t-elle une invitation ?"""
    return ":" not in sub and sur_invitation()


def admettre(sub: str, adresse: Optional[str], verifiee: bool,
             jeton: Optional[str]) -> dict:
    """Accepte pour le compte `sub`, qui naît, la première invitation qui le peut, et la
    rend ; lève `InscriptionsFermees` si aucune. Se joue dans la transaction de la
    naissance (`db.dans_la_transaction`)."""
    from . import org_store
    recue = org_store.get_invitation_by_token(jeton or "")
    if recue and _acceptee(recue, sub, adresse, verifiee, par_lien=True):
        return recue
    if adresse and verifiee:
        for inv in _de_l_adresse(adresse):
            if _acceptee(inv, sub, adresse, verifiee, par_lien=False):
                return inv
    raise InscriptionsFermees(sub)


def _de_l_adresse(adresse: str) -> Iterator[dict]:
    """Les invitations en attente de cette adresse : celles d'une organisation ou de la
    plateforme d'abord, la plus récente en tête, puis les partages."""
    from .db import _connect
    from .org_store import _PENDING
    with _connect() as conn:
        lignes = conn.execute(
            "SELECT id, org_id, email, org_role, group_id, group_role, invited_by, source, "
            "resource_type, resource_kind, resource_id, resource_role, resource_ttl_days, "
            f"resource_name, resource_sans_pret FROM org_invitations WHERE {_PENDING} AND lower(email) = %s "
            "ORDER BY resource_kind IS NOT NULL, created_at DESC",
            (adresse.strip().lower(),)).fetchall()
    return (dict(ligne) for ligne in lignes)


def _acceptee(inv: dict, sub: str, adresse: Optional[str], verifiee: bool, *,
              par_lien: bool) -> bool:
    """Accepte l'invitation pour `sub`, sous les gardes de `org.invite.accept`."""
    from . import db, org_store, partage_en_attente
    from .capabilities.orgs import invites
    if not db.invitation_du_tenant_de(inv, sub) or _organisation_fermee(inv):
        return False
    la_sienne = invites._same_address(inv.get("email"), adresse)
    if not inv.get("resource_kind"):
        if invites.donne_le_rang_d_admin(inv) and not (verifiee and la_sienne):
            return False
        # Par l'adresse, personne n'a cliqué : c'est le système qui accepte.
        return org_store._accept_invitation_row(
            inv, sub, actor=sub if par_lien else None) is not None
    if (inv["resource_kind"] in invites._PARTAGES_LIES_A_L_ADRESSE
            and not (verifiee and la_sienne)):
        return False
    return partage_en_attente.ouvre_un_compte(inv, sub,
                                              adresse_garantie=verifiee and la_sienne)


def _organisation_fermee(inv: dict) -> bool:
    """L'organisation de l'invitation, ou celle où vit l'objet partagé, est-elle archivée
    ou suspendue ? Lu en base, dans la transaction de la naissance."""
    from . import ownership
    from .db import _connect
    org = inv.get("org_id")
    if inv.get("resource_kind"):
        org, _ = ownership.org_ou_vit(inv["resource_kind"], str(inv["resource_id"]))
    if org is None:
        return False
    with _connect() as conn:
        return conn.execute(
            "SELECT 1 FROM orgs WHERE id = %s "
            "AND (archived_at IS NOT NULL OR suspended_at IS NOT NULL)",
            (int(org),)).fetchone() is not None
