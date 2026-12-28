"""FullEnrich : l'identifiant d'un travail est jugé avant la clé.

Aucun accès réseau : l'envoi de `requests` est remplacé.
"""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest
import requests
from fastmcp import FastMCP
from requests.adapters import HTTPAdapter

from oto_mcp import access, calllog
from oto_mcp.db.usage import BILLABLE_JOB_ARGS
from oto_mcp.mcp_errors import McpError
from oto_mcp.tools import fullenrich

ID = "2db5ea61-1752-42cf-8ea1-ab1da060cd0a"
REFUSES = ["", "../x?", "../x#", "x%2f..", "../x", "..", ".", "x", f"{ID}/", f"{ID}?a=1", f"{ID}#", f"{ID}\n",
           f" {ID}", f"{ID}/../x", f"{ID}%2f..", f"/{ID}", f"{ID};a", f"{ID}.", f"{ID}\\x", f"{ID}\x00",
           f"{ID}é", ID[:-1], f"{ID}0", ID.replace("-", ""), ID.replace("2", "g", 1), "a" * 24]


@pytest.fixture
def banc(monkeypatch):
    """Les requêtes parties et le nombre de clés résolues."""
    class _Envois(list):
        cles = 0
    banc = _Envois()

    def cle(*a, **k):
        banc.cles += 1
        return SimpleNamespace(key="k", is_platform=False, mode="org", entity_id="7")

    def envoyer(self, demande, **kw):
        banc.append((demande.method, demande.url))
        r = requests.Response()
        r.status_code, r.url, r.request = 200, demande.url, demande
        r._content = json.dumps({"status": "FINISHED", "data": [], "cost": {"credits": 0}}).encode()
        return r
    monkeypatch.setattr(access, "resolve_credential", cle)
    monkeypatch.setattr(HTTPAdapter, "send", envoyer)
    return banc


def _resultat(enrichment_id):
    m = FastMCP("banc")
    fullenrich.register(m)
    return asyncio.run(m.get_tool("fullenrich_result")).fn(enrichment_id=enrichment_id)


@pytest.mark.parametrize("donne", [ID, ID.upper()])
def test_l_identifiant_part_tel_quel(banc, donne):
    assert _resultat(donne) == {"done": True, "status": "FINISHED", "profiles": []}
    assert banc == [("GET", f"https://app.fullenrich.com/api/v2/contact/enrich/bulk/{donne}")]


@pytest.mark.parametrize("donne", REFUSES)
def test_toute_autre_valeur_est_refusee_avant_la_cle(banc, donne):
    with pytest.raises(McpError, match="`enrichment_id`.*not sent.*fullenrich_enrich_linkedin"):
        _resultat(donne)
    assert banc == [] and banc.cles == 0


def _journal(banc, donne):
    """La ligne que le journal écrit de l'appel, par son vrai middleware."""
    lignes: list[dict] = []

    async def sink(row):
        lignes.append(row)

    async def suite(_):
        return SimpleNamespace(content=[], structured_content=await asyncio.to_thread(_resultat, donne))

    async def jouer():
        message = SimpleNamespace(name="fullenrich_result", arguments={"enrichment_id": donne})
        try:
            await calllog.ToolCallLogger(sink, "oto").on_call_tool(SimpleNamespace(message=message), suite)
        except McpError:
            pass
        await asyncio.gather(*list(calllog._PENDING))
    asyncio.run(jouer())
    (ligne,) = lignes
    return ligne


@pytest.mark.parametrize("donne", [ID, ID.upper(), f" {ID}", f"{ID} ", f"{ID}\n"])
def test_le_numero_facture_est_celui_qui_est_parti(banc, donne):
    """`enrichment_id` du journal est la clé qui fait compter un lot une seule fois : ce qu'on
    enverrait sous une autre écriture compterait pour un second lot."""
    ligne = _journal(banc, donne)
    assert "enrichment_id" in BILLABLE_JOB_ARGS
    partis = [adresse.rsplit("/", 1)[1] for _, adresse in banc]
    assert partis == ([ligne["args"]["enrichment_id"]] if ligne["ok"] else [])
