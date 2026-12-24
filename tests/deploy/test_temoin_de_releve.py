"""Le témoin de relève : posé sur la couleur qui ne sert plus, jamais sur celle qui sert."""
from __future__ import annotations

import pytest

import _banc_bleu_vert as banc


def _jouer(scenario: str, avant: tuple[str, ...] = ()) -> tuple[str, list[str]]:
    releves = list(avant)
    trace = banc.rejouer(banc.DEPLOY_DU_DEPOT, scenario, releves=releves)
    return trace, releves


@pytest.mark.parametrize("scenario, relevee, servie", [
    ("prod-bleu-vers-vert", "blue", "green"), ("prod-vert-vers-bleu", "green", "blue"),
    ("prod-retour-arriere", "green", "blue"),
    # Le trafic public échoue : on revient sur l'ancienne, qui doit pouvoir lire.
    ("prod-public-ko-rebascule", "green", "blue")])
def test_la_couleur_qui_ne_sert_plus_est_la_seule_relevee(scenario, relevee, servie):
    trace, releves = _jouer(scenario)
    assert releves == [relevee]
    assert f"--- /etc/oto-mcp/active-prod\n{servie}\n" in trace
    # Un fichier, jamais un signal : un code qui ne le connaît pas n'en souffre pas.
    assert "systemctl kill" not in trace


@pytest.mark.parametrize("scenario", ["prod-couleur-morte", "prod-caddy-refuse",
                                      "prod-tag-sans-verrou", "prod-vidange-sans-fin"])
def test_sans_bascule_personne_n_est_releve(scenario):
    assert _jouer(scenario)[1] == []


@pytest.mark.parametrize("scenario, demarree, relevee", [
    ("prod-bleu-vers-vert", "green", "blue"), ("prod-retour-arriere", "blue", "green")])
def test_la_couleur_qui_demarre_perd_son_ancien_temoin(scenario, demarree, relevee):
    assert _jouer(scenario, avant=(demarree,))[1] == [relevee]


def test_un_temoin_non_ecrit_se_dit_et_n_arrete_pas_le_deploiement(tmp_path):
    from test_gestes_bleu_vert_967 import _DECLARATION, _charger
    fini = _charger({**_DECLARATION, "BG_TREE": str(tmp_path / "absent")},
                    "bg_relever blue 2>/dev/null; echo suite")
    assert fini.returncode == 0 and "suite" in fini.stdout
    assert "témoin de relève non écrit pour blue" in fini.stdout
