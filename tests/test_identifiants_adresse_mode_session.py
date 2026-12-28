"""Mode `session` : les identifiants de l'adresse servent à côté du compte de la carte. La
bibliothèque ne lit jamais qu'une adresse sans eux. Aucun réseau."""
from __future__ import annotations

import json

import pytest

from tests.test_identifiants_adresse_de_carte import (  # noqa: F401 — fixtures
    CARTE, PORTE, _client, amont, pot)

ETAPES = {"login": {"path": "/entree"}, "follow": {"field": "suite"},
          "hosts": ["autre.example"]}


@pytest.fixture
def adresses_lues(monkeypatch):
    from oto.tools.http import session as lib
    lues, construire = [], lib.SessionLogin.__init__

    def noter(self, base_url, *a, **k):
        lues.append(base_url)
        construire(self, base_url, *a, **k)
    monkeypatch.setattr(lib.SessionLogin, "__init__", noter)
    return lues


@pytest.mark.parametrize("suite,porte", [
    ("https://carte.example/fin", True), ("/fin", True),
    ("https://autre.example/fin", False), ("http://carte.example/fin", False)])
def test_ils_ne_partent_que_vers_la_carte(amont, pot, adresses_lues, suite, porte):  # noqa: F811
    amont.reponses["carte.example/entree"] = (
        200, json.dumps({"suite": suite}), {"Set-Cookie": "s=1"})
    _client(auth_mode="session", username="a", password="b",
            session=json.dumps(ETAPES)).request("GET", "/x")
    entree, fin, lecture = amont.envois
    assert entree[1]["Authorization"] == lecture[1]["Authorization"] == PORTE
    assert fin[1].get("Authorization") == (PORTE if porte else None)
    assert adresses_lues == ["https://carte.example"]
    assert all("@" not in url for url, _ in amont.envois)


def test_le_pot_de_cookies_reste_celui_de_la_carte(amont, pot):  # noqa: F811
    amont.reponses["carte.example/entree"] = (200, "{}", {"Set-Cookie": "s=1"})
    _client(auth_mode="session", username="a", password="b",
            session=json.dumps({"login": {"path": "/entree"}})).request("GET", "/x")
    lus, ecrits = pot
    assert lus[0]["base_url"] == CARTE and ecrits and "mot-de-test" not in "".join(ecrits)
