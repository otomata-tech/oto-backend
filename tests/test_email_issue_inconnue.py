"""`email_send` dont la réponse se perd : le mail a pu partir, l'agent ne doit pas lire
« Nothing was sent » et recommencer.

Trois issues par transport : envoyé, refusé à coup sûr (4xx, clé absente, rien d'émis),
inconnu (délai, coupure, 5xx). Le VRAI outil et les VRAIS transports, la vraie enveloppe
d'erreur ; seul `httpx.post` est doublé."""
from __future__ import annotations

import asyncio
import json

import httpx
import pytest

from oto_mcp import email as E

TO, SUJET, CORPS = "quelqu.un@exemple.test", "objet-d-essai", "corps-d-essai"


def _instance(monkeypatch, relais: bool):
    for v in ("OTO_MAILER_URL", "OTO_MAILER_SEND_BEARER", *E._TEM_INSTANCE):
        monkeypatch.delenv(v, raising=False)
    poser = ({"OTO_MAILER_URL": "https://relais.test/api/send", "OTO_MAILER_SEND_BEARER": "b"}
             if relais else dict(zip(E._TEM_INSTANCE, ("k", "p", "fr-par"))))
    for k, v in poser.items():
        monkeypatch.setenv(k, v)


@pytest.fixture(params=["resend", "scaleway", "relais", "tem-de-l-instance"])
def appel(request, monkeypatch):
    """`email_send` par ce transport ; `reponse` = ce que rend, ou lève, `httpx.post`."""
    from fastmcp import Client, FastMCP
    from oto_mcp.middleware.error_envelope import ErrorEnvelopeMiddleware
    from oto_mcp.tools import email as T

    commun = request.param in ("relais", "tem-de-l-instance")
    _instance(monkeypatch, relais=request.param == "relais")
    monkeypatch.setenv("OTO_MAIL_FROM", "oto@instance.test")
    monkeypatch.setenv("OTO_CONTACT_TO", "studio@instance.test")
    transport = "mailer" if commun else request.param
    route = {"org_id": None if commun else 1, "connector": None if commun else transport,
             "transport": transport, "from_email": "hello@org.test", "from_name": None,
             "reply_to": None, "quiet_hours": None, "footer": None}
    monkeypatch.setattr(T, "_resolve_route", lambda f: ("logto:x", route))
    monkeypatch.setattr(T.config, "front_for", lambda sub: (None, None))
    monkeypatch.setattr(T.access, "current_org", lambda sub: 1)
    monkeypatch.setattr(T.access, "resolve_api_key", lambda p: ("k", False))
    monkeypatch.setattr(T.access, "resolve_credential_fields",
                        lambda p: {"secret_key": "k", "project_id": "p"})
    monkeypatch.setattr(T.db, "destinataires_communs_du_jour", lambda **kw: 0)
    serveur = FastMCP("t")
    serveur.add_middleware(ErrorEnvelopeMiddleware())
    T.register(serveur)

    def jouer(reponse):
        requetes = []

        def post(url, **kw):
            requetes.append(url)
            if isinstance(reponse, Exception):
                raise reponse
            return reponse
        monkeypatch.setattr(httpx, "post", post)

        async def _appel():
            async with Client(serveur) as c:
                return await c.call_tool("email_send", {
                    "to": TO, "subject": SUJET, "body": CORPS, "force_now": True})
        try:
            return asyncio.run(_appel()).structured_content, requetes
        except Exception as e:  # noqa: BLE001 — l'erreur servie est l'objet de l'essai
            err = getattr(e, "error", None)
            return (str(e), (getattr(err, "data", None) or {}).get("oto") or {}), requetes
    jouer.transport = request.param
    return jouer


def _refus(statut):
    return httpx.Response(statut, json={"name": "validation_error",
                                        "message": f"{TO} {SUJET} {CORPS}"})


def test_envoye(appel):
    rendu, requetes = appel(httpx.Response(200, json={"id": "1"}))
    assert rendu["sent"] is True and len(requetes) == 1


@pytest.mark.parametrize("panne, cause", [
    (httpx.ReadTimeout(TO), "did not answer in time"),
    (httpx.WriteTimeout(TO), "did not answer in time"),
    (httpx.ReadError(TO), "was lost before its answer was read"),
    (httpx.RemoteProtocolError(TO), "was lost before its answer was read"),
    (_refus(500), "answered HTTP 500"),
    (_refus(503), "answered HTTP 503"), (_refus(504), "answered HTTP 504"),
    (_refus(408), "answered HTTP 408")],
    ids=["delai", "delai-ecriture", "coupure", "coupure-protocole", "500", "503", "504",
         "408"])
