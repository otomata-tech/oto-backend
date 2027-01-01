"""La clé métier dans SA table : `datastore_business_keys` et UN index unique.

Le service ne pose aucun index : la table, la fonction de la règle, les trois
déclencheurs et l'index naissent d'une révision (`db/cle_metier.py`). Contre la vraie base,
parce que tout le sujet est ce que POSTGRESQL tient seul :

- la ligne porte sa clé dès l'écriture, quel que soit le chemin (insertion, fusion,
  `UPDATE` brut), et l'index refuse le doublon ;
- l'upsert du store converge sur la ligne existante ;
- changer la clé recalcule les lignes en DML — un échange de valeurs passe, un doublon
  refuse et RIEN n'est écrit ; retirer la clé retire les entrées ; une pose qui garde la clé ne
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
    """La clé de chaque ligne ; une entrée sans sa ligne se voit aussi."""
    return {r[0]: r[1] for r in c.execute(
        "SELECT row_id, c.bkey FROM (SELECT row_id FROM datastore_rows WHERE ns_id = %(n)s) r "
        "FULL JOIN (SELECT row_id, bkey FROM datastore_business_keys WHERE ns_id = %(n)s) c "
        "USING (row_id)", {"n": ns_id})}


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
        "SELECT data, bkey FROM datastore_rows JOIN datastore_business_keys "
        "USING (ns_id, row_id) WHERE ns_id = %s", (ns_id,))}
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


@pytest.mark.parametrize("releve", ["entier", "coupé"])
def test_changer_pour_une_cle_en_doublon_refuse_et_n_ecrit_rien(pg, monkeypatch, releve):
    """Le refus vient de l'index, à la repose : schéma, clés et lignes sont ceux d'avant,
    jusqu'à leur version. Il cite les doublons, ou dit que sa liste est partielle."""
    from oto_mcp import db
    st, ns, ns_id = _table()
    for i in range(1, 7):
        _ins(pg, ns_id, f"r{i}", siren=str(i), autre="x (1)" if i < 4 else "yz"[i % 2])
    etat = lambda: [pg.execute(q, (ns_id,)).fetchall() for q in (   # noqa: E731
        "SELECT schema, xmin::text FROM user_datastores WHERE id = %s",
        "SELECT row_id, bkey, xmin::text FROM datastore_business_keys WHERE ns_id = %s ORDER BY 1",
        "SELECT row_id, data, rev, ctid::text, xmin::text FROM datastore_rows WHERE ns_id = %s "
        "ORDER BY 1")]
    avant = etat()
    if releve == "coupé":
        def coupe(*a, **k):
            raise psycopg.errors.QueryCanceled("canceling statement due to statement timeout")
        monkeypatch.setattr(db, "datastore_key_dup_groups", coupe)
    with pytest.raises(ValueError) as e:
        st.set_schema(ns, {**SCHEMA, "key": "autre"})
    assert str(e.value) == {
        "entier": "schema.key='autre' refusée : 2+ valeurs en DOUBLON dans les rows existantes "
                  "(ex. 'x (1)'×3, 'y'×2). Résorbe-les d'abord (data_write avec key='autre' "
                  "merge les doublons, ou supprime les rows en trop), puis re-déclare la clé.",
        "coupé": "schema.key='autre' refusée : au moins une valeur en DOUBLON dans les rows "
                 "existantes (ex. 'x (1)'). Liste PARTIELLE : le tableau est trop gros pour les "
                 "relever toutes ici, il peut y en avoir d'autres. Résorbe-les d'abord "
                 "(data_write avec key='autre' merge les doublons, ou supprime les rows en "
                 "trop), puis re-déclare la clé.",
    }[releve]
    assert etat() == avant
    _ins(pg, ns_id, "r7", siren="7", autre="x (1)")           # l'ancienne clé tient toujours
    with pytest.raises(psycopg.errors.UniqueViolation):
        _ins(pg, ns_id, "r8", siren="7")


def test_le_releve_des_doublons_est_borne(pg):
    from oto_mcp import db
    _, _, ns_id = _table({"fields": SCHEMA["fields"]})
    pg.execute("INSERT INTO datastore_rows (ns_id, row_id, data) SELECT %s, g::text, "
               "jsonb_build_object('siren', g %% 2) FROM generate_series(1, 5000) g", (ns_id,))
    with pytest.raises(psycopg.errors.QueryCanceled):
        db.datastore_key_dup_groups(ns_id, "siren", delai_ms=1)
    assert len(db.datastore_key_dup_groups(ns_id, "siren", delai_ms=8000)) == 2


