"""Un tri, un filtre et un comptage qui lisent `data` UNE fois et évaluent la valeur d'une
colonne UNE fois (`db/lecture_unique.py`) rendent EXACTEMENT ce que rendait la forme
d'avant : mêmes lignes, même ordre, même total, mêmes compteurs d'écart.

L'oracle est le SQL d'avant, FIGÉ ici tel qu'il était servi (CTE mince par `jsonb_each`,
règle de valeur réécrite à chaque emploi, page par `row_number()`), et joué sur la même
base. Il ne doit jamais être reconstruit depuis le code qu'il juge.

Vrai PostgreSQL (`live`), données fictives. Aucune durée : la machine ment. Ce qui se
vérifie du COÛT est la forme de la requête et les blocs lus.
"""
from __future__ import annotations

import contextlib
import json
import os

import pytest

pytest.importorskip("psycopg")

SUB = "usr_lecture_unique"
OPTIONS = ["ouvert", "gagné", "perdu"]           # ni alphabétique, ni inverse
BIZARRE = "l'écart %s 100%"                      # apostrophe et `%` : toujours un paramètre
SCHEMA = {"fields": [
    {"key": "montant", "type": "number"},
    {"key": "nom", "type": "text"},
    {"key": "echeance", "type": "date"},
    {"key": "etat", "type": "enum", "options": OPTIONS},
]}
ABSENT = object()

# Les formes qu'une case porte en base, communes à toutes les colonnes.
_COMMUNES = [ABSENT, None, "", {}, {"valeur": None, "comment": "c"},
             {"valeur": "", "origine": "o"}, {"comment": "sans valeur"},
             {"autre": 1}, ["a", "b"], "valeur", ["valeur"], True]
CASES = {
    "montant": [5, "5", 12.5, "-3", " 7 ", 1000, 0, "abc", "1e5", "12,5",
                {"valeur": 9, "comment": "c"}, {"valeur": "9", "link": "l"},
                {"valeur": "pas un nombre", "origine": "o"}, *_COMMUNES],
    "nom": ["Zoé", "zoé", "Alix", "alix", "Éloi", "42", "null", {"valeur": "Marc", "comment": "c"},
            {"valeur": "Alix"}, *_COMMUNES],
    "echeance": ["2026-09-04", "2026-09", "2026", "2026-09-04T12:00:00Z",
                 "2026-09-04T23:00:00+02:00", "2026-09-04 21:00", "2026-02-31", "bientôt",
                 "2025-12-31", {"valeur": "2026-10", "comment": "c"},
                 {"valeur": "jamais", "origine": "o"}, *_COMMUNES],
    "etat": ["ouvert", "gagné", "perdu", "Ouvert", "hors liste",
             {"valeur": "gagné", "origine": "o"}, {"valeur": "inconnu"}, *_COMMUNES],
    "libre": ["b", "a", 10, 9, {"valeur": "c", "comment": "c"}, *_COMMUNES],
    BIZARRE: ["x", "y", *_COMMUNES],
}
_N = 331


