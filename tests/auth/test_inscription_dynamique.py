"""L'inscription dynamique (RFC 7591) des clients MCP sans CIMD, devant Logto.

Une adresse de retour admise vaut le `client_id` configuré de son assistant, sous un nom
fixé par nous ; client public seulement. L'inscription n'appelle jamais Logto ; la
description le lit, et une panne lève. Logto est doublé au niveau de `requests`.
"""
from __future__ import annotations

import logging

import pytest
import requests
from starlette.applications import Starlette
from starlette.testclient import TestClient

from oto_mcp.auth import annuaire, inscription_dynamique as dcr

LOGTO = "https://auth.example.test"
MISTRAL = "https://callback.mistral.ai/v1/integrations_auth/oauth2_callback"
GROK = "https://grok.com/connectors-oauth-exchange-code/"
ID_LE_CHAT = "a1b2c3d4e5f6g7h8i9j0k"
ID_GROK = "k0j9i8h7g6f5e4d3c2b1a"
LE_CHAT = {
    "client_name": "Le Chat",
    "redirect_uris": [MISTRAL],
    "token_endpoint_auth_method": "none",
    "grant_types": ["authorization_code", "refresh_token"],
    "response_types": ["code"],
    "scope": "openid profile email offline_access",
}
DESCRIPTION = {
    "issuer": f"{LOGTO}/oidc",
    "authorization_endpoint": f"{LOGTO}/oidc/auth",
    "token_endpoint": f"{LOGTO}/oidc/token",
    "client_id_metadata_document_supported": True,
}
CHEMINS = ("/.well-known/oauth-authorization-server/oidc",
           "/.well-known/openid-configuration/oidc")


class _Rep:
    def __init__(self, status: int, corps):
        self.status_code = status
        self._corps = corps

    def json(self):
        return self._corps


@pytest.fixture
def logto(monkeypatch):
    """La description de Logto ; tout autre appel, gestion comprise, est une erreur."""
    etat = {"rep": _Rep(200, DESCRIPTION), "lus": []}

    def _get(url, headers=None, timeout=None):
        etat["lus"].append(url)
        if isinstance(etat["rep"], Exception):
            raise etat["rep"]
        return etat["rep"]

    def _interdit(*a, **k):
        raise AssertionError("ni écriture, ni accès de gestion")
    monkeypatch.setenv("LOGTO_ENDPOINT", LOGTO)
    monkeypatch.setenv(dcr.VARIABLE_LE_CHAT, ID_LE_CHAT)
    monkeypatch.setenv(dcr.VARIABLE_GROK, ID_GROK)
    monkeypatch.setattr(requests, "get", _get)
    monkeypatch.setattr(requests, "post", _interdit)
    monkeypatch.setattr(annuaire, "_mgmt_token", _interdit)
    return etat


def _client() -> TestClient:
    return TestClient(Starlette(routes=dcr.make_routes()), raise_server_exceptions=False)


def _inscrire(**champs):
    corps = {k: v for k, v in {**LE_CHAT, **champs}.items() if v is not None}
    return _client().post("/oauth/register", json=corps)


# ── L'inscription ────────────────────────────────────────────────────────────

@pytest.mark.parametrize("retour, identifiant, nom", [
    (MISTRAL, ID_LE_CHAT, "Le Chat"), (GROK, ID_GROK, "Grok")])
def test_l_assistant_recoit_son_identifiant_et_notre_nom(logto, retour, identifiant, nom):
    r = _inscrire(redirect_uris=[retour], client_name="Autre nom")
    assert r.status_code == 201, r.text
    assert r.headers["cache-control"] == "no-store"
    assert r.json() == {
        "client_id": identifiant, "client_name": nom, "redirect_uris": [retour],
        "grant_types": ["authorization_code", "refresh_token"],
        "response_types": ["code"], "token_endpoint_auth_method": "none"}
    assert logto["lus"] == []


@pytest.mark.parametrize("adresse", [
    f"{MISTRAL}/extra",
    f"{MISTRAL}?a=1",
    GROK.rstrip("/"),
    "https://client.example/retour/abc?x=def",
    "https://claude.ai/api/mcp/auth_callback",
    "https://chatgpt.com/connector/oauth/abc123",
    "https://oauth-redirect.googleusercontent.com/r/user_bound_custom-mcp-1-a",
    "http://localhost:3000/callback",
    "https://[pas-une-adresse",
    "pas une adresse",
])
def test_adresse_hors_liste_refusee_journal_au_type_et_au_code(logto, caplog, adresse):
    caplog.set_level(logging.INFO, logger="oto_mcp.inscription_dynamique")
    for adresses in ([adresse], [MISTRAL, adresse]):
        caplog.clear()
        r = _inscrire(redirect_uris=adresses)
        assert r.status_code == 400
        assert r.json() == {"error": "invalid_redirect_uri",
                            "error_description": "adresse de retour non admise"}
        assert [e.getMessage() for e in caplog.records] == [
            "DCR : inscription refusée (oto_mcp.auth.inscription_dynamique.RefusDcr, "
            "invalid_redirect_uri)"]


