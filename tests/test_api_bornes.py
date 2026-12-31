"""Un appel à une API personnalisée tient dans un nombre et dans une durée
(`connectors/api_bornes.py`), sur de vraies connexions : le serveur du banc écoute sur la
boucle locale, et la garde de sortie voit une adresse publique."""
from __future__ import annotations

import http.server
import json
import socket
import threading
import time

import anyio.to_thread
import pytest

from oto_mcp import bornes_processus, duree_totale, egress, egress_transport
from oto_mcp.connectors import api_bornes, api_mcp, api_operations
from oto_mcp.mcp_errors import McpError
from oto_mcp.tools import api, api_calls

LIGNE = ("org", "1", "lente")
CARTE = {"base_url": "http://api.exemple.test", "auth_mode": "bearer", "token": "t",
         "doc_path": "/goutte"}


@pytest.fixture
def serveur(monkeypatch):
    """`/ok` répond ; `/goutte` envoie un octet toutes les 20 ms, sans finir ; `/attente`
    ne répond qu'une fois `libre` posé. `vus` : les chemins reçus."""
    libre, fin, vus = threading.Event(), threading.Event(), []

    class Gestion(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def _repondre(self):
            n = int(self.headers.get("Content-Length") or 0)
            self.rfile.read(n)
            vus.append(self.path)
            if self.path == "/attente":
                libre.wait(10)
            if self.path == "/goutte":
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                try:
                    while not fin.wait(0.02):
                        self.wfile.write(b" ")
                except OSError:
                    pass            # coupée par le client : c'est ce qui est éprouvé
                self.close_connection = True
                return
            corps = json.dumps({"ok": True}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(corps)))
            self.end_headers()
            self.wfile.write(corps)

        do_GET = do_POST = do_DELETE = _repondre

        def log_message(self, *a):
            pass

    s = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Gestion)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    monkeypatch.setattr(egress, "resolved_addresses", lambda hote, port: {"93.184.216.34"})
    monkeypatch.setattr(egress_transport, "_ouvrir", lambda adresse, port, delai, *a:
                        socket.create_connection(s.server_address, delai))
    s.libre, s.vus = libre, vus
    yield s
    libre.set()
    fin.set()
    s.shutdown()
    s.server_close()


@pytest.fixture
def court(monkeypatch):
    monkeypatch.setattr(api_bornes, "DUREE_S", 0.4)
    monkeypatch.setattr(api_bornes, "ATTENTE_S", 0.1)


def _code(e) -> tuple:
    return e.value.error.data["code"], e.value.error.data["retryable"]


@pytest.mark.parametrize("appeler", [
    lambda c: c.get("/goutte"),
    lambda c: c.post("/goutte", json={}),
    lambda c: c.request_raw("GET", "/goutte", max_bytes=10**6),
    lambda c: c.get_raw("/goutte", max_bytes=10**6),
], ids=["get", "post", "request_raw", "get_raw"])
def test_une_reponse_sans_fin_est_coupee_a_la_duree(serveur, court, appeler):
    client = api.client_for(CARTE, row=LIGNE)
    debut = time.monotonic()
    with pytest.raises(api_bornes.BorneAtteinte) as e:
        appeler(client)
    assert e.value.code == "api_too_slow" and 0.4 <= time.monotonic() - debut < 3
    assert not api_bornes._en_cours


def test_l_agent_lit_un_refus_nomme(serveur, court):
    class Rc:
        fields, entity_type, entity_id, account = CARTE, *LIGNE

    with pytest.raises(McpError) as e:
        api_calls._send(Rc, {}, {"method": "POST", "path": "/goutte", "query": None,
                                 "body": {}})
    assert _code(e) == ("api_too_slow", False)
    assert "may have gone through" in e.value.error.message


def test_la_route_de_documentation_dit_la_duree(serveur, court):
    with pytest.raises(api_operations.ImportFailed, match="had not finished answering"):
        api_operations.fetch_doc_path_document(CARTE, row=LIGNE)


def test_un_serveur_mcp_lent_est_coupe_et_nomme(serveur, court):
    with pytest.raises(api_mcp.McpRefused) as e:
        api_mcp.list_tools({**CARTE, "base_url": "http://api.exemple.test/goutte"}, LIGNE, {})
    assert e.value.code == "api_too_slow"


def _occuper(n, row=LIGNE):
    """`n` appels en cours, chacun dans son fil ; rend leurs réponses."""
    recus: list = []
    fils = [threading.Thread(target=lambda: recus.append(
        api.client_for(CARTE, row=row).get("/attente"))) for _ in range(n)]
    for f in fils:
        f.start()
    return fils, recus


def _attendre_que(condition):
    fin = time.monotonic() + 10
    while not condition():
        assert time.monotonic() < fin
        time.sleep(0.005)


def test_au_dela_du_nombre_rien_n_est_envoye_et_une_autre_carte_passe(serveur, monkeypatch):
    monkeypatch.setattr(api_bornes, "ATTENTE_S", 0.1)
    fils, recus = _occuper(api_bornes.EN_COURS)
    _attendre_que(lambda: serveur.vus.count("/attente") == api_bornes.EN_COURS)

    with pytest.raises(McpError) as e:
        try:
            api.client_for(CARTE, row=LIGNE).get("/ok")
        except ValueError as refus:
            raise api._value_error(refus)
    assert _code(e) == ("api_busy", True) and "nothing was sent" in e.value.error.message
    assert "/ok" not in serveur.vus

    autre = ("org", "1", "autre")
    assert api.client_for(CARTE, row=autre).get("/ok") == {"ok": True}
    serveur.libre.set()
    for f in fils:
        f.join(5)
    assert recus == [{"ok": True}] * api_bornes.EN_COURS and not api_bornes._en_cours


