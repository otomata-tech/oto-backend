"""Banc de `test_rapports_requete_recue.py`, dans son propre processus : la vraie
`init_sentry()` et toutes les intégrations du SDK. Écrit en JSON les rapports partis."""
from __future__ import annotations

import json
import logging
import os
import sys

import sentry_sdk
from sentry_sdk.transport import Transport
from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.routing import Route
from starlette.testclient import TestClient

from oto_mcp import sentry_setup


class _Local(Transport):
    recus: list = []

    def capture_envelope(self, envelope):
        # L'enveloppe entière : son en-tête, les rapports, les compteurs de sessions.
        self.recus.append({"enveloppe": json.loads(json.dumps(envelope.headers, default=str))})
        for item in envelope.items:
            if item.payload.json is not None:
                self.recus.append(json.loads(json.dumps(item.payload.json, default=str)))


async def _panne(request):
    await request.json()
    raise RuntimeError("panne d'essai")


async def _ligne(request):
    logging.getLogger("essai").error("refus d'essai")
    return JSONResponse({})


async def _ok(request):
    await request.json()
    return JSONResponse({})


def main(entetes: str, adresse: str) -> None:
    os.environ["OTO_SENTRY_DSN"] = "https://x@example.invalid/1"
    vrai = sentry_sdk.init
    sentry_setup.sentry_sdk.init = lambda **kw: vrai(**{**kw, "transport": _Local()})
    sortie = {}
    for taux in ("0", "1"):
        os.environ["OTO_SENTRY_TRACES_SAMPLE_RATE"] = taux
        assert sentry_setup.init_sentry() is True
        # Après l'initialisation, comme au démarrage : le SDK y lit le modèle des routes.
        app = Starlette(routes=[Route(f"/{f.__name__}", f, methods=["POST"])
                                for f in (_panne, _ligne, _ok)])
        client = TestClient(app, raise_server_exceptions=False, client=(adresse, 4321))
        for route in ("_panne", "_ligne", "_ok"):
            _Local.recus = []
            client.post(f"/{route}?" + json.loads(entetes)["query"],
                        headers=json.loads(entetes)["headers"], json={})
            sentry_sdk.flush()
            sortie[f"{route} {taux}"] = _Local.recus
    print(json.dumps(sortie))


if __name__ == "__main__":
    main(*sys.argv[1:])