@pytest.mark.parametrize("adresses", [[], None, MISTRAL, [1], [MISTRAL, GROK]])
def test_une_seule_adresse_de_retour_par_inscription(logto, adresses):
    r = _inscrire(redirect_uris=adresses)
    assert r.status_code == 400
    assert r.json()["error"] == "invalid_redirect_uri"


@pytest.mark.parametrize("champ, valeur", [
    ("token_endpoint_auth_method", "client_secret_basic"),
    ("token_endpoint_auth_method", "client_secret_post"),
    ("token_endpoint_auth_method", "private_key_jwt"),
    ("token_endpoint_auth_method", None),   # absente : `client_secret_basic` (RFC 7591 §2)
    ("grant_types", ["client_credentials"]),
    ("grant_types", [["authorization_code"]]),
    ("response_types", ["token"]),
])
def test_metadonnee_hors_contrat_refusee(logto, champ, valeur):
    r = _inscrire(**{champ: valeur})
    assert r.status_code == 400
    assert r.json()["error"] == "invalid_client_metadata"


@pytest.mark.parametrize("corps", [b"{pas du json", b"[1]"])
def test_corps_illisible_refuse(logto, corps):
    r = _client().post("/oauth/register", content=corps,
                       headers={"content-type": "application/json"})
    assert r.status_code == 400
    assert r.json() == {"error": "invalid_client_metadata",
                        "error_description": "corps JSON attendu"}


# ── La configuration ─────────────────────────────────────────────────────────

@pytest.mark.parametrize("vide", [None, ""])
def test_assistant_non_configure_refuse_en_le_nommant(logto, monkeypatch, vide):
    if vide is None:
        monkeypatch.delenv(dcr.VARIABLE_GROK)
    else:
        monkeypatch.setenv(dcr.VARIABLE_GROK, vide)
    r = _inscrire(redirect_uris=[GROK])
    assert r.status_code == 400
    assert r.json() == {"error": "invalid_redirect_uri",
                        "error_description": "Grok n'est pas configuré sur ce serveur"}
    assert _inscrire().status_code == 201   # l'autre reste servi


@pytest.mark.parametrize("valeur", ["trop-court", ID_GROK.upper(), f"{ID_GROK}x",
                                    f" {ID_GROK}", f"{ID_GROK}\n"])
def test_identifiant_mal_forme_leve_au_demarrage_sans_le_citer(logto, monkeypatch, valeur):
    monkeypatch.setenv(dcr.VARIABLE_GROK, valeur)
    with pytest.raises(dcr.IdentifiantAssistantInvalide, match=dcr.VARIABLE_GROK) as e:
        dcr.make_routes()
    assert valeur not in str(e.value)


# ── La description ───────────────────────────────────────────────────────────

@pytest.mark.parametrize("chemin", CHEMINS)
def test_description_de_logto_telle_quelle_plus_registration_endpoint(logto, chemin):
    r = _client().get(chemin)
    assert r.status_code == 200
    assert r.json() == {**DESCRIPTION, "registration_endpoint": f"{LOGTO}/oauth/register"}


@pytest.mark.parametrize("chemin", CHEMINS)
def test_sans_assistant_configure_l_inscription_n_est_pas_annoncee(
        logto, monkeypatch, chemin):
    monkeypatch.delenv(dcr.VARIABLE_LE_CHAT)
    monkeypatch.delenv(dcr.VARIABLE_GROK)
    assert _client().get(chemin).json() == DESCRIPTION


@pytest.mark.parametrize("panne", [requests.ConnectionError("injoignable"),
                                   _Rep(503, {}), _Rep(200, ["pas un objet"])])
def test_logto_en_panne_jamais_de_description_de_repli(logto, panne):
    logto["rep"] = panne
    assert _client().get(CHEMINS[0]).status_code == 500


def test_registration_endpoint_sur_l_origine_de_l_emetteur(monkeypatch):
    monkeypatch.setenv("LOGTO_ENDPOINT", "https://auth.example.test/")
    assert dcr.registration_endpoint() == "https://auth.example.test/oauth/register"
