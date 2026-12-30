"""Réglage d'installation : durée et contenu des copies gardées (`OTO_CONTENUS_REDUITS`).

Trois copies que le service garde à côté de l'original, et que ce réglage réduit :

1. **les messages envoyés ou préparés**, au journal des appels et au journal du serveur :
   ni texte, ni objet, ni destinataires (`journal_messages`) ;
2. **les emails planifiés**, une fois finis : destinataire, objet et corps partent à terme
   (`db/conservation_emails`) ;
3. **les travaux de transcription** : pas de seconde copie du texte que la page porte, et le
   nom du fichier part à terme (`db/conservation_transcriptions`).

Absent, vide ou `0` : ces copies restent entières et sans durée. Le masquage des secrets et
l'effacement de l'audio n'en dépendent pas.

**Allumé après avoir été éteint**, il ne vaut que pour ce qui finit ensuite : ce qui est fini
avant attend `OTO_EMAILS_PLANIFIES_ANCIENS` et `OTO_TRANSCRIPTIONS_ANCIENNES`, et les lignes
déjà écrites au journal ne changent pas. **Éteint après avoir été allumé**, plus rien ne se
réduit ; ce qui l'est déjà ne revient pas.
"""
from __future__ import annotations

import logging
import os

from . import interrupteurs

logger = logging.getLogger(__name__)

ENV = "OTO_CONTENUS_REDUITS"


def actif() -> bool:
    """Lève `interrupteurs.InterrupteurIllisible` sur une valeur mal formée."""
    return interrupteurs.oui_non(ENV, os.environ.get(ENV))


def verifier_reglage() -> None:
    """Au démarrage (`server.main`) : une valeur mal formée refuse de démarrer ICI ; sinon
    l'état s'écrit une fois au journal du serveur."""
    logger.info("contenus gardés : %s (%s)",
                "réduits" if actif() else "entiers, sans durée", ENV)


def en_clair(texte: str, sinon: str = "") -> str:
    """Un morceau de ligne du journal du serveur qui cite un message ou son destinataire :
    `sinon` quand le réglage est allumé."""
    return sinon if actif() else texte
