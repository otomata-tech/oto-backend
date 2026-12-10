"""La révision `20261209_0735_effort_agents` pose `runner_triggers.effort` et
`runner_fleets.effort`.

L'effort de raisonnement qu'un agent ou un passage déclare. Deux colonnes NEUVES, nullables
sans défaut, que le démarrage pose aussi (même DDL) : la révision doit les poser sur une base
d'AVANT (qui ne les a pas), ne rien faire sur une base que le démarrage a déjà servie, et les
retirer au retour arrière. Joué sur une vraie base.
"""
from __future__ import annotations

from pathlib import Path

import pytest

RACINE = Path(__file__).resolve().parent.parent
_PRECEDENTE = "20261207_1505_app_act_as"
_REVISION = "20261209_0735_effort_agents"
_TABLES = ("runner_fleets", "runner_triggers")


def _alembic():
    from alembic.config import Config
    cfg = Config(str(RACINE / "alembic.ini"))
    cfg.set_main_option("script_location", str(RACINE / "oto_mcp" / "db" / "migrations"))
    return cfg


def _etat(dsn):
    import psycopg
    with psycopg.connect(dsn) as c:
        return c.execute(
            "SELECT table_name, data_type, is_nullable, column_default "
            "FROM information_schema.columns WHERE column_name = 'effort' "
            "AND table_name = ANY(%s) ORDER BY table_name", (list(_TABLES),)).fetchall()


_POSEES = [(t, "text", "YES", None) for t in _TABLES]
_ABSENTES: list = []


@pytest.fixture(scope="module")
def base_d_avant(live, pg_module_dsn):
    """Une base bootée, ramenée à l'état d'avant : colonnes retirées, estampillée à la
    révision précédente."""
    import psycopg
    from alembic import command

    with psycopg.connect(pg_module_dsn, autocommit=True) as c:
        for t in _TABLES:
            c.execute(f"ALTER TABLE {t} DROP COLUMN effort")
    command.stamp(_alembic(), _PRECEDENTE)
    return pg_module_dsn


def test_la_revision_pose_les_colonnes_et_le_retour_arriere_les_retire(base_d_avant):
    from alembic import command

    assert _etat(base_d_avant) == _ABSENTES
    command.upgrade(_alembic(), _REVISION)
    assert _etat(base_d_avant) == _POSEES
    command.downgrade(_alembic(), _PRECEDENTE)
    assert _etat(base_d_avant) == _ABSENTES
    command.upgrade(_alembic(), _REVISION)
    assert _etat(base_d_avant) == _POSEES


def test_rejouee_sur_une_base_que_le_demarrage_a_servie_elle_ne_fait_rien(base_d_avant):
    """Ordre indifférent avec le code : le démarrage a pu poser les colonnes avant."""
    from alembic import command

    command.upgrade(_alembic(), _REVISION)
    command.stamp(_alembic(), _PRECEDENTE)
    command.upgrade(_alembic(), _REVISION)   # les colonnes sont là : IF NOT EXISTS
    assert _etat(base_d_avant) == _POSEES
