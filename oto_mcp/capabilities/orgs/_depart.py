"""Le départ d'une org, côté capacités : l'aperçu, et ce qui se passe chez les
fournisseurs. La sélection et le nettoyage en base vivent dans `db.depart_org`.

`retirer` est le passage commun de `org.member.remove` et de `me.leave_org` :

1. HubSpot, AVANT : une connexion en un clic désinstalle son app du portail, ce qui
   demande la clé, que l'étape 2 efface ;
2. `org_store.remove_org_member` : l'appartenance et ce qui part avec elle, une
   transaction ;
3. les sièges de messagerie de la clé plateforme, APRÈS : supprimés chez le fournisseur
   dès qu'aucune autre org ne s'en sert (`unipile_me._free_platform_seat`).
   ⚠️ IRRÉVERSIBLE : se rebrancher demande une connexion complète.

**Un fournisseur en panne n'empêche personne de partir.** Il se journalise ; un siège
resté vivant lève en plus le signal `gap`/`billing` des admins de la plateforme.
"""
from __future__ import annotations

import logging
from typing import Optional

from pydantic import BaseModel

from ... import db, org_store
from .._types import AuthzDenied

logger = logging.getLogger(__name__)


class DepartureClaude(BaseModel):
    """L'abonnement de modèles dans CETTE org ; l'abonnement lui-même et ses autres orgs
    restent."""
    shared: bool    # prêté au pool de l'org
    used: bool      # sert ses agents dans l'org


class DepartureConnection(BaseModel):
    """Un connecteur dont les clés personnelles posées dans cette org sont supprimées,
    tous comptes confondus."""
    connector: str
    lent: bool      # au moins une de ces clés est prêtée


class DepartureMessaging(BaseModel):
    """Un compte de messagerie hébergée déconnecté de cette org."""
    channel: str
    account_name: Optional[str] = None
    # Vrai : supprimé aussi chez le fournisseur, sans retour. Faux : une autre org s'en
    # sert, ou le compte vit sur la clé de l'org.
    deleted_at_provider: bool
    lent: bool


class DepartureBorrowed(BaseModel):
    """Le compte d'un collègue que la personne pouvait opérer, et ne pourra plus."""
    channel: str
    account_name: Optional[str] = None
    owner_name: Optional[str] = None


class DepartureAgent(BaseModel):
    """Un agent allumé qui s'éteint ; il reste dans l'org, un admin peut le reprendre."""
    id: int
    name: str


class DeparturePreview(BaseModel):
    """Ce que quitter l'org retire. Rien n'est écrit, aucun secret n'est rendu."""
    org_id: int
    sub: str
    claude: DepartureClaude
    connections: list[DepartureConnection]
    messaging: list[DepartureMessaging]
    borrowed_accounts: list[DepartureBorrowed]
    agents: list[DepartureAgent]


def apercu(org_id: int, sub: str) -> dict:
    if org_store.get_org_role(org_id, sub) is None:
        raise AuthzDenied(404, "not_a_member", "Cette personne n'est pas membre de l'org.")
    part = db.depart_org.apercu(org_id, sub)
    connecteurs: dict[str, bool] = {}
    for c in part["cles"]:
        connecteurs[c["connector"]] = (connecteurs.get(c["connector"], False)
                                       or bool(c["share_side"]))
    return {
        "org_id": org_id,
        "sub": sub,
        "claude": {"shared": part["abonnement_prete"], "used": part["abonnement_sert"]},
        "connections": [{"connector": k, "lent": v} for k, v in connecteurs.items()],
        "messaging": [{"channel": c["provider"].lower(), "account_name": c["account_name"],
                       "deleted_at_provider": c["siege_a_rendre"], "lent": c["prete"]}
                      for c in part["comptes"]],
        "borrowed_accounts": [{"channel": e["provider"].lower(),
                               "account_name": e["account_name"],
                               "owner_name": e["owner_name"]} for e in part["empruntes"]],
        "agents": [{"id": a["id"], "name": a["name"]} for a in part["agents"]],
    }


def retirer(org_id: int, sub: str, *, actor: str) -> bool:
    """Sort `sub` de l'org. False s'il n'en était pas membre (rien n'est fait)."""
    if org_store.get_org_role(org_id, sub) is None:
        return False
    part = db.depart_org.apercu(org_id, sub)
    _desinstaller_hubspot(org_id, sub, part["cles"])
    if not org_store.remove_org_member(org_id, sub, actor=actor):
        return False
    # Un même compte peut tenir deux emplacements : il se rend une fois.
    for account_id in dict.fromkeys(c["account_id"] for c in part["comptes"]
                                    if c["platform_seat"]):
        _rendre_le_siege(org_id, sub, account_id)
    return True


def _desinstaller_hubspot(org_id: int, sub: str, cles: list[dict]) -> None:
    from ... import credentials_store
    from ...auth import hubspot
    for c in cles:
        if c["connector"] != hubspot.CONNECTOR:
            continue
        try:
            hubspot.uninstall_before_clear(
                credentials_store.MEMBER, credentials_store.member_id(org_id, sub),
                c["account"])
        except Exception:  # noqa: BLE001 — HubSpot en panne ne retient personne
            # Au retrait d'une clé, cet échec refuse ; ici la personne s'en va : la clé
            # part, l'app reste à désinstaller depuis HubSpot.
            logger.warning("départ de l'org %s : app HubSpot non désinstallée du portail, "
                           "la clé est supprimée quand même", org_id, exc_info=True)


def _rendre_le_siege(org_id: int, sub: str, account_id: str) -> None:
    from ..unipile_me import _free_platform_seat
    try:
        _free_platform_seat(sub, org_id, account_id)
    except Exception:  # noqa: BLE001 — le départ est écrit : il ne se rejoue pas
        logger.warning("départ de l'org %s : siège %s non rendu au fournisseur",
                       org_id, account_id, exc_info=True)
