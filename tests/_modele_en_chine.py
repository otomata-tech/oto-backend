"""Un modèle du catalogue avec un secours FICTIF en Chine, le temps d'un banc.

Aucun hôte épinglé n'est en région `cn` : la règle des orgs qui écartent cette région
(`orgs.allow_cn_models`) se prouve sur un hôte inventé, jamais sur le catalogue du jour.
"""
from __future__ import annotations

from oto_mcp import runner_models


def modele_en_chine(monkeypatch, model: str) -> None:
    """`model` tourne d'abord sur DeepInfra (US), puis sur « Hôte fictif » (Chine) — dans
    le catalogue servi comme dans la lecture par id."""
    modifie = runner_models._PAR_ID[model]._replace(providers=("deepinfra/fp8", "fictif/fp8"))
    monkeypatch.setitem(runner_models.HOTES, "fictif", ("Hôte fictif", "cn"))
    monkeypatch.setitem(runner_models._PAR_ID, model, modifie)
    monkeypatch.setattr(runner_models, "MODELES", tuple(
        modifie if m.id == model else m for m in runner_models.MODELES))
