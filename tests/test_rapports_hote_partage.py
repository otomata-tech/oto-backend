"""L'adresse d'un partage est réduite dans les rapports techniques."""
from __future__ import annotations

import json
import pathlib
import subprocess
import sys
import time

import pytest

from oto_mcp import sentry_setup

RACINE = pathlib.Path(__file__).resolve().parent.parent
NOM = "nom-d-essai-0123"

HOTES = {
    "partage": (f"{NOM}.share.oto.cx", "[redacted].share.oto.cx"),
    "point d'accès": (f"{NOM}.mcp.oto.cx", "[redacted].mcp.oto.cx"),
    "port": (f"{NOM}.share.oto.cx:8443", "[redacted].share.oto.cx:8443"),
    "majuscules": (f"{NOM.upper()}.Share.OTO.cx", "[redacted].Share.OTO.cx"),
    "plusieurs niveaux": (f"a.{NOM}.b.mcp.oto.cx", "[redacted].mcp.oto.cx"),
    "point final": (f"{NOM}.share.oto.cx.", "[redacted].share.oto.cx."),
}
ORDINAIRES = ["mcp.oto.cx", "oto.cx", "manage.oto.cx", "share.oto.cx", "nom.share.exemple.test",
              "nom.mcp.exemple.test", "nom.share.oto.cx.exemple.test", "nom.share.oto.cxx",
              "nommcp.oto.cx", "127.0.0.1:9103"]


@pytest.fixture(scope="module", params=HOTES, ids=HOTES)
def recus(request):
    hote, attendu = HOTES[request.param]
    r = subprocess.run(
        [sys.executable, "tests/_requete_recue.py",
         json.dumps({"headers": {"host": hote}, "query": "a=1"}), "203.0.113.7"],
        cwd=RACINE, text=True, capture_output=True, timeout=120)
    assert r.returncode == 0, r.stderr[-2000:]
    return json.loads(r.stdout.splitlines()[-1]), attendu


def test_panne_et_mesure(recus):
    par_cas, attendu = recus
    for cas in ("_panne 0", "_panne 1", "_ligne 1", "_ok 1"):
        rapports = [r for r in par_cas[cas] if "event_id" in r]
        assert rapports, "aucun rapport : l'essai ne prouve rien"
        for ev in rapports:
            ev["extra"].pop("sys.argv")             # la commande du banc
            assert ev["request"]["url"] == f"http://{attendu}/{cas.split()[0]}"
        assert NOM not in json.dumps(par_cas[cas]).lower()


@pytest.mark.parametrize("hote,attendu", HOTES.values(), ids=HOTES)
def test_dans_un_texte(hote, attendu):
    for avant, apres in (("GET https://u:p@", "/x?y=1 ok"), ("GET https://", " ok"),
                         ("(host='", "', port=443)"), ("Failed to resolve '", "'"),
                         ("", ""), ("https%3A%2F%2F", "%2Fmcp")):
        rendu = sentry_setup._hote_seul(f"{avant}{hote}{apres}")
        assert NOM not in rendu.lower() and attendu in rendu


@pytest.mark.parametrize("hote", ORDINAIRES)
def test_un_hote_ordinaire_ne_change_pas(hote):
    assert sentry_setup._hote_seul(f"https://{hote} et {hote}") == f"https://{hote} et {hote}"
    ev = sentry_setup._before_send({"request": {"url": f"https://{hote}/x"}}, {})
    assert ev["request"]["url"] == f"https://{hote}/x"


@pytest.mark.parametrize("envoi", ["_before_send", "_before_send_transaction"])
def test_chaque_partie_d_un_rapport(envoi):
    adresse = f"https://{NOM}.share.oto.cx/mcp"
    miette = sentry_setup._before_breadcrumb(
        {"message": f"GET {adresse}", "data": {"url": adresse, "server.address":
                                               f"{NOM}.share.oto.cx"}}, {})
    ev = {"request": {"url": adresse, "method": "GET"}, "transaction": adresse,
          "breadcrumbs": {"values": [miette]}}
    if envoi == "_before_send":
        ev |= {"message": adresse, "logentry": {"message": "%s", "formatted": adresse},
               "exception": {"values": [{"type": "X", "value": f"(host='{NOM}.mcp.oto.cx')"}]}}
    else:
        ev["spans"] = [{"description": f"GET {adresse}", "data": {"url": adresse}}]
    rendu = json.dumps(getattr(sentry_setup, envoi)(ev, {}))
    assert NOM not in rendu and "[redacted].share.oto.cx" in rendu


def test_le_domaine_est_celui_de_l_instance(monkeypatch):
    texte = "nom.share.oto.cx nom.mcp.exemple.test"
    monkeypatch.setenv("OTO_PROJECT_DOMAIN", " .Exemple.test ")
    assert sentry_setup._hote_seul(texte) == "nom.share.oto.cx [redacted].mcp.exemple.test"
    monkeypatch.setenv("OTO_PROJECT_DOMAIN", "")
    assert sentry_setup._hote_seul(texte) == texte


@pytest.mark.parametrize("motif", ["a.", "a.share.", "a.share.oto.cx.", "a.share.oto.cx "])
def test_le_cout_reste_lineaire(motif):
    texte = motif * (200_000 // len(motif))
    debut = time.monotonic()
    sentry_setup._hote_seul(texte)
    assert time.monotonic() - debut < 2
