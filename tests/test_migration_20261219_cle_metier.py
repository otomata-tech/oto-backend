"""La clé métier dans sa table : `20261219_0125_cle_metier_colonne`,
`20261219_0130_retrait_ds_bkey`, `20261229_1500_cles_metier_table` et
`20261230_1930_cles_metier_relues`.

Jouées sur une vraie base ramenée à chacun des DEUX états de départ :

- `index` : la base d'avant la clé métier commune, un `ds_bkey_<ns>` par tableau (plus un
  `_v2` laissé par une pose coupée) ;
- `colonne` : la base passée par la première forme de `20261219_0125`, une colonne
  `datastore_rows.bkey` indexée et tenue par deux déclencheurs. La version d'avant doit
  continuer de marcher sur cette base une fois montée, et reprendre la main.
"""
from __future__ import annotations

import json
import threading
import uuid
from pathlib import Path

import psycopg
import pytest
from psycopg import sql
from psycopg.rows import dict_row

RACINE = Path(__file__).resolve().parent.parent
_PRECEDENTE = "20261217_1500_apps_arbres"
_REVISION = "20261219_0125_cle_metier_colonne"
_RETRAIT = "20261219_0130_retrait_ds_bkey"
_AVANT_TABLE = "20261225_1300_app_row_files"
_TABLE = "20261229_1500_cles_metier_table"
_DON = "20261230_0900_don_a_allumer"
_RELUE = "20261230_1930_cles_metier_relues"
#: Cinq poses sous écritures continues : une seconde, une trentaine sur la colonne.
_DUREE_MAX_S = 180

#: La première forme de `20261219_0125`, FIGÉE : ce que portent les bases qui l'ont jouée.
_PREMIERE_FORME = (
    "ALTER TABLE datastore_rows ADD COLUMN bkey text",
    "CREATE FUNCTION datastore_rows_cle_metier() RETURNS trigger LANGUAGE plpgsql AS $$ "
    "DECLARE k text; BEGIN IF TG_OP = 'UPDATE' AND NEW.data IS NOT DISTINCT FROM OLD.data "
    "AND NEW.ns_id = OLD.ns_id THEN RETURN NEW; END IF; "
    "SELECT NULLIF(schema->>'key', '') INTO k FROM user_datastores WHERE id = NEW.ns_id "
    "FOR KEY SHARE; NEW.bkey := datastore_cle_metier_v1(NEW.data, k); RETURN NEW; END $$",
    "CREATE TRIGGER datastore_rows_15_cle_metier BEFORE INSERT OR UPDATE OF data, ns_id "
    "ON datastore_rows FOR EACH ROW EXECUTE FUNCTION datastore_rows_cle_metier()",
    "CREATE FUNCTION user_datastores_cle_metier() RETURNS trigger LANGUAGE plpgsql AS $$ "
    "DECLARE k text := NULLIF(NEW.schema->>'key', ''); BEGIN "
    "PERFORM 1 FROM user_datastores WHERE id = NEW.id FOR UPDATE; "
    "UPDATE datastore_rows SET bkey = NULL WHERE ns_id = NEW.id AND bkey IS NOT NULL; "
    "IF k IS NOT NULL THEN UPDATE datastore_rows SET bkey = datastore_cle_metier_v1(data, k) "
    "WHERE ns_id = NEW.id AND datastore_cle_metier_v1(data, k) IS NOT NULL; "
    "END IF; RETURN NULL; END $$",
    "CREATE TRIGGER user_datastores_cle_metier AFTER UPDATE OF schema ON user_datastores "
    "FOR EACH ROW WHEN (NULLIF(OLD.schema->>'key', '') IS DISTINCT FROM "
    "NULLIF(NEW.schema->>'key', '')) EXECUTE FUNCTION user_datastores_cle_metier()",
    "UPDATE datastore_rows r SET bkey = datastore_cle_metier_v1(r.data, d.schema->>'key') "
    "FROM user_datastores d WHERE d.id = r.ns_id",
    "CREATE UNIQUE INDEX uq_datastore_rows_bkey ON datastore_rows (ns_id, bkey) "
    "WHERE bkey IS NOT NULL",
)


