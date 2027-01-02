"""`data` : ce qu'une app partagée montre de ses données, DÉCLARÉ une fois pour les
surfaces qui le servent (`oto_apps`, `oto_resource`, `oto_resource_v2`). Produit par
`apps_pret.rapport` ; `tests/test_apps_partage_prete_db.py` confronte les deux."""
from __future__ import annotations

from typing import Any, Literal, Optional

from pydantic import BaseModel

# Ce qui ferme TOUTE l'app, et ce qui ferme UN tableau.
RaisonDeLApp = Literal["org_off", "not_manager", "not_member", "turned_off",
                       "version_not_seen", "security_standard", "not_approved",
                       "outside_org", "not_asked", "session_required",
                       "ask_lender", "cannot_share_table"]
RaisonDuTableau = Literal["org_off", "not_manager", "not_member", "turned_off",
                          "version_not_seen", "security_standard", "not_approved",
                          "outside_org", "not_asked", "session_required", "ask_lender",
                          "no_field_list", "cannot_share_table", "cannot_read_table"]


class AppLender(BaseModel):
    """La personne dont l'app prête l'accès ; `current` = son accord vaut pour la version
    en ligne."""
    sub: str
    email: Optional[str] = None
    at: Optional[Any] = None
    current: bool


class AppTableHidden(BaseModel):
    table: str
    reason: RaisonDuTableau


class AppData(BaseModel):
    """`status` : `shared` (tous les tableaux déclarés sont prêtés), `partial`, `hidden`
    (aucun), `none` (l'app n'en déclare pas). `reason` : ce qui ferme toute l'app, null
    sinon. `can_fix` : `oto_apps op=act_as enabled=true` par l'appelant serait accepté et
    montrerait au moins un tableau de plus. `people` / `people_outside` : combien de
    personnes lisent par ce que l'app prête, prêteur non compté, et combien d'entre elles
    sont hors de l'organisation de l'app. `people_outside_without` : combien de personnes
    hors d'elle ont l'app sans ses données, et les verraient par `op=act_as enabled=true
    lend_to_all=true`. `ask` : à qui demander, quand `recipient_reason` est `ask_lender`. `recipient_lent` : au partage, le destinataire
    voit-il ces données, sinon `recipient_reason` ; null hors d'un partage. À qui gère l'app sans la lire : ni tableaux
    ni prêteur."""
    status: Literal["shared", "partial", "hidden", "none"]
    reason: Optional[RaisonDeLApp] = None
    lender: Optional[AppLender] = None
    tables_lent: list[str]
    tables_hidden: list[AppTableHidden]
    can_fix: bool
    people: int = 0
    people_outside: int = 0
    people_outside_without: int = 0
    recipient_lent: Optional[bool] = None
    recipient_reason: Optional[RaisonDeLApp] = None
    ask: Optional[str] = None
