"""Un appel relayé au journal : les arguments de la CIBLE suivent la règle de la cible.

Un outil en appelle un autre, ou en porte l'appel : la cible est nommée dans les arguments
(`name`, `tool`), et les siens voyagent un niveau plus bas. Deux règles :

- **un relais déclaré** (`RELAIS`) : ce qui porte les arguments de la cible se lit en
  OBJET, même arrivé en texte JSON, et se masque alors comme l'objet. Ce qui ne se lit pas
  (texte illisible ou trop long, liste, relais dans un relais, cible absente) ne laisse que
  sa taille ;
- **un appel reconnu à sa forme**, où qu'il soit dans les arguments (le corps d'une
  recette, le tour enregistré d'un déroulé) : un objet qui nomme un outil à arguments
  secrets et porte ses arguments est masqué selon la déclaration de cet outil.

`tests/test_appels_relayes.py` échoue sur un nouvel outil ou un nouveau module qui relaie
sans être couvert ici.
"""
from __future__ import annotations

import json
import re
from typing import Any, NamedTuple, Optional

from . import journal_reglages, journal_secrets


class Relais(NamedTuple):
    #: L'argument qui nomme la cible.
    cible: str
    #: Les arguments qui portent un appel, ou les arguments de la cible.
    portes: tuple


RELAIS = {
    "oto_call": Relais("name", ("arguments",)),
    # `op=sample` appelle `tool` avec `arguments` ; `recipe` porte `{tool, arguments}`.
    "oto_recipe": Relais("tool", ("arguments", "recipe")),
}

_NOMS = ("name", "tool", "tool_name", "function")
_CHARGES = ("arguments", "input", "args", "params", "parameters")
#: Au-delà, un texte JSON n'est pas lu.
_TEXTE_MAX = 100_000
_PROFONDEUR = 64
_NOM_D_OUTIL = re.compile(r"[A-Za-z0-9_.:-]{1,128}")


def taille_seule(valeur: Any) -> str:
    """Ce qui reste d'une valeur que le journal ne sait pas lire."""
    return f"[not kept: {len(str(valeur))} characters]"


def lire_json(texte: str) -> Any:
    """L'objet ou la liste que porte `texte` ; None s'il est illisible, trop long, ou s'il
    porte autre chose."""
    if len(texte) > _TEXTE_MAX:
        return None
    try:
        lu = json.loads(texte)
    except (ValueError, RecursionError):
        return None
    return lu if isinstance(lu, (dict, list)) else None


def outil_vise(tool: Optional[str], arguments: Any = None) -> Optional[str]:
    """L'outil que l'appel exécute : la cible d'un appel relayé, sinon l'outil lui-même.
    None pour un `oto_call` qui ne nomme pas sa cible."""
    if tool not in RELAIS or not isinstance(arguments, dict):
        return tool
    cible = arguments.get(RELAIS[tool].cible)
    if isinstance(cible, str) and cible:
        return cible
    return None if tool == "oto_call" else tool


def noms_secrets(tool: Optional[str], arguments: Any) -> frozenset:
    """Les arguments à masquer dans un appel : ceux que déclare l'outil, ceux que déclare
    la cible d'un appel relayé, et ceux d'une écriture attribuée."""
    return (journal_secrets.secret_arg_names(tool)
            | journal_secrets.secret_arg_names(outil_vise(tool, arguments))
            | journal_secrets.args_attribues(tool, arguments))


def _nom_lisible(nom: Any) -> bool:
    return isinstance(nom, str) and bool(_NOM_D_OUTIL.fullmatch(nom))


def sans_le_nom_illisible(texte: str, tool: Optional[str], arguments: Any) -> str:
    """`texte`, sans la cible d'un relais quand elle n'a pas la forme d'un nom d'outil : le
    refus d'un outil inconnu la cite."""
    if tool in RELAIS and isinstance(arguments, dict):
        nom = arguments.get(RELAIS[tool].cible)
        if isinstance(nom, str) and nom and not _nom_lisible(nom):
            return texte.replace(nom, taille_seule(nom))
    return texte


def deplier(tool: Optional[str], arguments: Any) -> Any:
    """Les arguments d'un relais déclaré, ce qu'il porte lu en objet ou réduit à sa taille.
    Rend `arguments` tel quel pour tout autre outil."""
    if tool not in RELAIS or not isinstance(arguments, dict):
        return arguments
    relais, out = RELAIS[tool], dict(arguments)
    nom = out.get(relais.cible)
    if nom is not None and not _nom_lisible(nom):
        out[relais.cible], nom = taille_seule(nom), None
    for champ in relais.portes:
        recu = out.get(champ)
        if recu is None:
            continue
        lu = lire_json(recu) if isinstance(recu, str) else recu
        if not isinstance(lu, dict) or (champ == "arguments" and not nom):
            out[champ] = taille_seule(recu)
        elif champ == "arguments" and nom in RELAIS:
            out[champ] = {k: taille_seule(v) if k in RELAIS[nom].portes and v is not None
                          else v for k, v in lu.items()}
        else:
            out[champ] = lu
    return out


def masquer(tool: Optional[str], arguments: dict) -> dict:
    """`arguments` tels que le journal les garde : le relais déplié, puis chaque appel
    reconnu à sa forme masqué selon son outil."""
    arguments = deplier(tool, arguments)
    if tool not in RELAIS:
        return _parcourir(arguments, _PROFONDEUR)
    # Le premier niveau d'un relais est masqué par l'appelant, avec le reste de la ligne.
    return {k: _parcourir(v, _PROFONDEUR) for k, v in arguments.items()}


