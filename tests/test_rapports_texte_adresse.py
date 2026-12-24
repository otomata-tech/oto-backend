"""Le texte d'une erreur ne garde, dans un rapport technique, que l'hôte d'une adresse."""
from __future__ import annotations

import http.client
import http.server
import json
import threading
import time
import urllib.request

import httpx
import pytest
import requests
import urllib3
from sentry_sdk.utils import event_from_exception

from oto_mcp import sentry_setup

CLE = "cle-d-essai-0123456789"
PERSONNE = "camille@exemple.test"
CHEMIN = f"/webhook/{CLE}/l'essai?email={PERSONNE}&nom=d'{CLE}"


@pytest.fixture(scope="module")
def amont():
    class _Amont(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            redirige = self.path.startswith("/ailleurs")
            self.send_response(302 if redirige else 503)
            if redirige:
                self.send_header("location", CHEMIN)
            self.send_header("content-length", "0")
            self.end_headers()

        def log_message(self, *a):
            pass

    serveur = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Amont)
    threading.Thread(target=serveur.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{serveur.server_port}"
    serveur.shutdown()


def _rapport(faire) -> tuple[dict, list[str]]:
    """Le rapport d'une panne de `faire`, et les textes d'origine de sa chaîne."""
    try:
        faire()
    except Exception as e:
        event, hint = event_from_exception(e, client_options={
            "include_local_variables": False, "include_source_context": False,
            "max_value_length": None})
    avant = [x["value"] for x in event["exception"]["values"]]
    return sentry_setup._before_send(event, hint), avant


def _textes(event: dict) -> list[str]:
    return [x["value"] for x in event["exception"]["values"]]


INJOIGNABLE = "http://127.0.0.1:1"
CAS = {
    "requests, injoignable": lambda b: requests.get(INJOIGNABLE + CHEMIN),
    "requests, 503": lambda b: requests.get(b + CHEMIN).raise_for_status(),
    "requests, mandataire": lambda b: requests.get(
        "http://a.test" + CHEMIN, proxies={"http": INJOIGNABLE}),
    "requests, sans schéma": lambda b: requests.get(CHEMIN),
    "urllib3, injoignable": lambda b: urllib3.PoolManager(retries=0).request(
        "GET", INJOIGNABLE + CHEMIN),
    "urllib3, autre hôte": lambda b: urllib3.HTTPConnectionPool("a.test").urlopen(
        "GET", "http://b.test" + CHEMIN, assert_same_host=True),
    "httpx, 503": lambda b: httpx.get(b + CHEMIN).raise_for_status(),
    "httpx, redirection": lambda b: httpx.get(b + "/ailleurs").raise_for_status(),
    "urllib, sans schéma": lambda b: urllib.request.urlopen(CHEMIN),
    "http.client, espace": lambda b: http.client.HTTPConnection("127.0.0.1", 1).request(
        "GET", CHEMIN + ' "x" ' + CLE),
}


@pytest.mark.parametrize("cas", CAS)
def test_ni_chemin_ni_parametre(amont, cas):
    event, avant = _rapport(lambda: CAS[cas](amont))
    assert CLE in json.dumps(avant)             # la bibliothèque recopie bien l'adresse
    textes = json.dumps(_textes(event))
    assert CLE not in textes and PERSONNE not in textes and "essai" not in textes


def test_toute_la_chaine_et_le_reste_du_texte(amont):
    def faire():
        try:
            requests.get(INJOIGNABLE + CHEMIN)
        except requests.ConnectionError as e:
            raise RuntimeError(f"envoi refusé : {e}") from e

    event, avant = _rapport(faire)
    textes = _textes(event)
    assert sum(CLE in t for t in avant) >= 3
    assert CLE not in json.dumps(textes) and PERSONNE not in json.dumps(textes)
    attendu = ("envoi refusé : HTTPConnectionPool(host='127.0.0.1', port=1): Max retries "
               "exceeded with url: [redacted] (Caused by NewConnectionError(")
    assert any(t.startswith(attendu) and "Connection refused" in t for t in textes)


def test_le_503_garde_son_hote(amont):
    event, _ = _rapport(lambda: requests.get(amont + CHEMIN).raise_for_status())
    assert _textes(event) == [f"503 Server Error: Service Unavailable for url: {amont}"]


def test_la_raison_reste_apres_une_adresse_invalide():
    event, _ = _rapport(lambda: requests.get("http://" + CHEMIN))
    assert _textes(event)[-1] == "Invalid URL [redacted]: No host supplied"


def test_un_texte_coupe():
    assert sentry_setup._hote_seul(f"Invalid URL '/a/{CLE}") == "Invalid URL [redacted]"
    assert sentry_setup._hote_seul(f"Invalid URL '/a/{CLE}\\") == "Invalid URL [redacted]"


def test_une_ligne_de_log_et_un_message():
    texte = f"échec sur https://a.test{CHEMIN} puis with url: {CHEMIN} fin"
    event = sentry_setup._before_send(
        {"logentry": {"message": texte, "formatted": texte}, "message": texte}, {})
    attendu = "échec sur https://a.test puis with url: [redacted] fin"
    assert event == {"logentry": {"message": attendu, "formatted": attendu},
                     "message": attendu}


def test_la_reprise_d_urllib3_dans_une_miette(caplog):
    with pytest.raises(urllib3.exceptions.MaxRetryError):
        urllib3.PoolManager(retries=1).request("GET", INJOIGNABLE + CHEMIN)
    (ligne,) = [r.getMessage() for r in caplog.records if "Retrying" in r.getMessage()]
    assert CLE in ligne
    miette = sentry_setup._before_breadcrumb({"message": ligne}, {})
    assert CLE not in miette["message"] and "Connection refused" in miette["message"]


@pytest.mark.parametrize("texte", [
    "[Errno 111] Connection refused", "Invalid URL", "with url: ", "unknown url type: zz",
    "Expected 'a/b' or \"c?d\", got /x/y?z=1", "ratio 3:/4 (voir a.b.c)", "",
])
def test_un_texte_sans_adresse_ne_change_pas(texte):
    event = {"exception": {"values": [{"type": "X", "value": texte}]}}
    assert _textes(sentry_setup._before_send(event, {})) == [texte]


@pytest.mark.parametrize("motif", [
    "a-", "with url: ", "Invalid URL '", "Invalid URL 'a\\", "Redirect location: ",
    "after connection broken by : ", "a://"])
def test_le_cout_reste_lineaire(motif):
    texte = motif * (200_000 // len(motif))
    debut = time.monotonic()
    sentry_setup._hote_seul(texte)
    assert time.monotonic() - debut < 2
