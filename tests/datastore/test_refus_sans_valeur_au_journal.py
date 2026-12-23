"""Ce que le journal d'appels garde d'une écriture refusée (`datastore/trace.py`).

La réponse à l'appelant cite la valeur ; la ligne journalisée garde la colonne, l'attendu
et le type reçu. Une faute, une exception que rien ne déclare se tait.
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from fastmcp.exceptions import ToolError
from mcp.types import INVALID_PARAMS, ErrorData

from oto_mcp import calllog
from oto_mcp.datastore import errors
from oto_mcp.datastore import schema as dsv2
from oto_mcp.datastore.colonnes_non_declarees import refus as refus_de_colonne
from oto_mcp.datastore.trace import SANS_DETAIL, Faute, traces
from oto_mcp.mcp_errors import McpError

VALEUR = "valeur-refusee"


def _levee(tool: str, origine: Exception) -> ToolError:
    """L'exception telle qu'elle traverse le journal : l'origine, l'`McpError` de l'outil,
    l'enveloppe de FastMCP."""
    try:
        try:
            try:
                raise origine
            except Exception as e:
                raise McpError(ErrorData(code=INVALID_PARAMS, message=str(e) or VALEUR))
        except McpError as e:
            raise ToolError(f"Error calling tool {tool!r}: {e}") from e
    except ToolError as enveloppe:
        return enveloppe


def _journal(tool: str, origine: Exception, args: dict | None = None) -> dict:
    """La ligne écrite par le middleware pour un appel qui échoue sur `origine`."""
    lignes: list[dict] = []

    async def sink(row):
        lignes.append(row)

    async def echoue(_):
        raise _levee(tool, origine)

    async def jouer():
        contexte = SimpleNamespace(message=SimpleNamespace(name=tool, arguments=args or {}))
        with pytest.raises(ToolError) as leve:
            await calllog.ToolCallLogger(sink, "oto").on_call_tool(contexte, echoue)
        await asyncio.gather(*list(calllog._PENDING))
        return str(leve.value)

    reponse = asyncio.run(jouer())
    return {**lignes[0], "reponse": reponse}


@pytest.mark.parametrize("champ, valeur, trace", [
    ({"type": "text"}, 5, "c: expected text, got int"),
    ({"type": "number"}, VALEUR, "c: expected number, got str"),
    ({"type": "number"}, True, "c: expected number, got bool"),
    ({"type": "bool"}, VALEUR, "c: expected bool, got str"),
    ({"type": "date"}, VALEUR, "c: expected date, got str"),
    ({"type": "datetime"}, VALEUR, "c: expected datetime, got str"),
    ({"type": "url"}, VALEUR, "c: expected url, got str"),
    ({"type": "email"}, VALEUR, "c: expected email, got str"),
    ({"type": "phone"}, VALEUR, "c: expected phone, got str"),
    ({"type": "ref", "target": 1}, VALEUR, "c: expected ref, got str"),
    ({"type": "object", "fields": []}, VALEUR, "c: expected object, got str"),
    ({"type": "list", "of": {"type": "text"}}, VALEUR, "c: expected list, got str"),
    ({"type": "enum", "options": ["a"]}, VALEUR, "c: expected one of the declared options, got str"),
    ({"type": "enum", "options": ["a"]}, [VALEUR], "c: expected enum, got list"),
    ({"type": "text", "pattern": "^[0-9]+$", "max_length": 99}, VALEUR,
     "c: expected the declared pattern, got str"),
    ({"type": "text", "max_length": 3}, VALEUR, "c: 14 characters, maximum 3"),
    ({"type": "text", "required_layers": ["comment"]}, VALEUR,
     "c: value set without its required layers"),
    ({"type": "text", "lifecycle": {"states": ["a"]}}, VALEUR,
     "c: expected one of the declared states, got str"),
    ({"type": "text", "required": True}, "", "c: required field missing"),
    ({"type": "list", "of": {"type": "object", "fields": [{"key": "d", "type": "number"}]}},
     [{"d": VALEUR}], "c[0].d: expected number, got str"),
    ({"type": "object", "fields": [{"key": "d", "type": "text"}]}, {VALEUR: 1},
     "c: undeclared attribute"),
])
def test_chaque_faute_de_schema_garde_sa_colonne_et_jamais_la_valeur(champ, valeur, trace):
    schema = {"validation": "strict", "fields": [{"key": "c", **champ}]}
    fautes = dsv2.validate_row(schema, {"c": valeur})
    assert fautes and all(isinstance(f, Faute) for f in fautes), fautes
    ligne = _journal("data_write", errors.RowValidationError(fautes))
    assert trace in ligne["error"]
    assert ligne["error"].startswith("write refused by the schema: ")
    assert VALEUR not in ligne["error"]
    assert str(fautes[0])[:80] in ligne["reponse"]


