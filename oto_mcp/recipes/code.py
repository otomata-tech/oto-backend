"""Les recettes EN CODE (#1202, lot 2) : le corps d'une recette est du Python, joué dans
le bac à sable d'`oto_function` par le pont (`functions/pont.py`).

Une recette-code se range comme une recette déclarative — mêmes tables, même cycle
proposée → publiée, même `oto_recipe` — et s'en distingue par `kind: "code"` :

    {"kind": "code",
     "sources": {"recette.py": "async def run(oto, params): ..."},
     "entrypoint": "recette:run",
     "params": {"q": {"required": true}},
     "writes": ["folk_record:create"],  # lot 3 : les écritures chez un tiers, déclarées
     "limits": {"max_units": 200, "max_calls": 100, "max_seconds": 120, "max_writes": 50}}

Le code reçoit `oto` et les `params` résolus ; il appelle des outils (`await
oto.call(outil, arguments)`) et rend un reçu — des COMPTES, pas des données : il est
borné à `MAX_RECU` caractères. Ce qu'il peut appeler est jugé par `pont.appeleur_de_recette` :
outils de connecteur déclarés en lecture, `data_rows`, `data_write` dans le seul tableau
désigné par `op=run` (jamais en épreuve), et — lot 3 — les écritures chez un tiers de la
écritures chez un tiers que la recette DÉCLARE dans `writes` — tout outil de connecteur,
classé par le verbe de son op (`ecritures.classer_appel`, `effets`), jamais une op qui
détruit ; jamais en épreuve, `limits.max_writes` par exécution (et `limits.max_sends`
pour les envois, s'il est posé) ; un envoi exige `allow_sending: true`.

**Qui publie** : une recette-code tourne avec les droits de qui l'EXÉCUTE, jamais de qui
l'a écrite (#1202, tranché le 28/10/2026) : elle ne fait rien que son exécutant ne
pourrait faire avec ses propres outils, et l'auteur qui quitte l'org n'y change rien.
Son auteur l'éprouve et la publie dans sa portée (org ou soi) ; seule une PERSONNE le
fait, jamais un agent hébergé (`_code_humain`). La portée `platform` reste aux
opérateurs.
"""
from __future__ import annotations

import copy
import json
from typing import Any, Optional

from starlette.concurrency import run_in_threadpool

from .. import outils_du_travail
from ..functions import contract as contrat_fonctions
from ..functions import pont as pont_bac
from . import contrat, outils_cites, pont
from . import ecritures as ec

KIND = "code"
_CLES = {"kind", "sources", "entrypoint", "params", "limits", "writes", "allow_sending",
         "tables"}
#: Les tableaux qu'une recette-code peut écrire EN PLUS de celui de son exécution
#: (`tables`, 19/12/2026) : une liste fermée, nommée dans le corps versionné — donc
#: relue par qui épingle la version —, jamais « tout tableau que l'exécutant peut
#: écrire ». Au plus tant.
MAX_TABLEAUX = 20
#: Le reçu que rend le code : des comptes. Au-delà, il est remplacé par un refus — le
#: reçu n'est pas un canal de données.
MAX_RECU = 4000
#: Pas de plafond de plateforme sur `max_calls`, `max_units` ni `max_writes` : ce sont les
#: bornes de qui écrit la recette (`max_calls` absent = pas de borne). La durée garde le
#: sien, celui du bac à sable.
MAX_SECONDES = 600


def est_code(corps: Any) -> bool:
    return isinstance(corps, dict) and corps.get("kind") == KIND


