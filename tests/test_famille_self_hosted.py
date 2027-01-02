"""La famille `self_hosted` : un modèle ouvert servi par le GPU de l'instance.

Famille PRIVÉE : absente du catalogue d'une org tant qu'aucun worker de la famille ne
la sert (un worker GPU se limite à quelques orgs, `OTO_RUNNER_ORGS`), et jamais
proposée par défaut à une org que d'autres familles servent déjà.
"""
from __future__ import annotations

import pytest

from oto_mcp import runner_models as rm
from oto_mcp.capabilities import _modele
from oto_mcp.capabilities import runner_jobs as RJ
from oto_mcp.capabilities._types import AuthzDenied, ResolvedCtx
from oto_mcp.capabilities.orgs import models as om
from oto_mcp.db import runner_jobs as RJdb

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


def test_le_lieu_depend_de_l_installation_et_le_fabricant_reste_dit():
    assert rm.hebergement(ID) is None
    assert rm.lieu_de_traitement(ID) == {
        "status": "installation_dependent", "note": "Depends on the installation.",
        "maker": {"name": "Thinking Machines Lab", "country": "US"}}


def test_charge_du_travail_porte_famille_et_plafond():
    c = rm.charge(ID)
    assert c["model"] == ID and c["model_family"] == "self_hosted"
    assert rm._PAR_ID[ID].max_output_tokens == 8192
    assert rm._PAR_ID[ID].effort == "none"   # sans lui, le serveur raisonne au niveau 0,9


def test_libelles_neutres():
    """Les autres hôtes sont des noms propres : celui-ci ne porte pas une phrase
    française dans la sortie d'API."""
    assert rm._PAR_ID[ID].label == "Inkling 2 Mini (self-hosted)"
    assert rm.HOTES["self_hosted"][0] == "Self-hosted"


# ── l'id privé n'apparaît dans AUCUN refus servi à toutes les orgs ────────────

def test_les_ids_publics_excluent_les_familles_privees():
    assert ID not in rm.IDS_PUBLICS
    assert all(rm.famille(i) not in rm.FAMILLES_PRIVEES for i in rm.IDS_PUBLICS)
    assert set(rm.IDS_PUBLICS) | {ID} == {m.id for m in rm.MODELES}


def test_invalid_model_ne_nomme_pas_l_id_prive():
    with pytest.raises(AuthzDenied) as e:
        _modele.famille_declaree("gpt-9")
    assert e.value.code == "invalid_model"
    assert "claude-sonnet-5-6" in e.value.message and ID not in e.value.message


def test_model_required_ne_nomme_pas_l_id_prive():
    with pytest.raises(AuthzDenied) as e:
        _modele.exige_un_modele(None)
    assert e.value.code == "model_required"
    assert "claude-sonnet-5-6" in e.value.message and ID not in e.value.message


def test_unknown_model_ne_nomme_pas_l_id_prive():
    with pytest.raises(AuthzDenied) as e:
        om.basculer(1, "gpt-9", False, "admin")
    assert e.value.code == "unknown_model"
    assert "claude-sonnet-5-6" in e.value.message and ID not in e.value.message


# ── la réserve tient côté serveur, pas sur la seule variable du worker ────────

def _claim(**kw):
    # Une org nommée, comme `test_worker_cles_clients` : le refus vaut pour tout porteur.
    return RJ._jobs(ResolvedCtx(sub="worker:banc", org_id=42),
                    RJ.JobsInput(op="claim", **kw))


def test_un_claim_de_famille_privee_sans_org_ids_est_refuse_nommement(monkeypatch):
    """Sans `org_ids`, la présence se lirait nue et toutes les orgs verraient le modèle
    servi. Refus avant toute lecture ou écriture de la file."""
    monkeypatch.setattr(RJ.db, "claim_next_job",
                        lambda *a, **k: pytest.fail("file lue"))
    with pytest.raises(AuthzDenied) as e:
        _claim(provider="self_hosted")
    assert (e.value.status, e.value.code) == (400, "private_family_without_org_ids")


def test_un_claim_de_famille_privee_avec_org_ids_est_transmis(monkeypatch):
    vus = []
    monkeypatch.setattr(RJ.db, "claim_next_job",
                        lambda *a, **k: vus.append((k.get("depot"), k.get("org_ids"))) or None)
    monkeypatch.setattr(RJ, "_produire_pour_une_campagne", lambda org, bail: None)
    assert _claim(provider="self_hosted", org_ids=[4242]) == {"job": None}
    assert vus == [("self_hosted", [4242])] * 2


class _Conn:
    def __init__(self):
        self.params = []

    def execute(self, sql, params=None):
        self.params.append(params)
        return self

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def _presences(monkeypatch, depot, org_ids):
    conn = _Conn()
    monkeypatch.setattr(RJdb, "_connect", lambda: conn)
    RJdb._touch_platform_worker_presence("worker:banc", depot, org_ids)
    return [p[1] for p in conn.params if p and len(p) == 2]


def test_une_famille_privee_ne_se_note_jamais_nue(monkeypatch):
    assert _presences(monkeypatch, "self_hosted", None) == []


def test_une_famille_privee_se_note_avec_sa_portee(monkeypatch):
    assert _presences(monkeypatch, "self_hosted", [4242, 4343]) == [
        "self_hosted@org:4242", "self_hosted@org:4343"]


def test_une_famille_ordinaire_se_note_toujours_nue(monkeypatch):
    assert _presences(monkeypatch, "anthropic", None) == ["anthropic"]
