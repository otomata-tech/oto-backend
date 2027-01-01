"""Les comptes d'un lot d'app qui lisent les mêmes lignes n'en font qu'une lecture.

L'écran d'une app s'ouvre souvent sur plusieurs comptes d'un même tableau (« par état »,
« par pays », « par source ») : chacun relisait tout le tableau, l'un après l'autre, sur
l'unique connexion du lot. `apps_appel._lot` les réunit ici.

**Ce qui ne change pas.** Chaque lecture passe par `_lire` comme un appel seul : son
tableau, l'auteur, le lecteur, son rôle, son périmètre, ses champs, son refus dans SA
réponse. Aucun verdict n'est partagé. Ce module ne voit que des lectures déjà permises et
déjà construites ; il choisit combien de requêtes les servent.

**Ce qui se réunit** : le même tableau, la même identité de lecture (`Differee.identite`),
les mêmes filtres tels que PostgreSQL les reçoit (périmètre compris), un compte de lignes
par une colonne simple (`db/agregats._cle_de_fusion`). Tout le reste se lit seul.

**Une seule connexion, une seule borne** : la requête réunie passe par l'emprunt du lot,
en autocommit, sous le `statement_timeout` du pool. Coupée par lui, TOUTES ses lectures
répondent `read_timeout` et rien n'est relancé : les relire une à une dépasserait la borne
par morceaux.

**Une autre erreur de cette requête.** Une panne du serveur ou de la connexion
(`OperationalError`, ressources épuisées comprises) remonte, comme celle d'une lecture
seule : insister chargerait une base qui va mal. Le reste (SQL refusé, donnée qu'il ne
sait pas traiter) est un défaut de la fusion : il est journalisé en erreur, et chaque
lecture est rejouée seule, par la requête qu'elle aurait eue sans ce module.
"""
from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from typing import Any, Optional, Union

import psycopg

from .. import interrupteurs
from ..db import agregats

logger = logging.getLogger(__name__)

# Coupe la fusion sans retirer le code. Allumée par défaut : les réponses sont les mêmes,
# seul le nombre de requêtes change.
ENV_SANS_FUSION = "OTO_APPS_LOT_SANS_FUSION"
_COMPTES = ("count", "count_rows")


def active() -> bool:
    """Les comptes d'un lot se réunissent-ils sur cette instance ?"""
    return not interrupteurs.oui_non(ENV_SANS_FUSION, os.environ.get(ENV_SANS_FUSION))


def verifier_reglages() -> None:
    """Au démarrage : une valeur illisible refuse, plutôt que de faire échouer les lots."""
    active()


@dataclass(frozen=True)
class Differee:
    """Une lecture permise et construite, pas encore exécutée. `identite` : sous qui elle
    lit (compte, org, prêteur) et si c'est l'app qui lui ouvre le tableau."""
    pret: agregats.AgregatPret
    identite: tuple


def candidates(app: dict, reads: list[dict]) -> frozenset[int]:
    """Les rangs des lectures à différer : des comptes par une colonne, au moins deux sur
    le même tableau. Un tri sur la FORME reçue, pas un jugement : une lecture mal formée
    ou refusée l'est ensuite par `_lire`, et un lot sans candidate garde l'ancien chemin."""
    if not active():
        return frozenset()
    tables = app["manifest"].get("tables") or {}
    par_tableau: dict[str, list[int]] = {}
    for i, r in enumerate(reads):
        alias = r.get("table")
        t = tables.get(alias) if isinstance(alias, str) else None
        if (r.get("action") == "read_aggregate" and isinstance(t, dict)
                and _compte_par_colonne(r.get("options"))):
            par_tableau.setdefault(str(t.get("table")), []).append(i)
    return frozenset(i for rangs in par_tableau.values() if len(rangs) > 1 for i in rangs)


def _compte_par_colonne(o: Any) -> bool:
    if not isinstance(o, dict) or not isinstance(o.get("group_by"), str):
        return False
    metrics = o.get("metrics") or []
    return isinstance(metrics, list) and all(
        isinstance(m, dict) and m.get("op") in _COMPTES and not m.get("field")
        for m in metrics)


def executer(differees: dict[int, Differee]
             ) -> dict[int, Union[list, psycopg.errors.QueryCanceled]]:
    """Les groupes de chaque lecture différée, sous son rang, ou l'annulation
    (`statement_timeout`) qui l'a coupée."""
    ensembles: dict[tuple, list[int]] = {}
    for i, d in differees.items():
        cle = (("seule", i) if d.pret.cle_de_fusion is None
               else (d.identite, d.pret.cle_de_fusion))
        ensembles.setdefault(cle, []).append(i)
    out: dict[int, Any] = {}
    for rangs in ensembles.values():
        prets = [differees[i].pret for i in rangs]
        reunies = _reunies(prets) if len(prets) > 1 else None
        for i, issue in zip(rangs, reunies or map(_seule, prets)):
            out[i] = issue
    return out


def _seule(pret: agregats.AgregatPret) -> Union[list, psycopg.errors.QueryCanceled]:
    try:
        return agregats.executer(pret)
    except psycopg.errors.QueryCanceled as e:
        return e


def _reunies(prets: list[agregats.AgregatPret]) -> Optional[list]:
    """Une issue par lecture, ou None quand la requête réunie a un défaut : chacune se lit
    alors seule (cf. la docstring du module)."""
    try:
        return agregats.executer_ensemble(prets)
    except psycopg.errors.QueryCanceled as e:
        return [e] * len(prets)
    except psycopg.OperationalError:
        raise
    except psycopg.Error:
        logger.error("lot d'app : la lecture réunie de %d comptes du tableau %s a échoué, "
                     "chacun est relu seul", len(prets), prets[0].ns_id, exc_info=True)
        return None
