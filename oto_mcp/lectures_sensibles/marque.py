"""La MARQUE « lecture sensible » d'un outil : sa déclaration, et le registre qui les tient.

Un outil marqué rend le contenu d'un dossier sensible (un dossier patient). Sa déclaration
dit, sans rien exécuter, comment journaliser un appel :

- `nature(args)` : ce qui est lu (`visit`, `prescription`, `consent`…), lu dans les
  ARGUMENTS ;
- `servis(args, charge)` : UNE entrée `Servi` par patient servi, lue dans la RÉPONSE
  (`charge` = le résultat de l'outil, déballé : un objet ou une liste) — une liste de N
  patients rend N entrées, une liste vide n'en rend aucune ;
- `patient_exige` : le nom de l'argument qui DÉSIGNE le patient quand la réponse ne le
  porte pas. L'appel sans cet argument est refusé AVANT l'appel au connecteur
  (`sensitive_read_patient_required`), et un `Servi` sans patient le prend de lui ;
- `args_empreintes` : les arguments qui ne passent jamais en clair au journal d'appels
  (`tool_calls`) — une recherche par nom (`search`), par exemple. Ils y partent en
  empreinte (`journal_secrets.secret_arg_names`).

Toute lecture marquée est RÉSERVÉE : servie à un MEMBRE de l'org de
l'appel, appelant directement, et rien de ce qu'elle sert n'est gardé (agent intégré,
fil des runs, écriture dans un tableau).

Les références (`patient`, `dossier`) sont OPAQUES : un identifiant de l'outil de l'org,
jamais un nom, une adresse ni un texte. Rien ici ne peut le vérifier : c'est la règle
d'écriture d'une déclaration, relue avec elle.

Le registre est VIDE sur cette instance tant qu'aucun outil n'est marqué : le mécanisme
existe, aucun outil servi ne change de comportement. Ce module reste PUR (aucun import
d'oto_mcp) : le journal d'appels, l'agent intégré et le masquage des arguments le lisent.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Iterable, Optional

#: Longueur maximale d'une référence opaque : un identifiant, pas un texte.
REF_MAX = 128


@dataclass(frozen=True)
class Servi:
    """Un patient servi par l'appel, et le dossier lu pour lui (référence opaque, ou None
    quand l'outil sert le patient sans dossier distinct)."""
    patient: Optional[str]
    dossier: Optional[str] = None


@dataclass(frozen=True)
class LectureSensible:
    """La déclaration d'un outil marqué (voir le docstring du module)."""
    outil: str
    connecteur: str
    nature: Callable[[dict], str]
    servis: Callable[[dict, Any], Iterable[Servi]]
    patient_exige: Optional[str] = None
    args_empreintes: frozenset = field(default_factory=frozenset)


_MARQUES: dict[str, LectureSensible] = {}


class DeclarationInvalide(ValueError):
    """Une déclaration refusée au moment où elle se pose (jamais à l'appel)."""


def declarer(m: LectureSensible) -> LectureSensible:
    """Pose la marque de `m.outil`. Un outil ne se déclare qu'une fois : deux
    déclarations diraient deux façons de journaliser le même appel."""
    if not m.outil or not m.connecteur:
        raise DeclarationInvalide("une lecture sensible nomme son outil et son connecteur")
    if not callable(m.nature) or not callable(m.servis):
        raise DeclarationInvalide(f"`{m.outil}` : `nature` et `servis` sont des fonctions")
    if m.outil in _MARQUES:
        raise DeclarationInvalide(f"`{m.outil}` est déjà marqué lecture sensible")
    _MARQUES[m.outil] = m
    return m


def retirer(outil: str) -> None:
    """Retire une marque — pour les tests, qui posent les leurs et les reprennent."""
    _MARQUES.pop(outil, None)


def marque_de(outil: Optional[str]) -> Optional[LectureSensible]:
    """La déclaration de `outil` (nom CANONIQUE), ou None."""
    return _MARQUES.get(outil) if outil else None


def est_marque(outil: Optional[str]) -> bool:
    return marque_de(outil) is not None


def est_reservee(outil: Optional[str]) -> bool:
    """Une lecture réservée — toute lecture marquée l'est : ce que ni l'agent intégré, ni
    le fil des runs, ni une écriture dans un tableau ne reçoivent."""
    return est_marque(outil)


def outils_marques() -> frozenset:
    return frozenset(_MARQUES)


def args_empreintes(outil: Optional[str]) -> frozenset:
    """Les arguments de `outil` à ne jamais journaliser en clair (vide hors marque)."""
    m = marque_de(outil)
    return frozenset(m.args_empreintes) if m else frozenset()
