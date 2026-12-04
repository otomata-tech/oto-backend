"""La famille `self_hosted` : un modèle ouvert servi par le GPU de l'instance.

Famille PRIVÉE : absente du catalogue d'une org tant qu'aucun worker de la famille ne
la sert (un worker GPU se limite à quelques orgs, `OTO_RUNNER_ORGS`), et jamais
proposée par défaut à une org que d'autres familles servent déjà.
"""
from __future__ import annotations

from oto_mcp import runner_models as rm

ID = "thinkingmachines/inkling-2-mini:self-hosted"


def _ids(cat):
    return [m["id"] for m in cat]


def test_le_modele_est_au_catalogue_et_porte_sa_famille():
    assert rm.famille(ID) == "self_hosted"
    assert "self_hosted" in rm.FAMILLES
    assert "self_hosted" in rm.FAMILLES_PRIVEES


def test_absent_du_catalogue_d_une_org_que_la_famille_ne_sert_pas():
    cat = rm.catalogue({"anthropic", "openrouter"})
    assert ID not in _ids(cat)
    # les familles ordinaires non servies restent listées (« non servies »)
    assert any(m["family"] == "mistral" and not m["served"] for m in cat)


def test_present_et_servi_dans_l_org_que_le_worker_sert():
    cat = rm.catalogue({"anthropic", "self_hosted"})
    m = next(m for m in cat if m["id"] == ID)
    assert m["served"] is True


def test_jamais_le_defaut_quand_une_famille_d_avant_est_servie():
    cat = rm.catalogue({"anthropic", "self_hosted"})
    defaut = next(m["id"] for m in cat if m["default"])
    assert rm.famille(defaut) == "anthropic"


def test_hebergement_dit_ue_et_le_fabricant():
    h = rm.hebergement(ID)
    assert h["region"] == "eu"
    assert h["hosts"] == [{"name": "GPU de l'instance", "region": "eu", "role": "only"}]
    assert h["maker"] == {"name": "Thinking Machines Lab", "country": "US"}
    assert h["router"] is None


def test_charge_du_travail_porte_famille_et_plafond():
    c = rm.charge(ID)
    assert c["model"] == ID and c["model_family"] == "self_hosted"
    assert rm._PAR_ID[ID].max_output_tokens == 8192
    assert rm._PAR_ID[ID].effort == "none"   # sans lui, le serveur raisonne au niveau 0,9
