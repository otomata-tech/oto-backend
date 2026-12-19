"""La clé métier MATÉRIALISÉE : `datastore_rows.bkey` et UN index unique (19/12/2026).

Le service ne pose plus aucun index : la colonne, la fonction de la règle, les deux
déclencheurs et l'index naissent d'une révision (`db/cle_metier.py`). Contre la vraie base,
parce que tout le sujet est ce que POSTGRESQL tient seul :

- la ligne porte sa clé dès l'écriture, quel que soit le chemin (insertion, fusion,
  `UPDATE` brut), et l'index refuse le doublon ;
- l'upsert du store converge sur la ligne existante ;
- changer la clé recalcule les lignes en DML — un échange de valeurs passe, un doublon
  refuse et RIEN n'est écrit ; retirer la clé vide `bkey` ; une pose qui garde la clé ne
  touche aucune ligne ;
- une écriture EN VOL pendant un changement de clé finit recalculée ;
- supprimer un tableau ne laisse rien ;
- aucun de ces gestes n'émet de DDL (relevé par un déclencheur d'événement) ;
- la vérification quotidienne est en lecture seule, et voit un `ds_bkey_*` survivant.
"""
from __future__ import annotations

import json
import threading
import uuid

import psycopg
import pytest

pytestmark = pytest.mark.usefixtures("live")

SCHEMA = {"key": "siren", "fields": [{"key": "siren", "type": "text"},
                                     {"key": "autre", "type": "text"},
                                     {"key": "nom", "type": "text"}]}


@pytest.fixture()
def pg(pg_module_dsn):
    with psycopg.connect(pg_module_dsn, autocommit=True) as c:
        yield c


def _table(schema=SCHEMA):
    from oto_mcp import db
    from oto_mcp.datastore.core import make_store
    ns_id = db.create_datastore("user", "sub-bkey", "b-" + uuid.uuid4().hex[:8])
    st = make_store("sub-bkey")
    if schema is not None:
        st.set_schema(str(ns_id), schema)
    return st, str(ns_id), ns_id


def _bkeys(c, ns_id: int) -> dict:
    return {r[0]: r[1] for r in c.execute(
        "SELECT row_id, bkey FROM datastore_rows WHERE ns_id = %s", (ns_id,))}


def _ins(c, ns_id: int, rid: str, **data) -> None:
    c.execute("INSERT INTO datastore_rows (ns_id, row_id, data) VALUES (%s, %s, %s::jsonb)",
              (ns_id, rid, json.dumps(data)))


# ── la ligne porte sa clé, l'index refuse le doublon ─────────────────────────

def test_la_ligne_porte_sa_cle_par_tous_les_chemins(pg):
    from oto_mcp import db
    st, ns, ns_id = _table()
    st.append_row(ns, {"siren": "111", "nom": "A"})
    db.datastore_insert_row(ns_id, "brute", {"siren": {"valeur": "222", "comment": "c"}})
    _ins(pg, ns_id, "sql", siren=333)
    _ins(pg, ns_id, "sans", nom="pas de clé")
    vus = _bkeys(pg, ns_id)
    assert sorted(v for v in vus.values() if v) == ["111", "222", "333"]
    assert vus["sans"] is None
    pg.execute("UPDATE datastore_rows SET data = data || '{\"siren\": \"444\"}' "
               "WHERE ns_id = %s AND row_id = 'sql'", (ns_id,))
    assert _bkeys(pg, ns_id)["sql"] == "444"


def test_un_tableau_sans_cle_ne_remplit_rien(pg):
    _, _, ns_id = _table({"fields": SCHEMA["fields"]})
    _ins(pg, ns_id, "a", siren="1")
    _ins(pg, ns_id, "b", siren="1")
    assert _bkeys(pg, ns_id) == {"a": None, "b": None}


def test_l_index_refuse_le_doublon_dans_un_tableau_pas_entre_deux(pg):
    _, _, n1 = _table()
    _, _, n2 = _table()
    _ins(pg, n1, "a", siren="1")
    _ins(pg, n2, "a", siren="1")                     # autre tableau : permis
    with pytest.raises(psycopg.errors.UniqueViolation):
        _ins(pg, n1, "b", siren={"valeur": "1", "origine": "registre"})


def test_l_upsert_du_store_converge_sur_la_ligne_existante(pg):
    st, ns, ns_id = _table()
    st.append_row(ns, {"siren": "111", "nom": "A"})
    out = st.write_rows(ns, [{"siren": "111", "autre": "x"}, {"siren": "222"}],
                        key="siren", upsert=True)
    assert (out["inserted"], out["updated"]) == (1, 1)
    lignes = {r[1]: r[0] for r in pg.execute(
        "SELECT data, bkey FROM datastore_rows WHERE ns_id = %s", (ns_id,))}
    assert set(lignes) == {"111", "222"}
    assert lignes["111"]["nom"] == "A" and lignes["111"]["autre"] == "x"


