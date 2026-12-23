"""La révision `20261222_1205_don_a_allumer` pose `runner_triggers.don_a_allumer_at`.

Une colonne NEUVE, nullable sans défaut, que le démarrage pose aussi : la révision doit la
poser sur une base d'AVANT, ne rien remplir (un agent déjà là n'attend personne), ne rien
faire sur une base que le démarrage a déjà servie, et la retirer au retour arrière.
Joué sur une vraie base.
"""
from __future__ import annotations

from pathlib import Path

import pytest

RACINE = Path(__file__).resolve().parent.parent
_PRECEDENTE = "20261222_1200_lect_purge_definer"
_REVISION = "20261222_1205_don_a_allumer"
_POSEE = [("timestamp with time zone", "YES", None)]


def _alembic():
    from alembic.config import Config
    cfg = Config(str(RACINE / "alembic.ini"))
    cfg.set_main_option("script_location", str(RACINE / "oto_mcp" / "db" / "migrations"))
    return cfg


def _colonne(dsn):
    import psycopg
    with psycopg.connect(dsn) as c:
        return c.execute(
            "SELECT data_type, is_nullable, column_default FROM information_schema.columns "
            "WHERE table_name = 'runner_triggers' AND column_name = 'don_a_allumer_at'"
        ).fetchall()


@pytest.fixture(scope="module")
def base_d_avant(live, pg_module_dsn):
    """Une base bootée ramenée à l'état d'avant, avec un agent éteint."""
    import psycopg
    from alembic import command

    with psycopg.connect(pg_module_dsn, autocommit=True) as c:
        c.execute("ALTER TABLE runner_triggers DROP COLUMN don_a_allumer_at")
        c.execute("INSERT INTO runner_triggers (org_id, sub, procedure, tools, tz, enabled) "
                  "VALUES (8391, 'proprio', 'veille', '[]'::jsonb, 'UTC', false)")
    command.stamp(_alembic(), _PRECEDENTE)
    return pg_module_dsn


def test_la_revision_pose_la_colonne_sans_rien_remplir_et_le_retour_arriere_la_retire(
        base_d_avant):
    import psycopg
    from alembic import command

    assert _colonne(base_d_avant) == []
    command.upgrade(_alembic(), _REVISION)
    assert _colonne(base_d_avant) == _POSEE
    with psycopg.connect(base_d_avant) as c:
        assert c.execute("SELECT count(*) FROM runner_triggers "
                         "WHERE don_a_allumer_at IS NOT NULL").fetchone()[0] == 0
    command.downgrade(_alembic(), _PRECEDENTE)
    assert _colonne(base_d_avant) == []


def test_rejouee_sur_une_base_que_le_demarrage_a_servie_elle_ne_fait_rien(base_d_avant):
    from alembic import command

    command.upgrade(_alembic(), _REVISION)
    command.stamp(_alembic(), _PRECEDENTE)
    command.upgrade(_alembic(), _REVISION)   # IF NOT EXISTS
    assert _colonne(base_d_avant) == _POSEE