def test_reponse_perdue_le_mail_a_pu_partir(appel, panne, cause):
    (message, suite), requetes = appel(panne)
    assert "The email MAY have been sent" in message and cause in message
    assert "Do not send it again before checking" in message
    assert "Nothing was sent" not in message and "key" not in message
    assert suite["retryable"] is False and "retry" not in json.dumps(suite.get("hint") or "")
    assert not [p for p in (TO, SUJET, CORPS) if p in message + json.dumps(suite)]
    assert len(requetes) == 1


@pytest.mark.parametrize("panne, cause", [
    (_refus(400), "answered HTTP 400"),
    (_refus(422), "answered HTTP 422"),
    (_refus(429), "answered HTTP 429"),
    (httpx.ConnectError(TO), "could not be opened"),
    (httpx.ConnectTimeout(TO), "could not be opened"),
    (httpx.LocalProtocolError(TO), "could not be written")],
    ids=["400", "422", "429", "connexion", "ouverture", "entete"])
def test_refus_certain_rien_n_est_parti_et_la_cause_est_la_vraie(appel, panne, cause):
    (message, suite), _ = appel(panne)
    assert cause in message and message.rstrip().endswith("Nothing was sent.")
    assert " MAY " not in message and "Check the" not in message
    assert suite["retryable"] is False
    assert not [p for p in (TO, SUJET, CORPS) if p in message]


@pytest.mark.parametrize("statut", [401, 403])
def test_cle_ou_domaine_refuses_disent_quoi_verifier(appel, statut):
    (message, _), _ = appel(_refus(statut))
    assert f"HTTP {statut}" in message and "domain" in message and "key" in message
    assert message.rstrip().endswith("Nothing was sent.")


@pytest.mark.usefixtures("contenus_reduits")
@pytest.mark.parametrize("statut", [422, 500])
def test_le_code_nomme_du_refus_est_dit(appel, statut):
    (message, _), _ = appel(_refus(statut))
    assert f"answered HTTP {statut}, validation_error" in message


def test_relais_sans_cle(appel, monkeypatch):
    if appel.transport != "relais":
        pytest.skip("la clé des autres transports est exigée avant")
    monkeypatch.delenv("OTO_MAILER_SEND_BEARER")
    (message, _), requetes = appel(httpx.Response(200))
    assert "no key" in message and "Nothing was sent." in message and requetes == []


def test_les_autres_appelants_gardent_leur_faux(monkeypatch):
    """Sans `lever`, le contrat best-effort des emails de plateforme ne bouge pas."""
    _instance(monkeypatch, relais=True)
    monkeypatch.setenv("OTO_MAIL_FROM", "oto@instance.test")
    for panne in (httpx.ReadTimeout("t"), httpx.ConnectError("c")):
        monkeypatch.setattr(httpx, "post", lambda *a, _p=panne, **kw: (_ for _ in ()).throw(_p))
        assert E._send(TO, SUJET, CORPS) is False
    monkeypatch.setattr(httpx, "post", lambda *a, **kw: httpx.Response(503))
    assert E._send(TO, SUJET, CORPS) is False


def test_les_formes_que_httpx_donne_vraiment():
    """Une connexion refusée et une réponse jamais lue, par le vrai client sur la boucle
    locale : ce sont ces formes que `lost_answer` doit reconnaître."""
    import socket
    from oto_mcp import lost_answer
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    with pytest.raises(httpx.HTTPError) as refusee:
        httpx.post(f"http://127.0.0.1:{port}/", json={}, timeout=2, trust_env=False)
    assert lost_answer.never_sent(refusee.value)
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        s.listen()
        with pytest.raises(httpx.HTTPError) as muette:
            httpx.post(f"http://127.0.0.1:{s.getsockname()[1]}/", json={}, timeout=0.3,
                       trust_env=False)
    assert not lost_answer.never_sent(muette.value)
    with pytest.raises(Exception) as entete:
        httpx.post("http://127.0.0.1:1/", headers={"Authorization": "Bearer é"}, json={},
                   trust_env=False)
    assert lost_answer.never_sent(entete.value)
