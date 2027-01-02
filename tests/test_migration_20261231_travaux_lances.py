"""La révision `20261231_1200_travaux_lances` pose la table des travaux lancés.

Une table NEUVE, que le démarrage pose aussi (même DDL) : la révision la pose sur une base
d'AVANT, et la retire au retour arrière. Jouée sur une vraie base.
"""
from __future__ import annotations

from pathlib import Path

import pytest

RACINE = Path(__file__).resolve().parent.parent
_PRECEDENTE = "20261230_0900_don_a_allumer"
_REVISION = "20261231_1200_travaux_lances"


def _alembic():
    from alembic.config import Config
    cfg = Config(str(RACINE / "alembic.ini"))
    cfg.set_main_option("script_location", str(RACINE / "oto_mcp" / "db" / "migrations"))
    return cfg


def _etat(dsn):
    """La table, ses colonnes et ses index."""
    import psycopg
    with psycopg.connect(dsn) as c:
        colonnes = c.execute(
            "SELECT table_name, column_name, data_type, is_nullable "
            "FROM information_schema.columns WHERE table_name LIKE 'travaux_lances%' "
            "ORDER BY table_name, ordinal_position").fetchall()
        index = c.execute("SELECT indexname FROM pg_indexes WHERE tablename LIKE "
                          "'travaux_lances%' ORDER BY indexname").fetchall()
        return colonnes, [i for i, in index]


_ABSENTE = ([], [])
_INDEX = ["idx_travaux_lances_org", "idx_travaux_lances_sub", "travaux_lances_pkey"]


@pytest.fixture(scope="module")
def base_d_avant(live, pg_module_dsn):
    """Une base bootée, ramenée à l'état d'avant : table retirée, estampillée à la
    révision précédente. Rend son DSN et l'état que le démarrage avait posé."""
    import psycopg
    from alembic import command

    posee = _etat(pg_module_dsn)
    with psycopg.connect(pg_module_dsn, autocommit=True) as c:
        c.execute("DROP TABLE travaux_lances")
    command.stamp(_alembic(), _PRECEDENTE)
    return pg_module_dsn, posee


def test_la_revision_pose_ce_que_le_demarrage_pose_et_le_retour_arriere_le_retire(base_d_avant):
    from alembic import command

    dsn, posee = base_d_avant
    assert _etat(dsn) == _ABSENTE and posee[1] == _INDEX
    command.upgrade(_alembic(), _REVISION)
    assert _etat(dsn) == posee
    command.downgrade(_alembic(), _PRECEDENTE)
    assert _etat(dsn) == _ABSENTE
    command.upgrade(_alembic(), _REVISION)
    assert _etat(dsn) == posee