# ── changer, retirer, garder la clé ──────────────────────────────────────────

def test_changer_la_cle_recalcule_les_lignes_meme_en_echange(pg):
    """Deux lignes échangent leurs valeurs entre l'ancienne clé et la nouvelle : en un
    seul passage, la première heurterait la seconde. Le recalcul passe."""
    st, ns, ns_id = _table()
    _ins(pg, ns_id, "r1", siren="1", autre="2")
    _ins(pg, ns_id, "r2", siren="2", autre="1")
    _ins(pg, ns_id, "r3", siren="3")
    st.set_schema(ns, {**SCHEMA, "key": "autre"})
    assert _bkeys(pg, ns_id) == {"r1": "2", "r2": "1", "r3": None}


def test_changer_pour_une_cle_en_doublon_refuse_et_n_ecrit_rien(pg):
    from oto_mcp import db
    st, ns, ns_id = _table()
    _ins(pg, ns_id, "r1", siren="1", autre="x")
    _ins(pg, ns_id, "r2", siren="2", autre="x")
    with pytest.raises(ValueError, match="DOUBLON") as e:
        st.set_schema(ns, {**SCHEMA, "key": "autre"})
    assert "schema.key='autre' refusée" in str(e.value)
    assert (db.get_datastore_by_id(ns_id)["schema"] or {}).get("key") == "siren"
    assert _bkeys(pg, ns_id) == {"r1": "1", "r2": "2"}
    # Le même refus au niveau de la base, si le contrôle a été devancé : rien n'est écrit.
    with pytest.raises(psycopg.errors.UniqueViolation):
        db.set_datastore_schema(ns_id, {**SCHEMA, "key": "autre"})
    assert _bkeys(pg, ns_id) == {"r1": "1", "r2": "2"}


def test_retirer_la_cle_vide_bkey(pg):
    st, ns, ns_id = _table()
    _ins(pg, ns_id, "r1", siren="1")
    st.set_schema(ns, {"fields": SCHEMA["fields"]})
    assert _bkeys(pg, ns_id) == {"r1": None}
    _ins(pg, ns_id, "r2", siren="1")                 # plus de contrainte
    st.set_schema(ns, None)
    assert _bkeys(pg, ns_id) == {"r1": None, "r2": None}


def test_une_pose_qui_garde_la_cle_ne_touche_aucune_ligne(pg):
    st, ns, ns_id = _table()
    _ins(pg, ns_id, "r1", siren="1")
    avant = pg.execute("SELECT xmin::text FROM datastore_rows WHERE ns_id = %s",
                       (ns_id,)).fetchone()[0]
    st.set_schema(ns, {**SCHEMA, "fields": [*SCHEMA["fields"],
                                            {"key": "neuf", "type": "text"}]})
    apres = pg.execute("SELECT xmin::text FROM datastore_rows WHERE ns_id = %s",
                       (ns_id,)).fetchone()[0]
    assert avant == apres


def test_une_ecriture_en_vol_pendant_un_changement_de_cle_finit_recalculee(pg_module_dsn):
    """L'insertion tient la ligne du tableau `FOR KEY SHARE` jusqu'à son commit ; le
    changement de clé prend `FOR UPDATE` et l'attend, puis recalcule — la ligne neuve
    comprise. Sans cette garde, elle garderait la `bkey` de l'ancienne clé."""
    from oto_mcp import db
    _, _, ns_id = _table()
    with psycopg.connect(pg_module_dsn) as ecrivain:
        _ins(ecrivain, ns_id, "en-vol", siren="1", autre="9")      # transaction ouverte
        fini = threading.Event()

        def changer():
            db.set_datastore_schema(ns_id, {**SCHEMA, "key": "autre"})
            fini.set()

        t = threading.Thread(target=changer)
        t.start()
        assert not fini.wait(0.5), "le changement de clé doit attendre l'écriture en vol"
        ecrivain.commit()
        t.join(10)
    assert fini.is_set()
    with psycopg.connect(pg_module_dsn) as c:
        assert _bkeys(c, ns_id) == {"en-vol": "9"}


# ── supprimer un tableau ─────────────────────────────────────────────────────

def test_supprimer_un_tableau_ne_laisse_rien(pg):
    from oto_mcp import db
    _, _, ns_id = _table()
    _ins(pg, ns_id, "r1", siren="1")
    assert db.delete_datastore_by_id(ns_id)
    assert pg.execute("SELECT count(*) FROM datastore_rows WHERE ns_id = %s",
                      (ns_id,)).fetchone()[0] == 0