def test_changer_la_cle_ne_lit_les_lignes_qu_une_fois(pg, monkeypatch):
    from oto_mcp import db
    st, ns, ns_id = _table()
    _ins(pg, ns_id, "r1", siren="1", autre="x")
    monkeypatch.setattr(db, "datastore_key_dup_groups", lambda *a, **k: pytest.fail("relu"))
    st.set_schema(ns, {**SCHEMA, "key": "autre"})
    assert _bkeys(pg, ns_id) == {"r1": "x"}


def test_changer_la_cle_lit_d_abord_par_lots_sans_verrou(pg, pg_module_dsn, monkeypatch):
    """Les lots passent pendant qu'une écriture tient le tableau ; le recalcul, lui,
    l'attend. Une pose qui garde la clé ne lit rien."""
    from contextlib import contextmanager

    from oto_mcp import db
    from oto_mcp.db import datastore_ns
    _, _, ns_id = _table()
    for n in range(5):
        _ins(pg, ns_id, f"r{n}", siren=str(n), autre=f"a{n}")
    reel, lots = datastore_ns._connect, []

    class Temoin:
        def __init__(self, conn):
            self.conn = conn

        def execute(self, requete, params=None):
            if "FROM datastore_rows" in requete:
                lots.append(params)
            return self.conn.execute(requete, params)

    @contextmanager
    def espionne():
        with reel() as conn:
            yield Temoin(conn)
    monkeypatch.setattr(datastore_ns, "_connect", espionne)
    monkeypatch.setattr(datastore_ns, "LOT_DE_LECTURE", 2)
    db.set_datastore_schema(ns_id, SCHEMA)
    assert lots == []
    with psycopg.connect(pg_module_dsn) as ecrivain:
        _ins(ecrivain, ns_id, "r9", siren="9", autre="a9")
        t = threading.Thread(target=db.set_datastore_schema,
                             args=(ns_id, {**SCHEMA, "key": "autre"}))
        t.start()
        t.join(1.5)
        assert t.is_alive(), "le recalcul attend l'écriture en vol"
        assert [p[2] for p in lots] == ["", "r1", "r3", "r4"], "tout est lu avant le verrou"
        ecrivain.commit()
        t.join(10)
    assert _bkeys(pg, ns_id) == {**{f"r{n}": f"a{n}" for n in range(5)}, "r9": "a9"}


def test_retirer_la_cle_retire_les_entrees(pg):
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
    comprise. Sans cette garde, elle garderait l'ancienne clé."""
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
    assert _bkeys(pg, ns_id) == {}


def test_supprimer_ou_vider_une_ligne_retire_son_entree(pg):
    """Sa valeur redevient libre : une entrée restée refuserait un doublon qui n'en est
    pas un."""
    _, _, ns_id = _table()
    for i in range(4):
        _ins(pg, ns_id, f"r{i}", siren=str(i))
    pg.execute("DELETE FROM datastore_rows WHERE ns_id = %s AND row_id IN ('r0', 'r1')",
               (ns_id,))
    pg.execute("UPDATE datastore_rows SET data = %s::jsonb WHERE ns_id = %s AND row_id = 'r2'",
               (json.dumps({"siren": {"origine": "registre"}}), ns_id))
    assert _bkeys(pg, ns_id) == {"r2": None, "r3": "3"}
    for i in range(3):
        _ins(pg, ns_id, f"n{i}", siren=str(i))
    assert _bkeys(pg, ns_id) == {"r2": None, "r3": "3", "n0": "0", "n1": "1", "n2": "2"}


def test_une_ligne_renommee_ou_deplacee_emmene_son_entree(pg):
    _, _, n1 = _table()
    _, _, n2 = _table({**SCHEMA, "key": "autre"})
    _, _, n3 = _table({"fields": SCHEMA["fields"]})
    _ins(pg, n1, "a", siren="1", autre="9")
    pg.execute("UPDATE datastore_rows SET row_id = 'b' WHERE ns_id = %s", (n1,))
    assert _bkeys(pg, n1) == {"b": "1"}
    pg.execute("UPDATE datastore_rows SET ns_id = %s WHERE ns_id = %s", (n2, n1))
    assert (_bkeys(pg, n1), _bkeys(pg, n2)) == ({}, {"b": "9"})
    pg.execute("UPDATE datastore_rows SET ns_id = %s WHERE ns_id = %s", (n3, n2))
    assert (_bkeys(pg, n2), _bkeys(pg, n3)) == ({}, {"b": None})


