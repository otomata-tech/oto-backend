"""Les révisions `20261219_0125_cle_metier_colonne` et `20261219_0130_retrait_ds_bkey`.

Jouées sur une vraie base ramenée à l'état d'AVANT : pas de colonne `bkey`, ni fonction,
ni déclencheurs, ni index unique — et des `ds_bkey_<ns>` posés comme l'ancien code les
posait (plus un `_v2` laissé par une pose coupée). La première remplit `bkey` sans
toucher aux anciens index ; elle refuse sur des doublons, que la commande de fusion
résorbe ; la seconde retire les anciens, et refuse tant que l'index neuf manque. Les
deux retours arrière rendent l'état d'avant.
"""
from __future__ import annotations

import json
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
    from oto_mcp.db import cle_metier
    return c.execute(cle_metier.SQL_COLONNE_PRESENTE).fetchone() is not None


def test_les_revisions_sont_declarees():
    from oto_mcp.db import cle_metier, index_concurrent as ic
    assert cle_metier.REVISION == _REVISION and len(_REVISION) <= 32
    assert cle_metier.REVISION_RETRAIT == _RETRAIT and len(_RETRAIT) <= 32
    assert ic.index_de_revision(_REVISION) == (cle_metier.INDEX,)
    assert cle_metier.INDEX.unique and cle_metier.INDEX.table == "datastore_rows"


@pytest.fixture()
def avant(live, pg_module_dsn, monkeypatch):
    """La base ramenée à l'état d'avant, deux tableaux à clé peuplés et leurs `ds_bkey`,
    un tableau sans clé. Rend `(connexion, {nom: ns_id})`."""
    from alembic import command

    from oto_mcp import db
    from oto_mcp.db import cle_metier, index_concurrent as ic
    from oto_mcp.db.paths import bkey_index_expr

    monkeypatch.delenv(ic.PLAFOND_ENV, raising=False)
    with psycopg.connect(pg_module_dsn, autocommit=True) as c:
        c.execute(f"DROP INDEX IF EXISTS {cle_metier.INDEX.nom}")
        for ordre in cle_metier.DDL_RETRAIT:
            c.execute(ordre)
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
        c.execute(f"DROP INDEX IF EXISTS {cle_metier.INDEX.nom}")
        for nom in _anciens(c):
            c.execute(f'DROP INDEX "{nom}"')
        c.execute("DELETE FROM user_datastores WHERE id = ANY(%s)", (list(tableaux.values()),))
        with psycopg.connect(pg_module_dsn, autocommit=True, row_factory=dict_row) as d:
            cle_metier.poser(d)


def test_la_colonne_se_remplit_puis_les_anciens_index_partent(avant):
    from alembic import command

    from oto_mcp.db import cle_metier
    c, t = avant
    anciens = _anciens(c)
    assert len(anciens) == 3 and not _colonne(c)

    command.upgrade(_alembic(), _REVISION)
    assert _estampille(c) == _REVISION
    assert c.execute(cle_metier.INDEX.sql_validite).fetchone() == (True,)
    assert _anciens(c) == anciens, "la première révision ne retire rien"
    rangs = dict(c.execute("SELECT ns_id, count(bkey) FROM datastore_rows "
                           "WHERE ns_id = ANY(%s) GROUP BY 1", (list(t.values()),)))
    assert rangs == {t["siren"]: 30, t["email"]: 1, t["libre"]: 0}
    assert c.execute("SELECT bkey FROM datastore_rows WHERE row_id = 'e1' AND ns_id = %s",
                     (t["email"],)).fetchone() == ("a@x",)
    with pytest.raises(psycopg.errors.UniqueViolation):
        c.execute("INSERT INTO datastore_rows (ns_id, row_id, data) "
                  "VALUES (%s, 'dup', '{\"siren\": \"7\"}')", (t["siren"],))

    command.upgrade(_alembic(), _RETRAIT)
    assert _estampille(c) == _RETRAIT and _anciens(c) == []

    command.downgrade(_alembic(), _REVISION)
    assert sorted(_anciens(c)) == sorted(f"ds_bkey_{t[n]}" for n in ("siren", "email"))
    command.downgrade(_alembic(), _PRECEDENTE)
    assert not _colonne(c)
    assert c.execute(cle_metier.INDEX.sql_validite).fetchone() is None


def test_rejouee_elle_ne_refait_rien(avant):
    from alembic import command
    c, _ = avant
    command.upgrade(_alembic(), _REVISION)
    xmin = c.execute("SELECT sum(xmin::text::bigint) FROM datastore_rows").fetchone()
    command.stamp(_alembic(), _PRECEDENTE)
    command.upgrade(_alembic(), _REVISION)
    assert c.execute("SELECT sum(xmin::text::bigint) FROM datastore_rows").fetchone() == xmin


def test_des_doublons_la_font_refuser_puis_la_fusion_la_laisse_passer(avant):
    """Un tableau dont la clé n'avait PAS son `ds_bkey` a reçu un doublon : la révision
    refuse en nommant la commande, sans s'estampiller ; la fusion faite, elle passe."""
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
    assert c.execute(cle_metier.INDEX.sql_validite).fetchone() is None

    assert maintenance.cles_en_doublon(dry_run=False)["lignes_supprimees"] == 1
    command.upgrade(_alembic(), _REVISION)
    assert _estampille(c) == _REVISION


def test_le_retrait_refuse_sans_l_index_neuf(avant):
    from alembic import command

    from oto_mcp.db import cle_metier
    c, _ = avant
    command.upgrade(_alembic(), _REVISION)
    c.execute(f"DROP INDEX {cle_metier.INDEX.nom}")
    anciens = _anciens(c)
    with pytest.raises(Exception, match="laisserait les tableaux sans unicité"):
        command.upgrade(_alembic(), _RETRAIT)
    assert _anciens(c) == anciens and _estampille(c) == _REVISION
