"""La RÉCEPTION d'un formulaire public : un lien entrant, une ligne écrite
(`docs/datastore.md` §Formulaires publics ; la décision vit dans `formulaires.py`).

Synchrone À DESSEIN : la route l'appelle hors de la boucle (`run_in_threadpool`).

L'ordre est le contrat, et chaque étape a une raison :

1. l'instance sert des formulaires (`formulaires_ouverts`), puis le lien (empreinte), le
   formulaire, son état — fermé, expiré, lien révoqué ou servi, org archivée ;
2. l'org du tableau n'est pas suspendue — l'appel n'a pas de `sub`, aucune garde
   d'appel ne le verrait (`docs/orgs-suspendues.md`) ;
3. le pot de miel : accepté EN SILENCE, rien d'écrit, aucune place prise ;
4. le débit par adresse, puis le jugement de la réponse (rien n'est pris avant : une
   réponse à corriger ne brûle ni la place du jour ni un lien à usage unique) ;
5. la place du jour, puis l'usage unique — chacun RENDU si l'écriture échoue (sauf la
   place d'une réponse en double : voir `recevoir`) ;
6. l'écriture, sous l'org, signée `service:form:<id>` ;
7. l'agent prévenu, s'il y en a un — son refus ne fait jamais échouer la réception.
"""
from __future__ import annotations

import logging
from typing import Any, Optional

from .. import geste
from ..db import formulaires as dbf
from ..db import jetons_de_lien
from . import declaration as decl
from . import formulaires as fm
from . import formulaires_ouverts
from .errors import (BusinessKeyExists, BusinessKeyRequired, DatastoreNotFound,
                     DatastoreReadOnly, RowNotFound)

from ..journal_erreurs import type_de

logger = logging.getLogger(__name__)

INTROUVABLE = "This form link is not valid."


def _resoudre(jeton: str, *, avec_page: bool = False) -> dict:
    """Le lien et son formulaire, ouverts — ou `FormRefus`."""
    if not formulaires_ouverts.ouverts() or not jeton or len(jeton) > 200:
        raise fm.FormRefus(404, "form_not_found", INTROUVABLE)
    lien = dbf.par_empreinte(jetons_de_lien.empreinte(jeton), avec_page=avec_page)
    if lien is None or lien.get("revoked_at") is not None:
        raise fm.FormRefus(404, "form_not_found", INTROUVABLE)
    if not lien.get("published"):
        # Jamais publié : ni page, ni lecture, ni réception — avant tout usage du lien.
        raise fm.FormRefus(404, "form_not_published", "This form is not available yet.")
    if lien.get("closed_at") is not None or lien.get("form_expired") \
            or lien.get("link_expired"):
        raise fm.FormRefus(410, "form_closed", "This form is closed.")
    if lien.get("single_use") and lien.get("used_at") is not None:
        raise fm.FormRefus(410, "link_used", "This link has already been used.")
    from .. import org_store, org_suspension
    if org_store.is_archived_org(int(lien["org_id"])):
        raise fm.FormRefus(410, "form_closed", "This form is closed.")
    if org_suspension.refus(int(lien["org_id"])):
        raise fm.FormRefus(403, org_suspension.CODE, "This form is not available.")
    return lien


def _schema(lien: dict) -> Optional[dict]:
    """Le schéma du tableau, s'il appartient TOUJOURS à l'org du formulaire : un tableau
    cédé ou supprimé ferme le formulaire, et sa structure ne se lit plus par le lien."""
    from .. import db
    ns = db.get_datastore_by_id(int(lien["ns_id"]))
    if ns is None or (str(ns.get("owner_type")), str(ns.get("owner_id"))) != (
            "org", str(lien["org_id"])):
        raise fm.FormRefus(410, "form_closed", "This form is closed.")
    return ns.get("schema")


def apercu(jeton: str) -> dict:
    """Ce que `oto.load()` rend à la page : le titre, les champs qu'elle peut envoyer
    (type et options relus au schéma), et — lien d'une ligne, `prefill` posé — les
    valeurs de CES champs dans SA ligne, rien d'autre (ni valeurs cachées, ni colonnes
    hors formulaire)."""
    lien = _resoudre(jeton)
    schema = _schema(lien)
    champs = fm.vue_publique(lien, schema)
    out = {"title": lien["title"], "fields": champs, "values": None}
    if lien.get("prefill") and lien.get("row_id"):
        out["values"] = _valeurs_de_la_ligne(lien, [c["key"] for c in champs])
    return out


def page_servie(jeton: str) -> dict:
    """La page à servir (le HTML de l'auteur) et ce que l'hôte en affiche : titre, org."""
    lien = _resoudre(jeton, avec_page=True)
    from .. import org_store
    org = org_store.get_org(int(lien["org_id"])) or {}
    return {"title": lien["title"], "page": lien.get("page") or "",
            "page_rev": lien.get("page_rev"), "org_name": org.get("name")}


def _valeurs_de_la_ligne(lien: dict, cles: list[str]) -> dict:
    from .core import make_org_store
    store = make_org_store(int(lien["org_id"]), allowed_ns_ids={int(lien["ns_id"])})
    try:
        ligne = store.get_row(str(lien["ns_id"]), str(lien["row_id"]))
    except (RowNotFound, DatastoreNotFound):
        raise fm.FormRefus(410, "form_closed", "This form is closed.") from None
    return {k: ligne.get(k) for k in cles
            if isinstance(ligne.get(k), (str, int, float, bool))}


