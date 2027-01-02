"""Un agrégat qui lit `data` une fois par ligne (`db/agregats.py`) rend EXACTEMENT ce que
rendait la forme directe : mêmes groupes, même ordre, mêmes types, mêmes refus.

L'oracle est le SQL d'avant, FIGÉ ici tel qu'il était servi (règle de valeur réécrite à
chaque emploi, `COUNT(DISTINCT row_id)`), et joué sur la même base : jamais reconstruit
depuis le code qu'il juge. Vrai PostgreSQL (`live`), données fictives, aucune durée.
"""
from __future__ import annotations

import json
from decimal import Decimal

import pytest

pytest.importorskip("psycopg")

SUB = "usr_agregat_unique"
BIZARRE = "l'écart %s 100%"                      # apostrophe et `%` : toujours un paramètre
ABSENT = object()
_COMMUNES = [ABSENT, None, "", {}, {"valeur": None, "comment": "c"},
             {"valeur": "", "origine": "o"}, {"comment": "sans valeur"}, {"autre": 1},
             ["a", "b"], "null", True, False]
CASES = {
    "etat": ["ouvert", "gagné", "Ouvert", {"valeur": "gagné", "origine": "o"}, *_COMMUNES],
    "montant": [5, "5", 12.5, "-3", " 7 ", 0, "abc", "1e5", {"valeur": 9, "comment": "c"},
                {"valeur": "9.0"}, *_COMMUNES],
    "jour": ["2026-09-04", "2026-09", "2026-09-04T12:00:00Z", {"valeur": "2026-09-04"},
             *_COMMUNES],
    BIZARRE: ["x", "y", {"valeur": "x"}, *_COMMUNES],
}
_N = 1700                                        # `unique` : plus de 1 000 valeurs


