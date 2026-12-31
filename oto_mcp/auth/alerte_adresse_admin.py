"""L'alerte d'une adresse remplacée sur un compte d'ADMINISTRATION (#1986).

L'adresse d'un compte suit celle que son jeton dit vérifiée (`db.users.upsert_user`).
Quand ce compte est `admin` ou `super_admin`, le remplacement est dit par les deux voies
de l'alerte des facteurs (`alerte_facteurs_admin`) :

1. **Un courriel à l'ANCIENNE adresse**, et un courriel séparé à chacun des autres admins
   de la plateforme. La nouvelle adresse n'en reçoit pas.
2. **Le canal d'exploitation** : une ligne WARNING au journal et un message au suivi
   d'erreurs, sous la même liste blanche (sub, rôle, événement : aucune adresse).

**Une seule fois par remplacement.** Un compte garde pendant une heure des jetons émis
avant le changement : présentés tour à tour avec les neufs, ils font aller et venir
l'adresse de la ligne. La même paire d'adresses ne se signale donc qu'une fois par
`SILENCE_S`, dans ce processus.

**Hors de la requête.** `upsert_user` est appelé à l'authentification, sur la boucle
d'événements pour la face MCP : la lecture du rôle et les envois partent dans un fil. Rien
ici ne lève vers l'appelant ; un échec se dit au journal et au suivi d'erreurs.
"""
from __future__ import annotations

import logging
import threading
import time
from datetime import datetime, timezone

from . import alerte_facteurs_admin as facteurs

logger = logging.getLogger(__name__)

#: Le silence après une alerte, pour la même paire d'adresses du même compte : plus long
#: que la vie d'un jeton d'accès.
SILENCE_S = 2 * 3600

_VERROU = threading.Lock()
_DITES: dict[tuple, float] = {}


def _deja_dite(sub: str, ancienne: str, nouvelle: str) -> bool:
    maintenant = time.monotonic()
    cle = (sub, frozenset((ancienne, nouvelle)))
    with _VERROU:
        for vieille in [k for k, t in _DITES.items() if maintenant - t > SILENCE_S]:
            del _DITES[vieille]
        if cle in _DITES:
            return True
        _DITES[cle] = maintenant
    return False


def _en_fond(fonction, *args) -> None:
    """Lance `fonction` hors de la requête (seam de test)."""
    threading.Thread(target=fonction, args=args, daemon=True,
                     name="oto-alerte-adresse").start()


def signaler(sub: str, ancienne: str, nouvelle: str) -> None:
    """L'adresse enregistrée de `sub` vient d'être remplacée. Ne lève pas, n'attend pas."""
    ancienne, nouvelle = ancienne.strip(), (nouvelle or "").strip()
    if not ancienne or ancienne.lower() == nouvelle.lower():
        return
    if _deja_dite(sub, ancienne.lower(), nouvelle.lower()):
        return
    _en_fond(_alerter, sub, ancienne, nouvelle,
             datetime.now(timezone.utc).isoformat(timespec="seconds"))


def _alerter(sub: str, ancienne: str, nouvelle: str, quand: str) -> None:
    try:
        role = facteurs.role_a_alerter(sub)
    except Exception as e:  # noqa: SILENT — dit par `_echec` (journal ERROR + suivi)
        _echec(sub, quand, f"rôle illisible ({type(e).__name__})")
        return
    if not role:
        return
    message = f"adresse remplacée sur un compte admin plateforme : {sub} ({role})"
    logger.warning(message)
    facteurs._suivi(message, tag=facteurs.TAG_ADRESSE, valeur="adresse",
                    empreinte=[facteurs.TAG_ADRESSE, sub, quand], niveau="warning")
    _courriels(sub, role, ancienne, nouvelle, quand)


def _courriels(sub: str, role: str, ancienne: str, nouvelle: str, quand: str) -> None:
    """L'ancienne adresse d'abord, puis l'équipe, sans aucune des deux adresses du compte.
    L'équipe illisible n'empêche pas le premier envoi."""
    from .. import alertes_equipe, db, email_templates
    locale, equipe = None, []
    try:
        locale = (db.get_user(sub) or {}).get("locale")
        siennes = {ancienne.lower(), nouvelle.lower()}
        equipe = [a for a in alertes_equipe.destinataires() if a.lower() not in siennes]
    except Exception as e:  # noqa: SILENT — dit par `_echec` (journal ERROR + suivi)
        _echec(sub, quand, f"équipe illisible ({type(e).__name__})")
    for adresse, est_titulaire in [(ancienne, True), *((a, False) for a in equipe)]:
        try:
            parti = email_templates.send_admin_adresse_email(
                adresse, ancienne=ancienne, nouvelle=nouvelle, role=role, quand=quand,
                titulaire=est_titulaire, locale=locale if est_titulaire else None)
        except Exception as e:  # noqa: SILENT — dit par `_echec` (journal ERROR + suivi)
            parti, raison = False, type(e).__name__
        else:
            raison = "envoi refusé"
        if not parti:
            _echec(sub, quand, f"{'ancienne adresse' if est_titulaire else 'équipe'} : {raison}")


def _echec(sub: str, quand: str, raison: str) -> None:
    message = (f"alerte d'adresse d'un compte : courriel non envoyé pour {sub} — {raison}")
    logger.error(message)
    facteurs._suivi(message, tag=facteurs.TAG_ADRESSE_COURRIEL, valeur="adresse",
                    empreinte=[facteurs.TAG_ADRESSE_COURRIEL, sub, quand], niveau="error")