def sans_secret(outil: Optional[str], charge: Any, reste: int = _PROFONDEUR) -> bool:
    """L'appel de `outil` avec `charge` se lit en entier, et rien n'y est à masquer : ni un
    argument secret de l'outil, ni un réglage, ni un appel porté dedans qui en porte. Le
    doute (texte illisible, cible absente, profondeur) vaut non."""
    if charge is None:
        return True
    lu = _lu_en_entier(charge, _PROFONDEUR)
    if (not isinstance(lu, dict) or not _nom_lisible(outil) or reste <= 0
            or journal_reglages.est_un_reglage(outil)
            or masque_en_profondeur(lu, noms_secrets(outil, lu), _PROFONDEUR) != lu
            or not rien_a_masquer(lu)):
        return False
    if outil not in RELAIS or lu.get("arguments") is None:
        return True
    return sans_secret(lu.get(RELAIS[outil].cible), lu["arguments"], reste - 1)


def rien_a_masquer(valeur: Any) -> bool:
    """Aucun appel reconnu à sa forme dans `valeur` ne porte un secret ni un réglage."""
    lu = _lu_en_entier(valeur, _PROFONDEUR)
    return _parcourir(lu, _PROFONDEUR) == lu


def _lu_en_entier(valeur: Any, reste: int) -> Any:
    """`valeur`, chaque texte JSON lu en objet : le masquage en change la forme, et un écart
    ne doit dire ici qu'un secret."""
    lu = lire_json(valeur) if isinstance(valeur, str) else valeur
    if reste <= 0 or not isinstance(lu, (dict, list)):
        return valeur
    if isinstance(lu, list):
        return [_lu_en_entier(v, reste - 1) for v in lu]
    return {k: _lu_en_entier(v, reste - 1) for k, v in lu.items()}


def _parcourir(valeur: Any, reste: int) -> Any:
    if isinstance(valeur, str):
        return _parcourir_un_texte(valeur, reste)
    if not isinstance(valeur, (dict, list)):
        return valeur
    if reste <= 0:
        return taille_seule(valeur)
    if isinstance(valeur, list):
        return [_parcourir(v, reste - 1) for v in valeur]
    noms = [valeur[c] for c in _NOMS if isinstance(valeur.get(c), str)]
    return {k: (_charge(noms, v, reste) if k in _CHARGES and noms and v is not None
                else _parcourir(v, reste - 1))
            for k, v in valeur.items()}


def _charge(noms: list, charge: Any, reste: int) -> Any:
    lu = lire_json(charge) if isinstance(charge, str) else charge
    for nom in noms:
        if journal_reglages.est_un_reglage(nom):
            return journal_reglages.reduire(lu) if isinstance(lu, dict) else taille_seule(charge)
        caches = (journal_secrets.secret_arg_names(nom)
                  | journal_secrets.args_attribues(nom, lu))
        if caches:
            return (taille_seule(charge) if lu is None
                    else masque_en_profondeur(lu, caches, _PROFONDEUR))
    return _parcourir(charge, reste - 1)


def _parcourir_un_texte(texte: str, reste: int) -> str:
    if not (texte.lstrip().startswith(("{", "["))
            and any(n in texte for n in _NOMS) and any(c in texte for c in _CHARGES)):
        return texte
    lu = lire_json(texte)
    if lu is None:
        cites = journal_secrets.secret_arg_names_by_tool()
        return taille_seule(texte) if any(o in texte for o in cites) else texte
    masque = _parcourir(lu, reste - 1)
    return texte if masque == lu else json.dumps(masque, ensure_ascii=False)


def masque_en_profondeur(valeur: Any, caches, profondeur: int) -> Any:
    """Remplace par une empreinte toute valeur portée par une clé DÉCLARÉE secrète,
    quelle que soit sa profondeur d'imbrication ; au-delà de `profondeur`, un objet ou une
    liste ne laisse que sa taille.

    Une déclaration porte sur un NOM de champ, pas sur une place : `smtp_password` est
    un secret qu'il arrive à la racine des arguments, dans le sous-dictionnaire d'un
    outil composite, ou sous l'enveloppe d'un relais. Ne masquer qu'un niveau faisait
    tenir la déclaration sur le chemin direct et tomber sur le dispatch — c'est-à-dire,
    pour un outil hors du registre servi, sur le seul chemin par lequel il est appelé
    (mesuré le 2026-09-01).
    """
    if isinstance(valeur, str):
        return _masque_dans_un_texte(valeur, caches, profondeur)
    if not isinstance(valeur, (dict, list)):
        return valeur
    if profondeur <= 0:
        return taille_seule(valeur)
    if isinstance(valeur, dict):
        return {k: (journal_secrets.mask(v) if k in caches and v is not None
                    else masque_en_profondeur(v, caches, profondeur - 1))
                for k, v in valeur.items()}
    return [masque_en_profondeur(v, caches, profondeur - 1) for v in valeur]


def _masque_dans_un_texte(texte: str, caches, profondeur: int) -> str:
    """Un objet arrivé en TEXTE JSON se masque comme l'objet. Illisible, il ne laisse que
    sa taille s'il cite un nom déclaré ; tout autre texte est rendu tel quel."""
    if not texte.lstrip().startswith(("{", "[", '"')):
        return texte
    lu = lire_json(texte)
    if lu is None:
        return taille_seule(texte) if any(c in texte for c in caches) else texte
    masque = masque_en_profondeur(lu, caches, profondeur - 1)
    return texte if masque == lu else json.dumps(masque, ensure_ascii=False)
