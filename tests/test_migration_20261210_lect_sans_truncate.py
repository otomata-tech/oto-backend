"""La révision `20261210_1910_lect_sans_truncate` pose le déclencheur qui refuse un
`TRUNCATE` du journal des lectures sensibles.

Que le démarrage pose aussi : la révision le pose sur une base d'AVANT, ne fait rien sur
une base que le démarrage a servie, et le retire au retour arrière. Joué sur une vraie
base.
"""
from __future__ import annotations

from pathlib import Path

import pytest

RACINE = Path(__file__).resolve().parent.parent
_PRECEDENTE = "20261210_1900_lect_voie_compte"
_REVISION = "20261210_1910_lect_sans_truncate"


def _alembic():
    from alembic.config import Config
    cfg = Config(str(RACINE / "alembic.ini"))
    cfg.set_main_option("script_location", str(RACINE / "oto_mcp" / "db" / "migrations"))
    return cfg


def _declencheurs(dsn) -> list[str]:
    import psycopg
    with psycopg.connect(dsn) as c:
        return [r[0] for r in c.execute(
            "SELECT tgname FROM pg_trigger WHERE tgrelid = 'lectures_sensibles'::regclass "
            "AND NOT tgisinternal AND tgname = ANY(%s) ORDER BY tgname",
            (_APRES,)).fetchall()]


_AVANT = ["lectures_sensibles_ajout_seul"]
_APRES = ["lectures_sensibles_ajout_seul", "lectures_sensibles_sans_truncate"]


@pytest.fixture(scope="module")
def base_d_avant(live, pg_module_dsn):
    """Une base bootée, ramenée à l'état d'avant : déclencheur retiré, estampillée à la
    révision précédente."""
    import psycopg
    from alembic import command

    from oto_mcp.db.lectures_sensibles import NOM_DECLENCHEUR_SANS_TRUNCATE
    with psycopg.connect(pg_module_dsn, autocommit=True) as c:
        c.execute(f"DROP TRIGGER {NOM_DECLENCHEUR_SANS_TRUNCATE} ON lectures_sensibles")
    command.stamp(_alembic(), _PRECEDENTE)
    return pg_module_dsn


def test_la_revision_pose_le_declencheur_et_le_retour_arriere_le_retire(base_d_avant):
    from alembic import command

    assert _declencheurs(base_d_avant) == _AVANT
    command.upgrade(_alembic(), _REVISION)
    assert _declencheurs(base_d_avant) == _APRES
    command.downgrade(_alembic(), _PRECEDENTE)
    assert _declencheurs(base_d_avant) == _AVANT
    command.upgrade(_alembic(), _REVISION)
    assert _declencheurs(base_d_avant) == _APRES


def test_rejouee_sur_une_base_que_le_demarrage_a_servie_elle_ne_fait_rien(base_d_avant):
    from alembic import command

    command.upgrade(_alembic(), _REVISION)
    command.stamp(_alembic(), _PRECEDENTE)
    command.upgrade(_alembic(), _REVISION)   # le déclencheur est là : garde de catalogue
    assert _declencheurs(base_d_avant) == _APRES
