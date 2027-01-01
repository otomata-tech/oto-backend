"""Une écriture dont la réponse est perdue : « a pu aboutir, vérifie », jamais « réessaie ».

La vraie enveloppe et le vrai `executer_cible` (la voie d'`oto_call`), les vraies formes
d'erreur ; aucun réseau. Une LECTURE garde mot pour mot les textes et le caractère
réessayable de `classify`."""
from __future__ import annotations

import asyncio

import httpx
import pytest
import requests
from fastmcp import Client, FastMCP
from mcp.types import ErrorData, INVALID_PARAMS

from oto.tools.common.errors import UpstreamHTTPError
from oto_mcp import error_taxonomy as T, lost_answer
from oto_mcp.capabilities._authz import AuthzDenied
from oto_mcp.mcp_errors import McpError, RefusDeCapacite
from oto_mcp.middleware.error_envelope import ErrorEnvelopeMiddleware
from oto_mcp.tools import effets
from oto_mcp.tools.lecture import LECTURE


def _http(statut, methode="POST"):
    return UpstreamHTTPError(statut, {"error": "boom"}, service="x", method=methode)


def _requests_refusee():
    from urllib3.exceptions import MaxRetryError, NewConnectionError
    return requests.ConnectionError(MaxRetryError(None, "/x", NewConnectionError(None, "r")))


PERDUES = {
    "500": lambda: _http(500), "502": lambda: _http(502), "503": lambda: _http(503),
    "504": lambda: _http(504), "408": lambda: _http(408),
    # Une relecture qui échoue APRÈS l'écriture : le classement commun ne sait pas l'ordre.
    "get-503": lambda: _http(503, "GET"),
    "requests-delai": lambda: requests.ReadTimeout("read timed out"),
    "requests-coupure": lambda: requests.ConnectionError("Connection aborted."),
    "httpx-delai": lambda: httpx.ReadTimeout("The read operation timed out"),
    "httpx-coupure": lambda: httpx.RemoteProtocolError("t"),
    "delai": lambda: TimeoutError("timed out"),
    "coupure": lambda: ConnectionResetError("reset"),
}
CERTAINES = {
    "400": lambda: _http(400), "404": lambda: _http(404), "429": lambda: _http(429),
    "requests-refusee": _requests_refusee,
    "requests-ouverture": lambda: requests.ConnectTimeout("timed out"),
    "httpx-ouverture": lambda: httpx.ConnectTimeout("timed out"),
    "httpx-refusee": lambda: httpx.ConnectError("refused"),
    "bug": lambda: KeyError("x"),
}


def _servie(leve, *, nom="acme_do", annotations=None, args=None):
    """Ce que l'agent reçoit de l'outil `nom` quand il lève `leve()`."""
    serveur = FastMCP("t")
    serveur.add_middleware(ErrorEnvelopeMiddleware())

    def outil(op: str = "create"):
        raise leve()
    serveur.tool(outil, name=nom, annotations=annotations)

    async def _appel():
        async with Client(serveur) as c:
            return await c.call_tool(nom, args or {})
    with pytest.raises(Exception) as e:
        asyncio.run(_appel())
    err = e.value.error
    return err.message, err.data["oto"]


@pytest.mark.parametrize("leve", PERDUES.values(), ids=PERDUES)
def test_une_ecriture_sans_reponse_a_pu_aboutir(leve):
    message, suite = _servie(leve)
    assert message.endswith(T.MAY_BE_DONE) and suite["hint"] == T.MAY_BE_DONE_HINT
    assert suite["retryable"] is False
    assert "retry" not in message + suite["hint"]
    assert suite["code"] == T.classify(leve()).code, "la catégorie ne bouge pas"


@pytest.mark.parametrize("leve", [*PERDUES.values(), *CERTAINES.values()],
                         ids=[*PERDUES, *CERTAINES])
def test_une_lecture_garde_son_texte(leve):
    message, suite = _servie(leve, annotations=LECTURE)
    avant = T.classify(leve())
    assert (message, suite["retryable"], suite.get("hint"), suite["code"]) == (
        avant.message, avant.retryable, avant.hint, avant.code)


@pytest.mark.parametrize("leve", CERTAINES.values(), ids=CERTAINES)
def test_un_echec_certain_garde_son_texte(leve):
    message, suite = _servie(leve)
    avant = T.classify(leve())
    assert (message, suite["retryable"], suite.get("hint")) == (
        avant.message, avant.retryable, avant.hint)


def test_certificat_refuse_ou_adresse_illisible_rien_n_est_parti():
    import socket
    import ssl
    from urllib3.exceptions import MaxRetryError, SSLError
    certificat = requests.exceptions.SSLError(MaxRetryError(None, "/x", SSLError(
        ssl.SSLCertVerificationError("self-signed"))))
    for e in (certificat, requests.exceptions.InvalidURL("x"), socket.gaierror("x"),
              ConnectionRefusedError("x"), UnicodeEncodeError("ascii", "é", 0, 1, "x")):
        assert lost_answer.outcome_unknown(e) is False, repr(e)
    coupee = requests.exceptions.SSLError(MaxRetryError(None, "/x", SSLError("EOF")))
    assert lost_answer.outcome_unknown(coupee) is True
    assert lost_answer.outcome_unknown(KeyError("x")) is None


