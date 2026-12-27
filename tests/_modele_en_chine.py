"""Un hébergeur admis FICTIF en Chine, le temps d'un banc : tous les modèles routés y passent.

Aucun hébergeur admis n'est en région `cn` : la règle des orgs qui écartent cette région
(`orgs.allow_cn_models`) se prouve sur un hôte inventé, jamais sur le catalogue du jour.
"""
from __future__ import annotations

from oto_mcp import runner_models


def hebergeur_en_chine(monkeypatch) -> None:
    """« Hôte fictif » (Chine) rejoint les hébergeurs qu'OpenRouter peut choisir."""
    monkeypatch.setitem(runner_models.HOTES, "fictif", ("Hôte fictif", "cn"))
    monkeypatch.setattr(runner_models, "HEBERGEURS", (*runner_models.HEBERGEURS, "fictif"))
