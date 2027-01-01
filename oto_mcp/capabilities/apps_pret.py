"""Partager une app PRÊTE ses données, et le dit (`docs/apps.md` § Partager prête les
données).

Deux choses, une fois pour tous les chemins (partage, partage en attente, partage par
défaut à la création ; un transfert n'en prend que la seconde) :

- `au_partage` : après un partage réussi, prêter l'accès de l'APPELANT, comme
  `oto_apps op=act_as enabled=true` l'aurait fait — jamais plus que lui. Un prêt
  impossible n'annule ni ne fait échouer le partage : la fonction rend pourquoi ;
- `rapport` : `data`, ce que l'app montre vraiment à qui n'a pas d'accès propre à ses
  tableaux, tableau par tableau, et si l'appelant peut y remédier (`can_fix`).

**Jugé, puis écrit sous le verrou de la LIGNE.** Ce qui vit hors de la ligne de l'app
(droits, appartenance, réglage d'org, standard) se juge ici ; ce qui vit SUR elle
(version, écrivain, prêteur en place, coupure, propriétaire) se relit sous `FOR UPDATE`
dans la transaction qui écrit (`db.apps.set_acts_as`, `juge`) : l'app qui a bougé entre
les deux n'est pas prêtée sur un jugement périmé, elle est rejugée.
"""
from __future__ import annotations

import logging
from typing import Optional

from .. import db, org_suspension, ownership, roles
from ._types import AuthzDenied
from .apps_manifeste import org_de_l_app

log = logging.getLogger(__name__)

APP_RTYPE = "app"
# Une app qui bouge entre le jugement et l'écriture se rejuge au plus ce nombre de fois.
_ESSAIS = 3


def pret_vivant(row: dict) -> bool:
    """L'app prête l'accès de quelqu'un qui peut toujours le prêter, sur la version en
    ligne : ce prêt-là ne se remplace pas (409 `already_lent`). Suspendu, ou d'une
    personne partie, il se remplace d'un geste explicite."""
    from . import apps_appel
    return bool(row.get("acts_as") and row.get("acts_as_current")
                and apps_appel.preteur_perdu(row) is None)


def a_ecrit(sub: str, row: dict) -> bool:
    """`sub` CONNAÎT-il la version en ligne pour l'avoir écrite ? Il faut en être
    l'écrivain (`edited_by`) ET l'auteur (`updated_by`) : chacun seul peut désigner qui n'a
    changé que le titre d'une app dont le contenu est d'un autre
    (`db.apps.ecrire_sous_verrou`) — et avoir envoyé son MANIFESTE, c'est-à-dire ce que
    l'app ouvre : retoucher le HTML n'apprend rien de ce qu'un autre y a élargi. Pas su
    (`db.app_ecrivains`) : non."""
    return (row.get("updated_by") == sub and row.get("edited_by") in (None, sub)
            and db.app_ecrivains.connus(row).manifest_by == sub)


def empechement(sub: str, row: dict) -> Optional[str]:
    """Le code de ce qui empêche `sub` de prêter son accès à cette app, hors version et
    prêt en place : les gardes d'`op=act_as` (`apps._preter`), sans lever. None = rien."""
    from . import apps, apps_appel, apps_garde_fous
    org = org_de_l_app(row)
    if not (ownership.can_access(sub, APP_RTYPE, str(row["id"]), "read")
            and ownership.can_govern(sub, APP_RTYPE, str(row["id"]))):
        return "not_manager"
    if org is None or not roles.is_org_member(sub, int(org)):
        return "not_member"
    if not apps_appel.prets_permis(org) or org_suspension.etat(org):
        return "org_off"
    # Prêter EXPOSE l'app : au standard, quand l'instance l'exige.
    if apps.standard_exige() and apps_garde_fous.violations(row.get("manifest") or {},
                                                            apps.portees(row)):
        return "security_standard"
    return None


def _tableaux(row: dict) -> dict[str, dict]:
    return {a: t for a, t in ((row.get("manifest") or {}).get("tables") or {}).items()
            if isinstance(t, dict) and str(t.get("table") or "").isdigit()}


def _juger(sub: str, row: dict, expected_rev: Optional[str]) -> tuple[bool, Optional[str]]:
    """`(prêter ?, sinon pourquoi)` au partage. `(False, None)` = rien à faire : l'app ne
    déclare aucun tableau, ou quelqu'un prête déjà — un prêt SUSPENDU compte tant que sa
    personne peut prêter : un partage n'approuve jamais ce qu'un autre a changé."""
    from . import apps_appel
    if not _tableaux(row):
        return False, None
    if row.get("acts_as") and apps_appel.preteur_perdu(row) is None:
        return False, None
    if not row.get("acts_as") and row.get("acts_as_off"):
        return False, "turned_off"
    refus = empechement(sub, row)
    if refus:
        return False, refus
    if expected_rev != row["rev"] and not a_ecrit(sub, row):
        return False, "version_not_seen"
    return True, None