def _alembic():
    from alembic.config import Config
    cfg = Config(str(RACINE / "alembic.ini"))
    cfg.set_main_option("script_location", str(RACINE / "oto_mcp" / "db" / "migrations"))
    return cfg


def _estampille(c) -> str:
    return c.execute("SELECT version_num FROM alembic_version").fetchone()[0]


def _anciens(c) -> list:
    from oto_mcp.db import cle_metier
    return [r[0] for r in c.execute(cle_metier.SQL_ANCIENS_INDEX)]


def _colonne(c) -> bool:
    return c.execute("SELECT 1 FROM pg_attribute WHERE attrelid = 'datastore_rows'::regclass "
                     "AND attname = 'bkey' AND NOT attisdropped").fetchone() is not None


def _table(c) -> bool:
    return c.execute("SELECT to_regclass('datastore_business_keys')").fetchone()[0] is not None


def _cles(c, ns) -> dict:
    return dict(c.execute("SELECT row_id, bkey FROM datastore_business_keys WHERE ns_id = %s",
                          (ns,)))


def _justes(c) -> bool:
    from oto_mcp.db import cle_metier
    return c.execute(cle_metier.SQL_ECARTS).fetchall() == []


def test_les_revisions_sont_declarees():
    from oto_mcp.db import cle_metier
    assert (cle_metier.REVISION, cle_metier.REVISION_RETRAIT, cle_metier.REVISION_TABLE,
            cle_metier.REVISION_RELUE) == (_REVISION, _RETRAIT, _TABLE, _RELUE)
    assert max(map(len, (_REVISION, _RETRAIT, _TABLE, _RELUE))) <= 32


def _tout_retirer(c) -> None:
    from oto_mcp.db import cle_metier
    for ordre in (*cle_metier.DDL_RETRAIT, *cle_metier.DDL_RETRAIT_ANCIENNE_FORME,
                  cle_metier.DDL_RETRAIT_FONCTION):
        c.execute(ordre)


@pytest.fixture()
def avant(live, pg_module_dsn, monkeypatch):
    """La base ramenée à l'état d'avant, deux tableaux à clé peuplés et leurs `ds_bkey`,
    un tableau sans clé. Rend `(connexion, {nom: ns_id})`."""
    from alembic import command

    from oto_mcp import db
    from oto_mcp.db import cle_metier
    from oto_mcp.db.paths import bkey_index_expr

    monkeypatch.setattr(cle_metier, "PAUSE_ENTRE_ESSAIS_S", 0.05)
    with psycopg.connect(pg_module_dsn, autocommit=True) as c:
        _tout_retirer(c)
        for nom in _anciens(c):
            c.execute(f'DROP INDEX "{nom}"')
        tableaux = {}
        for nom, cle in (("siren", "siren"), ("email", "email"), ("libre", None)):
            ns = db.create_datastore("user", "sub-mig", f"m-{nom}-" + uuid.uuid4().hex[:6])
            schema = {"fields": [{"key": "siren"}, {"key": "email"}]}
            if cle:
                schema["key"] = cle
            c.execute("UPDATE user_datastores SET schema = %s::jsonb WHERE id = %s",
                      (json.dumps(schema), ns))
            tableaux[nom] = ns
        c.execute("INSERT INTO datastore_rows (ns_id, row_id, data) "
                  "SELECT %s, 'r' || g, jsonb_build_object('siren', g::text) "
                  "FROM generate_series(1, 30) g", (tableaux["siren"],))
        c.execute("INSERT INTO datastore_rows (ns_id, row_id, data) VALUES "
                  "(%s, 'e1', '{\"email\": {\"valeur\": \"a@x\", \"comment\": \"c\"}}'), "
                  "(%s, 'e2', '{\"email\": {\"origine\": \"\"}}'), "
                  "(%s, 'l1', '{\"siren\": \"1\"}'), (%s, 'l2', '{\"siren\": \"1\"}')",
                  (tableaux["email"], tableaux["email"], tableaux["libre"], tableaux["libre"]))
        for nom in ("siren", "email"):
            ns = tableaux[nom]
            c.execute(sql.SQL(
                "CREATE UNIQUE INDEX {n} ON datastore_rows (({e})) "
                "WHERE ns_id = {ns} AND {e} IS NOT NULL").format(
                    n=sql.Identifier(f"ds_bkey_{ns}"), e=bkey_index_expr(nom),
                    ns=sql.Literal(ns)))
        c.execute(sql.SQL("CREATE UNIQUE INDEX {n} ON datastore_rows ((data->>'siren')) "
                          "WHERE ns_id = {ns}").format(
                              n=sql.Identifier(f"ds_bkey_{tableaux['siren']}_v2"),
                              ns=sql.Literal(tableaux["siren"])))
        command.stamp(_alembic(), _PRECEDENTE)
        yield c, tableaux
        # Rendre au module la base telle que le démarrage la pose.
        command.stamp(_alembic(), _PRECEDENTE)
        _tout_retirer(c)
        for nom in _anciens(c):
            c.execute(f'DROP INDEX "{nom}"')
        c.execute("DELETE FROM user_datastores WHERE id = ANY(%s)", (list(tableaux.values()),))
        with psycopg.connect(pg_module_dsn, autocommit=True, row_factory=dict_row) as d:
            cle_metier.poser(d)


