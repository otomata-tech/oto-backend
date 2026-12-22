"""La révision `20261222_1200_lect_purge_definer` pose la fonction de purge du journal
des lectures sensibles, le déclencheur des valeurs imposées à l'insertion, les colonnes et
le déclencheur du délai de baisse de la conservation.

Que le démarrage pose aussi : la révision les pose sur une base d'AVANT, ne fait rien de
plus sur une base que le démarrage a servie, et les retire au retour arrière. Joué sur une
vraie base.
"""
from __future__ import annotations

from pathlib import Path

import pytest

RACINE = Path(__file__).resolve().parent.parent
_PRECEDENTE = "20261221_2330_transcr_cle_videe"
_REVISION = "20261222_1200_lect_purge_definer"


def _alembic():
    from alembic.config import Config
    cfg = Config(str(RACINE / "alembic.ini"))
    cfg.set_main_option("script_location", str(RACINE / "oto_mcp" / "db" / "migrations"))
    return cfg


def _etat(dsn) -> dict:
    import psycopg
    with psycopg.connect(dsn) as c:
        def un(q):
            return [r[0] for r in c.execute(q).fetchall()]
        return {
            "fonctions": un("SELECT proname FROM pg_proc WHERE proname IN ("
                            "'lectures_sensibles_purger', 'lectures_sensibles_valeurs_imposees', "
                            "'lectures_sensibles_conservation_garde') ORDER BY 1"),
            "declencheurs": un("SELECT tgname FROM pg_trigger WHERE NOT tgisinternal AND "
                               "tgname IN ('lectures_sensibles_valeurs_imposees', "
                               "'lectures_sensibles_conservation_garde') ORDER BY 1"),
            "colonnes": un("SELECT column_name FROM information_schema.columns WHERE "
                           "table_name = 'lectures_sensibles_conservation' AND column_name IN "
                           "('jours_avant', 'baisse_effective_le') ORDER BY 1"),
            "public": un("SELECT has_function_privilege('public', p.oid, 'EXECUTE')::text "
                         "FROM pg_proc p WHERE proname = 'lectures_sensibles_purger'"),
        }


_AVANT = {"fonctions": [], "declencheurs": [], "colonnes": [], "public": []}
_APRES = {"fonctions": ["lectures_sensibles_conservation_garde", "lectures_sensibles_purger",
                        "lectures_sensibles_valeurs_imposees"],
          "declencheurs": ["lectures_sensibles_conservation_garde",
                           "lectures_sensibles_valeurs_imposees"],
          "colonnes": ["baisse_effective_le", "jours_avant"],
          "public": ["false"]}


@pytest.fixture(scope="module")
def base_d_avant(live, pg_module_dsn):
    """Une base bootée, ramenée à l'état d'avant, estampillée à la révision précédente."""
    from alembic import command
    command.stamp(_alembic(), _REVISION)
    command.downgrade(_alembic(), _PRECEDENTE)
    return pg_module_dsn


def test_le_demarrage_pose_ce_que_pose_la_revision(live, pg_module_dsn):
    assert _etat(pg_module_dsn) == _APRES


def test_la_revision_pose_et_le_retour_arriere_retire(base_d_avant):
    from alembic import command
    assert _etat(base_d_avant) == _AVANT
    command.upgrade(_alembic(), _REVISION)
    assert _etat(base_d_avant) == _APRES
    command.downgrade(_alembic(), _PRECEDENTE)
    assert _etat(base_d_avant) == _AVANT
    command.upgrade(_alembic(), _REVISION)
    assert _etat(base_d_avant) == _APRES


def test_rejouee_sur_une_base_servie_elle_ne_fait_rien_de_plus(base_d_avant):
    from alembic import command
    command.upgrade(_alembic(), _REVISION)
    command.stamp(_alembic(), _PRECEDENTE)
    command.upgrade(_alembic(), _REVISION)
    assert _etat(base_d_avant) == _APRES