# ── aucun DDL ────────────────────────────────────────────────────────────────

@pytest.fixture()
def releve_ddl(pg):
    """Un déclencheur d'ÉVÉNEMENT relève toute commande DDL de la base pendant le banc :
    le seul témoin qui voit aussi un DDL composé ailleurs que là où on l'attend."""
    pg.execute("CREATE TABLE IF NOT EXISTS _releve_ddl (tag text)")
    pg.execute("TRUNCATE _releve_ddl")
    pg.execute("CREATE OR REPLACE FUNCTION _releve_ddl_f() RETURNS event_trigger "
               "LANGUAGE plpgsql AS $$ BEGIN INSERT INTO _releve_ddl VALUES (tg_tag); END $$")
    pg.execute("DROP EVENT TRIGGER IF EXISTS _releve_ddl_t")
    pg.execute("CREATE EVENT TRIGGER _releve_ddl_t ON ddl_command_start "
               "EXECUTE FUNCTION _releve_ddl_f()")
    try:
        yield lambda: [r[0] for r in pg.execute("SELECT tag FROM _releve_ddl")]
    finally:
        pg.execute("DROP EVENT TRIGGER IF EXISTS _releve_ddl_t")


def test_poser_changer_retirer_la_cle_et_supprimer_n_emettent_aucun_ddl(pg, releve_ddl):
    from oto_mcp import db
    st, ns, ns_id = _table(None)
    _ins(pg, ns_id, "r1", siren="1", autre="2")
    st.set_schema(ns, SCHEMA)
    st.set_schema(ns, {**SCHEMA, "key": "autre"})
    st.set_schema(ns, {"fields": SCHEMA["fields"]})
    st.set_schema(ns, SCHEMA)
    db.delete_datastore_by_id(ns_id)
    assert releve_ddl() == []


# ── la vérification quotidienne, en lecture seule ────────────────────────────

def test_la_verification_est_verte_puis_voit_un_ancien_index(pg, releve_ddl):
    from oto_mcp import maintenance
    out = maintenance.key_indexes()
    assert out["ok"] and out["index"] == "valide", out
    assert releve_ddl() == []
    _, _, ns_id = _table()
    pg.execute(f"CREATE UNIQUE INDEX ds_bkey_{ns_id} ON datastore_rows ((data->>'siren')) "
               f"WHERE ns_id = {ns_id}")
    try:
        out = maintenance.key_indexes()
        assert not out["ok"] and out["anciens_index"] == [f"ds_bkey_{ns_id}"], out
    finally:
        pg.execute(f"DROP INDEX ds_bkey_{ns_id}")


def test_une_bkey_fausse_se_voit(pg):
    from oto_mcp import maintenance
    _, _, ns_id = _table()
    _ins(pg, ns_id, "r1", siren="1")
    pg.execute("UPDATE datastore_rows SET bkey = 'faux' WHERE ns_id = %s", (ns_id,))
    try:
        out = maintenance.key_indexes()
        assert {"ns_id": ns_id, "lignes": 1} in out["ecarts"], out
    finally:
        pg.execute("UPDATE datastore_rows SET bkey = '1' WHERE ns_id = %s", (ns_id,))


def test_la_fusion_des_doublons_est_a_blanc_par_defaut(pg):
    """Le remède nommé par la révision : à blanc, la liste ; `--apply`, la fusion. Le
    doublon est fabriqué SOUS l'index (l'état d'un tableau qui n'avait pas son
    `ds_bkey_<ns>`), en retirant la `bkey` d'une des deux lignes."""
    from oto_mcp import maintenance
    _, _, ns_id = _table()
    _ins(pg, ns_id, "r1", siren="1", nom="A")
    _ins(pg, ns_id, "r2", siren="2", autre="x")
    # Le déclencheur recalculerait `bkey` sur la donnée neuve : suspendu le temps du geste.
    pg.execute("ALTER TABLE datastore_rows DISABLE TRIGGER datastore_rows_15_cle_metier")
    try:
        pg.execute("UPDATE datastore_rows SET data = data || '{\"siren\": \"1\"}', "
                   "bkey = NULL WHERE ns_id = %s AND row_id = 'r2'", (ns_id,))
    finally:
        pg.execute("ALTER TABLE datastore_rows ENABLE TRIGGER datastore_rows_15_cle_metier")
    a_blanc = maintenance.cles_en_doublon()
    assert [t["ns_id"] for t in a_blanc["tableaux"]] == [ns_id]
    assert len(_bkeys(pg, ns_id)) == 2
    fait = maintenance.cles_en_doublon(dry_run=False)
    assert fait["lignes_supprimees"] == 1
    assert _bkeys(pg, ns_id) == {"r1": "1"}
