"""Le texte d'une erreur porte la marque d'une valeur libre de l'appel, jamais la valeur.

Se remplacent, pour les champs que `journal_valeurs` désigne, à toute profondeur : la valeur
telle quelle, entre guillemets ou échappée (JSON, Python), encodée pour une adresse, en
base64 ; et, pour une forme coupée, son début ou sa fin sur `FRAGMENT` caractères au moins.
Une valeur de moins de `MINIMUM` caractères reste : la remplacer abîmerait le texte.

Le travail est borné : seuls les `TEXTE_MAX` premiers caractères d'un texte s'examinent ; au
delà de `VALEURS_MAX` valeurs, de `VALEURS_TAILLE_MAX` caractères de valeurs ou de huit niveaux
d'imbrication, ou si le masquage échoue, le texte entier est retenu (`RETENU`). Sans valeur à chercher, le texte est
rendu tel quel.
"""
from __future__ import annotations

import base64
import json
import logging
import re
from typing import Any, Optional
from urllib.parse import quote, quote_plus

from . import appels_relayes, journal_secrets, journal_valeurs

MINIMUM = 6
FRAGMENT = 12
TEXTE_MAX = 8192
VALEURS_MAX = 200
VALEURS_TAILLE_MAX = 32768
RETENU = "(message withheld)"
_PROFONDEUR = 8

logger = logging.getLogger("oto_mcp.valeurs_secretes")


class _TropProfond(Exception):
    """Une valeur est rangée plus bas que `_PROFONDEUR` : elle n'a pas été relevée."""


def valeurs(tool: Optional[str], arguments: Any) -> Optional[dict[str, str]]:
    """`{valeur → marque}` des champs libres d'un appel ; None s'il y en a trop, ou de trop
    imbriquées, pour les chercher."""
    trouvees: dict[str, str] = {}
    try:
        for libre in journal_valeurs.valeurs(tool, arguments):
            _relever(libre, _PROFONDEUR, trouvees)
    except _TropProfond:
        return None
    if len(trouvees) > VALEURS_MAX or sum(map(len, trouvees)) > VALEURS_TAILLE_MAX:
        return None
    return trouvees


def _relever(v: Any, reste: int, trouvees: dict) -> None:
    if len(trouvees) > VALEURS_MAX:
        return
    if isinstance(v, str):
        lu = appels_relayes.lire_json(v) if v.lstrip().startswith(("{", "[")) else None
        if lu is not None:
            _relever(lu, reste - 1, trouvees)
    if isinstance(v, (dict, list, tuple)):
        if v and reste <= 0:
            raise _TropProfond
        for sous in (v.values() if isinstance(v, dict) else v):
            _relever(sous, reste - 1, trouvees)
    elif isinstance(v, (str, int, float)) and not isinstance(v, bool):
        entiere = str(v)
        if len(entiere.strip()) >= MINIMUM:
            marque = journal_secrets.mask(v)
            # Une valeur plus longue que le texte examiné s'y cherche par ses deux bouts.
            trouvees[entiere[:TEXTE_MAX]] = marque
            trouvees[entiere[-TEXTE_MAX:]] = marque


def _formes(valeur: str) -> set[str]:
    brut = valeur.encode("utf-8", "replace")
    formes = {valeur, valeur.strip(),
              json.dumps(valeur)[1:-1], json.dumps(valeur, ensure_ascii=False)[1:-1],
              repr(valeur)[1:-1]}
    for adresse in (quote(brut, safe=""), quote(brut), quote_plus(brut)):
        formes.add(adresse)
        formes.add(re.sub(r"%[0-9A-F]{2}", lambda m: m[0].lower(), adresse))
    for encoder in (base64.b64encode, base64.urlsafe_b64encode):
        code = encoder(brut).decode("ascii")
        formes.update({code, code.rstrip("=")})
    return {f for f in formes if len(f) >= MINIMUM}


def _motifs(trouvees: dict[str, str]) -> list[tuple[str, str, str]]:
    """`(forme, forme à l'envers, marque)` de chaque valeur."""
    return [(f, f[::-1], marque)
            for valeur, marque in trouvees.items() for f in _formes(valeur)]


def _par_le_debut(texte: str, forme: str):
    """Les `(début, fin)` où `texte` porte `forme`, entière ou par son début. La recherche
    reprend à la fin de la plage trouvée : son coût suit la longueur du texte."""
    n = len(forme)
    tete = forme[:FRAGMENT]
    i = texte.find(tete)
    while i >= 0:
        lu = len(tete)
        while lu < n and i + lu < len(texte) and texte[i + lu] == forme[lu]:
            lu += 1
        yield i, i + lu
        # Une occurrence peut commencer dans les derniers caractères de la plage.
        pas = lu if n <= FRAGMENT else max(1, lu - FRAGMENT + 1)
        i = texte.find(tete, i + pas)


def _remplacer(texte: str, envers: str, motifs: list) -> str:
    plages = []
    for forme, a_l_envers, marque in motifs:
        plages += [(d, -f, marque) for d, f in _par_le_debut(texte, forme)]
        if len(forme) > FRAGMENT:
            plages += [(len(texte) - f, d - len(texte), marque)
                       for d, f in _par_le_debut(envers, a_l_envers)]
    morceaux, ecrit = [], 0
    for debut, fin_opposee, marque in sorted(plages):
        fin = -fin_opposee
        if fin <= ecrit:
            continue
        if debut >= ecrit:
            morceaux += [texte[ecrit:debut], marque]
        ecrit = fin
    morceaux.append(texte[ecrit:])
    return "".join(morceaux)


def masquer(texte: str, trouvees: Optional[dict[str, str]]) -> str:
    """`texte`, chaque valeur relevée remplacée par sa marque."""
    if trouvees is None:
        return RETENU
    if not trouvees:
        return texte
    try:
        coupe = len(texte) > TEXTE_MAX
        texte = texte[:TEXTE_MAX]
        texte = _remplacer(texte, texte[::-1], _motifs(trouvees))
        # La coupe d'entrée peut laisser un début de valeur trop court pour être reconnu.
        return texte[:1 - FRAGMENT] if coupe else texte
    # noqa: SILENT — dans le doute le texte est retenu, et la ligne le dit
    except Exception as e:  # noqa: BLE001 — un journal ne casse pas l'appel
        logger.warning("texte d'erreur retenu, masquage en échec (%s)", type(e).__name__)
        return RETENU
