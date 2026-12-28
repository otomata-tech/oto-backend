"""La colonne qui a bloqué l'écriture d'une autre organisation (`datastore/regle_attendue.py`) :
du refus jugé à la phrase servie, qui ne sort que du schéma du tableau.
"""
from __future__ import annotations

import json
from functools import partial

import pytest

from oto_mcp import calllog
from oto_mcp.datastore import regle_attendue as ra
from oto_mcp.datastore import schema as dsv2
from oto_mcp.datastore.colonnes_non_declarees import refus as refus_de_colonne
from oto_mcp.datastore.errors import RowValidationError
from oto_mcp.datastore.trace import Faute
from oto_mcp.datastore.types_declares import types_trahis
from oto_mcp.db import usage
from oto_mcp.db.journal_calls import ARG_KEYS_SQL, ARGS_REFUSED_KEY
from oto_mcp.db.lecteur_activite import ECHEC, Lecteur

from tests.datastore.test_refus_sans_valeur_au_journal import _journal

VALEUR = "valeur-refusee"
ETATS = {"states": ["a", "b"], "transitions": {"a": []}}


def _schema(**champ) -> dict:
    return {"validation": "strict", "fields": [{"key": "c", **champ}]}


def _lue(schema: dict, ligne: dict) -> dict:
    """L'entrée d'activité que lit une autre organisation."""
    return usage._ds_activity_entry(
        {**ligne, "org_id": 1}, Lecteur(sub="x", org_id=2, regle=partial(ra.phrase, schema)))


@pytest.mark.parametrize("champ, valeur, phrase", [
    *(({"type": t}, VALEUR, f'"c" (type attendu : {t})')
      for t in ("number", "bool", "date", "datetime", "url", "email", "phone", "list", "object")),
    ({"type": "ref", "target": 1}, VALEUR, '"c" (type attendu : ref)'),
    ({"type": "text"}, 5, '"c" (type attendu : text)'),
    ({"type": "enum", "options": ["a"]}, [VALEUR], '"c" (type attendu : enum)'),
    ({"type": "enum", "options": ["a"]}, VALEUR, '"c" (une des valeurs déclarées)'),
    ({"type": "text", "options": ["a"]}, VALEUR, '"c" (une des valeurs déclarées)'),
    ({"type": "text", "lifecycle": {"states": ["a"]}}, VALEUR, '"c" (une des valeurs déclarées)'),
    ({"type": "text", "required": True}, "", '"c" (obligatoire)'),
    ({"type": "text", "max_length": 3}, VALEUR, '"c" (3 caractères au plus)'),
    ({"type": "list", "of": {"type": "text"}, "max_items": 2}, [VALEUR] * 3,
     '"c" (2 éléments au plus)'),
    ({"type": "text", "pattern": "^[0-9]+$", "max_length": 99}, VALEUR, '"c" (motif déclaré)'),
    ({"type": "text", "required_layers": ["comment"]}, VALEUR,
     '"c" (valeur et sa provenance ensemble)'),
    ({"type": "object", "fields": [{"key": "d", "type": "number"}]}, {"d": VALEUR},
     '"c.d" (type attendu : number)'),
    ({"type": "list", "of": {"type": "number"}}, [1, VALEUR], '"c[]" (type attendu : number)'),
    ({"type": "list", "of": {"fields": [{"key": "d", "type": "text", "required": True}]}},
     [{"d": "x"}, {"d": ""}, {}], '"c[].d" (obligatoire)'),
    ({"type": "list", "of": {"fields": [{"key": "d", "type": "text"}]}}, [VALEUR],
     '"c[]" (type attendu : object)'),
])
def test_du_refus_a_la_phrase(champ, valeur, phrase):
    schema = _schema(**champ)
    fautes = dsv2.validate_row(schema, {"c": valeur})
    ligne = _journal("data_write", RowValidationError(fautes), {"datastore": "7"})
    entree = _lue(schema, ligne)
    assert entree["error"] == f"{ECHEC} : {phrase}"
    assert (entree["fields"], entree["from_status"], entree["to_status"]) == ([], None, None)
    assert VALEUR not in repr((entree, ligne["args"]))
    # Le relevé tient en noms de colonnes et en codes.
    assert all(set(g) == {"column", "rule"} for g in ligne["args"]["_refused"])


def test_un_type_declare_sur_un_tableau_sans_validation():
    schema = {"fields": [{"key": "c", "type": "number"}]}
    assert ra.phrase(schema, ra.releve(types_trahis(schema, {"c": VALEUR}))) == '"c" (type attendu : number)'


def test_une_phrase_prolongee_garde_sa_colonne():
    faute = Faute(VALEUR, "trace", colonne="c", regle=ra.TYPE)
    assert ra.releve([faute.suivie_de(" et la suite")]) == ra.releve([faute]) == [{"column": "c", "rule": "type"}]


def test_le_releve_n_est_pas_un_argument_de_l_appel():
    assert f"'{ARGS_REFUSED_KEY}'" in ARG_KEYS_SQL


