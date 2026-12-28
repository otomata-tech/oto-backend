"""Un identifiant posé dans le CHEMIN d'un appel au service FOD.

L'identifiant est vérifié ici, puis échappé : il reste un seul segment.

SIREN, SIRET et code commune ont chacun leur forme. Ailleurs, elle est celle de TOUT ce que
le service rend, pas celle d'un fonds : une décision s'y nomme `JURITEXT000…`, `001-123456` (CEDH), `62023CJ0123(01)` (CELEX) ou par une suite de
lettres et chiffres (Judilibre). Un identifiant bien formé et inconnu part donc comme
avant, et c'est le service qui le dit introuvable.
"""
from __future__ import annotations

import re
from urllib.parse import quote

from ..path_ids import segment as _segment

#: Lettres sans accent, chiffres, `_ . : ( ) -` et des espaces au milieu.
IDENTIFIANT = re.compile(r"[A-Za-z0-9_-](?:[A-Za-z0-9_.:() -]{0,126}[A-Za-z0-9_.:()-])?")
#: Le nom d'une fiche dans l'adresse d'un site : WordPress y laisse des lettres d'autres
#: écritures, telles quelles ou déjà échappées (`%e3%82%aa`) ; un caractère ordinaire n'y est
#: jamais échappé.
NOM_DE_PAGE = re.compile(
    r"(?:[\w-]|%[89A-Fa-f][0-9A-Fa-f])(?:[\w.~-]|%[89A-Fa-f][0-9A-Fa-f]){0,199}")

_SIREN = re.compile(r"[0-9]{9}")
_SIRET = re.compile(r"[0-9]{14}")
#: Corse comprise : `2A004`, `2B033`.
_COMMUNE = re.compile(r"(?:[0-9]{2}|2[AB])[0-9]{3}")


def segment(argument: str, valeur: str, *, source: str,
            forme: re.Pattern = IDENTIFIANT) -> str:
    """`valeur`, sans les espaces qui l'entourent, prête à entrer dans un chemin ; ou un
    refus qui nomme l'`argument` de l'outil et dit d'où vient sa valeur (`source`)."""
    return quote(_segment(argument, valeur.strip(), source=source, form=forme), safe="")


def siren(valeur: str) -> str:
    """Les espaces qui groupent les chiffres (`552 032 534`) sont retirés."""
    return segment("siren", "".join(valeur.split()), source="a 9-digit SIREN", forme=_SIREN)


def siret(valeur: str) -> str:
    """Comme `siren` : `552 032 534 00646`."""
    return segment("siret", "".join(valeur.split()), source="a 14-digit SIRET", forme=_SIRET)


def commune(valeur: str, argument: str = "code_insee") -> str:
    return segment(argument, valeur.upper(), source="a 5-character INSEE commune code",
                   forme=_COMMUNE)
