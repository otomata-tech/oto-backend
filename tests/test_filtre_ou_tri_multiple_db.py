"""Groupes OU (`{"any": [[…], […]]}`) dans les clauses de filtre du store, et clés de
tri SECONDAIRES (`then_by`) — contre un vrai PostgreSQL : l'ordre des paramètres d'une
requête ne se vérifie qu'en l'exécutant (cf. `datastore_list_rows`)."""
from __future__ import annotations

import uuid

import pytest


def _monte(rows, fields=None):
    from oto_mcp import db
    from oto_mcp.datastore.core import make_store

    st = make_store("sub-test")
    ns = str(db.create_datastore("user", "sub-test", "ou-" + uuid.uuid4().hex[:6]))
    st.set_schema(ns, {"fields": fields or [
        {"key": "nom"}, {"key": "etat"}, {"key": "montant", "type": "number"},
        {"key": "jour", "type": "date"}, {"key": "rang", "type": "number"}]})
    for r in rows:
        st.append_row(ns, r)
    return st, ns


LIGNES = [
    {"nom": "a", "etat": "ouvert", "montant": 5, "jour": "2026-01-10", "rang": 2},
    {"nom": "b", "etat": "ferme", "montant": 50, "jour": "2026-02-10", "rang": 1},
    {"nom": "c", "etat": "ouvert", "montant": 500, "jour": "2026-03-10", "rang": 1},
    {"nom": "d", "etat": "perdu", "montant": 20, "jour": "2026-04-10", "rang": 2},
]


def _noms(page):
    return sorted(r["nom"] for r in page["rows"])


def test_un_groupe_ou_vaut_si_une_branche_vaut(live):
    st, ns = _monte(LIGNES)
    ou = {"any": [[{"field": "etat", "op": "eq", "value": "ferme"}],
                  [{"field": "montant", "op": "gte", "value": 100},
                   {"field": "etat", "op": "eq", "value": "ouvert"}]]}
    assert _noms(st.page_rows(ns, filters=[ou])) == ["b", "c"]
    # En ET avec une clause hors du groupe : le groupe ne l'englobe pas.
    avec = [ou, {"field": "nom", "op": "ne", "value": "b"}]
    page = st.page_rows(ns, filters=avec)
    assert _noms(page) == ["c"] and page["total"] == 1
    # Le compte et l'agrégat lisent le même WHERE.
    groupes = st.aggregate(ns, group_by="etat", filters=[ou])
    assert sorted((g["etat"], g["count"]) for g in groupes) == [("ferme", 1), ("ouvert", 1)]


def test_un_groupe_ou_type_ses_dates_et_s_imbrique(live):
    st, ns = _monte(LIGNES)
    ou = {"any": [[{"field": "jour", "op": "lte", "value": "2026-01-31"}],
                  [{"any": [[{"field": "nom", "op": "eq", "value": "d"}],
                            [{"field": "jour", "op": "eq", "value": "2026-03"}]]}]]}
    assert _noms(st.page_rows(ns, filters=[ou])) == ["a", "c", "d"]


@pytest.mark.parametrize("groupe", [
    {"any": []},
    {"any": [[]]},
    {"any": [[{"field": "nom", "op": "eq", "value": "a"}]], "field": None, "x": 1},
    {"any": [{"field": "nom", "op": "eq", "value": "a"}]},
    {"any": [[{"any": [[{"any": [[{"any": [[{"field": "nom", "op": "eq", "value": "a"}]]}]]}]]}]]},
])
def test_un_groupe_mal_forme_est_refuse(live, groupe):
    st, ns = _monte(LIGNES[:1])
    with pytest.raises(ValueError):
        st.page_rows(ns, filters=[groupe])


def test_les_feuilles_d_un_groupe_comptent_dans_la_borne(live):
    st, ns = _monte(LIGNES[:1])
    trop = {"any": [[{"field": "nom", "op": "eq", "value": str(i)}] for i in range(16)]
            + [[{"field": "nom", "op": "eq", "value": "x"}] for _ in range(4)]}
    with pytest.raises(ValueError):
        st.page_rows(ns, filters=[trop, trop])


