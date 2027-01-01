"""Le FILTRE d'un webhook (`runner_triggers.hook_filter`) : quelles livraisons méritent
un run, jugé à la réception, AVANT d'enfiler — sans modèle, sans bac à sable.

Pourquoi. Une source envoie souvent bien plus d'événements qu'un agent n'en traite : un
agent branché sur la fin d'appel d'un outil d'emailing reçoit chaque ligne coupée du
numéroteur parallèle, chaque messagerie, chaque appel non décroché ; sa consigne les écarte
en première étape, mais chacun coûtait un run entier. La source ne sait pas filtrer sur ces
champs (un type d'événement, une campagne, au mieux). Le filtre fait ici ce que la consigne
faisait au prix
d'un modèle.

Forme, volontairement petite (pas un langage d'expression appliqué à une donnée
hostile, cf. `runner_hook._extraire`) :
  - une LISTE de clauses, toutes tenues (ET) ;
  - ou `{"any_of": [[clauses], [clauses], ...]}` : au moins un groupe tenu (OU de ET).
Une clause = `{path, op, value?, if_missing?}` :
  - `path` : un chemin dans le corps reçu (`type`, `data.id`, `$.items.0.x`) ;
  - `op` : eq | ne | in | not_in | gte | lte | prefix | exists ;
  - `value` : la valeur comparée (une liste pour in/not_in, un nombre pour gte/lte,
    un texte pour prefix — comparé sans casse ni espaces de tête) ;
  - `if_missing` : `pass` (défaut) ou `cut`. ⚠️ Par défaut un champ ABSENT laisse
    passer : le filtre ne coupe que sur une valeur PRÉSENTE et contraire. Une source qui
    change la forme de son corps fait donc partir des runs en trop, jamais perdre un
    événement — la consigne de l'agent refiltre derrière.

Une livraison écartée est ENREGISTRÉE (`filtered`, avec le motif : la première clause
qui a coupé), répond 200 à la source (rien à retenter) et n'enfile rien. Elle ne compte
ni comme acceptée (plafond journalier) ni comme refusée (`refused%`).
"""
from __future__ import annotations

import json
from typing import Any, Optional

#: Les opérateurs servis. Rien d'autre n'est accepté à la pose.
OPS = ("eq", "ne", "in", "not_in", "gte", "lte", "prefix", "exists")
#: Bornes de la pose : un filtre se lit d'un coup d'œil, et se juge à chaque livraison.
MAX_CLAUSES = 10
MAX_GROUPES = 5
MAX_VALEURS = 50
MAX_CHEMIN = 200
MAX_TEXTE = 200
_ABSENT = object()


class FiltreInvalide(ValueError):
    """Un filtre refusé à la pose, avec ce qui ne va pas (en clair, pour l'appelant)."""


def _valider_clause(c: Any, ou: str) -> dict:
    if not isinstance(c, dict):
        raise FiltreInvalide(f"{ou} : une clause est un objet {{path, op, value?}}")
    inconnues = set(c) - {"path", "op", "value", "if_missing"}
    if inconnues:
        raise FiltreInvalide(f"{ou} : clés inconnues {sorted(inconnues)}")
    chemin, op = c.get("path"), c.get("op")
    if not isinstance(chemin, str) or not chemin.lstrip("$").strip("."):
        raise FiltreInvalide(f"{ou} : `path` manque (un chemin dans le corps reçu)")
    if len(chemin) > MAX_CHEMIN:
        raise FiltreInvalide(f"{ou} : `path` fait au plus {MAX_CHEMIN} caractères")
    if op not in OPS:
        raise FiltreInvalide(f"{ou} : `op` parmi {', '.join(OPS)}")
    valeur = c.get("value")
    if op in ("in", "not_in"):
        if not isinstance(valeur, list) or not valeur or len(valeur) > MAX_VALEURS:
            raise FiltreInvalide(f"{ou} : `{op}` veut une liste de 1 à {MAX_VALEURS} valeurs")
    elif op in ("gte", "lte"):
        if isinstance(valeur, bool) or not isinstance(valeur, (int, float)):
            raise FiltreInvalide(f"{ou} : `{op}` veut un nombre")
    elif op == "prefix":
        if not isinstance(valeur, str) or not valeur.strip():
            raise FiltreInvalide(f"{ou} : `prefix` veut un texte non vide")
    elif op in ("eq", "ne"):
        if valeur is None or isinstance(valeur, (dict, list)):
            raise FiltreInvalide(f"{ou} : `{op}` veut une valeur simple")
    elif "value" in c:
        raise FiltreInvalide(f"{ou} : `exists` ne prend pas de `value`")
    for v in valeur if isinstance(valeur, list) else [valeur]:
        if isinstance(v, (dict, list)):
            raise FiltreInvalide(f"{ou} : `{op}` compare des valeurs simples")
        if v is not None and len(_texte(v)) > MAX_TEXTE:
            raise FiltreInvalide(f"{ou} : une valeur fait au plus {MAX_TEXTE} caractères")
    si_absent = c.get("if_missing", "pass")
    if si_absent not in ("pass", "cut"):
        raise FiltreInvalide(f"{ou} : `if_missing` vaut `pass` ou `cut`")
    propre = {"path": chemin, "op": op}
    if "value" in c:
        propre["value"] = valeur
    if si_absent != "pass":
        propre["if_missing"] = si_absent
    return propre