def test_un_appel_de_trop_part_des_qu_une_place_se_libere(serveur):
    fils, recus = _occuper(api_bornes.EN_COURS + 1)
    _attendre_que(lambda: serveur.vus.count("/attente") == api_bornes.EN_COURS)
    serveur.libre.set()
    for f in fils:
        f.join(5)
    assert len(recus) == api_bornes.EN_COURS + 1


def _tenir(lignes):
    """Un appel par ligne, chacun dans son fil, tenu jusqu'à `lacher()`. `issues` : `(ligne,
    "tenu" | le refus)`, dans l'ordre."""
    libre, issues = threading.Event(), []

    def un(ligne):
        try:
            with api_bornes.appel(ligne):
                issues.append((ligne, "tenu"))
                libre.wait(20)
        except api_bornes.BorneAtteinte as e:
            issues.append((ligne, str(e)))

    fils = [threading.Thread(target=un, args=(ligne,)) for ligne in lignes]
    for f in fils:
        f.start()

    def lacher():
        libre.set()
        for f in fils:
            f.join(10)
        assert not api_bornes._en_cours and not api_bornes._en_attente
    return issues, lacher


def _tenus(issues):
    return sum(i == "tenu" for _, i in issues)


def test_les_attentes_d_une_carte_sont_comptees_et_le_reste_refuse_aussitot(monkeypatch):
    monkeypatch.setattr(api_bornes, "ATTENTE_S", 20)
    issues, lacher = _tenir([LIGNE] * 40)
    refus = 40 - api_bornes.EN_COURS - api_bornes.ATTENTES_PAR_CARTE
    _attendre_que(lambda: len(issues) == api_bornes.EN_COURS + refus)
    assert _tenus(issues) == api_bornes.EN_COURS
    assert api_bornes._en_attente["tout"] == api_bornes.ATTENTES_PAR_CARTE
    lacher()
    assert _tenus(issues) == api_bornes.EN_COURS + api_bornes.ATTENTES_PAR_CARTE


@pytest.mark.parametrize("ligne", [
    lambda i: ("org", "1", f"c{i}"), lambda i: ("group", str(i), ""),
    lambda i: ("member", f"1:u{i}", "")], ids=["org", "equipes", "membres"])
def test_les_cartes_d_une_organisation_ont_une_borne_commune(monkeypatch, ligne):
    monkeypatch.setattr(api_bornes, "ATTENTE_S", 0.1)
    monkeypatch.setattr("oto_mcp.group_store.get_group", lambda g: {"id": g, "org_id": 1})
    issues, lacher = _tenir([ligne(i) for i in range(5) for _ in range(4)])
    _attendre_que(lambda: len(issues) == 20)
    refus = [i for _, i in issues if i != "tenu"]
    assert _tenus(issues) == api_bornes.PAR_ORG
    assert all("this organization already has 12" in r for r in refus)
    with api_bornes.appel(("org", "2", "")):
        pass                        # une autre organisation passe
    lacher()


def test_le_serveur_a_une_borne_et_garde_des_fils_aux_autres_outils(monkeypatch):
    monkeypatch.setattr(api_bornes, "ATTENTE_S", 20)
    issues, lacher = _tenir([("org", str(i), "") for i in range(30)] + [None] * 30)
    refus = 60 - api_bornes.EN_TOUT - api_bornes.ATTENTES_EN_TOUT
    _attendre_que(lambda: len(issues) == api_bornes.EN_TOUT + refus)
    assert _tenus(issues) == api_bornes.EN_TOUT
    assert all("the server already has 16" in i for _, i in issues if i != "tenu")
    lacher()

    async def fils():
        return anyio.to_thread.current_default_thread_limiter().total_tokens
    assert api_bornes.EN_TOUT + api_bornes.ATTENTES_EN_TOUT <= anyio.run(fils) - 16


def test_l_attente_et_l_appel_tiennent_dans_le_delai_d_un_outil():
    assert api_bornes.ATTENTE_S + api_bornes.DUREE_S < bornes_processus.OUTIL_S


def test_une_connexion_reutilisee_est_coupee_aussi(serveur, monkeypatch):
    """Ouverte avant la borne, gardée par la session : elle est rendue à l'échéance."""
    with egress_transport.session(connector="x", field="f", titulaire=egress.AGENT) as s:
        assert s.get("http://api.exemple.test/ok").json() == {"ok": True}
        ouvertes, reel = [], egress_transport._ouvrir
        monkeypatch.setattr(egress_transport, "_ouvrir",
                            lambda *a: ouvertes.append(a) or reel(*a))
        debut = time.monotonic()
        with duree_totale.au_plus(0.3) as coupure:
            try:
                s.get("http://api.exemple.test/goutte", timeout=5)
            except Exception:
                pass                # coupée, ou lue comme finie : `echue` le dit
        assert coupure.echue and time.monotonic() - debut < 3
        assert not ouvertes, "la connexion d'avant n'a pas resservi"
