"""L'effort de raisonnement DÉCLARÉ par un agent (déclencheur) ou un passage (flotte).

Il l'emporte sur celui du catalogue quand le modèle l'admet ; il se refuse à l'écriture
(`invalid_effort`) en nommant les valeurs admises ; un effort devenu inadmissible (le
modèle a changé) ne part pas avec le travail : le catalogue reprend.
"""
from __future__ import annotations

import pytest

from oto_mcp import runner_models as rm


def test_efforts_admis_par_famille_et_par_modele():
    assert rm.efforts_admis("claude-sonnet-5-5") == ("low", "medium", "high", "xhigh", "max")
    assert "none" in rm.efforts_admis("deepseek/deepseek-v4-pro")
    assert rm.efforts_admis("mistral-medium-2604") == ("none", "high")
    assert rm.efforts_admis("claude-haiku-4-5") == ()          # refuse tout effort
    assert rm.efforts_admis("mistral-large-2512") == ()         # aucun effort réglable
    assert rm.efforts_admis("sub:sonnet") == ()                 # abonnement : le CLI décide
    assert rm.efforts_admis("modele-inconnu") == ()


def test_l_effort_de_l_agent_l_emporte_sur_le_catalogue():
    assert rm.charge("claude-sonnet-5-5", "high")["effort"] == "high"
    assert rm.charge("mistral-medium-2604", "none")["effort"] == "none"   # catalogue : high


def test_sans_effort_declare_le_catalogue_reste():
    assert rm.charge("mistral-medium-2604")["effort"] == "high"
    assert "effort" not in rm.charge("claude-sonnet-5-5")


def test_un_effort_inadmissible_ne_part_pas():
    # Haiku 4.5 refuse tout effort : il garde `none` du catalogue, jamais `high`.
    assert rm.charge("claude-haiku-4-5", "high")["effort"] == "none"
    assert "effort" not in rm.charge("claude-sonnet-5-5", "none")      # none : pas chez Claude


def test_un_effort_de_raisonnement_emporte_un_plafond_hors_anthropic():
    c = rm.charge("deepseek/deepseek-v4-pro", "high")
    assert c["effort"] == "high" and c["max_output_tokens"] >= 8000
    assert "max_output_tokens" not in rm.charge("claude-sonnet-5-5", "high")


@pytest.mark.parametrize("effort,model", [(None, "claude-sonnet-5-5"), ("", "claude-sonnet-5-5"),
                                          ("max", "claude-sonnet-5-5"), ("high", None)])
def test_valider_effort_accepte(effort, model):
    assert rm.valider_effort(effort, model) == effort


@pytest.mark.parametrize("effort,model,motif", [
    ("none", "claude-sonnet-5-5", "low, medium"),
    ("high", "claude-haiku-4-5", "n'accepte pas"),
    ("beaucoup", None, "non admis"),
])
def test_valider_effort_refuse_en_nommant(effort, model, motif):
    with pytest.raises(ValueError, match=motif):
        rm.valider_effort(effort, model)