def _preter(sub: str, app_id: int, expected_rev: Optional[str]) -> Optional[str]:
    from . import apps_verrou
    with apps_verrou.tenir(app_id):
        for _ in range(_ESSAIS):
            row = db.apps.get(app_id)
            if row is None:
                return None
            oui, pourquoi = _juger(sub, row, expected_rev)
            if not oui:
                return pourquoi
            apps_verrou.confirmer()
            try:
                db.apps.set_acts_as(app_id, sub, row["rev"], juge=row)
                return None
            except (db.apps.AppConflict, db.apps.PretChange):
                continue
    return "version_not_seen"


def au_partage(sub: str, app_id, expected_rev: Optional[str] = None) -> Optional[str]:
    """Prêter l'accès de `sub` à l'app qu'il vient de partager. Rend le code de ce qui
    l'a empêché, `None` si l'app prête (ou n'a rien à prêter, ou prêtait déjà). Ne lève
    jamais : le partage est écrit."""
    try:
        return _preter(sub, int(app_id), expected_rev)
    except AuthzDenied as e:
        # L'app est tenue par un autre geste, ou son verrou s'est perdu : ce qu'elle est
        # devenue n'a pas été lu.
        log.warning("app %s : partagée, pas prêtée (%s)", app_id, e.code)
        return "version_not_seen"
    except Exception:
        log.exception("app %s : partagée, le prêt a échoué", app_id)
        return "version_not_seen"


def rapport(sub: str, row: dict, pourquoi: Optional[str] = None,
            pret: Optional[dict] = None) -> dict:
    """`data`, pour un ÉDITEUR de l'app `row` : `{status, reason, lender, tables_lent,
    tables_hidden: [{table, reason}], can_fix}`. `pourquoi` = ce que `au_partage` a rendu.
    `pret` = `apps._pret_vu(row)` déjà jugé. Une raison d'app vaut pour chaque tableau."""
    from . import apps, apps_appel
    tables = _tableaux(row)
    pret = pret if pret is not None else apps._pret_vu(row)
    raison: Optional[str] = None
    caches: dict[str, Optional[str]] = {}
    if tables:
        qui, refus = apps_appel._pret_de_l_app(row)
        if qui is None:
            raison = _raison_de_l_app(sub, row, pourquoi, refus.code)
            caches = {a: raison for a in tables}
        else:
            caches = {a: r.code for a, r in pret["tables"].items() if r}
    pretes = [a for a in tables if a not in caches]
    return {
        "status": ("none" if not tables else "shared" if not caches
                   else "partial" if pretes else "hidden"),
        "reason": raison,
        "lender": {k: pret[k] for k in ("sub", "email", "at", "current")} if pret else None,
        "tables_lent": sorted(pretes),
        "tables_hidden": [{"table": a, "reason": r} for a, r in sorted(caches.items())],
        "can_fix": bool(caches) and _peut_reparer(sub, row, {a: tables[a] for a in caches})}


def _raison_de_l_app(sub: str, row: dict, pourquoi: Optional[str], refus: str) -> str:
    """Pourquoi l'app ne prête RIEN. Le réglage de l'org d'abord : il ferme tout, quel que
    soit le reste. Sans prêteur : ce qui a empêché le partage, la coupure, ce qui
    empêcherait l'appelant ; sinon personne n'a encore approuvé (`not_approved`)."""
    from . import apps_appel
    if not apps_appel.prets_permis(org_de_l_app(row)):
        return "org_off"
    if row.get("acts_as"):
        perdu = apps_appel.preteur_perdu(row)
        return pourquoi or (perdu.code if perdu else refus)
    if row.get("acts_as_off"):
        return "turned_off"
    return pourquoi or empechement(sub, row) or "not_approved"


def _peut_reparer(sub: str, row: dict, caches: dict[str, dict]) -> bool:
    """`op=act_as enabled=true` par `sub`, sur la version en ligne, serait accepté ET
    montrerait au moins un des tableaux cachés."""
    from . import apps_appel
    if row.get("acts_as") != sub and pret_vivant(row):
        return False
    if empechement(sub, row) is not None:
        return False
    return any(qui for qui, _ in
               apps_appel._preteurs(row, caches, "read", (sub, "")).values())


def apres(sub: str, app_id, pourquoi: Optional[str] = None) -> dict:
    """`{"data": …}` sur l'app relue, après un geste qui la partage ou la cède. Un
    gérant qui n'est pas éditeur (il gouverne sans lire) n'apprend ni le nom des tableaux
    ni qui prête. Vide si le rapport échoue : le geste est écrit, il ne casse pas."""
    try:
        row = db.apps.get(int(app_id))
        if row is None:
            return {}
        if ownership.can_access(sub, APP_RTYPE, str(app_id), "write"):
            return {"data": rapport(sub, row, pourquoi)}
        if not ownership.can_govern(sub, APP_RTYPE, str(app_id)):
            return {}
        return {"data": {**rapport(sub, row, pourquoi), "lender": None, "tables_lent": [],
                         "tables_hidden": [], "can_fix": False}}
    except Exception:
        log.exception("app %s : l'état du prêt n'a pas pu être dit", app_id)
        return {}