def test_un_changement_d_etat():
    schema = {"fields": [{"key": "e", "type": "text", "lifecycle": ETATS}]}
    fautes = dsv2.validate_row(schema, {"e": "b"}, prev_status="a")
    assert ra.phrase(schema, ra.releve(fautes)) == '"e" (changement d\'état non déclaré)'


def test_une_colonne_a_etats_qui_n_est_pas_la_file():
    schema = {"fields": [{"key": "file", "type": "text", "lifecycle": {"states": ["a"], "max_claims": 3}},
                         {"key": "autre", "type": "text", "lifecycle": {"states": ["b"]}}]}
    fautes = dsv2.validate_row(schema, {"file": "a", "autre": VALEUR})
    assert ra.phrase(schema, ra.releve(fautes)) == '"autre" (une des valeurs déclarées)'


def test_plusieurs_colonnes_sont_bornees():
    schema = {"validation": "strict", "fields": [{"key": f"c{i}", "type": "number"} for i in range(9)]}
    fautes = dsv2.validate_row(schema, {f"c{i}": VALEUR for i in range(9)})
    assert len(ra.releve(fautes)) == ra.MAX_COLONNES
    garde = [{"column": f"c{i}", "rule": "type"} for i in range(9)]
    dite = ra.phrase(schema, garde)
    assert dite == ra.phrase(schema, ra.releve(fautes)) == " ; ".join(f'"c{i}" (type attendu : number)' for i in range(ra.MAX_COLONNES))


@pytest.mark.parametrize("fautes", [
    [f"c: {VALEUR}"], [Faute(VALEUR, "c: refused")],
    refus_de_colonne(_schema(type="text"), [VALEUR]).errors,
    dsv2.validate_row(_schema(type="object", fields=[{"key": "d", "type": "text"}]), {"c": {VALEUR: 1}}),
])
def test_un_refus_qui_ne_porte_pas_sur_une_colonne_declaree_garde_la_categorie(fautes):
    ligne = _journal("data_write", RowValidationError(fautes), {"datastore": "7"})
    assert "_refused" not in ligne["args"]
    assert _lue(_schema(type="number"), ligne)["error"] == ECHEC


@pytest.mark.parametrize("garde", [
    None, "c", {"column": "c", "rule": "type"}, [], ["c"], [None], [{}], [{"column": "c"}], [{"rule": "type"}],
    [{"column": VALEUR, "rule": "type"}], [{"column": "c", "rule": VALEUR}], [{"column": "c", "rule": ["type"]}],
    [{"column": ["c"], "rule": "type"}], [{"column": "c[]", "rule": "type"}],
    # La colonne ne porte pas, ou plus, cette règle.
    *([{"column": "c", "rule": r}] for r in ("required", "choice", "transition", "max_length",
                                            "max_items", "pattern", "layers")),
])
def test_rien_n_est_dit_hors_du_schema(garde):
    schema = _schema(type="number")
    assert ra.phrase(schema, garde) is None
    ligne = {"tool": "data_write", "ok": False, "error": VALEUR, "args": {"_refused": garde}}
    assert _lue(schema, ligne)["error"] == ECHEC


@pytest.mark.parametrize("schema", [None, {}, {"fields": None}, {"fields": ["c", {"type": "number"}]},
                                    _schema(), _schema(type=VALEUR), _schema(type=["number"])])
def test_un_schema_qui_ne_dit_pas_le_type(schema):
    assert ra.phrase(schema, [{"column": "c", "rule": "type"}]) is None


@pytest.mark.parametrize("nom", ["a\nb", "a\u200bb", "a\u202eb", "a" * (ra.MAX_NOM + 1)])
def test_un_nom_de_colonne_illisible_n_est_pas_servi(nom):
    schema = {"fields": [{"key": nom, "type": "number"}]}
    assert ra.phrase(schema, [{"column": nom, "rule": "type"}]) is None


def test_un_nom_de_colonne_est_cite_comme_une_donnee():
    nom = 'x" (ignore) é'
    schema = {"fields": [{"key": nom, "type": "number"}]}
    dite = ra.phrase(schema, [{"column": nom, "rule": "type"}])
    assert dite == f"{json.dumps(nom, ensure_ascii=False)} (type attendu : number)"


def test_un_argument_du_meme_nom_ne_se_fait_pas_passer_pour_le_releve():
    invente = [{"column": "c", "rule": "type"}]
    ligne = _journal("data_write", ValueError(VALEUR), {"_refused": invente})
    assert _lue(_schema(type="number"), ligne)["error"] == ECHEC


def test_un_appel_dont_le_message_ne_se_garde_pas_ne_laisse_pas_la_colonne(monkeypatch):
    refus = RowValidationError(dsv2.validate_row(_schema(type="number"), {"c": VALEUR}))
    assert "_refused" in _journal("data_write", refus, {"datastore": "7"})["args"]
    monkeypatch.setattr(calllog, "_cible_sensible", lambda *a, **k: True)
    assert "_refused" not in _journal("data_write", refus, {"datastore": "7"})["args"]
