"""Quelle colonne d'un tableau partagé a bloqué l'écriture d'une autre organisation.

Le message d'un refus ne va qu'à l'organisation qui a fait le geste. Les autres lisent la
colonne et la règle attendue : le journal garde le CHEMIN de la colonne et un CODE
(`releve`), et la phrase se construit à la lecture depuis le schéma du tableau (`phrase`).
Le chemin gardé ne sert qu'à retrouver une colonne déclarée : ni lui, ni une valeur, ni le
texte du refus n'est servi. Une colonne que le schéma ne déclare pas, une règle qu'elle ne
porte pas (ou plus) ne donnent rien.
"""
from __future__ import annotations

import json
import re
from typing import Any, Callable, Iterable, Optional

from .declaration import COMPOSITE_TYPES, SCALAR_TYPES, _fields, max_length_of, pattern_of

#: Les règles dont le journal garde le code.
TYPE, REQUIS, CHOIX, TRANSITION = "type", "required", "choice", "transition"
LONGUEUR, NOMBRE, MOTIF, COUCHES = "max_length", "max_items", "pattern", "layers"

#: Ce qu'une entrée d'activité nomme de colonnes, et la longueur d'un nom servi.
MAX_COLONNES, MAX_NOM = 5, 80


def _type(f: dict) -> str:
    # Un élément de liste qui déclare des sous-champs est un objet, sans avoir à le dire.
    attendu = f.get("type") or ("object" if isinstance(f.get("fields"), list) else None)
    return f"type attendu : {attendu}" if attendu in SCALAR_TYPES + COMPOSITE_TYPES else ""


def _nombre(f: dict) -> str:
    n = f.get("max_items")
    return f"{n} éléments au plus" if type(n) is int and n > 0 else ""


#: Ce que la déclaration d'une colonne dit de chacune ("" : elle ne la porte pas).
_REGLES: dict[str, Callable[[dict], str]] = {
    TYPE: _type,
    REQUIS: lambda f: "obligatoire" if f.get("required") or f.get("required_when") else "",
    CHOIX: lambda f: ("une des valeurs déclarées"
                      if f.get("options") or isinstance(f.get("lifecycle"), dict) else ""),
    TRANSITION: lambda f: ("changement d'état non déclaré"
                           if isinstance(f.get("lifecycle"), dict) else ""),
    LONGUEUR: lambda f: f"{max_length_of(f)} caractères au plus" if max_length_of(f) else "",
    NOMBRE: _nombre,
    MOTIF: lambda f: "motif déclaré" if pattern_of(f) else "",
    COUCHES: lambda f: "valeur et sa provenance ensemble" if f.get("required_layers") else "",
}


def releve(fautes: Iterable[str]) -> list[dict[str, str]]:
    """Ce que le journal garde des fautes qui portent sur une colonne : son chemin, sans le
    rang des éléments de liste, et le code de la règle."""
    vus = dict.fromkeys((re.sub(r"\[\d+\]", "[]", f.colonne), f.regle) for f in fautes
                        if getattr(f, "colonne", None) and getattr(f, "regle", None) in _REGLES)
    return [{"column": c, "rule": r} for c, r in list(vus)[:MAX_COLONNES]]


def _declarees(champs: list, prefixe: str = "") -> dict[str, dict]:
    """Chemin → déclaration, sous-champs (`adresse.ville`) et éléments (`contacts[]`,
    `contacts[].email`) compris."""
    out: dict[str, dict] = {}
    for f in champs:
        if not isinstance(f, dict) or not isinstance(f.get("key"), str) or not f["key"]:
            continue
        chemin = f"{prefixe}{f['key']}"
        while isinstance(f, dict):
            out[chemin] = f
            if isinstance(f.get("fields"), list):
                out.update(_declarees(f["fields"], f"{chemin}."))
            f, chemin = f.get("of"), f"{chemin}[]"
    return out


def phrase(schema: Optional[dict], garde: Any) -> Optional[str]:
    """`"montant" (type attendu : number)` pour chaque colonne du relevé `garde` que `schema`
    déclare encore, avec la règle ; None quand il n'en reste aucune."""
    if not isinstance(garde, list):
        return None
    declarees = _declarees(_fields(schema))
    dites = []
    for g in garde[:MAX_COLONNES]:
        if not isinstance(g, dict):
            continue
        nom = next((c for c in declarees if c == g.get("column")), None)
        regle = _REGLES.get(str(g.get("rule")))
        if nom is None or regle is None or len(nom) > MAX_NOM or not nom.isprintable():
            continue
        if attendue := regle(declarees[nom]):
            dites.append(f"{json.dumps(nom, ensure_ascii=False)} ({attendue})")
    return " ; ".join(dites) or None