def valider(corps: Any) -> dict:
    """Le corps normalisé (défauts posés), ou `contrat.RecetteInvalide`."""
    probs: list[str] = []
    c = copy.deepcopy(corps)
    inconnues = sorted(set(c) - _CLES)
    if inconnues:
        probs.append(f"unknown keys for a code recipe: {inconnues} (allowed: {sorted(_CLES)})")
    try:
        contrat_fonctions.valider(c.get("sources"), c.get("entrypoint") or "", [])
    except contrat_fonctions.VersionInvalide as e:
        probs.append(str(e))
    params = c.setdefault("params", {})
    if not isinstance(params, dict):
        probs.append("`params` is an object {name: {required?, default?}}")
    lim = c.get("limits")
    if not isinstance(lim, dict) or not isinstance(lim.get("max_units"), (int, float)) \
            or isinstance(lim.get("max_units"), bool) \
            or not 0 < lim["max_units"]:
        probs.append("`limits.max_units` (a hard cap on what the tools BILL, above 0) "
                     "is required: there is no default")
    else:
        lim.setdefault("max_seconds", 120)
        appels = lim.get("max_calls")
        if appels is not None and (not isinstance(appels, int) or isinstance(appels, bool)
                                   or appels < 1):
            probs.append("`limits.max_calls`: at least 1, or absent for no limit")
        if not isinstance(lim["max_seconds"], int) \
                or not 10 <= lim["max_seconds"] <= MAX_SECONDES:
            probs.append(f"`limits.max_seconds`: 10 to {MAX_SECONDES}")
        lim.setdefault("max_writes", 50 if c.get("writes") else 0)
        if not isinstance(lim["max_writes"], int) or isinstance(lim["max_writes"], bool) \
                or lim["max_writes"] < 0:
            probs.append("`limits.max_writes`: 0 or more")
        envois = lim.get("max_sends")
        if envois is not None and (not isinstance(envois, int) or isinstance(envois, bool)
                                   or envois < 0):
            probs.append("`limits.max_sends`: 0 or more, or absent (then `max_writes` "
                         "bounds the sends too)")
    probs += _probs_ecritures(c)
    probs += _probs_tableaux(c)
    if probs:
        raise contrat.RecetteInvalide(probs)
    return c


def _probs_tableaux(c: dict) -> list[str]:
    """`tables` : une liste sans doublon de numéros de tableau (au plus `MAX_TABLEAUX`)."""
    tables = c.setdefault("tables", [])
    if not isinstance(tables, list) or not all(
            isinstance(t, int) and not isinstance(t, bool) and t > 0 for t in tables):
        return ["`tables` is a list of table numbers the code may also write "
                "(`data_write(datastore=…)`, `data_delete_row`)"]
    if len(tables) > MAX_TABLEAUX:
        return [f"`tables`: at most {MAX_TABLEAUX}"]
    if len(set(tables)) != len(tables):
        return ["`tables` names each table once"]
    return []


def _probs_ecritures(c: dict) -> list[str]:
    """`writes` : une liste sans doublon d'écritures de connecteur
    (`ecritures.probleme_de_declaration`) ; `allow_sending: true` si l'une peut envoyer."""
    declarees = c.setdefault("writes", [])
    if not isinstance(declarees, list) or not all(isinstance(d, str) for d in declarees):
        return ["`writes` is a list of `tool:op` names (e.g. \"folk_record:create\")"]
    # `data_delete_row` : la suppression de lignes DANS les tableaux de l'exécution
    # (`pont.SUPPRIMER`), déclarée comme une écriture, jamais chez un tiers.
    probs = [f"`writes`: {p}" for p in
             (ec.probleme_de_declaration(d) for d in dict.fromkeys(declarees)
              if d != pont.SUPPRIMER) if p]
    if len(set(declarees)) != len(declarees):
        probs.append("`writes` names each write once")
    envoi = c.get("allow_sending", False)
    if not isinstance(envoi, bool):
        probs.append("`allow_sending` is true or false")
    elif ec.envoient(declarees) and envoi is not True:
        probs.append(f"{ec.envoient(declarees)} can trigger a send (a lead added to an "
                     "active campaign gets its sequence): `allow_sending: true` is required")
    return probs


def refus_hors_liste(manque: dict) -> dict:
    """Le reçu d'une recette-code refusée avant tout appel : les outils qu'elle cite et
    que l'agent n'a pas, et le geste qui les lui donne (`missing_tools`, `fix`)."""
    noms = manque["missing"]
    agent = f"agent {manque['trigger_id']}" if manque.get("trigger_id") else "this agent"
    return {"ok": False, "calls": 0, "units": 0, "refused": 0, "stopped": None,
            "writes": {}, "done": False, "code": outils_du_travail.CODE,
            "missing_tools": noms,
            "fix": outils_du_travail.correctif(manque.get("trigger_id"),
                                               manque.get("tools") or [], noms),
            "error": (f"{outils_du_travail.CODE}: this recipe calls {noms}, which "
                      f"{agent} is not allowed to use (job {manque['job_id']}). Nothing "
                      "was called. Stop the run with run_finish(outcome=\"blocked\") "
                      f"naming them: the owner adds them to {agent}'s tools in one "
                      "click (the agent's page shows them).")}