def test_une_colonne_composite_dans_un_groupe_reste_refusee(live):
    st, ns = _monte([{"nom": "a", "tags": ["x"]}],
                    [{"key": "nom"}, {"key": "tags", "type": "list", "of": {"type": "text"}}])
    ou = {"any": [[{"field": "tags", "op": "eq", "value": "x"}],
                  [{"field": "nom", "op": "eq", "value": "a"}]]}
    with pytest.raises(ValueError):
        st.page_rows(ns, filters=[ou])


def test_les_cles_secondaires_departagent(live):
    st, ns = _monte(LIGNES)
    page = st.page_rows(ns, order_by="rang", order_dir="asc", then_by=["-montant"])
    assert [r["nom"] for r in page["rows"]] == ["c", "b", "d", "a"]
    page = st.page_rows(ns, order_by="rang", order_dir="asc", then_by=["nom"])
    assert [r["nom"] for r in page["rows"]] == ["b", "c", "a", "d"]
    # Un texte, puis une date système.
    page = st.page_rows(ns, order_by="etat", order_dir="desc", then_by=["-_created_at"],
                        limit=2, offset=1)
    assert [r["nom"] for r in page["rows"]] == ["c", "a"] and page["total"] == 4
    # Avec un filtre (et donc sans la page mince).
    page = st.page_rows(ns, order_by="rang", order_dir="desc", then_by=["montant"],
                        filters=[{"field": "etat", "op": "ne", "value": "perdu"}])
    assert [r["nom"] for r in page["rows"]] == ["a", "b", "c"]


def test_sans_cle_secondaire_le_tri_ne_change_pas(live):
    st, ns = _monte(LIGNES)
    for ob, od in (("rang", "asc"), ("etat", "desc"), ("_created_at", "asc"), (None, "desc")):
        a = st.page_rows(ns, order_by=ob, order_dir=od)
        b = st.page_rows(ns, order_by=ob, order_dir=od, then_by=[])
        assert [r["_id"] for r in a["rows"]] == [r["_id"] for r in b["rows"]]


def test_trop_de_cles_secondaires(live):
    st, ns = _monte(LIGNES[:1])
    with pytest.raises(ValueError):
        st.page_rows(ns, order_by="nom", then_by=["a", "b", "c", "d", "e", "f"])


def test_une_cle_secondaire_typee_apres_un_texte(live):
    """Une clé secondaire TYPÉE (ses trois blocs, sans départage) après un tri texte :
    le départage par `row_id` vient une seule fois, après toutes les clés."""
    st, ns = _monte(LIGNES)
    page = st.page_rows(ns, order_by="etat", order_dir="desc", then_by=["rang", "-montant"])
    assert [r["nom"] for r in page["rows"]] == ["d", "c", "a", "b"]


def test_les_cles_d_un_tri_ne_portent_pas_le_departage():
    """`row_id` ne s'ajoute qu'une fois, à la fin : ni les clés typées ni les clés
    secondaires ne le portent, et rien ne se retire par suffixe de chaîne."""
    from oto_mcp.db.datastore import _ordre_secondaire
    from oto_mcp.db.query import typed_order_keys_sql, typed_order_sql

    cles, _ = typed_order_keys_sql("v", [], "number", None, "DESC")
    assert "row_id" not in cles
    tri, _ = typed_order_sql("v", [], "number", None, "DESC")
    assert tri == f"{cles}, row_id DESC"
    sec, _ = _ordre_secondaire([("montant", "ASC", "number", None), ("nom", "DESC", None, None),
                                ("_created_at", "DESC", None, None)])
    assert "row_id" not in sec and sec.endswith("created_at DESC")


def test_une_branche_sans_clause_leve(monkeypatch):
    """Une branche qui ne produirait aucune clause lève : jamais un `TRUE` de repli,
    qui ouvrirait le tableau entier dans un OU."""
    from oto_mcp.db import query as Q

    vrai = Q._ds_filter_clauses
    inerte = [{"field": "etat", "op": "eq", "value": "ouvert"}]
    monkeypatch.setattr(Q, "_ds_filter_clauses",
                        lambda f, *a: ([], []) if f == inerte else vrai(f, *a))
    ou = {"any": [inerte, [{"field": "nom", "op": "eq", "value": "b"}]]}
    with pytest.raises(ValueError, match="toutes les lignes"):
        vrai([ou])