@pytest.fixture()
def colonne(avant):
    """L'état d'une base passée par la première forme : la colonne, et plus de `ds_bkey`."""
    from alembic import command

    from oto_mcp.db import cle_metier
    c, t = avant
    c.execute(cle_metier.DDL_FONCTION)
    for ordre in _PREMIERE_FORME:
        c.execute(ordre)
    for nom in _anciens(c):
        c.execute(f'DROP INDEX "{nom}"')
    command.stamp(_alembic(), _AVANT_TABLE)
    return c, t


def test_depuis_les_index_par_tableau(avant):
    from alembic import command
    c, t = avant
    anciens = _anciens(c)
    assert len(anciens) == 3 and not _table(c)
    lignes = "SELECT ns_id, row_id, ctid::text, xmin::text, xmax::text FROM datastore_rows ORDER BY 1, 2"
    intactes = c.execute(lignes).fetchall()

    command.upgrade(_alembic(), _REVISION)
    assert _estampille(c) == _REVISION
    assert _anciens(c) == anciens, "la première révision ne retire rien"
    assert _cles(c, t["siren"]) == {f"r{g}": str(g) for g in range(1, 31)}
    assert (_cles(c, t["email"]), _cles(c, t["libre"])) == ({"e1": "a@x"}, {})
    assert _justes(c) and not _colonne(c)
    assert c.execute(lignes).fetchall() == intactes, "aucune ligne écrite ni verrouillée"

    command.upgrade(_alembic(), "head")
    assert _anciens(c) == [] and _justes(c)
    with pytest.raises(psycopg.errors.UniqueViolation):
        c.execute("INSERT INTO datastore_rows (ns_id, row_id, data) "
                  "VALUES (%s, 'dup', '{\"siren\": \"7\"}')", (t["siren"],))

    # `20261229_1500` n'a rien posé ici : son retour arrière laisse la table à `0125`.
    command.downgrade(_alembic(), _AVANT_TABLE)
    assert _table(c)
    command.stamp(_alembic(), _RETRAIT)
    command.downgrade(_alembic(), _REVISION)
    assert sorted(_anciens(c)) == sorted(f"ds_bkey_{t[n]}" for n in ("siren", "email"))
    command.downgrade(_alembic(), _PRECEDENTE)
    assert not _table(c)


