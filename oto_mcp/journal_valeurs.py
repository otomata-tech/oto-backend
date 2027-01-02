"""Un champ LIBRE au journal des appels : ses noms et ses tailles, jamais ses valeurs.

L'entrée d'une fonction, les paramètres d'une recette, le corps d'un appel à une API
extérieure : c'est l'auteur ou le service distant qui en décide la forme, et rien ne dit au
serveur ce qui y est sensible. Le journal en garde le nom de chaque champ du premier niveau
et ce qu'il portait : `{"siren": "[not kept: 9 characters]", "actif": "[not kept: boolean]"}`.
Un nom qui n'a pas la forme d'un nom devient une empreinte ; un texte illisible ou une liste
ne laisse que sa taille. Le CODE d'une recette ou d'une fonction garde de même le nom et la
taille de chaque fichier.

Un champ se déclare près de son connecteur (`VALEURS_LIBRES` dans `providers/<connecteur>.py`,
réuni par `providers.VALEURS_LIBRES_PAR_OUTIL`), ou ici pour la plateforme ; `recipe.params`
désigne le champ `params` de l'objet `recipe`. La règle vaut en appel direct, relayé ou cité
(`journal_messages`), et ne dépend d'aucun réglage. L'erreur de l'appel reste lisible, chaque
valeur libre qu'elle cite remplacée par une empreinte (`valeurs_secretes`).
"""
from __future__ import annotations

import re
from typing import Any, Iterator, Optional

from . import appels_relayes

DE_LA_PLATEFORME = {
    "oto_function": "input sources",
    "oto_recipe": "params recipe.params recipe.sources",
    "oto_trigger": "recipe.params",
}

#: Le champ qui porte du code : il se réduit, mais ne se cherche pas dans une erreur, qui en
#: cite les mots les plus ordinaires.
_CODE = "sources"
#: Un nom, ou l'empreinte qui en tient déjà lieu.
_NOM = re.compile(r"[^\W\d][\w.-]{0,63}|#[0-9a-f]{12}")
#: Au-delà, un objet est une table de données, dont les clés sont des valeurs.
_NOMS_MAX = 50
_DEJA_REDUIT = re.compile(r"\[not kept: (?:\d+ characters|boolean|number)\]")


def champs(outil: Optional[str]) -> tuple[str, ...]:
    """Les champs libres de `outil`, sous un ancien nom aussi."""
    if not isinstance(outil, str):
        return ()
    from . import deprecations, providers
    nom = deprecations.tool_canonique(outil)
    return (*providers.VALEURS_LIBRES_PAR_OUTIL.get(nom, ()),
            *DE_LA_PLATEFORME.get(nom, "").split())


def reduire(outil: Optional[str], arguments: dict) -> dict:
    """`arguments`, chaque champ libre de `outil` réduit. Idempotent."""
    for champ in champs(outil):
        arguments = _reduire_au_bout(arguments, champ.split("."))
    return arguments


def valeurs(tool: Optional[str], arguments: Any) -> Iterator[Any]:
    """Ce que portent les champs libres d'un appel, code excepté, ceux de la cible d'un
    appel relayé compris."""
    for outil, recus in ((tool, arguments), *_de_la_cible(tool, arguments)):
        for champ in champs(outil):
            *chemin, dernier = champ.split(".")
            if dernier == _CODE:
                continue
            valeur = recus
            for pas in (*chemin, dernier):
                valeur = (_objet(valeur) or {}).get(pas)
            if valeur is not None:
                yield valeur


def _de_la_cible(tool: Optional[str], arguments: Any) -> tuple:
    if tool not in appels_relayes.RELAIS or not isinstance(arguments, dict):
        return ()
    return ((appels_relayes.outil_vise(tool, arguments), arguments.get("arguments")),)


def _objet(valeur: Any) -> Optional[dict]:
    lu = appels_relayes.lire_json(valeur) if isinstance(valeur, str) else valeur
    return lu if isinstance(lu, dict) else None


def _reduire_au_bout(objet: dict, chemin: list[str]) -> dict:
    champ, *suite = chemin
    valeur = objet.get(champ)
    if valeur is None:
        return objet
    if not suite:
        return {**objet, champ: _noms_et_tailles(valeur)}
    lu = _objet(valeur)
    if lu is None:
        return {**objet, champ: _taille(valeur)}
    reduit = _reduire_au_bout(lu, suite)
    return objet if reduit is lu else {**objet, champ: reduit}


def _noms_et_tailles(valeur: Any) -> Any:
    lu = _objet(valeur)
    if lu is None or len(lu) > _NOMS_MAX:
        return _taille(valeur)
    from .journal_secrets import mask
    return {k if isinstance(k, str) and _NOM.fullmatch(k) else mask(k): _taille(v)
            for k, v in lu.items()}


def _taille(valeur: Any) -> Optional[str]:
    if valeur is None:
        return None
    if isinstance(valeur, bool):
        return "[not kept: boolean]"
    if isinstance(valeur, (int, float)):
        return "[not kept: number]"
    if isinstance(valeur, str) and _DEJA_REDUIT.fullmatch(valeur):
        return valeur
    return appels_relayes.taille_seule(valeur)
