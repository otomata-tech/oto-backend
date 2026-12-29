"""La clé métier compare la valeur que SERT la lecture, sur ses quatre chemins (oto#223).

Avant, trois règles pour une clé : l'index et le lookup comparaient le texte V1
(`COALESCE(data->'k'->>'valeur', data->>'k')`), les groupes de doublons et la fusion le
texte brut `data->>'k'`, la lecture la règle d'oto#163 (`unwrap`, `field_value_sql`).
Deux lignes qui servent la même valeur échappaient au contrôle ; deux lignes qui n'en
servent aucune se heurtaient, ou fusionnaient.

Depuis le 19/12/2026, la clé déclarée est STOCKÉE (`datastore_business_keys`, par la fonction
`datastore_cle_metier_v1`, `db/cle_metier.py`) sous UN index unique `(ns_id, bkey)`.
Contre un vrai PostgreSQL et le schéma réel, parce que le sujet est ce que la BASE compare :
- cellule par cellule, la valeur servie (`unwrap`) confrontée à `bkey`, à l'expression de
  lecture, au lookup, aux groupes de doublons et à la fusion ;
- les quatre reproductions de l'issue, jouées sur les vraies fonctions ;
- la définition enregistrée de l'index et le plan du vrai lookup, figés : le lookup d'une
  clé déclarée est servi par l'index, en plan personnalisé comme générique.
"""
from __future__ import annotations

import json
import uuid
from contextlib import contextmanager

import psycopg
import pytest
from psycopg import sql

pytestmark = pytest.mark.usefixtures("live")

INDEXDEF = ("CREATE UNIQUE INDEX uq_datastore_business_keys ON "
            "public.datastore_business_keys USING btree (ns_id, bkey)")
MODES = ("force_custom_plan", "force_generic_plan")


@pytest.fixture()
def pg(pg_module_dsn):
    with psycopg.connect(pg_module_dsn, autocommit=True) as c:
        yield c


def _tableau(cle: str | None = "k") -> int:
    from oto_mcp import db
    ns = db.create_datastore("user", "sub-223", "t223-" + uuid.uuid4().hex[:8])
    if cle:
        db.set_datastore_schema(ns, {"fields": [{"name": cle}], "key": cle})
    return ns


def _ins(c, ns: int, rid: str, cellule, **autres) -> None:
    c.execute("INSERT INTO datastore_rows (ns_id, row_id, data) VALUES (%s, %s, %s::jsonb)",
              (ns, rid, json.dumps({"k": cellule, **autres})))


# --- cellule par cellule : servie = comparée ---------------------------------

TEMOINS = [
    pytest.param("123", id="scalaire-a-plat"),
    pytest.param({"valeur": "123"}, id="enveloppe-valeur"),
    pytest.param({"valeur": "123", "comment": "c", "origine": "o"}, id="valeur-et-couches"),
    pytest.param({"origine": ""}, id="couches-seules"),
    pytest.param({"comment": "à vérifier", "link": "x"}, id="couches-seules-2"),
    pytest.param({"valeur": None, "origine": "x"}, id="valeur-null"),
    pytest.param({"raison": "sociale", "n": 1}, id="objet-json-metier"),
    pytest.param(5, id="nombre"),
    pytest.param(True, id="booleen"),
]


def _texte_servi(cellule):
    """La valeur servie (`unwrap`), rendue en texte comme `data->>` la rend."""
    from oto_mcp.datastore.couches import unwrap
    v = unwrap(cellule)
    if v is None:
        return None
    return v if isinstance(v, str) else json.dumps(v)


@pytest.mark.parametrize("cellule", TEMOINS)
def test_bkey_est_la_valeur_servie(pg, cellule):
    """`bkey` (posée par le déclencheur) ET l'expression de lecture rendent la même
    chose : la valeur servie."""
    from oto_mcp.db.paths import field_value_sql
    ns = _tableau()
    _ins(pg, ns, "r", cellule)
    lu = pg.execute(sql.SQL("SELECT bkey, {l} FROM datastore_rows LEFT JOIN "
                            "datastore_business_keys USING (ns_id, row_id) WHERE ns_id = %s").format(
        l=field_value_sql("k")), (ns,)).fetchone()
    servi = _texte_servi(cellule)
    if isinstance(cellule, dict) and "raison" in cellule:
        # Un objet métier se compare sur le texte JSONB de la base, pas sur un dump Python.
        servi = pg.execute("SELECT data->>'k' FROM datastore_rows WHERE ns_id = %s",
                           (ns,)).fetchone()[0]
    assert lu == (servi, servi)


@pytest.mark.parametrize("cellule", TEMOINS)
def test_le_lookup_trouve_la_ligne_par_sa_valeur_servie(pg, cellule):
    """Le lookup cherche la valeur DÉBALLÉE (ce que lui passent les écrivains) : il
    retrouve la ligne qui la sert, sous toutes ses formes — par `bkey` quand la clé est
    déclarée, par l'expression quand elle ne l'est pas."""
    from oto_mcp.datastore.couches import unwrap
    from oto_mcp.db.datastore import datastore_find_row_id_by_key
    v = unwrap(cellule)
    if v is None:
        return  # aucun écrivain ne cherche une clé absente
    for cle in ("k", None):
        ns = _tableau(cle)
        _ins(pg, ns, "r", cellule)
        assert datastore_find_row_id_by_key(ns, "k", v) == "r", cle