def test_depuis_la_colonne_l_ancienne_version_reprend_la_main(colonne):
    """La base montée, chaque version écrit à son tour : la colonne et la table disent la
    même chose, quel que soit le code qui écrit et le geste."""
    from alembic import command

    from oto_mcp import db
    c, t = colonne
    ns = t["siren"]
    command.upgrade(_alembic(), _TABLE)
    assert _estampille(c) == _TABLE and _justes(c) and _colonne(c)

    def la_colonne_dit_pareil() -> bool:
        return _cles(c, ns) == dict(c.execute(
            "SELECT row_id, bkey FROM datastore_rows WHERE ns_id = %s AND bkey IS NOT NULL",
            (ns,)))
    assert la_colonne_dit_pareil()
    # Le code neuf écrit, change la clé et supprime.
    db.datastore_insert_row(ns, "neuf", {"siren": "100", "email": "n@x"})
    c.execute("DELETE FROM datastore_rows WHERE ns_id = %s AND row_id = 'r1'", (ns,))
    db.set_datastore_schema(ns, {"key": "email", "fields": [{"key": "siren"}, {"key": "email"}]})
    assert _cles(c, ns) == {"neuf": "n@x"} and la_colonne_dit_pareil()
    db.set_datastore_schema(ns, {"key": "siren", "fields": [{"key": "siren"}, {"key": "email"}]})
    assert len(_cles(c, ns)) == 30 and la_colonne_dit_pareil()
    # L'ancien code, revenu, trouve par la colonne ce que le neuf a écrit ; ce qu'il écrit
    # à son tour se retrouve par la table.
    assert c.execute("SELECT row_id FROM datastore_rows WHERE ns_id = %s AND bkey = '100'",
                     (ns,)).fetchone() == ("neuf",)
    c.execute("UPDATE datastore_rows SET data = data || '{\"siren\": \"200\"}' "
              "WHERE ns_id = %s AND row_id = 'r2'", (ns,))
    assert db.datastore_find_row_id_by_key(ns, "siren", "200") == "r2"
    assert db.datastore_find_row_id_by_key(ns, "siren", "2") is None
    assert la_colonne_dit_pareil() and _justes(c)

    command.downgrade(_alembic(), _AVANT_TABLE)
    assert not _table(c) and _colonne(c)
    c.execute("UPDATE datastore_rows SET data = data || '{\"siren\": \"300\"}' "
              "WHERE ns_id = %s AND row_id = 'r2'", (ns,))
    command.upgrade(_alembic(), _TABLE)
    assert _cles(c, ns)["r2"] == "300" and la_colonne_dit_pareil()


def test_la_premiere_forme_interrompue_se_rejoue(avant):
    """Colonne et déclencheurs posés, remplissage coupé, pas d'index : la forme actuelle
    pose sa table à côté."""
    from alembic import command

    from oto_mcp.db import cle_metier
    c, t = avant
    c.execute(cle_metier.DDL_FONCTION)
    for ordre in _PREMIERE_FORME[:-2]:
        c.execute(ordre)
    command.upgrade(_alembic(), "head")
    assert _justes(c) and len(_cles(c, t["siren"])) == 30


def test_rejouee_elle_ne_refait_rien(avant):
    from alembic import command
    c, _ = avant
    command.upgrade(_alembic(), _REVISION)
    entrees = "SELECT ns_id, row_id, xmin::text, xmax::text FROM datastore_business_keys ORDER BY 1, 2"
    posees = c.execute(entrees).fetchall()
    command.stamp(_alembic(), _PRECEDENTE)
    command.upgrade(_alembic(), _REVISION)
    assert c.execute(entrees).fetchall() == posees


def test_interrompue_au_milieu_elle_reprend(avant, monkeypatch):
    from oto_mcp.db import cle_metier
    c, t = avant
    reel, tours = cle_metier._en_reessayant, []

    def coupee(conn, attente, geste):
        if attente == cle_metier.ATTENTE_LOT:
            tours.append(1)
            if len(tours) == 3:
                raise KeyboardInterrupt
        return reel(conn, attente, geste)
    monkeypatch.setattr(cle_metier, "_en_reessayant", coupee)
    with pytest.raises(KeyboardInterrupt):
        cle_metier.installer(c, lot=10)
    assert len(_cles(c, t["siren"])) == 20
    # Entre les deux, les écritures passent, sur une ligne remplie comme sur une autre.
    c.execute("DELETE FROM datastore_rows WHERE ns_id = %s AND row_id IN ('r1', 'r9')",
              (t["siren"],))
    c.execute("UPDATE datastore_rows SET data = '{\"siren\": \"x8\"}' WHERE ns_id = %s "
              "AND row_id = 'r8'", (t["siren"],))
    monkeypatch.setattr(cle_metier, "_en_reessayant", reel)
    cle_metier.installer(c, lot=10)
    assert _justes(c) and len(_cles(c, t["siren"])) == 28


