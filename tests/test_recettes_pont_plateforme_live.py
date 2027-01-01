"""Les lectures de PLATEFORME d'une recette-code (`pont.PLATEFORME_EN_LECTURE`,
19/12/2026) : une liste fermée de lentilles, op par op, jouées comme tout appel du pont
(`meta.executer_cible`) sous l'identité de l'exécutant — la garde de l'outil décide, le
pont n'élève rien. Un membre qui n'est pas opérateur ne lit pas `oto_admin_monitoring`
par une recette plus qu'en direct."""
from __future__ import annotations

import asyncio

import pytest

SUB = "sub-recettes-plateforme"


@pytest.fixture
def serveur(live, monkeypatch):
    from fastmcp import FastMCP

    from oto_mcp import access, db
    from oto_mcp.auth import hooks
    db.upsert_user(SUB, email=f"{SUB}@acme.test", name=SUB)
    monkeypatch.setattr(access, "current_user_sub_or_raise", lambda: SUB)
    monkeypatch.setattr(hooks, "current_user_sub_from_token", lambda: SUB)
    appels: list[str] = []
    m = FastMCP("t-recettes-plateforme")

    @m.tool()
    def oto_trigger(op: str, trigger_id: int | None = None) -> dict:
        appels.append(f"oto_trigger:{op}")
        return {"triggers": []}

    @m.tool()
    def oto_project(op: str) -> dict:
        appels.append(f"oto_project:{op}")
        return {}
    return m, appels


def _appeler(m, outil, arguments):
    from oto_mcp.recipes import pont
    return asyncio.run(pont.appeleur_de_recette(
        m, SUB, datastore=None, ecrire=True, org_id=1)(outil, arguments))


def test_une_op_qui_lit_passe_par_l_appel_ordinaire(serveur):
    m, appels = serveur
    r = _appeler(m, "oto_trigger", {"op": "list"})
    assert r["ok"], r
    assert appels == ["oto_trigger:list"]


@pytest.mark.parametrize("op", ["update", "run_now", "delete", None])
def test_une_op_de_plateforme_qui_ecrit_n_appelle_rien(serveur, op):
    m, appels = serveur
    r = _appeler(m, "oto_trigger", {"op": op} if op else {})
    assert r["ok"] is False and r["code"] == "write_op_not_allowed"
    assert appels == []


def test_un_outil_de_plateforme_hors_liste_reste_refuse(serveur):
    m, appels = serveur
    r = _appeler(m, "oto_project", {"op": "list"})
    assert r["ok"] is False and appels == []


@pytest.mark.parametrize("outil", ["oto_admin_monitoring", "oto_admin_model_spend"])
def test_aucun_outil_d_admin_meme_pour_un_operateur(serveur, monkeypatch, outil):
    """Un `oto_admin_*` reste hors de la liste : un opérateur qui lance une recette
    écrite par un autre ne lui prête pas son rôle plateforme. Refusé AVANT la garde de
    l'outil — l'exécutant est opérateur ici."""
    from _mcp_app import static_mcp

    from oto_mcp import access
    from oto_mcp.capabilities import _mcp_adapter
    monkeypatch.setattr(_mcp_adapter, "current_user_sub_from_token", lambda: SUB)
    monkeypatch.setattr(access, "is_platform_operator", lambda sub: True)
    r = _appeler(static_mcp(), outil, {"op": "summary"})
    assert r["ok"] is False and r["code"] == "tool_not_allowed"


@pytest.mark.parametrize("op", ["calls", "call", "run", "export", "signals", "ajoutee_demain", None])
def test_une_op_de_supervision_hors_liste_n_appelle_rien(serveur, op):
    m, appels = serveur

    @m.tool()
    def oto_org_monitoring(op: str, org_id: int = 1) -> dict:
        appels.append(f"oto_org_monitoring:{op}")
        return {}
    r = _appeler(m, "oto_org_monitoring", {"op": op} if op else {})
    assert r["ok"] is False and r["code"] == "write_op_not_allowed"
    assert appels == []
    assert _appeler(m, "oto_org_monitoring", {"op": "summary"})["ok"]


def test_les_ops_ouvertes_existent_sur_l_outil():
    from typing import get_args

    from oto_mcp.capabilities.org_monitoring import OrgMonitoringInput
    from oto_mcp.recipes import pont
    connues = set(get_args(OrgMonitoringInput.model_fields["op"].annotation))
    assert pont.PLATEFORME_EN_LECTURE["oto_org_monitoring"] <= connues


def test_ni_corps_de_livraison_ni_instruction_d_agent(live, serveur):
    from fastmcp import FastMCP
    m = FastMCP("t-recettes-suivi")
    appels: list = []
    agent = {"id": 1, "label": "veille", "input": "la consigne",
             "hook_url": "https://mcp.example.test/api/hooks/h_abc"}

    @m.tool()
    def oto_trigger(op: str, with_input: bool | None = None) -> dict:
        appels.append(op)
        return {"triggers": [agent]} if op == "list" else {"trigger": agent}
    refus = _appeler(m, "oto_trigger", {"op": "deliveries", "with_input": True})
    assert refus["code"] == "argument_not_allowed" and appels == []
    sans = {"id": 1, "label": "veille"}
    assert _appeler(m, "oto_trigger", {"op": "get"})["result"] == {"trigger": sans}
    assert _appeler(m, "oto_trigger", {"op": "list"})["result"] == {"triggers": [sans]}
