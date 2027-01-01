"""La révision `20261230_1200_slack_mention_off` : une org NEUVE naît sans « mention seule ».

Sur une base d'AVANT (colonne à défaut TRUE) : le défaut passe à FALSE et AUCUNE org
existante ne bouge — ni celle qui a choisi TRUE, ni celle qui a choisi FALSE, ni celle qui
n'a rien choisi ; une org neuve naît à FALSE ; rejouée, elle ne fait rien ; le retour
arrière rend le défaut TRUE, sans toucher une org. Joué sur une vraie base.
"""
from __future__ import annotations

from pathlib import Path

import pytest

RACINE = Path(__file__).resolve().parent.parent
_PRECEDENTE = "20261230_0900_don_a_allumer"
_REVISION = "20261230_1200_slack_mention_off"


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


def _defaut(c):
    return c.execute(
        "SELECT column_default FROM information_schema.columns "
        "WHERE table_name = 'orgs' AND column_name = 'slack_mention_only'").fetchone()[0]


def _valeur(c, oid):
    return c.execute("SELECT slack_mention_only FROM orgs WHERE id = %s",
                     (oid,)).fetchone()[0]


def _valeurs(c, oids):
    return [_valeur(c, oid) for oid in oids]


@pytest.fixture(scope="module")
def base_d_avant(live, pg_module_dsn):
    """Une base bootée, ramenée à l'état d'avant (défaut TRUE), estampillée à la révision
    précédente : une org qui n'a rien choisi, une qui a choisi TRUE, une FALSE."""
    import psycopg
    from alembic import command
    from oto_mcp.db import slack_reglage

    with psycopg.connect(pg_module_dsn, autocommit=True) as c:
        c.execute("ALTER TABLE orgs ALTER COLUMN slack_mention_only SET DEFAULT TRUE")
        oids = [c.execute("INSERT INTO orgs (name) VALUES (%s) RETURNING id",
                          (nom,)).fetchone()[0]
                for nom in ("sans choix", "a choisi TRUE", "a choisi FALSE")]
    assert slack_reglage.poser_mention_seule(oids[1], True)
    assert slack_reglage.poser_mention_seule(oids[2], False)
    command.stamp(_alembic(), _PRECEDENTE)
    return pg_module_dsn, oids


def test_seul_le_defaut_change_aucune_org_existante_ne_bouge(base_d_avant):
    import psycopg
    from alembic import command

    dsn, oids = base_d_avant
    avant = [True, True, False]
    with psycopg.connect(dsn) as c:
        assert (_defaut(c), _valeurs(c, oids)) == ("true", avant)
    command.upgrade(_alembic(), _REVISION)
    with psycopg.connect(dsn, autocommit=True) as c:
        assert (_defaut(c), _valeurs(c, oids)) == ("false", avant)
        neuve = c.execute("INSERT INTO orgs (name) VALUES ('neuve') RETURNING id"
                          ).fetchone()[0]
        assert _valeur(c, neuve) is False, "une org neuve naît sans « mention seule »"
    command.stamp(_alembic(), _PRECEDENTE)
    command.upgrade(_alembic(), _REVISION)   # rejouée : rien ne bouge
    with psycopg.connect(dsn) as c:
        assert (_defaut(c), _valeurs(c, [*oids, neuve])) == ("false", [*avant, False])
    command.downgrade(_alembic(), _PRECEDENTE)
    with psycopg.connect(dsn) as c:
        assert (_defaut(c), _valeurs(c, [*oids, neuve])) == ("true", [*avant, False])
    command.upgrade(_alembic(), _REVISION)
