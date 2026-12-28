"""Dropcontact : l'identifiant d'un lot est jugé avant la clé.

Aucun accès réseau : l'envoi de `requests` est remplacé.
"""
from __future__ import annotations

import asyncio
import json
import string
import sys
import unicodedata
from urllib.parse import unquote, urlsplit

import pytest
import requests
from fastmcp import FastMCP
from requests.adapters import HTTPAdapter

from oto_mcp import access, path_ids
from oto_mcp.db.usage import BILLABLE_JOB_ARGS
from oto_mcp.mcp_errors import McpError
from oto_mcp.tools import dropcontact

ID = "qzmxkpvlrtdnhwa"
ADMIS = ["a;b", ID, "2db5ea61-1752-42cf-8ea1-ab1da060cd0a", "Ab3_" * 2, "x", "a" * 512, "..a", "a..", "a.b:c;d=e+f@g",
         "lot-é", "批次1", "".join(c for c in string.punctuation if c not in "/?#%\\")]
#: Un critère de refus, ses valeurs.
REFUSES = {
    "barre": [f"{ID}/", f"{ID}/../x", "../x", f"/{ID}", f"https://api.dropcontact.com/v1/enrich/all/{ID}"],
    "barre inverse": [f"{ID}\\x", "..\\x"],
    "pourcent": [f"{ID}%2f..", "%2e%2e", f"{ID}%"],
    "requête": [f"{ID}?", f"{ID}?forceResults=true"],
    "fragment": [f"{ID}#", f"{ID}#x"],
    "espace": [f"{ID}{c}{ID}" for c in " \t\n\r\x0b\x0c\x1c\x85\xa0\u1680\u2009\u2028\u2029\u202f\u3000"],
    "caractère de contrôle": [f"{ID}{c}{ID}" for c in "\x00\x1b\x7f\x9f"],
    "largeur nulle": [f"{ID}{c}{ID}" for c in "\xad\u034f\u200b\u200c\u200d\u2060\ufeff"],
    "marque de sens": [f"{ID}{c}{ID}" for c in "\u061c\u200e\u200f\u202a\u202e\u2066\u2069"],
    "autre invisible": [f"{ID}{c}{ID}" for c in "\u115f\u1160\u3164\uffa0\u2800\ufe0f\U000e0061\ud800\ue000"],
    "longueur": ["a" * 513],
    "vide": ["", " ", "\n", "\u00a0"],
    "points seuls": [".", "..", "...", " .. ", "." * 512],
    "points seuls avant un point-virgule": ["..;", ".;", "..;a=b"],
}


@pytest.fixture
def banc(monkeypatch):
    """Les requêtes parties et le nombre de clés résolues."""
    class _Envois(list):
        cles = 0
    banc = _Envois()

    def cle(*a, **k):
        banc.cles += 1
        return ("k", False)

    def envoyer(self, demande, **kw):
        banc.append((demande.method, demande.url))
        r = requests.Response()
        r.status_code, r.url, r.request = 200, demande.url, demande
        r._content = json.dumps({"success": True, "data": [], "credits_left": 3}).encode()
        return r
    monkeypatch.setattr(access, "resolve_api_key", cle)
    monkeypatch.setattr(HTTPAdapter, "send", envoyer)
    return banc


def _resultat(request_id, **k):
    m = FastMCP("banc")
    dropcontact.register(m)
    return asyncio.run(m.get_tool("dropcontact_result")).fn(request_id=request_id, **k)


@pytest.mark.parametrize("force, suite", [(False, ""), (True, "?forceResults=true")])
@pytest.mark.parametrize("donne", ADMIS)
def test_l_identifiant_part_tel_quel(banc, donne, force, suite):
    assert _resultat(donne, force_results=force) == {"done": True, "credits_left": 3, "profiles": []}
    (methode, adresse), = banc
    prefixe = "https://api.dropcontact.com/v1/enrich/all/"
    partie = adresse.removeprefix(prefixe).removesuffix(suite)
    assert methode == "GET" and adresse == f"{prefixe}{partie}{suite}"
    # Un seul segment, sans requête ni fragment à lui, et c'est la valeur donnée.
    assert urlsplit(prefixe + partie).path == urlsplit(prefixe).path + partie
    assert "/" not in partie and unquote(partie) == donne


@pytest.mark.parametrize("donne", [f" {ID}", f"{ID}\n", f"\t{ID}\u00a0 "])
def test_les_espaces_autour_tombent(banc, donne):
    _resultat(donne)
    assert banc == [("GET", f"https://api.dropcontact.com/v1/enrich/all/{ID}")]
    # Le journal garde la valeur donnée : elle ne doit compter pour rien.
    assert "request_id" not in BILLABLE_JOB_ARGS


@pytest.mark.parametrize("force", [False, True])
@pytest.mark.parametrize("critere", REFUSES)
def test_toute_autre_valeur_est_refusee_avant_la_cle(banc, critere, force):
    for donne in REFUSES[critere]:
        with pytest.raises(McpError, match="`request_id`.*not sent.*dropcontact_enrich"):
            _resultat(donne, force_results=force)
        assert banc == [] and banc.cles == 0, ascii(donne)


def test_aucun_caractere_admis_n_est_invisible():
    admis = [c for c in map(chr, range(sys.maxunicode + 1)) if path_ids.AS_GIVEN.fullmatch("a" + c)]
    assert {c for c in map(chr, range(128)) if c.isprintable()} - set(admis) == set(" /\\%?#")
    assert {unicodedata.category(c)[0] for c in admis if ord(c) > 127} == {"L", "N"}
    # Les seules lettres sans dessin.
    assert not {"\u115f", "\u1160", "\u3164", "\uffa0"} & set(admis)
