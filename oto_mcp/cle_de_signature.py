"""La rotation de la clé qui signe les jetons de l'instance (`OTO_MCP_OAUTH_STATE_SECRET`).

Une seule clé signe aujourd'hui plusieurs familles de jetons (states OAuth, uploads,
liens de fichiers, relais, code du bureau, liens de désinscription…) et sert de clé
aux empreintes du journal. La faire tourner d'un coup est sans douleur pour presque
toutes : leurs jetons vivent de quelques minutes à quelques jours, et un jeton refusé
se refrappe. Une seule famille ne se refrappe pas : le **lien de désinscription**
d'un courriel déjà envoyé, qui n'expire jamais (`outreach_optout`).

`OTO_MCP_OAUTH_STATE_SECRET_PREVIOUS`, facultative, porte l'ANCIENNE clé pendant et
après une rotation. Elle n'est lue que par ce module, et ne sert qu'en VÉRIFICATION,
pour les seuls `typ` que `outreach_optout` lui confie : trois liens de désinscription
(`optout`, `digest_optout`, `readers_digest_optout`). Pas celui des alertes d'agents,
messages de service.
Elle ne signe jamais rien ; aucune autre famille ne la consulte — sinon la rotation
ne couperait plus rien de ce qu'elle doit couper. Procédure et effets :
`docs/cle-de-signature.md`.

⚠️ **Une ancienne clé égale à la courante est une erreur de déclaration**, pas une
rotation : le démarrage la refuse (`verifier_reglages`, appelé par `server.main`), et
la vérification qui la consulterait lève aussi (`ClePrecedenteInvalide`), jamais un
repli silencieux. Même refus pour une valeur faite d'espaces ou plus courte que
`LONGUEUR_MIN` (la clé courante n'a pas de plancher dans le code ; celui-ci est celui
d'une clé générée par la procédure, `docs/cle-de-signature.md`).
"""
from __future__ import annotations

import os
from typing import Optional


#: Longueur minimale de l'ancienne clé, en caractères.
LONGUEUR_MIN = 32


class ClePrecedenteInvalide(RuntimeError):
    """`OTO_MCP_OAUTH_STATE_SECRET_PREVIOUS` est mal déclarée : égale à la clé courante,
    faite d'espaces, ou trop courte."""


def precedente() -> Optional[bytes]:
    """L'ancienne clé, à n'utiliser qu'en VÉRIFICATION. `None` si la variable est
    absente ou vide (rien ne change) ; `ClePrecedenteInvalide` si elle est faite
    d'espaces, plus courte que `LONGUEUR_MIN`, ou égale à la clé courante."""
    brut = os.environ.get("OTO_MCP_OAUTH_STATE_SECRET_PREVIOUS")
    if not brut:
        return None
    if not brut.strip():
        raise ClePrecedenteInvalide(
            "OTO_MCP_OAUTH_STATE_SECRET_PREVIOUS n'est faite que d'espaces : la poser à "
            "l'ancienne clé, ou la laisser vide.")
    if len(brut) < LONGUEUR_MIN:
        raise ClePrecedenteInvalide(
            f"OTO_MCP_OAUTH_STATE_SECRET_PREVIOUS fait moins de {LONGUEUR_MIN} caractères : "
            "ce n'est pas une clé de signature.")
    if brut == os.environ.get("OTO_MCP_OAUTH_STATE_SECRET"):
        raise ClePrecedenteInvalide(
            "OTO_MCP_OAUTH_STATE_SECRET_PREVIOUS est égale à OTO_MCP_OAUTH_STATE_SECRET : "
            "l'ancienne clé doit être celle d'AVANT la rotation, ou ne pas être posée.")
    return brut.encode()


def verifier_reglages() -> None:
    """Au démarrage : une ancienne clé mal déclarée (égale à la courante, faite
    d'espaces, trop courte) refuse le démarrage."""
    precedente()