def test_les_entrees_nees_entre_deux_declencheurs_ne_restent_pas(avant):
    """Coupée entre deux déclencheurs, la base a pu changer de clé sans que la table le
    sache : la reprise repart d'une table vide."""
    from oto_mcp.db import cle_metier
    c, t = avant
    for ordre in cle_metier.ordres_de_la_table(lambda sql: next(iter(
            c.execute(sql).fetchone() or [None]))):
        c.execute(ordre)
    c.execute(cle_metier.DECLENCHEURS[0][2])
    c.execute("INSERT INTO datastore_rows (ns_id, row_id, data) VALUES "
              "(%s, 'n1', '{\"siren\": \"n\", \"email\": \"m\"}')", (t["siren"],))
    c.execute("UPDATE user_datastores SET schema = jsonb_set(schema, '{key}', '\"email\"') "
              "WHERE id = %s", (t["siren"],))
    assert _cles(c, t["siren"]) == {"n1": "n"}, "le témoin : l'entrée est périmée"
    cle_metier.installer(c)
    assert _cles(c, t["siren"]) == {"n1": "m"} and _justes(c)


@pytest.mark.parametrize("depart", ["avant", "colonne"])
def test_les_ecritures_pendant_la_pose_restent_justes(depart, request, pg_module_dsn):
    """Pendant toute la pose, on insère, modifie, vide, supprime et change la clé. Aucune
    écriture n'échoue ; sur la colonne, l'ancien changement de clé réécrit les lignes, donc
    s'interbloque parfois avec une suppression, table ou pas : l'écriture se retente.

    Le tableau garde sa taille : chaque ligne ajoutée est retirée plus loin. Sans quoi, sur la
    colonne, chaque changement de clé réécrit un tableau qui grossit, sous le verrou que la
    pose attend. Passé `_DUREE_MAX_S`, les écritures s'arrêtent et l'essai échoue."""
    from oto_mcp.db import cle_metier
    c, t = request.getfixturevalue(depart)
    c.execute("INSERT INTO datastore_rows (ns_id, row_id, data) SELECT %s, 'p' || g, "
              "jsonb_build_object('siren', 'p' || g, 'email', 'e' || g) "
              "FROM generate_series(1, 400) g", (t["siren"],))
    fini, erreurs, faites = threading.Event(), [], []
    trop_long = threading.Event()
    garde = threading.Timer(_DUREE_MAX_S, lambda: (trop_long.set(), fini.set()))

    def ecrire(n):
        def jouer(d, *ordre):
            while True:
                try:
                    return d.execute(*ordre)
                except psycopg.errors.DeadlockDetected:
                    if depart != "colonne":
                        raise

        try:
            with psycopg.connect(pg_module_dsn, autocommit=True) as d:
                for i in range(n, 10 ** 6, 3):
                    if fini.is_set():
                        break
                    r, ns = f"p{i % 400 + 1}", t["siren"]
                    jouer(d, "INSERT INTO datastore_rows (ns_id, row_id, data) VALUES "
                              "(%s, %s, %s::jsonb)", (ns, f"q{i}", json.dumps(
                                  {"siren": f"q{i}", "email": f"qe{i}"})))
                    jouer(d, "DELETE FROM datastore_rows WHERE ns_id = %s AND row_id = %s",
                              (ns, f"q{i - 60}"))
                    jouer(d, "UPDATE datastore_rows SET data = %s::jsonb WHERE ns_id = %s "
                              "AND row_id = %s", (json.dumps(
                                  {} if i % 5 == 0 else {"siren": f"m{i}", "email": f"me{i}"}), ns, r))
                    if i % 4 == 0:
                        jouer(d, "DELETE FROM datastore_rows WHERE ns_id = %s AND row_id = %s",
                                  (ns, r))
                    if i % 40 == 0:
                        jouer(d, "UPDATE user_datastores SET schema = jsonb_set(schema, '{key}', "
                                  "to_jsonb(%s::text)) WHERE id = %s",
                                  ("email" if i % 80 else "siren", ns))
                    faites.append(i)
        except psycopg.Error as e:
            erreurs.append(e)
    fils = [threading.Thread(target=ecrire, args=(n,)) for n in range(3)]
    garde.start()
    for f in fils:
        f.start()
    try:
        for _ in range(4):
            cle_metier.installer(c, lot=20)
            for ordre in cle_metier.DDL_RETRAIT[:3]:
                cle_metier._en_reessayant(c, "2s", lambda o=ordre: c.execute(o))
        cle_metier.installer(c, lot=20)
    finally:
        garde.cancel()
        fini.set()
        for f in fils:
            f.join(30)
    assert not trop_long.is_set(), f"la pose n'a pas fini en {_DUREE_MAX_S} s sous écritures"
    assert not any(f.is_alive() for f in fils)
    assert erreurs == [] and len(faites) > 20
    assert _justes(c)


