"""La demande de jeton d'une API personnalisée a une durée totale, en-têtes et corps compris."""
from __future__ import annotations

import contextlib
import socket
import threading
import time

import pytest

from oto_mcp import egress
from oto_mcp.auth import api_oauth
from oto_mcp.auth import flow as oauth_flow

ENTETES = b"HTTP/1.0 200 OK\r\nContent-Type: application/json\r\n"


@contextlib.contextmanager
def _serveur(debut: bytes, suite: bytes):
    """Envoie `debut`, puis `suite` un octet toutes les 0,2 s."""
    ecoute = socket.create_server(("127.0.0.1", 0))

    def servir():
        with contextlib.suppress(OSError):
            client, _ = ecoute.accept()
            with client:
                client.recv(65536)
                client.sendall(debut)
                for octet in suite:
                    time.sleep(0.2)
                    client.sendall(bytes([octet]))
                # tout lire avant de fermer : sinon la fermeture coupe la réponse
                client.shutdown(socket.SHUT_WR)
                client.settimeout(5)
                while client.recv(65536):
                    pass
    threading.Thread(target=servir, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{ecoute.getsockname()[1]}/token"
    finally:
        ecoute.close()


@pytest.fixture(autouse=True)
def _garde_ouverte(monkeypatch):
    monkeypatch.setattr(egress, "check_url", lambda *a, **k: None)
    monkeypatch.setattr(egress, "decide", lambda *a, **k: None)
    monkeypatch.setattr(api_oauth, "_TIMEOUT", 1)


def _demander(url: str):
    return api_oauth._token_request(url, {"grant_type": "refresh_token", "client_id": "c"},
                                    annoncee=False, titulaire=egress.AUCUN)


@pytest.mark.parametrize("debut,suite", [
    (b"HTTP/1.0 200 OK\r\n", b"X-Essai: " + b"a" * 40),
    (ENTETES + b"\r\n", b" " * 40),
    (ENTETES + b"Content-Length: 500\r\n\r\n", b" " * 40),
    # un corps qui se lit tel quel : coupé, il ne sert pas
    (ENTETES + b"\r\n" + b'{"access_token": "a"}', b" " * 40),
], ids=["en-têtes", "corps", "corps annoncé", "corps lisible"])
def test_l_echange_est_coupe_au_terme(debut, suite):
    with _serveur(debut, suite) as url:
        depart = time.monotonic()
        with pytest.raises(oauth_flow.OAuthExchangeRefused, match="did not finish"):
            _demander(url)
        assert time.monotonic() - depart < 3


def test_une_reponse_dans_les_temps_est_lue():
    corps = b'{"access_token": "a"}'
    with _serveur(ENTETES + b"\r\n" + corps, b"") as url:
        assert _demander(url) == {"access_token": "a"}
