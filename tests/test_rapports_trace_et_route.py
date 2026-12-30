"""Une trace commence et finit chez nous, et d'une adresse reçue un rapport technique garde
le modèle de la route."""
from __future__ import annotations

import json
import pathlib
import subprocess
import sys

import pytest

RACINE = pathlib.Path(__file__).resolve().parent.parent
VALEUR = "valeurdessai0123456789"


@pytest.fixture(scope="module")
def banc():
    r = subprocess.run([sys.executable, "tests/_trace_et_route.py"], input=VALEUR, cwd=RACINE,
                       text=True, capture_output=True, timeout=120)
    assert r.returncode == 0, r.stderr[-3000:]
    return json.loads(r.stdout.splitlines()[-1])


@pytest.mark.parametrize("taux", "01")
def test_aucun_en_tete_de_suivi_n_entre(banc, taux):
    recus = banc["recus"][f"panne {taux}"]
    assert any("exception" in r for r in recus), "aucun rapport : l'essai ne prouve rien"
    texte = json.dumps(recus)
    assert not [v for v in (VALEUR, "a" * 32, "b" * 16) if v in texte]


def test_les_mesures_suivent_le_taux_de_l_instance(banc):
    """Quel que soit l'en-tête de suivi reçu : aucune à 0, une par requête à 1."""
    for nom, recus in banc["recus"].items():
        mesures = [r for r in recus if r.get("type") == "transaction"]
        assert len([r for r in mesures if "event_id" in r]) == int(nom[-1]), nom


def test_aucun_en_tete_de_suivi_ne_sort(banc):
    assert len(banc["entetes"]) >= 4                      # deux clients, deux taux
    assert not [n for e in banc["entetes"] for n in e
                if n.lower() in ("sentry-trace", "baggage", "traceparent")]


@pytest.mark.parametrize("cas,chemin", [
    ("panne", "/panne"), ("route", "/route/{champ}"), ("monte", "/[redacted]"),
    ("inconnue", "/[redacted]")])
def test_l_adresse_recue_devient_le_modele_de_sa_route(banc, cas, chemin):
    for taux in "01":
        recus = banc["recus"][f"{cas} {taux}"]
        assert VALEUR not in json.dumps(recus)
        rapports = [r for r in recus if "event_id" in r]
        assert len(rapports) >= 1 + int(taux)
        for ev in rapports:
            assert ev["request"]["url"] == f"http://testserver{chemin}"
            if cas == "inconnue":
                assert "testserver" not in ev["transaction"]