def _valider_groupe(g: Any, ou: str) -> list[dict]:
    if not isinstance(g, list) or not g:
        raise FiltreInvalide(f"{ou} : une liste non vide de clauses")
    if len(g) > MAX_CLAUSES:
        raise FiltreInvalide(f"{ou} : au plus {MAX_CLAUSES} clauses")
    return [_valider_clause(c, f"{ou}[{i}]") for i, c in enumerate(g)]


def valider(filtre: Any) -> Optional[Any]:
    """Le filtre normalisé, prêt à stocker ; None = aucun filtre (`[]` ou `{}` le
    retirent). Lève `FiltreInvalide` avec ce qui ne va pas."""
    if filtre in (None, [], {}):
        return None
    if isinstance(filtre, list):
        return _valider_groupe(filtre, "hook_filter")
    if isinstance(filtre, dict) and set(filtre) == {"any_of"}:
        groupes = filtre["any_of"]
        if not isinstance(groupes, list) or not groupes or len(groupes) > MAX_GROUPES:
            raise FiltreInvalide(f"hook_filter.any_of : 1 à {MAX_GROUPES} groupes")
        return {"any_of": [_valider_groupe(g, f"hook_filter.any_of[{i}]")
                           for i, g in enumerate(groupes)]}
    raise FiltreInvalide("hook_filter : une liste de clauses, ou {\"any_of\": [[...], ...]}")


def _valeur(corps: Any, chemin: str) -> Any:
    """La valeur BRUTE au bout de `chemin` (mêmes règles de descente que
    `runner_hook._extraire`), `_ABSENT` si le chemin ne mène nulle part."""
    courant = corps
    for cle in chemin.lstrip("$").strip(".").split("."):
        if not cle:
            continue
        if isinstance(courant, dict) and cle in courant:
            courant = courant[cle]
        elif isinstance(courant, list) and cle.isdigit() and int(cle) < len(courant):
            courant = courant[int(cle)]
        else:
            return _ABSENT
    return _ABSENT if courant is None else courant


def _texte(v: Any) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (dict, list)):
        return json.dumps(v, ensure_ascii=False, sort_keys=True)
    return str(v)


def _nombre(v: Any) -> Optional[float]:
    if isinstance(v, bool):
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _tenue(c: dict, corps: Any) -> bool:
    v = _valeur(corps, c["path"])
    op = c["op"]
    if op == "exists":
        return v is not _ABSENT
    if v is _ABSENT:
        return c.get("if_missing", "pass") == "pass"
    if op == "eq":
        return _texte(v) == _texte(c["value"])
    if op == "ne":
        return _texte(v) != _texte(c["value"])
    if op == "in":
        return _texte(v) in {_texte(x) for x in c["value"]}
    if op == "not_in":
        return _texte(v) not in {_texte(x) for x in c["value"]}
    if op in ("gte", "lte"):
        n = _nombre(v)
        if n is None:
            # Une valeur présente mais pas un nombre : on ne sait pas juger — elle
            # passe, comme un champ absent (le filtre ne coupe que ce qu'il sait).
            return True
        return n >= c["value"] if op == "gte" else n <= c["value"]
    if op == "prefix":
        return _texte(v).strip().lower().startswith(c["value"].strip().lower())
    return True


def _motif(c: dict) -> str:
    return f"{c['path']} {c['op']} {_texte(c.get('value', ''))}".strip()[:200]


def ecartee(filtre: Any, corps: Any) -> Optional[str]:
    """None quand la livraison passe (ou qu'il n'y a pas de filtre) ; sinon le motif :
    la clause qui a coupé, une par groupe pour `any_of` (séparées par ` | `).

    ⚠️ Ne lève jamais : un filtre stocké illisible laisse PASSER (un run de trop vaut
    mieux qu'un événement perdu sans trace)."""
    if not filtre:
        return None
    try:
        groupes = filtre["any_of"] if isinstance(filtre, dict) else [filtre]
        motifs = []
        for g in groupes:
            coupee = next((c for c in g if not _tenue(c, corps)), None)
            if coupee is None:
                return None
            motifs.append(_motif(coupee))
        return " | ".join(motifs)[:500]
    except Exception:  # noqa: SILENT — un filtre illisible laisse passer (docstring)
        return None