@pytest.mark.parametrize("cellule", TEMOINS)
def test_doublons_et_fusion_voient_ce_que_l_index_voit(pg, cellule):
    """Deux lignes, sur un tableau SANS clé : la cellule témoin, et la même valeur servie
    écrite à plat. Les groupes de doublons les voient ensemble exactement quand l'index
    les refuserait ensemble ; une cellule sans valeur servie ne fait doublon avec rien.
    Après résorption, la clé se déclare."""
    from oto_mcp import db
    from oto_mcp.datastore.couches import unwrap
    from oto_mcp.db.datastore import (datastore_key_dup_groups,
                                      datastore_merge_key_duplicates)
    ns = _tableau(None)
    v = unwrap(cellule)
    _ins(pg, ns, "r1", cellule, a=1)
    _ins(pg, ns, "r2", cellule if v is None else v, b=2)
    groupes = datastore_key_dup_groups(ns, "k")
    if v is None:
        assert groupes == []
        assert datastore_merge_key_duplicates(ns, "k") == 0
    else:
        assert [g["n"] for g in groupes] == [2]
        with pytest.raises(psycopg.errors.UniqueViolation):
            db.set_datastore_schema(ns, {"fields": [{"name": "k"}], "key": "k"})
        assert datastore_merge_key_duplicates(ns, "k") == 1
        reste = pg.execute("SELECT row_id, data FROM datastore_rows WHERE ns_id = %s",
                           (ns,)).fetchall()
        assert [r[0] for r in reste] == ["r1"]
        assert reste[0][1]["a"] == 1 and reste[0][1]["b"] == 2
    db.set_datastore_schema(ns, {"fields": [{"name": "k"}], "key": "k"})   # posable


# --- les quatre reproductions de l'issue --------------------------------------

def test_repro_1_deux_cases_sans_valeur_ne_se_heurtent_pas(pg):
    ns = _tableau()
    _ins(pg, ns, "r1", {"origine": ""})
    _ins(pg, ns, "r2", {"origine": ""})        # V1 : UniqueViolation
    assert pg.execute("SELECT count(*) FROM datastore_rows WHERE ns_id = %s",
                      (ns,)).fetchone()[0] == 2


def test_repro_2_une_cle_nue_et_la_meme_enveloppee_sont_un_doublon(pg):
    from oto_mcp.db.datastore import (datastore_key_dup_groups,
                                      datastore_merge_key_duplicates)
    ns = _tableau()
    _ins(pg, ns, "r1", "123")
    with pytest.raises(psycopg.errors.UniqueViolation):
        _ins(pg, ns, "r2", {"valeur": "123", "comment": "c"})
    ns2 = _tableau(None)
    _ins(pg, ns2, "r1", "123")
    _ins(pg, ns2, "r2", {"valeur": "123", "comment": "c"})
    assert datastore_key_dup_groups(ns2, "k") == [{"value": "123", "n": 2}]
    assert datastore_merge_key_duplicates(ns2, "k") == 1


def test_repro_3_pas_de_faux_doublon_sur_une_enveloppe_sans_valeur(pg):
    from oto_mcp.db.datastore import datastore_key_dup_groups
    ns = _tableau(None)
    _ins(pg, ns, "r1", {"comment": "à vérifier"})
    _ins(pg, ns, "r2", {"comment": "à vérifier"})
    assert datastore_key_dup_groups(ns, "k") == []


def test_repro_4_la_fusion_ne_confond_pas_deux_cles_vides(pg):
    from oto_mcp.db.datastore import datastore_merge_key_duplicates
    ns = _tableau(None)
    _ins(pg, ns, "r1", {"origine": ""}, a=1)
    _ins(pg, ns, "r2", {"origine": ""}, b=2)
    assert datastore_merge_key_duplicates(ns, "k") == 0
    assert pg.execute("SELECT count(*) FROM datastore_rows WHERE ns_id = %s",
                      (ns,)).fetchone()[0] == 2


def test_le_lookup_rend_le_texte_comme_la_base(pg):
    """`True` en Python, `true` en base : le texte de la valeur cherchée est rendu par
    la base, pas par `str()` — sinon une clé booléenne ne se retrouvait jamais."""
    from oto_mcp.db.datastore import datastore_find_row_id_by_key
    n1, n2 = _tableau(), _tableau()
    _ins(pg, n1, "r", True)
    _ins(pg, n2, "s", 5)
    assert datastore_find_row_id_by_key(n1, "k", True) == "r"
    assert datastore_find_row_id_by_key(n2, "k", "5") == "s"
    assert datastore_find_row_id_by_key(n2, "k", 5) == "s"


# --- la définition et le plan, figés ------------------------------------------

