"""La révision `20261225_1200_objets_a_retirer` pose la file des objets à retirer.

Deux tables NEUVES, que le démarrage pose aussi (même DDL) : la révision les pose sur une base
d'AVANT, ne fait rien sur une base que le démarrage a déjà servie, et les retire au retour
arrière. Jouée sur une vraie base.
"""
from __future__ import annotations

from pathlib import Path

import pytest

RACINE = Path(__file__).resolve().parent.parent
_PRECEDENTE = "20261222_1200_lect_purge_definer"
_REVISION = "20261225_1200_objets_a_retirer"


def _alembic():
    from alembic.config import Config
    cfg = Config(str(RACINE / "alembic.ini"))
    cfg.set_main_option("script_location", str(RACINE / "oto_mcp" / "db" / "migrations"))
    return cfg


def _etat(dsn):
    """Les tables, colonnes et index de la file."""
    import psycopg
    with psycopg.connect(dsn) as c:
        colonnes = c.execute(
            "SELECT table_name, column_name, data_type, is_nullable "
            "FROM information_schema.columns WHERE table_name LIKE 'objets_a_retirer%' "
            "ORDER BY table_name, ordinal_position").fetchall()
        index = c.execute("SELECT indexname FROM pg_indexes WHERE tablename LIKE "
                          "'objets_a_retirer%' ORDER BY indexname").fetchall()
        return colonnes, [i for i, in index]


_ABSENTE = ([], [])
_INDEX = ["objets_a_retirer_debut_pkey", "objets_a_retirer_pkey",
          "objets_a_retirer_prochain_idx", "objets_a_retirer_s3_key_key",
          "objets_a_retirer_sub_idx"]


@pytest.fixture(scope="module")
def base_d_avant(live, pg_module_dsn):
    """Une base bootée, ramenée à l'état d'avant : tables retirées, estampillée à la
    révision précédente. Rend son DSN et l'état que le démarrage avait posé."""
    import psycopg
    from alembic import command

    posee = _etat(pg_module_dsn)
    with psycopg.connect(pg_module_dsn, autocommit=True) as c:
        c.execute("DROP TABLE objets_a_retirer, objets_a_retirer_debut")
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


def test_rejouee_sur_une_base_que_le_demarrage_a_servie_elle_ne_fait_rien(base_d_avant):
    """Ordre indifférent avec le code : le démarrage a pu poser les tables avant."""
    from alembic import command

    dsn, posee = base_d_avant
    command.upgrade(_alembic(), _REVISION)
    command.stamp(_alembic(), _PRECEDENTE)
    command.upgrade(_alembic(), _REVISION)   # elles sont là : IF NOT EXISTS
    assert _etat(dsn) == posee