def _part_a_coup_sur(corps: dict, manquants: list) -> bool:
    """Un des `manquants` est-il appelé à chaque run ? Sans lecture sûre de l'entrée
    (`None`), on refuse comme avant : le doute garde le plancher."""
    surs = outils_cites.outils_inconditionnels(corps)
    if surs is None:
        return True
    canon = outils_du_travail.deprecations.tool_canonique
    return any(canon(n) in manquants for n in surs)


async def executer(corps: dict, params: dict, *, fastmcp, sub: Optional[str],
                   datastore: Any = None, ecrire: bool,
                   org_id: Optional[int] = None) -> dict:
    """Joue une recette-code VALIDÉE. `ecrire=False` = l'épreuve : aucune écriture,
    `data_write` et les écritures chez un tiers refusés. Rend le reçu `{ok, result |
    error, calls, units, refused, stopped, writes, done}` (+ `journal` en épreuve, où
    seule la plateforme lit) ; `writes` compte les écritures chez un tiers TENTÉES, par
    nom déclaré."""
    lim = corps["limits"]
    # Lancée par un agent hébergé : ce que le code CITE et que la liste du travail n'a
    # pas est jugé ici, avant le premier appel. Refusé UNE fois, en nommant chaque outil
    # manquant, dès que l'un d'eux part À COUP SÛR (`outils_inconditionnels`) — sinon le
    # code découvrirait un outil par exécution, après des écritures. Un outil qui n'est
    # appelé que dans une branche (le CRM d'une recette « sans CRM ») ne bloque plus le
    # run (#1948, 23/11/2026) : il est dit dans le reçu, et l'appel reste jugé s'il part.
    manque = await run_in_threadpool(outils_du_travail.manquants,
                                     outils_cites.outils_cites(corps))
    if manque and _part_a_coup_sur(corps, manque["missing"]):
        return refus_hors_liste(manque)
    ecritures = pont.compteur_neuf()
    sortie = await pont_bac.executer_avec_pont(
        sources=corps["sources"], entrypoint=corps["entrypoint"], entree=params, sub=sub, org_id=org_id,
        appeler=pont.appeleur_de_recette(
            fastmcp, sub, datastore=datastore, ecrire=ecrire,
            ecritures=frozenset(corps.get("writes") or ()),
            tableaux=frozenset(str(int(t)) for t in corps.get("tables") or ()),
            max_ecritures=lim.get("max_writes", 0), max_envois=lim.get("max_sends"),
            compteur=ecritures),
        budget=pont_bac.Budget(appels=lim.get("max_calls"), unites=float(lim["max_units"]),
                               delai_s=float(lim["max_seconds"])))
    recu = {k: sortie.get(k) for k in ("ok", "calls", "units", "refused", "stopped")}
    # Les écritures chez un tiers, tentées (un délai dépassé a pu écrire) : le reçu les
    # compte par nom déclaré, et dit si leur plafond a arrêté le code.
    recu["writes"] = ecritures["writes"]
    recu["stopped"] = recu["stopped"] or ecritures["stopped"]
    if sortie.get("ok"):
        if len(json.dumps(sortie.get("result"))) > MAX_RECU:
            recu.update(ok=False, error=f"receipt_too_large: the recipe returned more than "
                                        f"{MAX_RECU} characters — return counts, not data")
        else:
            recu["result"] = sortie.get("result")
    else:
        recu["error"] = sortie.get("error")
    recu["done"] = bool(recu["ok"]) and recu["stopped"] is None
    if manque:
        recu["missing_tools"] = manque["missing"]
        recu["missing_tools_note"] = (
            f"this recipe can call {manque['missing']}, which this agent is not allowed "
            "to use; this run did not need them up front, and any such call was refused "
            f"({outils_du_travail.CODE}).")
    if not ecrire:
        recu["journal"] = sortie.get("journal") or ""
    return recu