def test_un_lot_attend_l_ecriture_en_vol(avant, pg_module_dsn):
    """Une suppression validée pendant le lot : sans le verrou du tableau, le lot, qui l'a
    lue avant, poserait l'entrée d'une ligne disparue."""
    from oto_mcp.db import cle_metier
    c, t = avant
    cle_metier.installer(c)
    c.execute("DELETE FROM datastore_business_keys WHERE ns_id = %s", (t["siren"],))
    with psycopg.connect(pg_module_dsn) as d, psycopg.connect(
            pg_module_dsn, autocommit=True) as e:
        d.execute("DELETE FROM datastore_rows WHERE ns_id = %s AND row_id = 'r5'", (t["siren"],))
        f = threading.Thread(target=cle_metier.remplir, args=(e,))
        f.start()
        f.join(0.5)
        assert f.is_alive()
        d.commit()
        f.join(30)
    assert "r5" not in _cles(c, t["siren"]) and _justes(c)


def test_une_ecriture_longue_retarde_la_pose_sans_l_arreter(avant, pg_module_dsn, monkeypatch):
    from oto_mcp.db import cle_metier
    c, t = avant
    monkeypatch.setattr(cle_metier, "ATTENTE_DECLENCHEUR", "50ms")
    with psycopg.connect(pg_module_dsn) as d:
        d.execute("DELETE FROM datastore_rows WHERE ns_id = %s AND row_id = 'r1'", (t["siren"],))
        fin = threading.Timer(0.6, d.commit)
        fin.start()
        cle_metier.installer(c)
        fin.join()
    assert _justes(c) and len(_cles(c, t["siren"])) == 29


def test_un_verrou_tenu_trop_longtemps_arrete_la_pose_sans_rien_casser(
        avant, pg_module_dsn, monkeypatch):
    from oto_mcp.db import cle_metier
    c, t = avant
    monkeypatch.setattr(cle_metier, "ESSAIS", 2)
    monkeypatch.setattr(cle_metier, "ATTENTE_DECLENCHEUR", "100ms")
    with psycopg.connect(pg_module_dsn) as d:
        d.execute("UPDATE datastore_rows SET data = data WHERE ns_id = %s", (t["siren"],))
        with pytest.raises(psycopg.errors.LockNotAvailable):
            cle_metier.installer(c)
    c.execute("UPDATE datastore_rows SET data = data || '{\"siren\": \"z\"}' "
              "WHERE ns_id = %s AND row_id = 'r1'", (t["siren"],))
    cle_metier.installer(c)
    assert _cles(c, t["siren"])["r1"] == "z" and _justes(c)