def test_une_ecriture_qui_garde_la_cle_ne_touche_pas_l_entree(pg):
    _, _, ns_id = _table()
    _ins(pg, ns_id, "r1", siren="1")
    lire = "SELECT xmin::text, xmax::text FROM datastore_business_keys WHERE ns_id = %s"
    avant = pg.execute(lire, (ns_id,)).fetchone()
    pg.execute("UPDATE datastore_rows SET data = data || '{\"nom\": \"A\"}' WHERE ns_id = %s",
               (ns_id,))
    assert pg.execute(lire, (ns_id,)).fetchone() == avant


def test_changer_la_cle_n_ecrit_aucune_ligne(pg):
    """Tout l'intérêt de la table : le coût d'un changement de clé n'est plus celui de
    réécrire les lignes et leurs index."""
    from oto_mcp import db
    _, _, ns_id = _table()
    for i in range(50):
        _ins(pg, ns_id, f"r{i}", siren=str(i), autre=f"x{i}")
    lire = "SELECT row_id, ctid::text, xmin::text FROM datastore_rows WHERE ns_id = %s ORDER BY 1"
    avant = pg.execute(lire, (ns_id,)).fetchall()
    db.set_datastore_schema(ns_id, {**SCHEMA, "key": "autre"})
    assert _bkeys(pg, ns_id) == {f"r{i}": f"x{i}" for i in range(50)}
    assert pg.execute(lire, (ns_id,)).fetchall() == avant


# ── au même instant ──────────────────────────────────────────────────────────

def _en_parallele(*gestes) -> list:
    """Les gestes partent ensemble ; rend l'erreur de chacun, ou None."""
    depart, erreurs = threading.Barrier(len(gestes)), [None] * len(gestes)

    def jouer(i, geste):
        depart.wait(10)
        try:
            geste()
        except psycopg.Error as e:
            erreurs[i] = e
    fils = [threading.Thread(target=jouer, args=(i, g)) for i, g in enumerate(gestes)]
    for f in fils:
        f.start()
    for f in fils:
        f.join(60)
        assert not f.is_alive()
    return erreurs


def test_huit_ecrivains_de_la_meme_cle_un_seul_passe(pg, pg_module_dsn):
    _, _, ns_id = _table()

    def ecrire(i):
        def geste():
            with psycopg.connect(pg_module_dsn) as c:
                _ins(c, ns_id, f"r{i}", siren="1", nom=str(i))
        return geste
    erreurs = _en_parallele(*(ecrire(i) for i in range(8)))
    assert sorted(type(e).__name__ for e in erreurs if e) == ["UniqueViolation"] * 7
    assert list(_bkeys(pg, ns_id).values()) == ["1"]


def test_l_upsert_simultane_du_store_ne_cree_qu_une_ligne(pg):
    from oto_mcp.datastore.core import make_store
    _, ns, ns_id = _table()
    _en_parallele(*(lambda i=i: make_store("sub-bkey").write_rows(
        ns, [{"siren": "1", "nom": str(i)}], key="siren", upsert=True) for i in range(6)))
    assert list(_bkeys(pg, ns_id).values()) == ["1"]


def test_ecritures_suppressions_et_changements_de_cle_meles_restent_justes(pg, pg_module_dsn):
    """Deux changements de clé simultanés, à répétition, pendant qu'on insère, modifie,
    vide et supprime : à la fin, chaque entrée est celle que la règle rend."""
    from oto_mcp.db import cle_metier
    _, _, ns_id = _table()
    for i in range(60):
        _ins(pg, ns_id, f"r{i}", siren=f"s{i}", autre=f"a{i}")

    def changer(cles):
        def geste():
            with psycopg.connect(pg_module_dsn, autocommit=True) as c:
                for cle in cles * 15:
                    c.execute("UPDATE user_datastores SET schema = jsonb_set(schema, '{key}', "
                              "to_jsonb(%s::text)) WHERE id = %s", (cle, ns_id))
        return geste

    def ecrire(n):
        def geste():
            with psycopg.connect(pg_module_dsn, autocommit=True) as c:
                for i in range(n, 60, 3):
                    _ins(c, ns_id, f"n{i}", siren=f"ns{i}", autre=f"na{i}")
                    c.execute("UPDATE datastore_rows SET data = data || %s::jsonb "
                              "WHERE ns_id = %s AND row_id = %s",
                              (json.dumps({"autre": None if i % 2 else f"b{i}"}), ns_id, f"r{i}"))
                    c.execute("DELETE FROM datastore_rows WHERE ns_id = %s AND row_id = %s",
                              (ns_id, f"r{(i + 30) % 60}" if i % 4 == 0 else f"n{i}"))
        return geste
    assert _en_parallele(changer(["autre", "siren"]), changer(["siren", "autre"]),
                         *(ecrire(n) for n in range(3))) == [None] * 5
    assert [r for r in pg.execute(cle_metier.SQL_ECARTS) if r[0] == ns_id] == []


