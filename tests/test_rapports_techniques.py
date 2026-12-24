"""Un rapport technique n'inclut pas le contenu de la requête.

Vraie application Starlette, vraie `init_sentry()`, envoi remplacé par un transport local.
Deux barrières, chacune essayée sans l'autre : le réglage du SDK, et le filtre avant envoi."""
from __future__ import annotations

import json

import pytest
import sentry_sdk
from sentry_sdk.integrations.starlette import StarletteIntegration
from sentry_sdk.transport import Transport
from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.routing import Route
from starlette.testclient import TestClient

from oto_mcp import sentry_setup

VALEUR = "contenu-d-essai-0123456789"
CORPS = {"simple": {"champ": VALEUR}, "imbriqué": {"champs": {"a": [{"b": VALEUR}]}}}
#: (route, taux, en-têtes de la requête)
CAS = {
    "panne": ("/panne", "0", {}),
    "réussite 1": ("/ok", "1", {}),
    "réussite 2": (
        "/ok", "0", {"sentry-trace": f"{'a' * 32}-{'b' * 16}-1"}),
}


class _Local(Transport):
    def __init__(self):
        super().__init__()
        self.recus: list[dict] = []

    def capture_envelope(self, envelope):
        for item in envelope.items:
            if item.payload.json is not None:
                self.recus.append(json.loads(json.dumps(item.payload.json, default=str)))


async def _panne(request):
    await request.json()
    raise RuntimeError("panne d'essai")


async def _ok(request):
    await request.json()
    return JSONResponse({"ok": True})


@pytest.fixture
def envoyer(monkeypatch):
    """Envoie `corps` à une route et rend les rapports partis. `reglage` et `filtre`
    retirent une barrière."""
    scope = sentry_sdk.get_global_scope()
    avant = scope.client
    vrai_init = sentry_sdk.init

    def _envoyer(route, taux, entetes, corps, *, reglage=True, filtre=True):
        local = _Local()

        def init(**kw):
            if not reglage:
                kw["max_request_body_size"] = "always"
            # Une seule intégration : le SDK n'en retire aucune entre deux essais.
            return vrai_init(**{**kw, "transport": local, "default_integrations": False,
                                "integrations": [StarletteIntegration()]})

        monkeypatch.setattr(sentry_setup.sentry_sdk, "init", init)
        monkeypatch.setattr(sentry_setup, "ignore_logger", lambda nom: None)
        if not filtre:
            monkeypatch.setattr(sentry_setup, "_retirer_le_contenu", lambda event: None)
        monkeypatch.setenv("OTO_SENTRY_DSN", "https://x@example.invalid/1")
        monkeypatch.setenv("OTO_SENTRY_TRACES_SAMPLE_RATE", taux)
        assert sentry_setup.init_sentry() is True
        app = Starlette(routes=[Route("/panne", _panne, methods=["POST"]),
                                Route("/ok", _ok, methods=["POST"])])
        with TestClient(app, raise_server_exceptions=False) as c:
            reponse = c.post(route, json=corps, headers=entetes)
        assert reponse.status_code == (500 if route == "/panne" else 200)
        sentry_sdk.flush()
        return [r for r in local.recus if "request" in r]

    yield _envoyer
    scope.set_client(avant)


@pytest.mark.parametrize("barriere", ["les deux", "réglage seul", "filtre seul"])
@pytest.mark.parametrize("corps", CORPS)
@pytest.mark.parametrize("cas", CAS)
def test_le_contenu_de_la_requete_n_est_pas_joint(envoyer, cas, corps, barriere):
    recus = envoyer(*CAS[cas], CORPS[corps], reglage=barriere != "filtre seul",
                    filtre=barriere != "réglage seul")
    assert recus, "aucun rapport : l'essai ne prouve rien"
    assert VALEUR not in json.dumps(recus, ensure_ascii=False)
    assert all("method" in r["request"] for r in recus)
