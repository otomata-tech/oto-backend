"""La requête en cours est-elle la session d'une PERSONNE dans le TABLEAU DE BORD ?

Une seule réponse, pour les gardes qui n'ouvrent un geste qu'à cet écran
(`capabilities/_publication.reserver_a_une_personne`). Reconnue POSITIVEMENT, sur le
porteur que l'authentification REST a posé (`garde_admin.Porteur`) :

- c'est une session (`garde_admin.SESSION` : un JWT vérifié), ni un jeton `oto_`, ni une
  délégation, ni une machine ;
- l'application cliente et son émetteur, lus ensemble sur les claims vérifiées, sont
  déclarés par l'instance (`OTO_DASHBOARD_CLIENT_IDS`) ;
- la requête ne consulte pas « en tant que » un autre compte.

Hors requête REST, rien n'est posé : ce n'est pas le tableau de bord. Liste vide (le
défaut) : aucune session n'est reconnue, et le démarrage le dit (`avertir`).

La connexion d'un client de bureau (`desktop_handoff`) garde sa propre liste : ouvrir ce
geste-là et reconnaître l'écran sont deux réglages.
"""
from __future__ import annotations

import logging
import os
from typing import Optional

from . import garde_admin, session_org
from .auth import decouverte
from .tenancy import normalize_issuer

logger = logging.getLogger(__name__)

#: Ce qui fait que la requête n'est pas celle du tableau de bord.
PORTEUR, VUE, REGLAGE, CLIENT = "porteur", "vue", "reglage", "client"


def applications() -> frozenset[tuple[str, str]]:
    """Les applications du tableau de bord, en `(émetteur, identifiant)`.

    `OTO_DASHBOARD_CLIENT_IDS`, séparées par des virgules : un identifiant seul est celui
    de l'annuaire de l'instance (`LOGTO_ENDPOINT`) ; `<émetteur>#<identifiant>` nomme
    l'écran d'un tenant qui a le sien. Relu à chaque appel."""
    paires = set()
    for entree in (os.environ.get("OTO_DASHBOARD_CLIENT_IDS") or "").split(","):
        emetteur, _, client = entree.strip().rpartition("#")
        if client:
            paires.add((normalize_issuer(emetteur or decouverte.emetteur_primaire()), client))
    return frozenset(paires)


def ecart() -> Optional[str]:
    """None si la requête est la session d'une personne dans le tableau de bord ; sinon ce
    qui l'en écarte (`PORTEUR`, `VUE`, `REGLAGE`, `CLIENT`)."""
    porteur = garde_admin.courant()
    if porteur is None or porteur.nature != garde_admin.SESSION:
        return PORTEUR
    if session_org.current_view_user() is not None:
        return VUE
    connues = applications()
    if not connues:
        return REGLAGE
    return (None if (normalize_issuer(porteur.emetteur), porteur.client_id) in connues
            else CLIENT)


def avertir() -> None:
    """Au démarrage : une instance qui ne déclare pas son tableau de bord le dit."""
    if not applications():
        logger.warning(
            "OTO_DASHBOARD_CLIENT_IDS n'est pas posé : aucune session n'est reconnue comme "
            "celle du tableau de bord, et aucun projet ne peut être publié sans compte "
            "(403 publication_reservee_a_l_humain).")