def test_le_geste_vient_de_la_table_des_effets():
    """Outil multiplexé : c'est l'`op` de l'appel qui décide."""
    multiplexe = next(n for n, d in effets.EFFETS.items()
                      if isinstance(d, dict) and "lire" in d and "ecrire" in d
                      and n not in effets.JUGES)
    par_op = effets.classes_par_op(multiplexe)
    lit = next(o for o, c in par_op.items() if c == "lire")
    ecrit = next(o for o, c in par_op.items() if c == "ecrire")
    assert _servie(PERDUES["503"], nom=multiplexe, args={"op": lit})[1]["retryable"] is True
    assert _servie(PERDUES["503"], nom=multiplexe, args={"op": ecrit})[1]["retryable"] is False


def test_un_geste_injugeable_est_une_ecriture(monkeypatch):
    def refuse(*a):
        raise RuntimeError("base injoignable")
    monkeypatch.setattr(effets, "ecrit", refuse)
    message, suite = _servie(PERDUES["503"])
    assert message.endswith(T.MAY_BE_DONE) and suite["retryable"] is False


def test_un_refus_redige_garde_ses_mots():
    """Un refus que l'outil a rédigé, ou celui d'une capacité, sait déjà son issue."""
    def redige():
        try:
            raise requests.ReadTimeout("t")
        except requests.ReadTimeout as e:
            raise McpError(ErrorData(code=INVALID_PARAMS, message="Dit par l'outil.")) from e

    def capacite():
        d = AuthzDenied(503, "sandbox_unavailable", "Pas démarré.")
        e = RefusDeCapacite(ErrorData(code=INVALID_PARAMS, message=d.message,
                                      data={"code": d.code, "status": d.status}))
        e.__cause__ = d
        return e

    class Redige:
        def __call__(self):
            try:
                redige()
            except McpError as e:
                return e
    assert _servie(Redige())[0] == "Dit par l'outil."
    message, suite = _servie(capacite)
    assert message == "Pas démarré." and suite["retryable"] is True


def test_ce_qui_se_rejoue_sans_dommage_se_declare():
    def leve():
        try:
            with lost_answer.retry_is_safe():
                raise _http(503)
        except UpstreamHTTPError as e:
            return e
    assert _servie(leve)[1]["retryable"] is True


def test_une_requete_annulee_par_notre_base_ne_seme_pas_de_doute():
    import psycopg
    leve = lambda: psycopg.errors.LockNotAvailable(  # noqa: E731
        "canceling statement due to lock timeout")
    assert T.classify(leve()).retryable is True
    assert _servie(leve)[1]["retryable"] is True


@pytest.mark.parametrize("annotations, reessayable", [(None, False), (LECTURE, True)],
                         ids=["ecriture", "lecture"])
def test_la_cible_d_un_oto_call_dit_le_doute_dans_son_message(monkeypatch, annotations,
                                                              reessayable):
    """`oto_call` ne rend que le message : le doute doit y être."""
    from oto_mcp.tools import meta

    async def rien(*a, **k):
        return None
    monkeypatch.setattr(meta.outils_du_travail, "exiger", rien)
    monkeypatch.setattr(meta.activation_gate, "require_active", rien)
    monkeypatch.setattr(meta.access_level_gate, "require_covered", rien)
    monkeypatch.setattr(meta, "_clore_cible", rien)
    monkeypatch.setattr(meta.quota_dns, "cle_de", lambda sub: "essai")
    serveur = FastMCP("t")

    def outil():
        raise _http(503)
    serveur.tool(outil, name="acme_do", annotations=annotations)

    async def _jouer():
        tool = await meta.resoudre_outil(serveur, "acme_do")
        return await meta.executer_cible(tool, None, "acme_do", "acme_do", {})
    issue = asyncio.run(_jouer())
    assert issue.ok is False and issue.code == "upstream_5xx"
    assert issue.retryable is reessayable
    assert issue.message.endswith(T.MAY_BE_DONE) is not reessayable


@pytest.mark.parametrize("statut, lit, reessayable", [
    (503, True, True), (503, False, False), (429, True, True), (429, False, True),
    (502, False, False)])
def test_api_generique_n_invite_pas_a_refaire_une_ecriture(statut, lit, reessayable):
    from oto_mcp.tools.api import _upstream_error
    r = requests.Response()
    r.status_code, r._content = statut, b"panne"
    err = _upstream_error(requests.HTTPError(response=r), reads=lit).error
    assert err.data["retryable"] is reessayable
    assert ("retrying is legitimate" in err.message) is reessayable
    assert (T.MAY_BE_DONE in err.message) is (not lit and statut >= 500)