def _ligne(i: int, decalage: int) -> dict:
    d = {}
    for rang, (cle, cases) in enumerate(CASES.items()):
        case = cases[(i * (2 * rang + 1) + decalage + i // len(cases)) % len(cases)]
        if case is not ABSENT:
            d[cle] = case
    return d


@pytest.fixture(scope="module")
def tableaux(live):
    """Deux tableaux qui portent les MÊMES `row_id` et des données différentes : `row_id`
    n'est unique que par tableau."""
    from oto_mcp import db
    from oto_mcp.db._conn import _connect

    db.upsert_user(SUB, email=f"{SUB}@lecture.invalid", name=SUB)
    ids = []
    for t, decalage in enumerate((0, 5)):
        ns_id = db.create_datastore("user", SUB, f"lecture-{t}")
        db.set_datastore_schema(ns_id, SCHEMA)
        with _connect() as conn:
            conn.cursor().executemany(
                "INSERT INTO datastore_rows (ns_id, row_id, data, created_at, updated_at) "
                "VALUES (%s, %s, %s::jsonb, timestamptz '2026-01-01Z' + %s * interval '1 hour', "
                "timestamptz '2026-03-01Z' + %s * interval '1 hour')",
                [(ns_id, f"r-{(i * 37) % _N:04d}", json.dumps(_ligne(i, decalage)),
                  i % 50, (i * 7) % 90) for i in range(_N)])
        ids.append(ns_id)
    return ids


# ── l'oracle : le SQL d'avant, figé ───────────────────────────────────────────

_REGLE_AVANT = (
    "CASE WHEN jsonb_typeof((data->%s)) = 'object' AND (data->%s) ? 'valeur' "
    "THEN (data->%s)->>'valeur' "
    "WHEN jsonb_typeof((data->%s)) = 'object' AND (data->%s) <> '{}'::jsonb "
    "AND ((data->%s) - ARRAY['origine', 'comment', 'link']::text[]) = '{}'::jsonb THEN NULL "
    "ELSE data->>%s END")
_CTE_AVANT = (
    "s AS MATERIALIZED (SELECT row_id, created_at, updated_at, "
    "(SELECT COALESCE(jsonb_object_agg(e.key, e.value), '{}'::jsonb) "
    " FROM jsonb_each(data) e WHERE e.key = ANY(%s)) AS data FROM datastore_rows ")


def _valeur_avant(cle: str) -> tuple[str, list]:
    return _REGLE_AVANT, [cle] * 7


def _tri_avant(cle, otype, options, sens) -> tuple[str, list, str, list]:
    """L'ORDER BY et les compteurs d'avant, écrits en toutes lettres."""
    V, p = _valeur_avant(cle)
    vide, vide_p = f"({V} IS NULL OR {V} = '')", p * 2
    if otype == "number":
        conforme, conforme_p = f"{V} ~ %s", p + [r'^\s*-?[0-9]+(\.[0-9]+)?\s*$']
        type_, type_p = f"({V})::numeric", p
    elif otype == "enum":
        conforme, conforme_p = f"{V} = ANY(%s::text[])", p + [options]
        type_, type_p = f"array_position(%s::text[], {V})", [options] + p
    else:
        from oto_mcp.db.query import date_debut_sql      # inchangée par ce lot
        type_, type_p = date_debut_sql(V), p
        conforme, conforme_p = f"{type_} IS NOT NULL", p
    ordre = (f"CASE WHEN {vide} THEN 2 WHEN {conforme} THEN 0 ELSE 1 END, "
             f"CASE WHEN NOT {vide} AND {conforme} THEN {type_} END {sens}, "
             f"{V} ASC, row_id {sens}")
    ordre_p = vide_p + conforme_p + vide_p + conforme_p + type_p + p
    sante = (f"COUNT(*) FILTER (WHERE NOT {vide} AND NOT {conforme}) AS off_type, "
             f"COUNT(*) FILTER (WHERE {vide}) AS empty")
    return ordre, ordre_p, sante, vide_p + conforme_p + vide_p


def _page_avant(ns_id, cles, ordre, ordre_p, sante, sante_p, filtres, limit, offset):
    from oto_mcp.db._conn import _connect
    from oto_mcp.db.datastore import _page_en_un_message
    from oto_mcp.db.query import _ds_filter_clauses

    clauses, clauses_p = _ds_filter_clauses(filtres)     # lecture par défaut : sur `data`
    ou = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    sql = (f"WITH {_CTE_AVANT} WHERE ns_id = %s), f AS (SELECT * FROM s {ou}), "
           f"agg AS (SELECT COUNT(*) AS total, {sante} FROM f), "
           f"p AS (SELECT row_id, row_number() OVER (ORDER BY {ordre}) AS rn "
           "FROM f ORDER BY rn LIMIT %s OFFSET %s) "
           "SELECT agg.total, agg.off_type, agg.empty, p.rn, dr.row_id, dr.created_at, "
           "dr.updated_at, dr.data, dr.rev, dr.claimed_by, dr.claimed_until, dr.claimed_run, "
           "dr.claims, dr.abandon_reason, dr.abandon_run, "
           "(dr.claimed_until IS NOT NULL AND dr.claimed_until > NOW()) AS claim_active "
           "FROM agg LEFT JOIN p ON TRUE LEFT JOIN datastore_rows dr "
           "ON dr.row_id = p.row_id AND dr.ns_id = %s ORDER BY p.rn")
    params = [sorted(cles), ns_id, *clauses_p, *sante_p, *ordre_p, limit, offset, ns_id]
    with _connect() as conn:
        r = _page_en_un_message(
            conn, sql, tuple(params),
            stats="max(t.total) AS total, max(t.off_type) AS off_type, max(t.empty) AS empty, ")
    return r["lignes"], int(r["total"]), int(r["off_type"]), int(r["empty"])


def _filtres(nom):
    from oto_mcp.datastore.dates import typer_les_clauses

    return typer_les_clauses({
        "aucun": [],
        "texte": [{"field": "nom", "op": "contains", "value": "a"}],
        "nombre": [{"field": "montant", "op": "gte", "value": 5}],
        "meme colonne, vide": [{"field": "montant", "op": "not_empty"},
                               {"field": "etat", "op": "ne", "value": "perdu"}],
        "date": [{"field": "echeance", "op": "gte", "value": "2026-09"},
                 {"field": "echeance", "op": "ne", "value": "2026-09-04"}],
        "groupe": [{"any": [[{"field": "etat", "op": "in", "value": ["ouvert", "gagné"]},
                             {"field": "libre", "op": "empty"}],
                            [{"field": "echeance", "op": "lt", "value": "2026-09"}]]}],
        "plusieurs colonnes": [{"fields": ["nom", BIZARRE], "op": "empty", "match": "all"}],
        "meta": [{"field": "_updated_at", "op": "gte", "value": "2026-03-02"},
                 {"field": BIZARRE, "op": "eq", "value": "x"}],
    }[nom], lambda: SCHEMA)


FILTRES = ["aucun", "texte", "nombre", "meme colonne, vide", "date", "groupe",
           "plusieurs colonnes", "meta"]


def _cles(colonne, filtres):
    from oto_mcp.db.query import thinnable_read_keys      # inchangée par ce lot
    return thinnable_read_keys(colonne, filtres)


# ── tris : lignes, ordre, total, compteurs ────────────────────────────────────

@pytest.mark.parametrize("filtre", FILTRES)
@pytest.mark.parametrize("sens", ["asc", "desc"])
@pytest.mark.parametrize("colonne,otype,options", [
    ("montant", "number", None), ("echeance", "date", None), ("etat", "enum", OPTIONS),
    # `""` parmi les options : vide d'abord, jamais rangé comme l'option.
    ("etat", "enum", [*OPTIONS, ""])])
def test_tri_type_identique_a_la_forme_d_avant(tableaux, colonne, otype, options, sens, filtre):
    from oto_mcp.db import datastore as dsdb

    filtres = _filtres(filtre)
    tri = _tri_avant(colonne, otype, options, sens.upper())
    for ns_id in tableaux:
        for offset, limit in ((0, 40), (40, 40), (200, 60), (0, _N), (_N + 9, 5)):
            attendu = _page_avant(ns_id, _cles(colonne, filtres), *tri, filtres, limit, offset)
            rendu = dsdb.datastore_page_with_stats(
                ns_id, offset=offset, limit=limit, order_by=colonne, order_dir=sens,
                filters=filtres or None, order_type=otype, order_options=options)
            assert rendu == attendu
        if filtre == "aucun":
            assert attendu[1] == _N and attendu[2] > 0 and attendu[3] > 0, "banc sans écart"
        assert attendu[1] > 0, "un filtre qui ne garde rien ne prouve rien"


@pytest.mark.parametrize("filtre", FILTRES)
@pytest.mark.parametrize("sens", ["asc", "desc"])
@pytest.mark.parametrize("colonne", ["nom", "libre", BIZARRE])
def test_tri_de_texte_ou_non_declare_identique(tableaux, colonne, sens, filtre):
    """Sans filtre, ce tri passait par les lignes entières (`datastore_list_rows`) et un
    compte à part : `datastore_page_with_stats` les sert maintenant, à l'identique."""
    from oto_mcp.db import datastore as dsdb

    filtres = _filtres(filtre)
    V, p = _valeur_avant(colonne)
    ordre = f"{V} {sens.upper()}, row_id {sens.upper()}"
    for ns_id in tableaux:
        for offset, limit in ((0, 40), (40, 40), (0, _N), (_N + 9, 5)):
            rendu = dsdb.datastore_page_with_stats(
                ns_id, offset=offset, limit=limit, order_by=colonne, order_dir=sens,
                filters=filtres or None)
            assert rendu == _page_avant(ns_id, _cles(colonne, filtres), ordre, p,
                                        "0 AS off_type, 0 AS empty", [], filtres, limit, offset)
            # … et comme le chemin historique, que la face MCP et `then_by` prennent encore.
            assert rendu[0] == dsdb.datastore_list_rows(
                ns_id, offset=offset, limit=limit, order_by=colonne, order_dir=sens,
                filters=filtres or None)


@pytest.mark.parametrize("sens", ["asc", "desc"])
@pytest.mark.parametrize("meta,ordre", [
    (None, "created_at {s}, row_id {s}"), ("_updated_at", "updated_at {s}, row_id {s}"),
    ("_id", "row_id {s}")])
def test_tri_meta_filtre_identique(tableaux, meta, ordre, sens):
    from oto_mcp.db import datastore as dsdb

    for filtre in FILTRES[1:]:
        filtres = _filtres(filtre)
        for offset in (0, 20):
            assert dsdb.datastore_page_with_stats(
                tableaux[0], offset=offset, limit=20, order_by=meta, order_dir=sens,
                filters=filtres) == _page_avant(
                    tableaux[0], _cles(None, filtres), ordre.format(s=sens.upper()), [],
                    "0 AS off_type, 0 AS empty", [], filtres, 20, offset)


def test_sans_borne_et_sous_projection(tableaux):
    """`limit=None` rend tout, dans l'ordre ; `cles_data` ne change que `data`."""
    from oto_mcp.db import datastore as dsdb

    kw = {"order_by": "montant", "order_type": "number", "order_dir": "asc"}
    page = dsdb.datastore_page_with_stats(tableaux[0], limit=_N, **kw)
    tout = dsdb.datastore_page_with_stats(tableaux[0], limit=None, **kw)
    assert [r["row_id"] for r in tout[0]] == [r["row_id"] for r in page[0]]
    assert tout[1:] == page[1:] and len(tout[0]) == _N
    reduite = dsdb.datastore_page_with_stats(tableaux[0], limit=_N, cles_data=["nom"], **kw)
    assert reduite[1:] == page[1:]
    assert [(r["row_id"], r["data"]) for r in reduite[0]] == [
        (r["row_id"], {k: v for k, v in r["data"].items() if k == "nom"}) for r in page[0]]


@pytest.mark.parametrize("kw", [
    {}, {"order_by": "_updated_at"}, {"order_by": "nom.comment"},
    {"order_by": "montant", "filters": [{"field": "nom.comment", "op": "not_empty"}]},
    {"order_by": "nom", "q": "alix"}])
def test_ce_qui_ne_se_lit_pas_colonne_par_colonne_garde_son_chemin(tableaux, kw):
    from oto_mcp.db import datastore as dsdb

    assert dsdb.datastore_page_with_stats(tableaux[0], limit=5, **kw) is None


# ── la CTE mince des autres lectures ──────────────────────────────────────────

def test_la_cte_mince_rend_le_meme_data_cle_absente_comprise(tableaux):
    """`datastore_list_rows`, `datastore_count_rows` et `datastore_order_health` ne lisent
    que `s` : la même `s`, à l'octet près, vaut les mêmes réponses. Une clé absente reste
    absente, un `null` stocké reste un `null` — la règle de valeur les confond, donc aucun
    tri ne verrait la différence."""
    from oto_mcp.db._conn import _connect
    from oto_mcp.db.query import thin_read_cte_sql

    colonnes = list(CASES)
    for cles in ([colonnes[0]], colonnes[:2], colonnes):
        filtres = [{"field": k, "op": "empty"} for k in cles]
        for ns_id in tableaux:
            cte, params, _w, _wp = thin_read_cte_sql(ns_id, None, filtres)
            lire = "SELECT row_id, created_at, updated_at, data::text AS d FROM s ORDER BY row_id"
            with _connect() as conn:
                apres = conn.execute(f"WITH {cte} {lire}", params).fetchall()
                avant = conn.execute(f"WITH {_CTE_AVANT} WHERE ns_id = %s) {lire}",
                                     [sorted(cles), ns_id]).fetchall()
                formes = conn.execute(
                    f"WITH {cte} SELECT data ? 'montant' AS la, jsonb_typeof(data->'montant') "
                    "AS forme, COUNT(*) AS n FROM s GROUP BY 1, 2", params).fetchall()
            assert apres == avant and len(apres) == _N
            vues = {(f["la"], f["forme"]) for f in formes}
            assert {(False, None), (True, "null"), (True, "string")} <= vues


# ── count_by ──────────────────────────────────────────────────────────────────

def _compte_avant(ns_id, champs, q, dedans, apres, cles, limite):
    from oto_mcp.db._conn import _connect
    from oto_mcp.db.query import _ds_filter_clauses, _ds_where

    ou_dedans, dedans_p = _ds_where(ns_id, q, dedans)
    clauses, clauses_p = _ds_filter_clauses(apres)
    ou = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    vals = ", ".join(f"({i}, {_REGLE_AVANT})" for i in range(len(champs)))
    sql = (f"WITH {_CTE_AVANT} {ou_dedans}), "
           "u AS (SELECT _u.i, NULLIF(_u.v, '') AS v FROM s, "
           f"LATERAL (VALUES {vals}) AS _u(i, v) {ou}), "
           "g AS (SELECT i, v, COUNT(*) AS n FROM u GROUP BY i, v), "
           "r AS (SELECT i, v, n, "
           "row_number() OVER (PARTITION BY i, (v IS NULL) ORDER BY n DESC, v ASC) AS rk, "
           "COUNT(*) FILTER (WHERE v IS NOT NULL) OVER (PARTITION BY i) AS distinct_n, "
           "SUM(n) OVER (PARTITION BY i) AS total_n FROM g) "
           "SELECT i, v, n, distinct_n, total_n FROM r WHERE v IS NULL OR rk <= %s "
           "ORDER BY i, (v IS NULL), n DESC, v ASC")
    params = [sorted(cles), *dedans_p, *[k for c in champs for k in [c] * 7], *clauses_p, limite]
    with _connect() as conn:
        return conn.execute(sql, params).fetchall()


@pytest.mark.parametrize("filtre", [*FILTRES, "couche", "recherche"])
@pytest.mark.parametrize("champs", [["etat"], list(CASES)], ids=["une", "toutes"])
def test_count_by_identique_a_la_forme_d_avant(tableaux, champs, filtre):
    from oto_mcp.datastore.recherche import recherche
    from oto_mcp.db._conn import _connect
    from oto_mcp.db.query import _build_count_by

    q, dedans, apres = None, None, None
    if filtre == "couche":          # pas amincissable : posé à la source
        dedans = [{"field": "nom.comment", "op": "not_empty"}]
    elif filtre == "recherche":     # lit `data` entière : à la source aussi
        q, apres = recherche("alix", None), _filtres("nombre")
    else:
        apres = _filtres(filtre)
    cles = set(champs) | (_cles(None, apres) or set())
    for ns_id in tableaux:
        for limite in (2, 500):
            sql, params, noms = _build_count_by(ns_id, champs, q, dedans or apres, limite)
            with _connect() as conn:
                rendu = conn.execute(sql, params).fetchall()
            assert noms == champs
            assert rendu == _compte_avant(ns_id, champs, q, dedans, apres, cles, limite)
            assert rendu, "un filtre qui ne garde rien ne prouve rien"


# ── le coût, par la forme et par les blocs ────────────────────────────────────

def _requete_de(monkeypatch, appel) -> tuple[str, tuple]:
    from oto_mcp.db import datastore as dsdb

    vus = []

    class _Conn:
        def execute(self, sql, params=()):
            vus.append((sql, params))
            return self

        def fetchone(self):
            return {"lignes": [], "total": 0, "off_type": 0, "empty": 0}

        def fetchall(self):
            return []

    @contextlib.contextmanager
    def faux():
        yield _Conn()

    with monkeypatch.context() as m:
        m.setattr(dsdb, "_connect", faux)
        appel(dsdb)
    (requete,) = vus
    return requete


@pytest.mark.parametrize("otype,options", [("number", None), ("date", None),
                                           ("enum", OPTIONS), (None, None)])
def test_la_regle_de_valeur_s_evalue_une_fois_par_colonne(live, monkeypatch, otype, options):
    """Écrite une fois, ET planifiée une fois : sans les `OFFSET 0`, PostgreSQL déplie les
    sous-requêtes et la règle entière revient à chaque emploi de la valeur."""
    from oto_mcp.db._conn import _connect

    def plan_de(appel):
        sql, params = _requete_de(monkeypatch, appel)
        with _connect() as conn:
            plan = "\n".join(r["QUERY PLAN"] for r in conn.execute(
                "EXPLAIN (VERBOSE) " + sql, params).fetchall())
        assert "jsonb_each" not in sql
        return plan

    plan = plan_de(lambda d: d.datastore_page_with_stats(
        1, limit=5, order_by="a", order_type=otype, order_options=options,
        filters=[{"field": "a", "op": "not_empty"}, {"field": "b", "op": "eq", "value": 1}],
    ))
    # `data` détoastée une fois ; deux cases lues, deux valeurs ; une valeur typée.
    assert (plan.count("data ||"), plan.count("-> '"), plan.count("? 'valeur'")) == (1, 2, 2)
    if otype:
        assert plan.count({"number": ")::numeric", "date": "pg_input_is_valid",
                           "enum": "array_position"}[otype]) == 1
    plan = plan_de(lambda d: d.datastore_count_by(1, ["a", "b", "c"]))
    assert (plan.count("data ||"), plan.count("-> '"), plan.count("? 'valeur'")) == (1, 3, 3)


def test_les_blocs_lus_ne_dependent_pas_du_nombre_de_colonnes(live):
    """Sur des lignes TOASTées, lire six colonnes coûte les blocs d'une seule : c'est ce
    que perdrait un `OFFSET 0` retiré (le planificateur déplierait la sous-requête et
    détoasterait `data` à chaque colonne)."""
    from oto_mcp import db
    from oto_mcp.db._conn import _connect
    from oto_mcp.db.query import _build_count_by

    db.upsert_user(SUB, email=f"{SUB}@lecture.invalid", name=SUB)
    ns_id = db.create_datastore("user", SUB, "lecture-toast")
    with _connect() as conn:
        conn.cursor().executemany(
            "INSERT INTO datastore_rows (ns_id, row_id, data) VALUES (%s, %s, %s::jsonb)",
            [(ns_id, f"r-{i:04d}", json.dumps({
                **{f"c{k}": f"{(i + k) % 4}" for k in range(6)},
                "lourd": os.urandom(4000).hex()})) for i in range(300)])

    def blocs(champs):
        sql, params, _ = _build_count_by(ns_id, champs, None, None, 50)
        with _connect() as conn:
            plan = conn.execute("EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) " + sql,
                                params).fetchone()
        racine = list(plan.values())[0][0]["Plan"]
        return racine["Shared Hit Blocks"] + racine["Shared Read Blocks"]

    blocs(["c0"])                                       # chauffe le catalogue
    une, six = blocs(["c0"]), blocs([f"c{k}" for k in range(6)])
    assert une > 600, "lignes non TOASTées : le banc ne mesure rien"
    assert six < une * 1.2, (une, six)
