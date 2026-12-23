"""Actions décrites du connecteur « api » : le chemin est vérifié avant l'appel.

La règle est la même (`custom_ops.path_fault`) pour le chemin fixe d'une action, pour un
argument, pour le chemin rempli et pour l'appel brut. Le client est le vrai, son envoi est
remplacé : un refus n'émet rien.
"""
from __future__ import annotations

import time
from urllib.parse import quote

import pytest
import requests

from oto_mcp import custom_ops as co
from oto_mcp.connectors import api_apps, api_operations as store
from oto_mcp.mcp_errors import McpError
from tests.test_api_ops_tools import _act, _lire, _sans_application, compte  # noqa: F401

BASE = "https://payroll.example.test/api/public/v1"


def _encode(texte: str, fois: int) -> str:
    """Tout en `%XX`, puis le `%` encodé à son tour."""
    texte = "".join(f"%{ord(c):02x}" for c in texte)
    for _ in range(fois - 1):
        texte = quote(texte, safe="")
    return texte


#: Un segment refusé partout : chemin fixe, argument, appel brut.
REFUSES = ["..", ".", "..;", "..;a=b", "..%3b", "..%253b", ".;", ".;x", "%2e.", "..%3Bx",
           "..?x", "..#x", "..%3Fx", ".%23", "..%253Fx",
           *(_encode("..", n) for n in (1, 2, 3, 4)), _encode("..;", 2)]
#: Un argument qui ne remplit pas un segment et un seul, est blanc ou porte un caractère de
#: contrôle.
PAS_UN_SEGMENT = ["", ";x", "a/b", "a\\b", "a%2Fb", "a%5Cb", "a%252fb", "..\\x", "x;/../y",
                  _encode("..", 15),
                  " ", "   ", "\u00a0", "\u202f \ufeff", "%20", "%2520", "..\t", "a\tb", "a\nb",
                  "a\x00", "\x85", "a%09", "a%250a", "%00", "a%c2%85", "a\ud800"]
LEGITIMES = ["org 1", "a;b", "a;..", "50%", "100%25", "a..b", "..a", "a..", "...", "é€", "a:b@c",
             "2026-10", "~x", "{id}", "a+b", "C#", "1?", "Pourquoi ?", "#general", "a?..", "?",
             " org 1 ", "12\u00a0", "\u00a012", "Dupont\u00a0SA", "50% de remise", "a%20b", "10%2009"]


def _action(nom, methode, chemin, *arguments):
    return {"name": nom, "description": "d", "method": methode, "path": chemin,
            "input": {"type": "object",
                      "properties": {a: {"type": "string"} for a in arguments},
                      "required": list(arguments)}}


@pytest.fixture
def envois(monkeypatch, compte):  # noqa: F811
    """Les requêtes émises, `(verbe, adresse sur le fil)` ; la carte porte une lecture et
    une suppression."""
    faits: list[tuple[str, str]] = []

    def envoi(self, requete, **_):
        faits.append((requete.method, requete.url))
        r = requests.Response()
        r.status_code, r._content, r.request, r.url = 200, b"{}", requete, requete.url
        return r
    monkeypatch.setattr(requests.Session, "send", envoi)
    compte["configs"]["paie"].update(variables={}, operations=[
        _action("lire", "GET", "/clients/{id}/notes", "id"),
        _action("supprimer", "DELETE", "/clients/{id}/notes", "id")])
    return faits


@pytest.mark.parametrize("operation", ["lire", "supprimer"])
@pytest.mark.parametrize("valeur", REFUSES + PAS_UN_SEGMENT)
def test_un_argument_refuse_ne_part_pas(envois, operation, valeur):
    with pytest.raises(McpError) as e:
        _act("call", operation=operation, args={"id": valeur})
    assert envois == []
    message = str(e.value)
    assert "argument `id`" in message and "pass the id or name alone" in message
    assert not co._CONTROL.search(message)


@pytest.mark.parametrize("operation, verbe", [("lire", "GET"), ("supprimer", "DELETE")])
@pytest.mark.parametrize("valeur", LEGITIMES)
def test_une_valeur_ordinaire_part_a_l_identique(envois, operation, verbe, valeur):
    _act("call", operation=operation, args={"id": valeur})
    assert envois == [(verbe, f"{BASE}/clients/{quote(valeur, safe='')}/notes")]


@pytest.mark.parametrize("verbe", ["GET", "DELETE"])
@pytest.mark.parametrize("segment", REFUSES + ["a\\..\\b", "a%2F..%2Fb", "a%5c..", "x;%2f.."])
def test_un_chemin_brut_refuse_ne_part_pas(envois, verbe, segment):
    with pytest.raises(McpError, match="segment|carries no"):
        _act("request", method=verbe, path=f"/clients/{segment}/x")
    assert envois == []


@pytest.mark.parametrize("chemin", ["/a;b=1/c", "/files/a%2Fb", "/a//b/", "/a..b/..c", "/50%25",
                                    "/a:run", "/%C3%A9"])
