"""La révision `20261202_1132_file_expiry` pose `project_files.expires_at` et son index
partiel.

L'échéance d'un gros fichier de projet (`large_uploads`). Une colonne NEUVE, nullable
sans défaut, que le démarrage pose aussi (même DDL) : la révision doit la poser sur une
base d'AVANT (qui ne l'a pas), ne rien faire sur une base que le démarrage a déjà servie,
et la retirer au retour arrière. Joué sur une vraie base.
"""
from __future__ import annotations

from pathlib import Path

import pytest

RACINE = Path(__file__).resolve().parent.parent
_PRECEDENTE = "20261201_1720_agents_sans_office"
_REVISION = "20261202_1132_file_expiry"


def _alembic():
    from alembic.config import Config
    cfg = Config(str(RACINE / "alembic.ini"))
    cfg.set_main_option("script_location", str(RACINE / "oto_mcp" / "db" / "migrations"))
    return cfg


def _etat(dsn):
    import psycopg
    with psycopg.connect(dsn) as c:
        colonnes = c.execute(
            "SELECT data_type, is_nullable, column_default FROM information_schema.columns "
            "WHERE table_name = 'project_files' AND column_name = 'expires_at'").fetchall()
        index = c.execute(
            "SELECT indexname FROM pg_indexes WHERE tablename = 'project_files' "
            "AND indexname = 'idx_project_files_expires'").fetchall()
        return colonnes, index


_POSEE = ([("timestamp with time zone", "YES", None)], [("idx_project_files_expires",)])
_ABSENTE = ([], [])


@pytest.fixture(scope="module")
def base_d_avant(live, pg_module_dsn):
    """Une base bootée, ramenée à l'état d'avant : colonne et index retirés, estampillée
    à la révision précédente."""
    import psycopg
    from alembic import command

    with psycopg.connect(pg_module_dsn, autocommit=True) as c:
        c.execute("DROP INDEX IF EXISTS idx_project_files_expires")
        c.execute("ALTER TABLE project_files DROP COLUMN expires_at")
    command.stamp(_alembic(), _PRECEDENTE)
    return pg_module_dsn


def test_la_revision_pose_la_colonne_et_le_retour_arriere_la_retire(base_d_avant):
    from alembic import command

    assert _etat(base_d_avant) == _ABSENTE
    command.upgrade(_alembic(), _REVISION)
    assert _etat(base_d_avant) == _POSEE
    command.downgrade(_alembic(), _PRECEDENTE)
    assert _etat(base_d_avant) == _ABSENTE
    command.upgrade(_alembic(), _REVISION)
    assert _etat(base_d_avant) == _POSEE


def test_rejouee_sur_une_base_que_le_demarrage_a_servie_elle_ne_fait_rien(base_d_avant):
    """Ordre indifférent avec le code : le démarrage a pu poser la colonne avant."""
    from alembic import command

    command.upgrade(_alembic(), _REVISION)
    command.stamp(_alembic(), _PRECEDENTE)
    command.upgrade(_alembic(), _REVISION)   # la colonne est là : IF NOT EXISTS
    assert _etat(base_d_avant) == _POSEE
