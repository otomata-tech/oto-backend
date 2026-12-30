"""L'adresse d'un partage sous un ancien domaine est réduite dans les rapports techniques."""
from __future__ import annotations

import ast
import json
import os
import pathlib
import subprocess
import sys

import pytest

from oto_mcp import config, sentry_setup, subdomain_project

RACINE = pathlib.Path(__file__).resolve().parent.parent
REGLAGE = "OTO_FORMER_PROJECT_DOMAINS"
NOM = "nom-d-essai-0123"


@pytest.fixture
def anciens(monkeypatch):
    monkeypatch.setenv("OTO_PROJECT_DOMAIN", "actuel.test")
    monkeypatch.setenv(REGLAGE, " ancien.test, .Avant.Exemple.org ")


@pytest.mark.parametrize("domaine", ["actuel.test", "ancien.test", "avant.exemple.org",
                                     "ANCIEN.test"])
@pytest.mark.parametrize("sorte", ["mcp", "share"])
def test_un_partage_est_reduit(anciens, domaine, sorte):
    for hote in (NOM, f"a.{NOM}", NOM.upper()):
        for fin in ("", ":8443", "."):
            attendu = f"[redacted].{sorte}.{domaine}{fin}"
            assert sentry_setup._hote_seul(f"(host='{hote}.{sorte}.{domaine}{fin}')") == (
                f"(host='{attendu}')")
            for envoi in (sentry_setup._before_send, sentry_setup._before_send_transaction):
                ev = envoi({"request": {"url": f"https://{hote}.{sorte}.{domaine}{fin}/x"}}, {})
                assert ev["request"]["url"] == f"https://{attendu}/x"


@pytest.mark.parametrize("hote", [
    "mcp.ancien.test", "share.ancien.test", "ancien.test", "app.ancien.test",
    "nom.mcp.tiers.test", "nom.share.ancien.test.tiers.org", "nom.share.pasancien.test"])
def test_un_autre_hote_ne_change_pas(anciens, hote):
    assert sentry_setup._hote_seul(f"https://{hote} {hote}") == f"https://{hote} {hote}"


@pytest.mark.parametrize("valeur", [None, "", "  "])
def test_sans_reglage_rien_ne_change(monkeypatch, valeur):
    if valeur is None:
        monkeypatch.delenv(REGLAGE, raising=False)
    else:
        monkeypatch.setenv(REGLAGE, valeur)
    config.verifier_anciens_domaines()
    assert config.anciens_domaines_de_projet() == ()
    assert sentry_setup._hote_seul("nom.share.ancien.test") == "nom.share.ancien.test"


@pytest.mark.parametrize("valeur", [
    "https://ancien.test", "ancien.test:443", "*.ancien.test", "ancien", "ancien.test,",
    "ancien.test,,avant.test", "ancien.test avant.test", "ancien..test", "-a.test", "a.test/x",
    "|", "ancien.test\n", "10.0.0.1"])
def test_une_valeur_mal_formee_refuse_de_demarrer(monkeypatch, valeur):
    monkeypatch.setenv(REGLAGE, valeur)
    if valeur == "ancien.test\n":                 # une fin de ligne n'est pas une faute
        assert config.anciens_domaines_de_projet() == ("ancien.test",)
        return
    with pytest.raises(config.AnciensDomainesInvalides) as e:
        config.verifier_anciens_domaines()
    assert REGLAGE in str(e.value)


def test_le_demarrage_verifie_avant_le_suivi_des_erreurs():
    source = (RACINE / "oto_mcp" / "server.py").read_text(encoding="utf-8")
    assert 0 < source.index("    verifier_anciens_domaines()") < source.index("    init_sentry()")


def test_le_reglage_ne_sert_qu_aux_rapports():
    lecteurs = set()
    for f in (RACINE / "oto_mcp").rglob("*.py"):
        for n in ast.walk(ast.parse(f.read_text(encoding="utf-8"))):
            if isinstance(n, ast.Call) and "anciens_domaines_de_projet" in (
                    getattr(n.func, "attr", None), getattr(n.func, "id", None)):
                lecteurs.add(f.name)
    assert lecteurs == {"config.py", "adresses.py"}


def test_un_ancien_domaine_n_est_pas_servi(anciens):
    assert subdomain_project._slug_from_host("nom.mcp.actuel.test")
    assert not subdomain_project._slug_from_host("nom.mcp.ancien.test")
    assert not subdomain_project._slug_from_host("nom.share.ancien.test")


def test_un_rapport_entier():
    """Le vrai envoi : une panne et une mesure, sous un ancien domaine."""
    env = {**os.environ, "OTO_PROJECT_DOMAIN": "actuel.test", REGLAGE: "ancien.test"}
    r = subprocess.run(
        [sys.executable, "tests/_requete_recue.py",
         json.dumps({"headers": {"host": f"{NOM}.share.ancien.test"}, "query": ""}),
         "203.0.113.7"], cwd=RACINE, env=env, text=True, capture_output=True, timeout=120)
    assert r.returncode == 0, r.stderr[-2000:]
    par_cas = json.loads(r.stdout.splitlines()[-1])
    for cas in ("_panne 0", "_ok 1"):
        rapports = [x for x in par_cas[cas] if "event_id" in x]
        assert rapports
        for ev in rapports:
            ev["extra"].pop("sys.argv")            # la commande du banc
            assert ev["request"]["url"].startswith("http://[redacted].share.ancien.test/")
        assert NOM not in json.dumps(par_cas[cas])
