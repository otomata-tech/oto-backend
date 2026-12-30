"""Une adresse dans un texte, réduite à son hôte : pour les rapports techniques
(`sentry_setup`) et l'erreur d'une ligne du journal (`db/usage`)."""
from __future__ import annotations

import functools
import os
import re

from . import config

# Une adresse va jusqu'au premier blanc : apostrophe, guillemet, chevron et parenthèse peuvent
# en faire partie. Le schéma ne démarre qu'en tête d'une suite de ses caractères (coût linéaire).
_ADRESSE = re.compile(r"(?<![a-z0-9+.-])[a-z0-9+.-]+://\S+", re.IGNORECASE)

# Les bibliothèques HTTP écrivent aussi une adresse sans son schéma, après une formule fixe :
# un chemin nu (urllib3), un `repr` (requests, urllib, http.client ; sans sa fin si le texte
# est coupé) ou une fin de ligne (httpx).
_APRES_URL = re.compile(r"(?<=with url: )(?![a-z0-9+.-]+://)\S+", re.IGNORECASE)
_APRES_REPR = re.compile(
    r"(Invalid URL |unknown url type: |URL can't contain control characters\. )"
    r"(?:'(?:[^'\\]|\\.)*|\"(?:[^\"\\]|\\.)*)['\"\\]?", re.DOTALL)
_REDIRECTION = re.compile(r"(?<=Redirect location: )[^\n]+")
_REPRISE = re.compile(r"(?<=after connection broken by )[^\n]+")
RETIREE = "[redacted]"

_FIN_D_HOTE = r"\s/\\?#@:'\"<>()\[\],;="


@functools.lru_cache(maxsize=4)
def _motif_de_partage(domaines: tuple[str, ...]) -> re.Pattern:
    # Ancré au début de l'hôte : coût linéaire.
    return re.compile(rf"(?<![^{_FIN_D_HOTE}])[^{_FIN_D_HOTE}]+"
                      rf"(?=\.(?:mcp|share)\.(?:{'|'.join(map(re.escape, domaines))})"
                      r"(?![\w-]|\.\w))", re.IGNORECASE)


def sans_partage(texte: str, *, anciens: bool = True) -> str:
    """`texte`, l'adresse d'un partage réduite à son domaine : `[redacted].share.<D>`,
    `[redacted].mcp.<D>`. `<D>` est le domaine des projets publiés, celui que lit
    `config.project_domain`, ou l'un des anciens (`config.anciens_domaines_de_projet`) ;
    sans aucun, l'instance n'a pas de partage. Les anciens ne servent qu'aux rapports
    techniques. À appliquer en dernier : le résultat n'est plus une adresse lisible par
    `urlsplit`."""
    domaines = config.anciens_domaines_de_projet() if anciens else ()
    if os.environ.get("OTO_PROJECT_DOMAIN", "").strip():
        domaines = (config.project_domain(), *domaines)
    return _motif_de_partage(domaines).sub(RETIREE, texte) if domaines else texte


def hote_seul(texte: str) -> str:
    """`texte`, chaque adresse réduite à son schéma et son hôte ; sans schéma, retirée."""
    from urllib.parse import urlsplit

    def reduire(m):
        try:
            parts = urlsplit(m[0])
            return f"{parts.scheme}://{parts.netloc.rpartition('@')[2]}"
        except ValueError:
            return RETIREE
    texte = _APRES_REPR.sub(rf"\1{RETIREE}", texte)
    texte = _ADRESSE.sub(reduire, texte)
    texte = _APRES_URL.sub(RETIREE, texte)
    texte = _REDIRECTION.sub(RETIREE, texte)
    texte = _REPRISE.sub(lambda m: f"{m[0].rpartition(': ')[0]}: {RETIREE}", texte)
    return texte
