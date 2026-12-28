"""Connecteur « api » : un chemin reste sous l'adresse de base de la carte ; tout autre
chemin part tel qu'il est écrit."""
from __future__ import annotations

import pytest

from oto_mcp.tools import api as outil_api
from tests._client_hors_reseau import appeler, envois  # noqa: F401

BASE = "https://a.test/v1"


@pytest.fixture
def carte(monkeypatch, envois):  # noqa: F811
    champs = {"base_url": BASE, "auth_mode": "bearer", "token": "k",
              "doc_path": "/openapi.json"}
    ligne = type("Ligne", (), {"fields": champs, "entity_type": "org", "entity_id": "1",
                               "account": None})()
    monkeypatch.setattr(outil_api, "_resolve", lambda: ligne)
    import requests
    monkeypatch.setattr(outil_api, "_session", lambda *a, **k: requests.Session())
    monkeypatch.setattr(outil_api.egress, "check_url", lambda *a, **k: None)
    return champs


@pytest.mark.parametrize("chemin", ["/clients/", "/clients//12", "/clients?x=1&y=2",
                                    "/files/a%2Fb", "/v2/a..b", "/x?vers=../y", "/t:run",
                                    "/%C3%A9t%C3%A9", "/a;b=1/c,d", "/a%2Fb;v=1"])
def test_un_chemin_part_tel_qu_il_est_ecrit(carte, envois, chemin):  # noqa: F811
    for outil in ("api_get", "api_post"):
        refuse, texte, _ = appeler("api", outil, path=chemin)
        assert refuse is False, texte
    assert [a for _, a in envois] == [BASE + chemin] * 2


@pytest.mark.parametrize("chemin", ["/../admin", "/a/../../admin", "/./a", "/%2e%2e/admin",
                                    "/a/..", "/..;/x", "/..;a=b/x", "/..%3b/x", "/.;/x",
                                    "/%252e%252e/x", "/%2525252e%2525252e/x", "/..\\x"])
@pytest.mark.parametrize("outil", ["api_get", "api_post"])
def test_un_chemin_qui_sort_de_la_base_est_une_entree_invalide(carte, envois, outil, chemin):  # noqa: F811
    refuse, texte, connus = appeler("api", outil, path=chemin)
    assert refuse and envois == []
    assert "path must not hold" in texte and "relative to base_url" in texte
    assert "path" in connus and "Internal" not in texte


def test_un_chemin_encode_sans_fin_est_une_entree_invalide(carte, envois):  # noqa: F811
    refuse, texte, _ = appeler("api", "api_get", path="/%" + "25" * 100_000)
    assert refuse and envois == []
    assert "path is percent-encoded too many times" in texte and len(texte) < 400


def test_la_route_de_documentation_nomme_la_carte(carte, envois):  # noqa: F811
    carte["doc_path"] = "/../openapi.json"
    refuse, texte, _ = appeler("api", "api_doc")
    assert refuse and envois == []
    assert "`doc_path`, set on its card" in texte and "must not hold" in texte