def test_deux_colonnes_a_etats(monkeypatch):
    etats = {"states": ["a", "b"], "transitions": {"a": []}}
    schema = {"fields": [{"key": "e", "type": "text", "lifecycle": etats}]}
    fautes = dsv2.validate_row(schema, {"e": "b"}, prev_status="a")
    assert traces(fautes) == "e: transition not allowed"


def test_une_colonne_a_etats_qui_n_est_pas_la_file():
    """`etats_declares` : la seconde colonne à états, jugée hors de la file de travail."""
    schema = {"fields": [{"key": "file", "type": "text",
                          "lifecycle": {"states": ["a"], "max_claims": 3}},
                         {"key": "autre", "type": "text", "lifecycle": {"states": ["b"]}}]}
    fautes = dsv2.validate_row(schema, {"file": "a", "autre": VALEUR})
    assert VALEUR in "".join(fautes)
    assert traces(fautes) == "autre: expected one of the declared states, got str"


def test_une_faute_sans_trace_se_tait():
    e = errors.RowValidationError([f"c: {VALEUR}", Faute(VALEUR, "d: expected x, got str")])
    assert VALEUR in str(e)
    assert e.trace_de_refus == (
        f"write refused by the schema: {SANS_DETAIL}; d: expected x, got str")


def test_une_faute_prolongee_garde_sa_trace():
    f = Faute("phrase", "trace").suivie_de(f" et {VALEUR}")
    assert (f, f.trace) == (f"phrase et {VALEUR}", "trace")


@pytest.mark.parametrize("origine, garde", [
    (errors.BusinessKeyExists(VALEUR, key="nom", details={"valeur": VALEUR}),
     "write refused: a row already carries this value of the business key `nom`"),
    (errors.BusinessKeyRequired(VALEUR, key="nom", value=VALEUR),
     "write refused: it targets no existing row by the business key `nom`"),
    (errors.RowLocked(VALEUR, claimed_by=VALEUR), "write refused: the row is held by another job"),
    (errors.RowClaimed(VALEUR, claimed_by=VALEUR), "the row is already under lease"),
    (errors.RevisionConflict(VALEUR, 1, 2),
     "revision_conflict: the row has changed since it was read"),
    (errors.DatastoreNotFound("7", indice=f"org 3 \"{VALEUR}\""), "datastore unknown"),
    (errors.TableauParNom(VALEUR),
     "datastore_by_name: a table is addressed by its number only"),
    (errors.RowNotFound(VALEUR), "row not found"),
    (errors.DatastoreReadOnly(VALEUR), "datastore shared read-only"),
    (errors.DatastoreForbidden(VALEUR), "not allowed to govern this datastore"),
    (errors.DatastoreExists(VALEUR), "datastore already exists"),
    (errors.InvalidCursor(VALEUR), "invalid cursor"),
    (refus_de_colonne({"fields": [{"key": "a"}]}, [VALEUR]),
     "write refused by the schema: undeclared column"),
    (ValueError(VALEUR), "withheld: ValueError (message withheld)"),
])
def test_chaque_refus_de_tableau_garde_sa_nature(origine, garde):
    ligne = _journal("data_write", origine)
    assert ligne["error"] == garde
    assert str(origine) in ligne["reponse"]


def test_un_refus_leve_par_l_outil_seul_garde_son_type():
    async def echoue(_):
        raise McpError(ErrorData(code=INVALID_PARAMS, message=VALEUR))
    with pytest.raises(McpError) as leve:
        asyncio.run(echoue(None))
    assert calllog.erreur_journalisable("data_share", leve.value) == (
        "withheld: McpError (message withheld)")


def test_un_refus_nomme_garde_son_code():
    e = McpError(ErrorData(code=INVALID_PARAMS, message=VALEUR, data={"code": "row_not_found"}))
    assert calllog.erreur_journalisable("data_rows", e) == (
        "withheld: row_not_found (message withheld)")


def test_un_autre_outil_garde_son_message_sauf_un_refus_de_tableau():
    assert VALEUR in calllog.erreur_journalisable("autre", _levee("autre", ValueError(VALEUR)))
    refus = errors.RowValidationError([Faute(VALEUR, "c: expected number, got str")])
    assert calllog.erreur_journalisable("autre", _levee("autre", refus)) == (
        "write refused by the schema: c: expected number, got str")
