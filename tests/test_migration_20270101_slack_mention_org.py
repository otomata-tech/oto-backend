"""La révision `20270101_2200_slack_mention_org` pose `orgs.slack_mention_only_choice`.

Une colonne NEUVE, nullable sans défaut, que le démarrage pose aussi : la révision doit la
poser sur une base d'AVANT sans réécrire une seule org ni toucher `slack_mention_only`, ne
rien faire sur une base que le démarrage a déjà servie, et la retirer au retour arrière en
laissant à l'ancienne colonne le choix posé entre-temps. Joué sur une vraie base.
"""
from __future__ import annotations

from pathlib import Path

import pytest

RACINE = Path(__file__).resolve().parent.parent
_PRECEDENTE = "20261230_0900_don_a_allumer"
_REVISION = "20270101_2200_slack_mention_org"
_POSEE = [("boolean", "YES", None)]


def _alembic():
    from alembic.config import Config
    cfg = Config(str(RACINE / "alembic.ini"))
    cfg.set_main_option("script_location", str(RACINE / "oto_mcp" / "db" / "migrations"))
    return cfg


def test_la_revision_est_au_registre_et_suit_la_precedente():
    from alembic.script import ScriptDirectory
    rev = ScriptDirectory.from_config(_alembic()).get_revision(_REVISION)
    assert rev is not None and rev.down_revision == _PRECEDENTE
    assert len(_REVISION) <= 32 and Path(rev.path).stem == _REVISION


def _colonne(dsn, nom="slack_mention_only_choice"):
    import psycopg
    with psycopg.connect(dsn) as c:
        return c.execute(
            "SELECT data_type, is_nullable, column_default FROM information_schema.columns "
            "WHERE table_name = 'orgs' AND column_name = %s", (nom,)).fetchall()


def _lignes(dsn):
    """Chaque org, son ancienne valeur, et la VERSION de la ligne (`xmin`)."""
    import psycopg
    with psycopg.connect(dsn) as c:
        return c.execute("SELECT id, slack_mention_only, xmin::text FROM orgs ORDER BY id"
                         ).fetchall()


@pytest.fixture(scope="module")
def base_d_avant(live, pg_module_dsn):
    import psycopg
    from alembic import command

    with psycopg.connect(pg_module_dsn, autocommit=True) as c:
        c.execute("ALTER TABLE orgs DROP COLUMN slack_mention_only_choice")
        for valeur in (True, False):
            c.execute("INSERT INTO orgs (name, slack_mention_only) VALUES ('org', %s)",
                      (valeur,))
    command.stamp(_alembic(), _PRECEDENTE)
    return pg_module_dsn


def test_la_revision_ne_reecrit_aucune_org_et_le_retour_arriere_garde_un_choix(
        base_d_avant):
    import psycopg
    from alembic import command
    from oto_mcp.db import slack_reglage

    avant, ancienne = _lignes(base_d_avant), _colonne(base_d_avant, "slack_mention_only")
    assert _colonne(base_d_avant) == [] and ancienne == [("boolean", "NO", "true")]
    command.upgrade(_alembic(), _REVISION)
    assert _colonne(base_d_avant) == _POSEE
    assert _lignes(base_d_avant) == avant, "ni valeur ni version de ligne n'a changé"
    assert _colonne(base_d_avant, "slack_mention_only") == ancienne
    with psycopg.connect(base_d_avant) as c:
        assert c.execute("SELECT count(*) FROM orgs WHERE slack_mention_only_choice "
                         "IS NOT NULL").fetchone()[0] == 0
    org = next(i for i, seule, _ in avant if seule)
    assert slack_reglage.poser_mention_seule(org, False)
    command.downgrade(_alembic(), _PRECEDENTE)
    assert _colonne(base_d_avant) == []
    assert dict((i, v) for i, v, _ in _lignes(base_d_avant))[org] is False


def test_rejouee_sur_une_base_que_le_demarrage_a_servie_elle_ne_fait_rien(base_d_avant):
    from alembic import command

    command.upgrade(_alembic(), _REVISION)
    command.stamp(_alembic(), _PRECEDENTE)
    command.upgrade(_alembic(), _REVISION)   # IF NOT EXISTS
    assert _colonne(base_d_avant) == _POSEE