def test_des_doublons_la_font_refuser_puis_la_fusion_la_laisse_passer(avant):
    """Un tableau dont la clé n'avait PAS son `ds_bkey` a reçu un doublon : la révision
    refuse en nommant la commande, sans s'estampiller ni poser de déclencheur ; la fusion
    faite, elle passe."""
    from alembic import command

    from oto_mcp import maintenance
    from oto_mcp.db import cle_metier
    c, t = avant
    c.execute(f'DROP INDEX "ds_bkey_{t["siren"]}"')
    c.execute(f'DROP INDEX "ds_bkey_{t["siren"]}_v2"')
    c.execute("INSERT INTO datastore_rows (ns_id, row_id, data) "
              "VALUES (%s, 'r1-bis', '{\"siren\": {\"valeur\": \"1\"}}')", (t["siren"],))
    with pytest.raises(cle_metier.DoublonsDeCle) as e:
        command.upgrade(_alembic(), _REVISION)
    assert "oto-mcp maintenance cles-en-doublon" in str(e.value)
    assert _estampille(c) == _PRECEDENTE
    # Les lignes en double s'écrivent encore : aucun déclencheur ne les refuse.
    c.execute("UPDATE datastore_rows SET data = data || '{\"nom\": \"A\"}' "
              "WHERE ns_id = %s AND row_id IN ('r1', 'r1-bis')", (t["siren"],))

    assert maintenance.cles_en_doublon(dry_run=False)["lignes_supprimees"] == 1
    command.upgrade(_alembic(), _REVISION)
    assert _estampille(c) == _REVISION and _justes(c)


def test_le_retrait_refuse_sans_l_index_neuf(avant):
    from alembic import command

    from oto_mcp.db import cle_metier
    c, _ = avant
    command.upgrade(_alembic(), _REVISION)
    c.execute(f"DROP INDEX {cle_metier.INDEX}")
    anciens = _anciens(c)
    with pytest.raises(Exception, match="laisserait les tableaux sans unicité"):
        command.upgrade(_alembic(), _RETRAIT)
    assert _anciens(c) == anciens and _estampille(c) == _REVISION


def test_le_role_du_service_ecrit_des_que_la_table_existe(avant, pg_module_dsn, pg_dsn):
    """La pose ne rejoue pas la table des droits : le service en marche écrit pourtant sans
    attendre ce rejeu, et ne reçoit rien de plus que ce qu'il a sur `datastore_rows`."""
    from oto_mcp.db import cle_metier
    c, t = avant
    role = "oto_test_cle_" + uuid.uuid4().hex[:8]
    with psycopg.connect(pg_dsn, autocommit=True) as root:
        root.execute(f"CREATE ROLE {role} LOGIN PASSWORD 'x'")
    try:
        c.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON datastore_rows, user_datastores, "
                  f"datastore_row_revisions, datastore_cell_sources TO {role}")
        c.execute(f"GRANT USAGE ON ALL SEQUENCES IN SCHEMA public TO {role}")
        cle_metier.installer(c)
        assert sorted(c.execute(
            "SELECT a.grantee::regrole::text, a.privilege_type FROM pg_class c, "
            "aclexplode(c.relacl) a WHERE c.relname = 'datastore_business_keys' "
            "AND a.grantee <> c.relowner")) == [
                (role, p) for p in ("DELETE", "INSERT", "SELECT", "UPDATE")]
        with psycopg.connect(f"postgresql://{role}:x@" + pg_module_dsn.split("@", 1)[1],
                             autocommit=True) as s:
            ns = t["siren"]
            s.execute("INSERT INTO datastore_rows (ns_id, row_id, data) "
                      "VALUES (%s, 's1', '{\"siren\": \"s\", \"email\": \"m\"}')", (ns,))
            s.execute("DELETE FROM datastore_rows WHERE ns_id = %s AND row_id <> 's1'", (ns,))
            s.execute("UPDATE user_datastores SET schema = jsonb_set(schema, '{key}', "
                      "'\"email\"') WHERE id = %s", (ns,))
        assert _cles(c, ns) == {"s1": "m"} and _justes(c)
    finally:
        c.execute(f"DROP OWNED BY {role}")
        with psycopg.connect(pg_dsn, autocommit=True) as root:
            root.execute(f"DROP ROLE {role}")


# ── Les deux ordres : l'agent donné et la table, chacun joué seul d'abord ────────────

_ENTREES = ("SELECT ns_id, row_id, bkey, xmin::text FROM datastore_business_keys "
            "ORDER BY 1, 2")


def _don(c) -> bool:
    return c.execute("SELECT 1 FROM pg_attribute WHERE attrelid = 'runner_triggers'::regclass "
                     "AND attname = 'don_a_allumer_at' AND NOT attisdropped").fetchone() is not None


