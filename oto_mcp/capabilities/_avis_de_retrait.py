"""Ce qu'un retrait ne retire pas : l'autorisation donnée par « Connecter » reste chez
le fournisseur. Dit à qui débranche une connexion faite ainsi, avec l'endroit où la
retirer.

À lire AVANT d'effacer la ligne (elle dit comment la connexion a été posée)."""
from __future__ import annotations

import logging
from typing import Optional

from .. import credentials_store
from ..auth import posthog, sellsy
from ..journal_erreurs import type_de

logger = logging.getLogger(__name__)

_AVIS = {posthog.CONNECTOR: posthog.AVIS_DE_RETRAIT, sellsy.CONNECTOR: sellsy.AVIS_DE_RETRAIT}


def avis_de_retrait(provider: str, entity_type: str, entity_id: str,
                    account: str) -> Optional[str]:
    """La phrase à servir pour ce retrait, ou None (clé collée, autre connecteur)."""
    if provider not in _AVIS:
        return None
    try:
        row = credentials_store.get_credential_with_meta(entity_type, entity_id, provider,
                                                         account=account)
    except Exception as e:  # noqa: BLE001
        # noqa: SILENT — une ligne illisible doit rester retirable
        logger.warning("retrait %s : connexion illisible (%s)", provider, type_de(e))
        return None
    if not row or (row.get("meta") or {}).get("auth") != "oauth":
        return None
    return _AVIS[provider]
