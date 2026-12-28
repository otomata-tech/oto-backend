"""Un refus de tableau rendu par la cible d'un `oto_call` : ce que gardent les DEUX lignes du
journal, celle de la cible et celle de l'enveloppe. Le vrai `oto_call`, sous le vrai
middleware du journal ; la réponse à l'appelant garde la valeur refusée."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from fastmcp import FastMCP
from mcp.types import INVALID_PARAMS, ErrorData

from oto_mcp import calllog, db, session_org
from oto_mcp.datastore.errors import RowValidationError
from oto_mcp.datastore.trace import Faute
from oto_mcp.mcp_errors import McpError
from oto_mcp.tools import meta

VALEUR = "valeur-refusee"
TRACE = "write refused by the schema: montant: expected number, got str"


def _refus() -> RowValidationError:
    return RowValidationError([Faute(f"montant: expected number, got {VALEUR!r}",
                                     "montant: expected number, got str",
                                     colonne="montant", regle="type")])


@pytest.fixture()
def appeler(monkeypatch):
    """`appeler(cible, nom)` : la réponse d'`oto_call`, la ligne de la cible, celle de
    l'enveloppe."""
    lignes: list[dict] = []

    async def rien(*_a, **_k):
        return []

    monkeypatch.setattr(db, "insert_tool_call", lignes.append)
    monkeypatch.setattr(meta, "current_user_sub_from_token", lambda: "u-1")
    monkeypatch.setattr(meta.access, "current_org", lambda sub: 1)
    monkeypatch.setattr(meta.call_axes, "axes_for_call", lambda name: [])
    monkeypatch.setattr(meta.run_org, "pin_for_call", rien)
    monkeypatch.setattr(meta.redaction, "extract_payload", lambda result: result)
    monkeypatch.setattr(meta.redaction, "redact_payload",
                        lambda service, payload: meta.redaction.PASSTHROUGH)

    def jouer(run, nom="serper_search"):
        async def resoudre(ctx, name):
            return SimpleNamespace(name=name, parameters={}, run=run)

        monkeypatch.setattr(meta, "_resolve_tool", resoudre)
        serveur = FastMCP("t")
        meta.register(serveur)
        enveloppes: list[dict] = []

        async def sink(row):
            enveloppes.append(row)

        async def suite(_):
            fn = (await serveur.get_tool("oto_call")).fn
            return SimpleNamespace(content=[], structured_content=await fn(
                name=nom, arguments={}, ctx=SimpleNamespace()))

        async def tout():
            jeton = session_org.set_call_trace({})
            try:
                contexte = SimpleNamespace(message=SimpleNamespace(
                    name="oto_call", arguments={"name": nom, "arguments": {}}))
                rendu = await calllog.ToolCallLogger(sink, "oto").on_call_tool(contexte, suite)
                await asyncio.gather(*list(calllog._PENDING))
                return rendu.structured_content
            finally:
                session_org.reset_call_trace(jeton)

        reponse = asyncio.run(tout())
        (cible,), (enveloppe,) = lignes, enveloppes
        return reponse, cible, enveloppe

    return jouer


def test_l_enveloppe_garde_la_trace_de_sa_cible(appeler):
    async def run(args):
        try:
            raise _refus()
        except RowValidationError as e:
            raise McpError(ErrorData(code=INVALID_PARAMS, message=str(e))) from e

    reponse, cible, enveloppe = appeler(run)
    assert reponse["ok"] is False and VALEUR in reponse["error"]
    assert cible["tool"] == "serper_search" and enveloppe["tool"] == "oto_call"
    assert enveloppe["ok"] is False
    assert cible["error"] == enveloppe["error"] == TRACE
    assert VALEUR not in repr((cible, enveloppe))
    # La colonne pour les autres organisations : sur la ligne de la cible, celle que lit
    # l'activité du tableau.
    assert cible["args"]["_refused"] == [{"column": "montant", "rule": "type"}]


def test_une_cible_data_sans_trace_se_tait_aussi_sur_l_enveloppe(appeler, monkeypatch):
    monkeypatch.setattr(meta, "_NON_DISPATCHABLE", frozenset({"oto"}))

    async def run(args):
        raise ValueError(VALEUR)

    _, cible, enveloppe = appeler(run, "data_write")
    assert cible["error"] == enveloppe["error"] == "withheld: ValueError (message withheld)"


def test_une_autre_cible_garde_son_message(appeler):
    async def run(args):
        raise ValueError("amont indisponible")

    reponse, cible, enveloppe = appeler(run)
    assert "amont indisponible" in cible["error"]
    assert reponse["error"] and enveloppe["error"] == reponse["error"]


def test_une_cible_data_dont_rien_n_a_ete_releve_se_tait():
    assert calllog._erreur_de_l_enveloppe(VALEUR, {"name": "data_write"}) == (
        "withheld: target error (message withheld)")
