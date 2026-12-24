"""Banc de `test_rapports_appels_sortants.py`, dans son propre processus : les intégrations
du SDK, une fois actives, le restent. Écrit en JSON les rapports partis, par client."""
from __future__ import annotations

import asyncio
import http.server
import json
import logging
import os
import sys
import threading
import urllib.request

import httpx
import requests
import sentry_sdk
import urllib3
from sentry_sdk.transport import Transport
from starlette.applications import Starlette
from starlette.responses import PlainTextResponse
from starlette.routing import Route
from starlette.testclient import TestClient

from oto_mcp import sentry_setup


class _Amont(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("content-length", "2")
        self.end_headers()
        self.wfile.write(b"ok")

    def log_message(self, *a):
        pass


class _Local(Transport):
    recus: list[dict] = []

    def capture_envelope(self, envelope):
        for item in envelope.items:
            if item.payload.json is not None and "event_id" in item.payload.json:
                self.recus.append(json.loads(json.dumps(item.payload.json, default=str)))


def main(chemin: str, cle: str) -> None:
    os.environ.update(OTO_SENTRY_DSN="https://x@example.invalid/1",
                      OTO_SENTRY_TRACES_SAMPLE_RATE="1")
    logging.getLogger("httpx").setLevel(logging.INFO)
    vrai = sentry_sdk.init
    sentry_setup.sentry_sdk.init = lambda **kw: vrai(**{**kw, "transport": _Local()})
    assert sentry_setup.init_sentry() is True

    amont = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Amont)
    threading.Thread(target=amont.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{amont.server_port}{chemin}"

    async def _httpx_async():
        async with httpx.AsyncClient() as c:
            await c.get(url)

    clients = {
        "httpx": lambda: httpx.get(url),
        "httpx, asynchrone": lambda: asyncio.run(_httpx_async()),
        "requests": lambda: requests.get(url),
        "urllib3": lambda: urllib3.PoolManager().request("GET", url),
        "urllib": lambda: urllib.request.urlopen(url).read(),
    }

    def route(request):
        clients[request.query_params["client"]]()
        raise RuntimeError("panne d'essai")

    http_ = TestClient(Starlette(routes=[Route("/r", route)]), raise_server_exceptions=False)
    sortie = {}
    for nom in clients:
        _Local.recus = []
        http_.get("/r", params={"client": nom})
        sentry_sdk.flush()
        sortie[nom] = _Local.recus
    _Local.recus = []
    logging.getLogger("essai").error("refus de %s (%s)", f"https://a.test/v1?api_key={cle}", 401)
    sentry_sdk.flush()
    print(json.dumps({"journal": _Local.recus, "hote": f"http://127.0.0.1:{amont.server_port}", "recus": sortie}))


if __name__ == "__main__":
    main(*sys.argv[1:])