def _ligne(i: int) -> dict:
    d = {"unique": f"v{(i * 7919) % 1300:04d}"}
    for rang, (cle, cases) in enumerate(CASES.items()):
        case = cases[(i * (2 * rang + 1) + i // len(cases)) % len(cases)]
        if case is not ABSENT:
            d[cle] = case
    d["contacts"] = [{"role": r} for r in ("DAF", "DAF", "DRH")[:i % 4]]
    return d


@pytest.fixture(scope="module")
def ns(live) -> int:
    from oto_mcp import db
    from oto_mcp.db._conn import _connect

    db.upsert_user(SUB, email=f"{SUB}@lecture.invalid", name=SUB)
    voisin = db.create_datastore("user", SUB, "voisin")
    ns_id = db.create_datastore("user", SUB, "agregats")
    with _connect() as conn:
        conn.cursor().executemany(
            "INSERT INTO datastore_rows (ns_id, row_id, data, created_at, updated_at) VALUES "
            "(%s, %s, %s::jsonb, timestamptz '2026-01-01Z' + %s * interval '1 hour', now())",
            # Les MÊMES `row_id` chez le voisin : uniques par tableau seulement.
            [(t, f"r-{i:04d}", json.dumps(_ligne(i + k)), i % 50)
             for k, t in enumerate((ns_id, voisin)) for i in range(_N)])
    return ns_id


_REGLE_AVANT = (
    "CASE WHEN jsonb_typeof((data->%s)) = 'object' AND (data->%s) ? 'valeur' "
    "THEN (data->%s)->>'valeur' "
    "WHEN jsonb_typeof((data->%s)) = 'object' AND (data->%s) <> '{}'::jsonb "
    "AND ((data->%s) - ARRAY['origine', 'comment', 'link']::text[]) = '{}'::jsonb THEN NULL "
    "ELSE data->>%s END")
_NUM = r'^\s*-?[0-9]+(\.[0-9]+)?\s*$'


def _avant(ns_id: int, group_by, metrics, filters, limit: int = 1000) -> list[dict]:
    """L'agrégat d'avant : `metrics` = `(op, champ | None, filtres | None, nom servi)`."""
    from oto_mcp.db._conn import _connect
    from oto_mcp.db.query import _ds_filter_clauses     # lecture par défaut : sur `data`

    colonnes, params = [], []
    if group_by:
        colonnes.append(f"{_REGLE_AVANT} AS grp")
        params += [group_by] * 7
    for i, (op, champ, si, _nom) in enumerate(metrics):
        v, vp = _REGLE_AVANT, [champ] * 7
        si_c, si_p = _ds_filter_clauses(si)
        si_sql = f" FILTER (WHERE {' AND '.join(si_c)})" if si_c else ""
        if op == "count_rows":
            expr, ep = "COUNT(DISTINCT row_id)", []
        elif op == "count":
            expr, ep = ("COUNT(*)", []) if champ is None else (f"COUNT({v})", vp)
        else:
            expr = f"{op.upper()}(CASE WHEN {v} ~ %s THEN ({v})::numeric END)"
            ep = vp + [_NUM] + vp
        colonnes.append(f"{expr}{si_sql} AS m{i}")
        params += ep + si_p
    clauses, clauses_p = _ds_filter_clauses(filters)
    sql = (f"SELECT {', '.join(colonnes)} FROM datastore_rows WHERE ns_id = %s"
           + "".join(f" AND {c}" for c in clauses)
           + (" GROUP BY grp ORDER BY m0 DESC NULLS LAST, grp ASC" if group_by else "")
           + " LIMIT %s")
    with _connect() as conn:
        rows = conn.execute(sql, (*params, ns_id, *clauses_p, limit)).fetchall()
    return [{**({group_by: r["grp"]} if group_by else {}),
             **{m[3]: float(r[f"m{i}"]) if isinstance(r[f"m{i}"], Decimal) else r[f"m{i}"]
                for i, m in enumerate(metrics)}} for r in rows]


_SI = [{"field": "etat", "op": "eq", "value": "gagné"}]
METRIQUES = {
    "lignes": [("count_rows", None, None, "count_rows")],
    "toutes": [("count", None, None, "n"), ("count_rows", None, None, "lignes"),
               ("count", "montant", None, "remplis"), ("sum", "montant", None, "somme"),
               ("avg", "montant", None, "moyenne"), ("min", "montant", None, "mini"),
               ("max", "montant", None, "maxi")],
    "conditionnelle": [("count_rows", None, _SI, "gagnes"), ("count", None, None, "n"),
                       ("sum", "montant", _SI, "somme")],
    # La 1re métrique TRIE : NULL en fin, égalités départagées par la valeur du groupe.
    "tri_par_mesure": [("max", "montant", None, "maxi")],
    # Une métadonnée de la ligne, mesurée ou en condition : ce que rendait l'ancien chemin.
    "meta": [("count", "_created_at", None, "n"), ("count", "_id", None, "ids"),
             ("count_rows", None, [{"field": "_created_at", "op": "gte",
                                    "value": "2026-01-02"}], "recentes"),
             ("max", "_updated_at", None, "maxi")],
}
FILTRES = {
    "sans": None,
    "egal": [{"field": "etat", "op": "eq", "value": "gagné"}],
    "vide": [{"field": BIZARRE, "op": "empty", "value": True}],
    "nombre": [{"field": "montant", "op": "gte", "value": 5}],
    "ou": [{"any": [[{"field": "etat", "op": "in", "value": ["ouvert", True]}],
                    [{"field": "jour", "op": "contains", "value": "2026"}]]}],
    "plusieurs": [{"fields": ["etat", BIZARRE], "op": "not_empty", "value": True,
                   "match": "all"}, {"field": "_created_at", "op": "gte", "value": "2026-01-02"}],
    "meta_seul": [{"field": "_id", "op": "in", "value": ["r-0003", "r-0004", "r-0005"]}],
    # Ni l'un ni l'autre ne s'isole en une colonne : ils restent à la source.
    "couche_et_liste": [{"field": "etat.origine", "op": "empty", "value": True},
                        {"field": "contacts[].role", "op": "eq", "value": "DRH"},
                        {"field": "jour", "op": "not_empty", "value": True}],
    "rien": [{"field": "etat", "op": "eq", "value": "aucune ligne"}],
}


@pytest.mark.parametrize("filtre", FILTRES)
@pytest.mark.parametrize("metrique", METRIQUES)
@pytest.mark.parametrize("group_by", [None, "unique", "absente", "_id", "_created_at",
                                      "_updated_at", *CASES])
def test_un_agregat_rend_ce_que_rendait_la_forme_directe(ns, group_by, metrique, filtre):
    from oto_mcp import db

    m, f = METRIQUES[metrique], FILTRES[filtre]
    rendu = db.datastore_aggregate(
        ns, group_by=group_by, filters=f,
        metrics=[{"op": op, **({"field": c} if c else {}), **({"where": si} if si else {}),
                  "label": nom} for op, c, si, nom in m])
    # `repr` : `1`, `1.0` et `True` sont égaux en Python, pas pour qui lit la réponse.
    assert repr(rendu) == repr(_avant(ns, group_by, m, f))
    if group_by == "unique" and filtre == "sans":
        assert len(rendu) == 1000, "le banc ne coupe plus la liste des groupes"


@pytest.mark.parametrize("champ", ["contacts[].role", ["etat", BIZARRE]])
def test_count_rows_compte_encore_les_fiches_quand_une_ligne_se_repete(ns, champ):
    """Une liste déroulée ou une union répète la ligne : `COUNT(*)` compterait des items."""
    from oto_mcp import db

    rendu = db.datastore_aggregate(ns, group_by=champ, metrics=[
        {"op": "count", "label": "occurrences"}, {"op": "count_rows", "label": "fiches"}])
    assert any(r["occurrences"] > r["fiches"] for r in rendu), "aucune ligne répétée"
    if champ == "contacts[].role":
        attendu = {"DAF": (sum(min(i % 4, 2) for i in range(_N)), sum(i % 4 > 0 for i in range(_N))),
                   "DRH": (sum(i % 4 == 3 for i in range(_N)),) * 2}
        assert {r["contacts[].role"]: (r["occurrences"], r["fiches"])
                for r in rendu if r["contacts[].role"] is not None} == attendu


@pytest.mark.parametrize("entree", [
    {"group_by": "etat", "metrics": [{"op": "mediane"}]},
    {"group_by": "etat", "metrics": [{"op": "sum"}]},
    {"group_by": "etat", "metrics": [{"op": "count", "where": "etat"}]},
    {"group_by": "etat", "metrics": [{"op": "count", "where": [{"field": "x", "op": "zz"}]}]},
    {"group_by": "etat", "filters": [{"field": "etat", "op": "eq", "value": None}]},
    {"group_by": "etat", "filters": [{"field": "etat", "op": "in", "value": []}]},
    {"group_by": "etat", "filters": ["etat"]},
    {"group_by": "etat", "filters": [{"any": []}]},
    # Répartis entre la source et l'extérieur, 31 filtres restent 31.
    {"group_by": "etat", "filters": [{"field": "_id", "op": "ne", "value": "x"}] * 16
     + [{"field": "etat", "op": "ne", "value": "x"}] * 15},
    # Deux fautes : c'est toujours la métrique qui parle.
    {"group_by": "etat", "metrics": [{"op": "mediane"}],
     "filters": [{"field": "etat", "op": "zz", "value": 1}]},
])
def test_un_refus_garde_son_texte(entree):
    from oto_mcp.db import agregats
    from oto_mcp.db.query import _build_aggregate

    with pytest.raises(ValueError) as directe:
        _build_aggregate(1, entree.get("group_by"), entree.get("metrics"), None,
                         entree.get("filters"), 1000)
    with pytest.raises(ValueError) as servie:
        agregats.preparer(1, **entree)
    assert str(servie.value) == str(directe.value)


def test_la_regle_de_valeur_s_ecrit_une_fois_par_colonne():
    """Le gain : 4 colonnes lues, la règle écrite 4 fois, quel que soit le nombre d'emplois."""
    from oto_mcp.db import agregats

    sql = agregats.preparer(
        1, group_by="etat", metrics=[{"op": "sum", "field": "montant"},
                                     {"op": "avg", "field": "montant"},
                                     {"op": "count", "where": _SI}],
        filters=[{"field": "jour", "op": "gte", "value": "2026"},
                 {"field": "ville", "op": "eq", "value": "x"}]).sql
    regle = "jsonb_typeof((c.c0))"
    assert sql.count(regle) == 2, "la règle a changé de forme : revoir ce banc"
    assert sql.count("jsonb_typeof") == 4 * 2
    assert sql.count("FROM datastore_rows") == 1 and "DISTINCT" not in sql


def test_ce_qui_ne_s_isole_pas_garde_la_forme_directe():
    from oto_mcp.db import agregats

    for champ in ("etat.origine", "contacts[].role", "contacts[0].role", ["etat", "jour"]):
        assert agregats.source_unique(1, champ, None, None, None) is None, champ
    # Compter les lignes ne lit aucune colonne : rien à détoaster.
    assert agregats.source_unique(1, None, [{"op": "count_rows"}], None, None) is None
    assert agregats.source_unique(1, "etat", None, None, None) is not None