@pytest.fixture()
def peuplee(pg):
    """Deux tableaux à clé `siren`, assez peuplés pour que le planner choisisse sans
    qu'on le force."""
    from oto_mcp import db
    nss = []
    for _ in range(2):
        ns = db.create_datastore("user", "sub-223", "p223-" + uuid.uuid4().hex[:8])
        db.set_datastore_schema(ns, {"fields": [{"name": "siren"}], "key": "siren"})
        pg.execute("INSERT INTO datastore_rows (ns_id, row_id, data) "
                   "SELECT %s, 'g' || g, jsonb_build_object('siren', lpad(g::text, 9, '0')) "
                   "FROM generate_series(1, 3000) g", (ns,))
        nss.append(ns)
    pg.execute("INSERT INTO datastore_rows (ns_id, row_id, data) VALUES "
               "(%s, 'a', '{\"siren\": \"552081317\"}'), "
               "(%s, 'b', '{\"siren\": {\"valeur\": \"111111111\", \"comment\": \"registre\"}}')",
               (nss[0], nss[0]))
    pg.execute("ANALYZE datastore_rows")
    pg.execute("ANALYZE user_datastores")
    return pg, nss[0]


def _plan(conn, requete: str, params: dict, mode: str) -> str:
    """Le plan de la requête PRÉPARÉE, dans le mode demandé — le chemin qu'emprunte une
    requête que psycopg a préparée côté serveur."""
    noms = list(params)
    texte = requete
    for i, nom in enumerate(noms, 1):
        texte = texte.replace(f"%({nom})s", f"${i}")
    conn.execute(f"SET plan_cache_mode = {mode}")
    conn.execute(f"PREPARE lookup_223 AS {texte}")
    try:
        appel = sql.SQL("EXPLAIN EXECUTE lookup_223({})").format(
            sql.SQL(", ").join(sql.Literal(params[n]) for n in noms))
        return "\n".join(r[0] for r in conn.execute(appel))
    finally:
        conn.execute("DEALLOCATE lookup_223")
        conn.execute("RESET plan_cache_mode")


def _lookup_capture(monkeypatch, ns: int, cle) -> tuple[str, dict, object]:
    """Exécute le VRAI lookup et rend `(requête, paramètres, row_id trouvé)`, capturés sur
    sa connexion — rien n'est recomposé ici."""
    from oto_mcp.db import datastore as dsdb
    vu: dict = {}
    reel = dsdb._connect

    @contextmanager
    def espion():
        with reel() as conn:
            class _Connexion:
                def execute(self, requete, params=None):
                    vu["requete"] = requete.as_string(conn)
                    vu["params"] = dict(params or {})
                    return conn.execute(requete, params)
            yield _Connexion()

    monkeypatch.setattr(dsdb, "_connect", espion)
    trouve = dsdb.datastore_find_row_id_by_key(ns, "siren", cle)
    monkeypatch.undo()
    return vu["requete"], vu["params"], trouve


def test_la_definition_enregistree_par_postgres_est_l_index_unique(pg):
    indexdef = pg.execute(
        "SELECT pg_get_indexdef('uq_datastore_business_keys'::regclass)").fetchone()[0]
    assert indexdef == INDEXDEF


def test_le_lookup_trouve_une_cle_nue_comme_une_cle_enveloppee(peuplee, monkeypatch):
    _, ns = peuplee
    assert _lookup_capture(monkeypatch, ns, "552081317")[2] == "a"
    assert _lookup_capture(monkeypatch, ns, "111111111")[2] == "b"


@pytest.mark.parametrize("mode", MODES)
def test_le_lookup_est_servi_par_l_index_dans_les_deux_plans(peuplee, monkeypatch, mode):
    """`ns_id` est une COLONNE de l'index, plus le prédicat d'un index partiel par
    tableau (oto#225) : le plan GÉNÉRIQUE, celui que PostgreSQL peut retenir une fois que
    psycopg a préparé la requête, l'emprunte aussi. Le lookup rend la bonne ligne."""
    conn, ns = peuplee
    requete, params, trouve = _lookup_capture(monkeypatch, ns, "552081317")
    assert trouve == "a"
    plan = _plan(conn, requete, params, mode)
    assert "uq_datastore_business_keys" in plan, plan


def test_temoin_une_cle_non_declaree_ne_prend_pas_l_index(peuplee, monkeypatch):
    """Sans ce témoin, l'épreuve précédente pourrait être verte par construction : le même
    lookup sur une colonne que le tableau ne déclare pas compare l'expression de lecture,
    et ne trouve pas l'index (la branche `bkey` est écartée une fois pour toutes)."""
    conn, ns = peuplee
    from oto_mcp.db import datastore as dsdb
    requete, params, _ = _lookup_capture(monkeypatch, ns, "552081317")
    params = {**params, "k": "autre"}
    plan = _plan(conn, requete, params, "force_custom_plan")
    assert "One-Time Filter" in plan, plan
    assert dsdb.datastore_find_row_id_by_key(ns, "autre", "552081317") is None
