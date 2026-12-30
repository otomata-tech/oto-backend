"""Banc de `test_rapports_trace_et_route.py`, dans son propre processus : la vraie
`init_sentry()`, toutes les intégrations du SDK et une application. Lit la valeur d'essai sur
l'entrée standard, écrit en JSON les enveloppes entières et les en-têtes sortants."""
from __future__ import annotations

import http.server
import json
import logging
import os
import sys
import threading

import httpx
import requests
import sentry_sdk
from sentry_sdk.transport import Transport
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.routing import Mount, Route
from starlette.testclient import TestClient

from oto_mcp import sentry_setup

log = logging.getLogger("essai")
ENTETES: list = []


class _Local(Transport):
    recus: list = []

    def capture_envelope(self, envelope):
        self.recus.append({"enveloppe": json.loads(json.dumps(envelope.headers, default=str))})
        for item in envelope.items:
            self.recus.append({"entete": json.loads(json.dumps(item.headers, default=str))})
            if item.payload.json is not None:
                self.recus.append(json.loads(json.dumps(item.payload.json, default=str)))


class _Amont(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        ENTETES.append(dict(self.headers))
        self.send_response(204)
        self.end_headers()

    def log_message(self, *a):
        pass


async def _panne(request):
    httpx.get(AMONT)
    requests.get(AMONT, timeout=5)
    raise RuntimeError("panne d'essai")


class _Refuse:
    """Journalise une erreur avant toute route."""
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["path"].startswith("/inconnue"):
            log.error("aucune route")
        await self.app(scope, receive, send)


def main() -> None:
    global AMONT
    valeur = sys.stdin.read().strip()
    amont = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Amont)
    threading.Thread(target=amont.serve_forever, daemon=True).start()
    AMONT = f"http://127.0.0.1:{amont.server_port}"
    os.environ["OTO_SENTRY_DSN"] = "https://x@example.invalid/1"
    vrai = sentry_sdk.init
    sentry_setup.sentry_sdk.init = lambda **kw: vrai(**{**kw, "transport": _Local()})
    entetes = {"sentry-trace": f"{'a' * 32}-{'b' * 16}-1",
               "baggage": f"sentry-trace_id={'a' * 32},sentry-environment={valeur},"
                          f"sentry-transaction={valeur},autre={valeur}"}
    sortie = {}
    for taux in ("0", "1"):
        os.environ["OTO_SENTRY_TRACES_SAMPLE_RATE"] = taux
        assert sentry_setup.init_sentry() is True
        # Après l'initialisation, comme au démarrage : le SDK y lit le modèle des routes.
        app = Starlette(routes=[Route("/panne", _panne, methods=["POST"]),
                                Route("/route/{champ}", _panne, methods=["POST"]),
                                Mount("/monte", routes=[Route("/{champ}", _panne,
                                                              methods=["POST"])])],
                        middleware=[Middleware(_Refuse)])
        http_ = TestClient(app, raise_server_exceptions=False)
        for nom, chemin in {"panne": "/panne", "route": f"/route/{valeur}",
                            "monte": f"/monte/{valeur}",
                            "inconnue": f"/inconnue/{valeur}"}.items():
            _Local.recus = []
            with sentry_sdk.isolation_scope():
                http_.post(chemin, headers=entetes)
            sentry_sdk.flush()
            sortie[f"{nom} {taux}"] = _Local.recus
    print(json.dumps({"recus": sortie, "entetes": ENTETES}))


if __name__ == "__main__":
    main()