def recevoir(jeton: str, data: Any, ip: Optional[str]) -> dict:
    lien = _resoudre(jeton)
    form_id, ns_id, org_id = int(lien["id"]), int(lien["ns_id"]), int(lien["org_id"])
    succes = {"ok": True}
    if isinstance(data, dict) and str(data.get(fm.HONEYPOT) or "").strip():
        logger.info("formulaire %s : pot de miel rempli, rien d'écrit", form_id)
        return succes
    schema = _schema(lien)
    ligne = fm.juger(lien, schema, data)
    # Le débit borne les ÉCRITURES : pris après le jugement, une réponse à corriger
    # ne coûte rien à qui la corrige (une adresse de bureau, trois fautes de saisie).
    if not fm.debit_ok(ip, form_id):
        raise fm.FormRefus(429, "rate_limited", "Too many answers from this connection. "
                           "Try again in a few minutes.")
    row_id = lien.get("row_id")
    if row_id is None and decl.creation_refusee(schema):
        # Ce tableau n'accepte pas de ligne neuve : son append MODIFIERAIT une ligne.
        raise fm.FormRefus(410, "form_closed", "This form is closed.")
    if not dbf.prendre_une_place(form_id):
        raise fm.FormRefus(429, "form_daily_cap", "This form has received its maximum "
                           "number of answers for today. Try again tomorrow.")
    link_id = int(lien["link_id"])
    if lien.get("single_use") and not dbf.consommer(link_id):
        dbf.rendre_une_place(form_id)
        raise fm.FormRefus(410, "link_used", "This link has already been used.")
    try:
        ecrite = _ecrire(form_id, org_id, ns_id, row_id, ligne)
    except BaseException as e:
        # Une réponse en double GARDE sa place : rendue, le plafond du jour ne bornerait
        # pas qui essaierait des valeurs pour savoir lesquelles sont déjà dans le tableau.
        if not (isinstance(e, fm.FormRefus) and e.code == "duplicate_answer"):
            dbf.rendre_une_place(form_id)
        if lien.get("single_use"):
            dbf.rendre(link_id)
        raise
    dbf.compter_reception(link_id)
    if lien.get("trigger_id"):
        _prevenir(lien, ecrite)
    return succes


def _ecrire(form_id: int, org_id: int, ns_id: int, row_id: Optional[str],
            ligne: dict) -> str:
    from .core import make_org_store
    store = make_org_store(org_id, allowed_ns_ids={ns_id})
    soumission = fm.nouvelle_soumission()
    try:
        with geste.portee(geste.SYSTEM, geste.service(f"form:{form_id}"), soumission):
            if row_id is None:
                out = store.append_row(str(ns_id), ligne)
            else:
                out = store.update_row(str(ns_id), str(row_id), ligne)
    except BusinessKeyExists:
        # Neutre : ni la ligne qui porte la valeur, ni la clé.
        raise fm.FormRefus(409, "duplicate_answer",
                           "An answer with these details already exists.") from None
    except (RowNotFound, BusinessKeyRequired):
        raise fm.FormRefus(410, "form_closed", "This form is closed.") from None
    except (DatastoreNotFound, DatastoreReadOnly):
        # Le tableau n'est plus à l'org, ou plus écrivable par elle.
        logger.warning("formulaire %s : tableau %s non écrivable par l'org %s",
                       form_id, ns_id, org_id)
        raise fm.FormRefus(410, "form_closed", "This form is closed.") from None
    except ValueError as e:
        # Le format déclaré a refusé (type, motif, borne) : le message du store est
        # écrit pour un agent et peut citer d'autres colonnes — on ne le sert pas.
        logger.info("formulaire %s : réponse refusée par le schéma (%s)", form_id,
                    type_de(e))
        raise fm.FormRefus(400, "invalid_fields",
                           "Some answers are not in the expected format.") from None
    return str((out or {}).get("_id") or row_id or "")


def _prevenir(lien: dict, row_id: str) -> None:
    """Enfile l'agent nommé par le formulaire, avec une RÉFÉRENCE (tableau, ligne),
    jamais les réponses. Tout refus est journalisé, la réception a déjà réussi."""
    from .. import db, runner_hook
    try:
        t = db.get_trigger(int(lien["trigger_id"]), int(lien["org_id"]))
        if t is None or t.get("kind") != "webhook":
            logger.warning("formulaire %s : agent %s introuvable ou pas un webhook",
                           lien["id"], lien["trigger_id"])
            return
        corps = {"event": "form.submitted", "form_id": int(lien["id"]),
                 "datastore": int(lien["ns_id"]), "row_id": row_id}
        # La référence est écrite PAR NOUS (des numéros, aucune réponse) : elle est
        # jointe quel que soit le `payload_mode` de l'agent — en `ignore`, il ne
        # saurait pas quelle ligne lire.
        entree = runner_hook.instruction_augmentee(t.get("input") or "", corps,
                                                   runner_hook.INLINE, None,
                                                   trigger_id=int(t["id"]),
                                                   # La ligne qu'il va lire vient d'un
                                                   # inconnu : l'agent doit le savoir.
                                                   sans_preuve=True)
        # Une marque par RÉPONSE : un lien de ligne réutilisable écrit la même ligne
        # plusieurs fois, et `enfiler` écarte une marque déjà acceptée.
        externe = f"form:{lien['id']}:{row_id}:{fm.nouvelle_soumission()}"
        runner_hook.enfiler(t, externe[:200], "form",
                            corps=corps, entree=entree)
    except Exception as e:  # noqa: BLE001 — journalisé ; la ligne est écrite
        logger.warning("formulaire %s : agent %s non prévenu (%s)", lien["id"],
                       lien.get("trigger_id"), type(e).__name__)
