"""CETTE instance sert-elle des formulaires publics ?

`OTO_PUBLIC_FORMS`, FERMÉ par défaut (`docs/datastore.md` § Formulaires publics) : servir
sur notre domaine une page écrite par un tiers, et écrire sans compte, est un choix de
l'exploitant. Fermé, `data_form` et sa route ne sont pas montés (`Capability.gate`), et
les liens DÉJÀ remis cessent de répondre (le même 404 qu'un lien inconnu) ; rien n'est
effacé, rouvrir les rend.

Une valeur illisible FERME, avec une erreur au journal du serveur : elle ne lève pas, un
visiteur n'a pas à recevoir une panne pour une faute de déclaration."""
from __future__ import annotations

import logging
import os

from .. import interrupteurs
from ..journal_erreurs import type_de

logger = logging.getLogger(__name__)

ENV = "OTO_PUBLIC_FORMS"


def ouverts() -> bool:
    try:
        return interrupteurs.oui_non(ENV, os.environ.get("OTO_PUBLIC_FORMS"))
    except interrupteurs.InterrupteurIllisible as e:
        logger.error("%s illisible (%s) : aucun formulaire public n'est servi.",
                     ENV, type_de(e))
        return False