def test_une_base_estampillee_au_dela_recoit_la_table_pleine(colonne):
    """`20261230_0900` jouée avant la table : Alembic tient `20261229_1500` pour jouée."""
    from alembic import command
    c, t = colonne
    command.stamp(_alembic(), _DON)
    assert not _table(c)
    command.upgrade(_alembic(), _RELUE)
    assert _estampille(c) == _RELUE and _justes(c)
    assert _cles(c, t["siren"]) == {f"r{g}": str(g) for g in range(1, 31)}
    posees = c.execute(_ENTREES).fetchall()
    command.stamp(_alembic(), _DON)
    command.upgrade(_alembic(), _RELUE)
    assert c.execute(_ENTREES).fetchall() == posees, "rejouée, elle n'écrit rien"


def test_une_base_qui_a_deja_la_table_recoit_l_agent_donne(avant):
    """`20261229_1500` jouée seule : la file lui joue `20261230_0900`, sans toucher à la table."""
    from alembic import command
    c, _ = avant
    command.upgrade(_alembic(), _TABLE)
    c.execute("ALTER TABLE runner_triggers DROP COLUMN don_a_allumer_at")
    posees = c.execute(_ENTREES).fetchall()
    command.upgrade(_alembic(), _RELUE)
    assert _don(c) and _estampille(c) == _RELUE
    assert c.execute(_ENTREES).fetchall() == posees != []


@pytest.mark.parametrize("reste", [0, 7])
def test_une_table_vide_ou_incomplete_se_remplit(avant, reste):
    from alembic import command
    c, t = avant
    command.upgrade(_alembic(), _DON)
    c.execute("DELETE FROM datastore_business_keys WHERE row_id NOT IN "
              "(SELECT row_id FROM datastore_business_keys ORDER BY row_id LIMIT %s)", (reste,))
    command.upgrade(_alembic(), _RELUE)
    assert _justes(c) and len(_cles(c, t["siren"])) == 30


def test_une_entree_fausse_arrete_la_montee(avant):
    from alembic import command

    from oto_mcp.db import cle_metier
    c, t = avant
    command.upgrade(_alembic(), _DON)
    c.execute("UPDATE datastore_business_keys SET bkey = 'faux' WHERE ns_id = %s "
              "AND row_id = 'r3'", (t["siren"],))
    with pytest.raises(cle_metier.TableIncomplete, match=f"tableau {t['siren']} : 1"):
        command.upgrade(_alembic(), _RELUE)
    assert _estampille(c) == _DON


def test_les_deux_commandes_disent_le_refus(colonne, monkeypatch, capsys):
    """Le journal retient le texte d'une exception non rattrapée : l'opérateur doit lire
    le geste à faire."""
    from alembic import command

    from oto_mcp import migrer, preparer_base
    c, t = colonne
    monkeypatch.delenv("OTO_MCP_APP_ROLE", raising=False)
    assert preparer_base.main(["preparer"]) == 1
    assert "oto-mcp migrer upgrade head" in capsys.readouterr().err and not _table(c)
    command.upgrade(_alembic(), _DON)
    c.execute("UPDATE datastore_business_keys SET bkey = 'faux' WHERE ns_id = %s "
              "AND row_id = 'r3'", (t["siren"],))
    with pytest.raises(SystemExit, match=f"tableau {t['siren']} : 1"):
        migrer.main(["upgrade", "head"])


def test_le_schema_du_demarrage_refuse_une_table_nee_vide(colonne, pg_module_dsn):
    from oto_mcp.db import cle_metier
    c, t = colonne
    with psycopg.connect(pg_module_dsn, row_factory=dict_row) as d:
        with pytest.raises(cle_metier.TableIncomplete, match="oto-mcp migrer upgrade head"):
            with d.transaction():
                cle_metier.poser(d)
    assert not _table(c), "rien ne reste d'un schéma refusé"
    cle_metier.installer(c)
    with psycopg.connect(pg_module_dsn, row_factory=dict_row) as d:
        cle_metier.poser(d)
    assert _justes(c)
