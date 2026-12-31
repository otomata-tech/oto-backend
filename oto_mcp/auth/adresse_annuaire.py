"""Une nouvelle adresse que le jeton ne dit pas vérifiée : l'annuaire la confirme-t-il ?

L'adresse enregistrée d'un compte ne se remplace que par une adresse vérifiée
(`db.users.upsert_user`). Ici le jeton d'accès de l'annuaire ne porte pas
`email_verified` : on demande l'adresse primaire à l'annuaire de l'installation (accès
d'administration), posée seulement après vérification. Si c'est celle du jeton, elle
remplace l'adresse enregistrée.

**Hors de la requête**, dans un fil, et une fois par couple compte et adresse pendant
`SILENCE_S`, dans ce processus : un jeton présenté à chaque appel ne fait pas un appel à
l'annuaire à chaque fois. L'adresse suit donc à la requête d'après. Annuaire muet ou
compte d'un tenant tiers : rien ne change, et l'essai suivant attend `SILENCE_S`.

`FILS_MAX` lectures au plus à la fois : au-delà, rien n'est demandé et le couple ne compte
pas comme demandé, pour qu'un annuaire lent n'empile pas les fils.
"""
from __future__ import annotations

import logging
import threading
import time

from ..journal_erreurs import type_de

logger = logging.getLogger(__name__)

SILENCE_S = 10 * 60
FILS_MAX = 4

_VERROU = threading.Lock()
_PLACES = threading.BoundedSemaphore(FILS_MAX)
_DEMANDEES: dict[tuple[str, str], float] = {}


def _en_fond(fonction, *args) -> None:
    """Lance `fonction` hors de la requête (seam de test)."""
    threading.Thread(target=fonction, args=args, daemon=True,
                     name="oto-adresse-annuaire").start()


def confirmer(sub: str, adresse: str) -> None:
    """Le jeton de `sub` présente `adresse`, autre que l'enregistrée, sans la dire
    vérifiée. Ne lève pas, n'attend pas."""
    cle, maintenant = (sub, adresse.strip().lower()), time.monotonic()
    with _VERROU:
        for vieille in [k for k, t in _DEMANDEES.items() if maintenant - t > SILENCE_S]:
            del _DEMANDEES[vieille]
        if cle in _DEMANDEES or not _PLACES.acquire(blocking=False):
            return
        _DEMANDEES[cle] = maintenant
    try:
        _en_fond(_verifier, sub, adresse)
    except RuntimeError as e:  # le fil n'a pas pu s'ouvrir
        with _VERROU:
            _DEMANDEES.pop(cle, None)
        _PLACES.release()
        logger.error("adresse de %s non confirmée : %s", sub, type_de(e))


def _verifier(sub: str, adresse: str) -> None:
    # La même lecture que les invitations (`_adresse_verifiee`) : None pour un tenant
    # tiers, et None si l'annuaire ne répond pas.
    try:
        from ..capabilities.orgs import invites

        primaire = invites._adresse_verifiee(sub)
        if primaire and primaire.strip().lower() == adresse.strip().lower():
            from ..db import users
            users.remplacer_adresse(sub, adresse)
    except Exception as e:  # noqa: BLE001 — hors requête : dit au journal
        logger.error("adresse de %s non confirmée : %s", sub, type_de(e))
    finally:
        _PLACES.release()
