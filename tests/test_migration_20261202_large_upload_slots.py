"""La révision `20261202_1800_large_upload_slots` pose la table des dépôts de gros fichiers
ouverts.

Une table NEUVE, que le démarrage pose aussi (même DDL) : la révision doit la poser sur
une base d'AVANT (qui ne l'a pas), ne rien faire sur une base que le démarrage a déjà
servie, et la retirer au retour arrière. Jouée sur une vraie base.
"""
from __future__ import annotations

from pathlib import Path

import pytest

RACINE = Path(__file__).resolve().parent.parent
_PRECEDENTE = "20261202_1148_cause_blocages"
_REVISION = "20261202_1800_large_upload_slots"


def _alembic():
    from alembic.config import Config
    cfg = Config(str(RACINE / "alembic.ini"))
    cfg.set_main_option("script_location", str(RACINE / "oto_mcp" / "db" / "migrations"))
    return cfg


def _etat(dsn):
    import psycopg
    with psycopg.connect(dsn) as c:
        colonnes = c.execute(
            "SELECT column_name, data_type, is_nullable FROM information_schema.columns "
            "WHERE table_name = 'large_upload_slots' ORDER BY ordinal_position").fetchall()
        index = c.execute(
            "SELECT indexname FROM pg_indexes WHERE tablename = 'large_upload_slots' "
            "ORDER BY indexname").fetchall()
        return colonnes, index


_POSEE = ([("id", "bigint", "NO"), ("project_id", "bigint", "NO"),
           ("perimetre", "text", "NO"), ("s3_key", "text", "NO"),
           ("opened_at", "timestamp with time zone", "NO")],
          [("idx_large_upload_slots_perimetre",), ("large_upload_slots_pkey",),
           ("large_upload_slots_s3_key_key",)])
_ABSENTE = ([], [])


@pytest.fixture(scope="module")
def base_d_avant(live, pg_module_dsn):
    """Une base bootée, ramenée à l'état d'avant : table retirée, estampillée à la
    révision précédente."""
    import psycopg
    from alembic import command

    with psycopg.connect(pg_module_dsn, autocommit=True) as c:
        c.execute("DROP TABLE IF EXISTS large_upload_slots")
    command.stamp(_alembic(), _PRECEDENTE)
    return pg_module_dsn


def test_la_revision_pose_la_table_et_le_retour_arriere_la_retire(base_d_avant):
    from alembic import command

    assert _etat(base_d_avant) == _ABSENTE
    command.upgrade(_alembic(), _REVISION)
    assert _etat(base_d_avant) == _POSEE
    command.downgrade(_alembic(), _PRECEDENTE)
    assert _etat(base_d_avant) == _ABSENTE
    command.upgrade(_alembic(), _REVISION)
    assert _etat(base_d_avant) == _POSEE


def test_rejouee_sur_une_base_que_le_demarrage_a_servie_elle_ne_fait_rien(base_d_avant):
    """Ordre indifférent avec le code : le démarrage a pu poser la table avant."""
    from alembic import command

    command.upgrade(_alembic(), _REVISION)
    command.stamp(_alembic(), _PRECEDENTE)
    command.upgrade(_alembic(), _REVISION)   # la table est là : IF NOT EXISTS
    assert _etat(base_d_avant) == _POSEE
