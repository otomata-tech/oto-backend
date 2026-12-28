"""Ce qui se GARDE d'un refus d'écriture, à côté de ce qui se RÉPOND.

Le message rendu à l'appelant cite la valeur refusée : c'est ce qui lui permet de la
corriger, et elle vient de lui. Le journal d'appels, lui, est conservé et lu par
d'autres : il garde la colonne, ce qui était attendu et le TYPE reçu, jamais la valeur.

Les deux textes naissent au même endroit, là où la faute est jugée : `Faute` est la
phrase servie, et porte sa `trace`. Une phrase sans trace est gardée comme `SANS_DETAIL`
— une nouvelle faute non tracée se tait au lieu de recopier.

Elle porte aussi, quand c'en est une de colonne déclarée, le chemin de la colonne et le code
de la règle (`regle_attendue.py`), pour les autres organisations d'un tableau partagé.
"""
from __future__ import annotations

from typing import Any, Iterable, Optional

#: Ce qui est gardé d'une faute qui ne dit pas ce qu'on peut en garder.
SANS_DETAIL = "refused (message withheld)"


class Faute(str):
    """Une phrase de refus et ce qui s'en garde. Une `trace` qui est elle-même une `Faute`
    donne sa colonne et sa règle."""

    trace: str
    colonne: Optional[str]
    regle: Optional[str]

    def __new__(cls, texte: str, trace: str, *, colonne: Optional[str] = None,
                regle: Optional[str] = None) -> "Faute":
        faute = super().__new__(cls, texte)
        faute.trace = trace
        faute.colonne = colonne or getattr(trace, "colonne", None)
        faute.regle = regle or getattr(trace, "regle", None)
        return faute

    def suivie_de(self, suite: str) -> "Faute":
        """La même faute, sa phrase servie prolongée."""
        return Faute(str(self) + suite, self.trace, colonne=self.colonne, regle=self.regle)


def recu(valeur: Any) -> str:
    """Le type d'une valeur refusée, et rien d'elle."""
    return type(valeur).__name__


def trace_de(faute: str) -> str:
    return getattr(faute, "trace", SANS_DETAIL)


def traces(fautes: Iterable[str]) -> str:
    return "; ".join(dict.fromkeys(trace_de(f) for f in fautes))
