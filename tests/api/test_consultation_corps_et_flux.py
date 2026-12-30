"""Une réponse en flux servie en consultation : le corps lu par la garde, puis rejoué.

Un VRAI uvicorn, dans son propre processus, sert le vrai `ViewAsMiddleware` sur des
doublures de rôles, sans base. Chaque attente a une limite de temps, et le processus est
arrêté à la fin de chaque essai quoi qu'il arrive.
"""
from __future__ import annotations

import http.client
import json
import multiprocessing
import socket
import time

import pytest

OPERATEUR, CIBLE = "u-operateur", "u-cible"
ENTETES = {"Authorization": "Bearer x", "X-Oto-View-As": CIBLE, "X-Oto-View-As-Write": "1"}
LIMITE_S = 5


def _servir(tuyau) -> None:
    import asyncio

    import uvicorn
    from starlette.applications import Starlette
    from starlette.responses import JSONResponse, StreamingResponse
    from starlette.routing import Route

    from oto_mcp import access, db
    from oto_mcp.api import routes as api_routes

    async def authentifie(request, verifier, **kw):
        return OPERATEUR, None
    api_routes._authenticate = authentifie
    access.get_user_role = lambda sub: "super_admin" if sub == OPERATEUR else "member"
    db.get_user = lambda sub: {"sub": sub}
    access.current_org = lambda sub: 1
    etat = {"ouverts": 0, "fermes": 0}

    async def flux(request):
        corps = await request.body()
        sans_fin = "sans_fin" in request.query_params

        async def morceaux():
            etat["ouverts"] += 1
            try:
                yield corps + b"|"
                n = 0
                while sans_fin or n < 5:
                    await asyncio.sleep(0.1)
                    yield b"."
                    n += 1
            finally:
                etat["fermes"] += 1
        return StreamingResponse(morceaux())

    async def lire_etat(request):
        return JSONResponse(etat)

    # Le chemin d'une route qui déclare `op` : la garde n'en lit le corps que là.
    app = Starlette(routes=[Route("/api/me/projects", flux, methods=["POST"]),
                            Route("/api/etat", lire_etat)])
    prise = socket.socket()
    prise.bind(("127.0.0.1", 0))
    prise.listen()
    tuyau.send(prise.getsockname()[1])
    uvicorn.Server(uvicorn.Config(api_routes.ViewAsMiddleware(app, verifier=None),
                                  log_level="error", lifespan="off")).run(sockets=[prise])


@pytest.fixture
def port():
    ctx = multiprocessing.get_context("spawn")
    ici, la_bas = ctx.Pipe()
    p = ctx.Process(target=_servir, args=(la_bas,), daemon=True)
    p.start()
    try:
        assert ici.poll(60), "le serveur d'essai n'a pas démarré"
        yield ici.recv()
    finally:
        p.kill()
        p.join(LIMITE_S)


def _demander(port: int, corps=None, chemin="/api/me/projects") -> http.client.HTTPConnection:
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=LIMITE_S)
    c.request("POST", chemin, body=corps, headers=ENTETES)
    return c


def _etat(port: int) -> dict:
    """Une autre requête, ordinaire, au même serveur."""
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=LIMITE_S)
    c.request("GET", "/api/etat")
    return json.loads(c.getresponse().read())


def _attendre_ferme(port: int) -> dict:
    fin = time.monotonic() + LIMITE_S
    while (etat := _etat(port))["fermes"] < 1 and time.monotonic() < fin:
        time.sleep(0.05)
    return etat


def _en_morceaux():
    for m in (b'{"te', b'xt":', b'"a"}'):
        yield m
        time.sleep(0.05)


@pytest.mark.parametrize("corps,lu", [
    (b'{"text":"a"}', b'{"text":"a"}'),
    (_en_morceaux, b'{"text":"a"}'),
    (None, b""),
], ids=["entier", "en_morceaux", "vide"])
def test_le_flux_va_jusqu_au_bout(port, corps, lu):
    c = _demander(port, corps() if callable(corps) else corps)
    r = c.getresponse()
    assert r.status == 200 and r.read() == lu + b"|....."
    assert _etat(port) == {"ouverts": 1, "fermes": 1}


def test_le_serveur_repond_aux_autres_pendant_le_flux(port):
    c = _demander(port, b"{}", "/api/me/projects?sans_fin=1")
    r = c.getresponse()
    assert r.read(3) == b"{}|"
    assert _etat(port) == {"ouverts": 1, "fermes": 0}
    assert r.read(2) == b".."


def test_le_client_qui_coupe_ferme_le_flux(port):
    c = _demander(port, b"{}", "/api/me/projects?sans_fin=1")
    r = c.getresponse()
    assert r.read(3) == b"{}|"
    r.close()
    c.close()
    assert _attendre_ferme(port) == {"ouverts": 1, "fermes": 1}


def test_le_client_qui_part_pendant_le_corps_ne_retient_rien(port):
    s = socket.create_connection(("127.0.0.1", port), timeout=LIMITE_S)
    entetes = "".join(f"{k}: {v}\r\n" for k, v in ENTETES.items())
    s.sendall(f"POST /api/me/projects HTTP/1.1\r\nHost: t\r\nContent-Length: 50\r\n{entetes}\r\n"
              .encode() + b'{"te')
    s.close()
    time.sleep(0.2)
    assert _etat(port) == {"ouverts": 0, "fermes": 0}
