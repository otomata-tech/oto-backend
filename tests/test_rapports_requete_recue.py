"""D'une requête reçue, un rapport technique ne garde que la méthode et l'adresse."""
from __future__ import annotations

import json
import pathlib
import re
import subprocess
import sys

import pytest

from oto_mcp import sentry_setup

RACINE = pathlib.Path(__file__).resolve().parent.parent
IP = "203.0.113.7"
NOMS = (
    "authorization", "cookie", "x-api-key", "referer", "user-agent", "origin", "accept-language",
    "mcp-session-id", "mcp-protocol-version", "last-event-id", "x-oto-org", "x-oto-group",
    "x-oto-secret", "x-request-id", "idempotency-key", "x-hub-signature-256",
    "stripe-signature", "svix-signature", "x-slack-signature", "x-gitlab-token",
    "x-forwarded-host", "x-original-url", "x-en-tete-inconnu",
)
IPS = ("cf-connecting-ip", "x-forwarded-for", "x-real-ip", "forwarded", "true-client-ip",
       "x-client-ip")
ENTETES = {nom: f"val{i:02d}essai" for i, nom in enumerate(NOMS)}
VALEURS = [*ENTETES.values(), "valparametre", "nomparametre", IP, "203.0.113"]


@pytest.fixture(scope="module")
def recus():
    envoi = {"headers": {**ENTETES, **{n: IP for n in IPS}},
             "query": "nomparametre=valparametre"}
    r = subprocess.run([sys.executable, "tests/_requete_recue.py", json.dumps(envoi), IP],
                       cwd=RACINE, text=True, capture_output=True, timeout=120)
    assert r.returncode == 0, r.stderr[-2000:]
    return json.loads(r.stdout.splitlines()[-1])


@pytest.mark.parametrize("cas", ["_panne 0", "_panne 1", "_ligne 0", "_ligne 1", "_ok 1"])
def test_ni_en_tete_ni_parametre_ni_adresse_ip(recus, cas):
    rapports = [r for r in recus[cas] if "event_id" in r]
    assert rapports, "aucun rapport : l'essai ne prouve rien"
    for ev in recus[cas]:
        # La commande du banc porte les valeurs : hors de ce que la requête a apporté.
        ev.get("extra", {}).pop("sys.argv", None)
        texte = json.dumps(ev, ensure_ascii=False)
        assert [v for v in VALEURS if v in texte] == []
    for ev in rapports:
        assert ev["request"] == {"method": "POST",
                                 "url": f"http://testserver/{cas.split()[0]}"}
        assert "ip_address" not in (ev.get("user") or {})


@pytest.mark.parametrize("envoi", ["_before_send", "_before_send_transaction"])
@pytest.mark.parametrize("url,attendu", [
    ("https://a.test/x?y=1#z", "https://a.test/x"), ("https://a.test/x#z?y=1", "https://a.test/x"),
    ("https://a.test/x", "https://a.test/x"), ("/x?y", "/x"),
    ("https://a.test/api/hooks/h_1?y=1", "https://a.test/api/hooks/[redacted]"),
])
def test_l_adresse_n_a_ni_parametre_ni_fragment(envoi, url, attendu):
    ev = getattr(sentry_setup, envoi)({"request": {
        "url": url, "method": "GET", "query_string": "y=1", "cookies": {"a": "b"},
        "headers": {"content-type": "text/plain"}, "env": {"REMOTE_ADDR": IP}, "data": "d",
        "champ_futur": "c"}}, {})
    assert ev["request"] == {"url": attendu, "method": "GET"}


@pytest.mark.parametrize("envoi", ["_before_send", "_before_send_transaction"])
@pytest.mark.parametrize("partie", ["request", "logentry"])
@pytest.mark.parametrize("illisible", [None, "texte", ["texte"], {"url": ["texte"], "message": 3}])
def test_une_partie_illisible_part_vide(envoi, partie, illisible):
    assert getattr(sentry_setup, envoi)({partie: illisible}, {}) == {partie: {}}


def test_les_masques_ne_rajoutent_rien():
    """Seul l'adresse change après le retrait du contenu."""
    source = (RACINE / "oto_mcp/sentry_setup.py").read_text(encoding="utf-8")
    assert set(re.findall(r'req\["(\w+)"\] = ', source)) == {"url"}