@pytest.mark.parametrize("geste", ["supprimer", "vider"])
def test_un_changement_de_cle_attend_la_ligne_qui_part(pg, pg_module_dsn, request, geste):
    """La ligne n'a pas d'entrée sous l'ancienne clé : sans le verrou du tableau, le
    recalcul la lirait encore entière et poserait une entrée que plus rien ne retire. Le
    journal des révisions prend le même verrou par sa clé étrangère : suspendu ici, la clé
    métier ne doit pas compter dessus."""
    from oto_mcp import db
    for nom in ("update", "delete"):
        request.addfinalizer(lambda nom=nom: pg.execute(
            f"ALTER TABLE datastore_rows ENABLE TRIGGER datastore_rows_30_journal_{nom}"))
        pg.execute(f"ALTER TABLE datastore_rows DISABLE TRIGGER datastore_rows_30_journal_{nom}")
    _, _, ns_id = _table()
    _ins(pg, ns_id, "r1", autre="9")
    with psycopg.connect(pg_module_dsn) as c:
        c.execute("DELETE FROM datastore_rows WHERE ns_id = %s" if geste == "supprimer" else
                  "UPDATE datastore_rows SET data = '{}' WHERE ns_id = %s", (ns_id,))
        t = threading.Thread(target=db.set_datastore_schema,
                             args=(ns_id, {**SCHEMA, "key": "autre"}))
        t.start()
        t.join(0.5)
        assert t.is_alive(), "le changement de clé doit attendre l'écriture en vol"
        c.commit()
        t.join(10)
    assert _bkeys(pg, ns_id) == ({} if geste == "supprimer" else {"r1": None})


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


@pytest.mark.parametrize("abimer", [
    "UPDATE datastore_business_keys SET bkey = 'faux' WHERE ns_id = %s",
    "DELETE FROM datastore_business_keys WHERE ns_id = %s",
    "UPDATE datastore_business_keys SET row_id = 'disparue' WHERE ns_id = %s"])
def test_une_entree_fausse_manquante_ou_orpheline_se_voit(pg, abimer):
    from oto_mcp import maintenance
    _, _, ns_id = _table()
    _ins(pg, ns_id, "r1", siren="1")
    pg.execute(abimer, (ns_id,))
    try:
        assert ns_id in [e["ns_id"] for e in maintenance.key_indexes()["ecarts"]]
    finally:
        pg.execute("DELETE FROM datastore_business_keys WHERE ns_id = %s", (ns_id,))
        pg.execute("DELETE FROM user_datastores WHERE id = %s", (ns_id,))


def test_la_fusion_des_doublons_est_a_blanc_par_defaut(pg):
    """Le remède nommé par la révision : à blanc, la liste ; `--apply`, la fusion. Le
    doublon est fabriqué SOUS l'index (l'état d'un tableau qui n'avait pas son
    `ds_bkey_<ns>`), déclencheurs suspendus."""
    from oto_mcp import maintenance
    _, _, ns_id = _table()
    _ins(pg, ns_id, "r1", siren="1", nom="A")
    _ins(pg, ns_id, "r2", siren="2", autre="x")
    pg.execute("DELETE FROM datastore_business_keys WHERE ns_id = %s AND row_id = 'r2'",
               (ns_id,))
    pg.execute("ALTER TABLE datastore_rows DISABLE TRIGGER datastore_rows_40_cle_ecrire")
    try:
        pg.execute("UPDATE datastore_rows SET data = data || '{\"siren\": \"1\"}' "
                   "WHERE ns_id = %s AND row_id = 'r2'", (ns_id,))
    finally:
        pg.execute("ALTER TABLE datastore_rows ENABLE TRIGGER datastore_rows_40_cle_ecrire")
    a_blanc = maintenance.cles_en_doublon()
    assert [t["ns_id"] for t in a_blanc["tableaux"]] == [ns_id]
    assert len(_bkeys(pg, ns_id)) == 2
    fait = maintenance.cles_en_doublon(dry_run=False)
    assert fait["lignes_supprimees"] == 1
    assert _bkeys(pg, ns_id) == {"r1": "1"}
