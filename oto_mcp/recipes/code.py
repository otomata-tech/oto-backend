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
borné à `MAX_RECU` caractères (au-delà, l'épreuve le refuse et l'exécution le raccourcit,
`raccourcir`). Ce qu'il peut appeler est jugé par `pont.appeleur_de_recette` :
outils de connecteur déclarés en lecture, `data_rows`, `data_write` dans le tableau
désigné par `op=run` ou ceux de `tables` (jamais en épreuve), et — lot 3 — les écritures chez un tiers de la
écritures chez un tiers que la recette DÉCLARE dans `writes` — tout outil de connecteur,
classé par le verbe de son op (`ecritures.classer_appel`, `effets`), jamais une op qui
détruit ; jamais en épreuve, `limits.max_writes` par exécution (et `limits.max_sends`
pour les envois, s'il est posé) ; un envoi exige `allow_sending: true`. Un seul outil de
plateforme qui écrit, déclaré lui aussi : `data_create_datastore` (`ecritures.CREATION_DE_TABLEAUX`),
propriétaire et projet dans l'org du run (`org_id`), un tableau = une écriture.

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
from . import contrat, moteur, outils_cites, pont
from . import ecritures as ec

KIND = "code"
_CLES = {"kind", "sources", "entrypoint", "params", "limits", "writes", "allow_sending",
         "tables"}
#: Les tableaux qu'une recette-code peut écrire EN PLUS de celui de son exécution
#: (`tables`, 19/12/2026) : une liste fermée, nommée dans le corps versionné — donc
#: relue par qui épingle la version —, jamais « tout tableau que l'exécutant peut
#: écrire ». Au plus tant.
MAX_TABLEAUX = 20
#: Les plafonds de plateforme par exécution (`pont`), refusés à la publication au-dessus.
PLAFOND_ECRITURES = pont.PLAFOND_ECRITURES
PLAFOND_SUPPRESSIONS = pont.PLAFOND_SUPPRESSIONS
#: Le reçu que rend le code : des comptes, pas un canal de données. Au-delà, l'épreuve le
#: refuse (l'auteur l'apprend avant de publier) ; l'exécution, dont les écritures sont
#: déjà faites, le rend RACCOURCI (`raccourcir`) au lieu de passer pour un échec.
MAX_RECU = 4000
#: Ce qu'on garde d'une chaîne d'un reçu raccourci : assez, puis le strict nécessaire.
_CHAINES = (500, 100)
#: Les chemins nommés dans `receipt_truncated`, et la longueur de chacun.
_MAX_CHEMINS = 8
_MAX_CHEMIN = 60
#: Pas de plafond de plateforme sur `max_calls` ni `max_units` : ce sont les bornes de qui
#: écrit la recette (`max_calls` absent = pas de borne). La durée garde le sien, celui du
#: bac à sable ; les écritures et les suppressions ont le leur (ci-dessus).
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
    if isinstance(lim, dict):
        probs += probs_plafonds(c)
    probs += _probs_ecritures(c)
    probs += _probs_tableaux(c)
    if probs:
        raise contrat.RecetteInvalide(probs)
    return c


def probs_plafonds(c: dict) -> list[str]:
    """Les bornes déclarées au-dessus des plafonds de plateforme. Jugé à l'écriture d'une
    version ET à sa publication (une version rangée avant un plafond ne passe pas)."""
    lim = c.get("limits") or {}
    probs = []
    ecritures = lim.get("max_writes")
    if isinstance(ecritures, int) and ecritures > PLAFOND_ECRITURES:
        probs.append(f"`limits.max_writes`: at most {PLAFOND_ECRITURES} per run")
    if "max_deletes" in lim:
        n = lim["max_deletes"]
        if not isinstance(n, int) or isinstance(n, bool) \
                or not 0 <= n <= PLAFOND_SUPPRESSIONS:
            probs.append(f"`limits.max_deletes`: 0 to {PLAFOND_SUPPRESSIONS} per run")
    return probs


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


def _taille(valeur: Any) -> Optional[int]:
    """Les caractères du reçu tels qu'on les lit : « é » en compte un, pas les six de son
    échappement. `None` = trop imbriqué pour être sérialisé."""
    try:
        return len(json.dumps(valeur, ensure_ascii=False))
    except RecursionError:
        return None


def _tient(valeur: Any) -> bool:
    taille = _taille(valeur)
    return taille is not None and taille <= MAX_RECU


class _TropLong(Exception):
    """La copie en cours dépasse déjà la borne : inutile de la finir."""


def _couper(valeur: Any, elements: int, caracteres: int) -> tuple[Any, dict, dict]:
    """Copie où chaque liste garde ses `elements` premiers et chaque chaîne ses
    `caracteres` premiers ; rend aussi ce qui manque, par chemin (`lignes[].tags` : les
    éléments d'une même liste se cumulent). S'arrête (`_TropLong`) dès que la copie ne
    peut plus tenir : le coût suit la borne, pas la taille du reçu."""
    reste = MAX_RECU
    items: dict[str, int] = {}
    chars: dict[str, int] = {}

    def copier(v: Any, chemin: str) -> Any:
        nonlocal reste
        if isinstance(v, str) and len(v) > caracteres:
            chars[chemin] = chars.get(chemin, 0) + len(v) - caracteres
            v = v[:caracteres] + "…"
        reste -= len(v) if isinstance(v, str) else 1
        if reste < 0:
            raise _TropLong
        if isinstance(v, dict):
            copie = {}
            for k, x in v.items():
                reste -= len(k)
                copie[k] = copier(x, f"{chemin}.{k}"[-_MAX_CHEMIN:] if chemin
                                  else k[:_MAX_CHEMIN])
            return copie
        if isinstance(v, list):
            if len(v) > elements:
                items[chemin] = items.get(chemin, 0) + len(v) - elements
            return [copier(x, f"{chemin}[]"[-_MAX_CHEMIN:]) for x in v[:elements]]
        return v

    return copier(valeur, ""), items, chars


def _avis(message: str, **manque: dict) -> dict:
    """`receipt_truncated` : le message, et ce qui manque aux chemins qui ont le plus perdu."""
    avis: dict[str, Any] = {"message": message}
    for nom, par_chemin in manque.items():
        if par_chemin:
            tri = sorted(par_chemin.items(), key=lambda c: -c[1])
            avis[nom] = {c or "(result)": n for c, n in tri[:_MAX_CHEMINS]}
            if len(tri) > _MAX_CHEMINS:
                avis[f"{nom}_more_paths"] = len(tri) - _MAX_CHEMINS
    return avis


def raccourcir(resultat: Any) -> dict:
    """Le reçu trop long d'une EXÉCUTION : `{result?, receipt_truncated}`, à eux deux dans
    `MAX_RECU`. Les listes sont coupées à la plus grande longueur commune qui tient, les
    longues chaînes aussi ; un compte n'est jamais modifié. Si rien ne tient ainsi (un
    objet aux milliers de clés, une imbrication sans fond), restent les valeurs simples du
    premier niveau, sinon aucun `result`. Pure ; ne lève jamais."""
    message = (f"the code ran to its end, but its receipt was over {MAX_RECU} characters: "
               "{} Do not run it again to get the rest: return counts, not data.")

    def essai(elements: int, caracteres: int) -> Optional[dict]:
        try:
            copie, items, chars = _couper(resultat, elements, caracteres)
        except (_TropLong, RecursionError):
            return None
        rendu = {"result": copie, "receipt_truncated": _avis(
            message.format("lists and long texts were cut (what is missing, by path)."),
            omitted_items=items, omitted_characters=chars)}
        return rendu if _tient(rendu) else None

    for caracteres in _CHAINES:
        garde = essai(0, caracteres)
        if garde is None:
            continue
        # Dichotomie : `bas` tient toujours, `haut` jamais (un élément, sa virgule et son
        # espace font au moins trois caractères).
        bas, haut = 0, MAX_RECU // 3 + 1
        while haut - bas > 1:
            milieu = (bas + haut) // 2
            candidat = essai(milieu, caracteres)
            if candidat is None:
                haut = milieu
            else:
                bas, garde = milieu, candidat
        return garde
    if isinstance(resultat, dict):
        simples = {k: v for k, v in resultat.items() if not isinstance(v, (dict, list))}
        avis = _avis(message.format("only its top-level plain values are kept."))
        avis["omitted_fields"] = len(resultat) - len(simples)
        rendu = {"result": simples, "receipt_truncated": avis}
        if simples and _tient(rendu):
            return rendu
    return {"receipt_truncated": _avis(message.format("it could not be shortened and is "
                                                      "not returned."))}


async def executer(corps: dict, params: dict, *, fastmcp, sub: Optional[str],
                   datastore: Any = None, ecrire: bool,
                   org_id: Optional[int] = None, lanceur: Optional[str] = None) -> dict:
    """Joue une recette-code VALIDÉE. `ecrire=False` = l'épreuve : aucune écriture,
    `data_write` et les écritures chez un tiers refusés. Rend le reçu `{ok, result |
    error, calls, units, refused, stopped, writes, done}` (+ `journal` en épreuve, où
    seule la plateforme lit) ; `writes` compte les écritures chez un tiers TENTÉES, par
    nom déclaré. Un reçu trop long est refusé en épreuve (`receipt_too_large`) ; en
    exécution il est raccourci et `receipt_truncated` dit ce qui manque (`raccourcir`).
    `lanceur` : l'exécutant quand la recette lui appartient (`appeleur_de_recette`)."""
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
    # Un tableau de `tables` hors de l'org du run arrête tout AVANT le départ (le pont le
    # rejuge à chaque appel). Celui que le lanceur nomme (`datastore`) n'est pas concerné.
    declares = [t for t in corps.get("tables") or () if str(t) != str(datastore)]
    dehors = await run_in_threadpool(pont.tableaux_hors_de_l_org, declares, org_id) \
        if declares else []
    if dehors:
        raise moteur.RecetteRefusee(pont.CODE_TABLEAU_HORS_ORG,
                                    pont.message_tableaux_hors_de_l_org(dehors, org_id))
    ecritures = pont.compteur_neuf()
    sortie = await pont_bac.executer_avec_pont(
        sources=corps["sources"], entrypoint=corps["entrypoint"], entree=params, sub=sub, org_id=org_id,
        appeler=pont.appeleur_de_recette(
            fastmcp, sub, datastore=datastore, ecrire=ecrire,
            ecritures=frozenset(corps.get("writes") or ()),
            tableaux=frozenset(str(int(t)) for t in corps.get("tables") or ()),
            max_ecritures=lim.get("max_writes", 0), max_envois=lim.get("max_sends"),
            compteur=ecritures, org_id=org_id,
            max_suppressions=lim.get("max_deletes"), lanceur=lanceur),
        budget=pont_bac.Budget(appels=lim.get("max_calls"), unites=float(lim["max_units"]),
                               delai_s=float(lim["max_seconds"])))
    recu = {k: sortie.get(k) for k in ("ok", "calls", "units", "refused", "stopped")}
    # Les écritures chez un tiers, tentées (un délai dépassé a pu écrire) : le reçu les
    # compte par nom déclaré, et dit si leur plafond a arrêté le code.
    recu["writes"] = ecritures["writes"]
    recu["stopped"] = recu["stopped"] or ecritures["stopped"]
    if sortie.get("ok"):
        if _tient(sortie.get("result")):
            recu["result"] = sortie.get("result")
        elif ecrire:
            # Le code est allé au bout et ses écritures sont faites : un `ok: false` ferait
            # relancer la recette pour rien.
            recu.update(raccourcir(sortie.get("result")))
        else:
            recu.update(ok=False, error=f"receipt_too_large: the recipe returned more than "
                                        f"{MAX_RECU} characters — return counts, not data")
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