def test_un_chemin_ordinaire_part_a_l_identique(envois, compte, chemin):  # noqa: F811
    _act("request", method="GET", path=chemin)
    compte["configs"]["paie"]["operations"] = co.validate_operations(
        [_action("fixe", "DELETE", chemin)])
    _act("call", operation="fixe")
    assert envois == [("GET", BASE + chemin), ("DELETE", BASE + chemin)]


@pytest.mark.parametrize("modele, args, noms", [
    ("/x/.%2{a}/y", {"a": "e"}, ["a"]),
    ("/x/{a}{b}/y", {"a": "%2", "b": "e."}, ["a", "b"]),
    ("/x/a%2F.{a}{b}", {"a": "%2", "b": "e"}, ["a", "b"]),
])
def test_le_chemin_rempli_est_juge_entier(envois, compte, modele, args, noms):  # noqa: F811
    """Chaque valeur est admise seule, pas le chemin rempli."""
    compte["configs"]["paie"]["operations"] = co.validate_operations(
        [_action("deux", "DELETE", modele, *args)])
    with pytest.raises(McpError) as e:
        _act("call", operation="deux", args=args)
    assert envois == []
    assert f"argument(s) {', '.join(f'`{n}`' for n in noms)} fill" in str(e.value)


@pytest.mark.parametrize("segment", REFUSES)
def test_un_chemin_fixe_se_refuse_a_l_enregistrement(segment):
    with pytest.raises(co.OperationsInvalid, match="write it in its plain form|carries no"):
        co.validate_operations([_action("a", "GET", f"/v1/{segment}/x")])


@pytest.mark.parametrize("valeur", ["%" + "25" * 1_000_000 + "2e", "%" + "25" * 60 + "2e."])
def test_un_texte_encode_sans_fin_est_refuse_sans_attendre(envois, valeur):
    debut = time.monotonic()
    with pytest.raises(McpError, match="percent-encoded too many times") as e:
        _act("call", operation="supprimer", args={"id": valeur})
    assert len(str(e.value)) < 400
    with pytest.raises(McpError, match="percent-encoded too many times"):
        _act("request", method="DELETE", path=f"/clients/{valeur}")
    assert envois == [] and time.monotonic() - debut < 5


# ── une action enregistrée avant la règle ───────────────────────────────────────────

ANCIENNE = _action("ancienne", "DELETE", "/v1/.;/x")


@pytest.fixture
def carte(envois, compte):  # noqa: F811
    lire = compte["configs"]["paie"]["operations"][0]
    compte["configs"]["paie"]["operations"] = [lire, ANCIENNE]
    return lire


def _enregistrees(compte):  # noqa: F811
    return compte["configs"]["paie"]["operations"]


def test_l_action_se_lit_et_c_est_son_appel_qui_est_refuse(carte, envois, compte):  # noqa: F811
    compte["compte"] = "paie"
    assert [o["name"] for o in _lire(op="list")["operations"]] == ["lire", "ancienne"]
    with pytest.raises(McpError) as e:
        _act("call", operation="ancienne")
    assert envois == []
    assert "saved `path` of `ancienne`" in str(e.value) and "set_definition" in str(e.value)
    _act("call", operation="lire", args={"id": "1"})
    assert len(envois) == 1


def test_la_carte_et_ses_autres_actions_se_corrigent(carte, compte):  # noqa: F811
    corrigee = {**carte, "description": "Mieux."}
    _act("set_definition", label="Autre nom", operations=[corrigee, ANCIENNE])
    assert _enregistrees(compte) == [corrigee, ANCIENNE]
    store.save("org", "35", "paie", [carte, {**ANCIENNE, "description": "Vieux."}])
    assert _enregistrees(compte)[1]["description"] == "Vieux."


def test_l_action_se_corrige_ou_se_retire(carte, compte):  # noqa: F811
    _act("set_definition", operations=[carte, {**ANCIENNE, "path": "/v1/x"}])
    assert _enregistrees(compte)[1]["path"] == "/v1/x"
    _act("set_definition", operations=[carte])
    assert _enregistrees(compte) == [carte]


def test_un_autre_chemin_fautif_ne_s_ajoute_pas(carte, compte):  # noqa: F811
    with pytest.raises(McpError, match="write it in its plain form"):
        _act("set_definition", operations=[ANCIENNE, _action("b", "GET", "/v2/.;/x")])
    assert _enregistrees(compte) == [carte, ANCIENNE]


def test_une_application_garde_la_meme_souplesse():
    saved = {"operations": [ANCIENNE]}
    rendue = api_apps.valider_definition({"operations": [ANCIENNE]}, {}, saved=saved)
    assert [o["path"] for o in rendue["operations"]] == [ANCIENNE["path"]]
    with pytest.raises(api_apps.AppRefused, match="write it in its plain form"):
        api_apps.valider_definition({"operations": [ANCIENNE]}, {}, saved=None)
