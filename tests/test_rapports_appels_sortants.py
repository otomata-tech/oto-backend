"""Un rapport technique ne garde d'un appel sortant que l'hôte joint, son code et sa durée."""
from __future__ import annotations

import json
import pathlib
import subprocess
import sys
import time

import pytest

from oto_mcp import sentry_setup

VALEUR = "valeur-d-essai-0123456789"
RACINE = pathlib.Path(__file__).resolve().parent.parent
CLIENTS = ("httpx", "httpx, asynchrone", "requests", "urllib3", "urllib")


V = VALEUR
CHEMINS = {
    "simple": f"/v1/{V}?q={V}#{V}",
    "apostrophe, chemin": f"/p/d'{V}",
    "apostrophe, paramètre": f"/p?nom=d'{V}",
    "autres signes": f"/a\"{V}/<{V}>/({V})/e%20{V}?a=\"{V}\"&b=<{V}>&c=({V})&d=e%20{V}",
}


@pytest.fixture(scope="module", params=CHEMINS.values(), ids=CHEMINS)
def banc(request):
    r = subprocess.run([sys.executable, "tests/_appels_sortants.py", request.param, VALEUR],
                       cwd=RACINE, text=True, capture_output=True, timeout=120)
    assert r.returncode == 0, r.stderr[-2000:]
    return json.loads(r.stdout.splitlines()[-1])


@pytest.mark.parametrize("client", CLIENTS)
def test_seul_l_hote_reste(banc, client):
    recus = banc["recus"][client]
    miettes = [m for r in recus if "exception" in r for m in r["breadcrumbs"]["values"]]
    appels = [s for r in recus if r.get("type") == "transaction" for s in r["spans"]]
    assert VALEUR not in json.dumps([miettes, appels])
    assert any((m.get("data") or {}).get("url") == banc["hote"] for m in miettes)
    assert any(s["data"].get("url") == banc["hote"]
               and s["description"] == f"GET {banc['hote']}" for s in appels)


@pytest.mark.parametrize("texte,attendu", [
    ("GET https://u:p@a.test:8443/x?y=1#z ok", "GET https://a.test:8443 ok"),
    ("deux : http://a.test/x, http://b.test", "deux : http://a.test http://b.test"),
    ("rien ici", "rien ici"),
    ("GET http://a.test/p/d'Artagnan?n=l'an ok", "GET http://a.test ok"),
    ("GET http://a.test/\"x\"/<y>/(z)/e%20f?q=\"x\"&r=<y>&s=(z) ok", "GET http://a.test ok"),
    ("https://[a/x", "[redacted]"),
])
def test_une_adresse_dans_un_texte(texte, attendu):
    assert sentry_setup._hote_seul(texte) == attendu


def test_une_ligne_de_log_part_sans_ses_arguments(banc):
    (rapport,) = banc["journal"]
    rapport["extra"].pop("sys.argv")        # la commande du banc, qui porte la valeur
    assert VALEUR not in json.dumps(rapport)
    assert "params" not in rapport["logentry"]
    assert rapport["logentry"]["message"] == "refus de %s (%s)"


def test_le_masque_reste_lineaire():
    texte = "a-" * 100_000
    debut = time.monotonic()
    assert sentry_setup._hote_seul(texte) == texte
    assert time.monotonic() - debut < 2
