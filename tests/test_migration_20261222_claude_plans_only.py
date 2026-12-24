"""La révision `20261222_2200_claude_plans_only` pose `orgs.claude_plans_only`.

Sur une base d'AVANT (colonne absente, une org existante) : la colonne naît, l'org lit
FALSE ; rejouée, elle ne fait rien ; le retour arrière la retire et garde l'org. Joué sur
une vraie base.
"""
from __future__ import annotations

from pathlib import Path

RACINE = Path(__file__).resolve().parent.parent
_PRECEDENTE = "20261222_1200_lect_purge_definer"
_REVISION = "20261222_2200_claude_plans_only"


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


def _presente(c):
    return c.execute("SELECT 1 FROM information_schema.columns WHERE table_name = 'orgs' "
                     "AND column_name = 'claude_plans_only'").fetchone() is not None


def test_la_colonne_nait_a_false_et_le_retour_arriere_la_retire(live, pg_module_dsn):
    import psycopg
    from alembic import command

    def valeur(c, oid):
        return c.execute("SELECT claude_plans_only FROM orgs WHERE id = %s",
                         (oid,)).fetchone()[0]

    with psycopg.connect(pg_module_dsn, autocommit=True) as c:
        assert _presente(c), "le démarrage la pose aussi"
        c.execute("ALTER TABLE orgs DROP COLUMN claude_plans_only")
        oid = c.execute("INSERT INTO orgs (name) VALUES ('org d''avant') RETURNING id"
                        ).fetchone()[0]
    command.stamp(_alembic(), _PRECEDENTE)
    command.upgrade(_alembic(), _REVISION)
    with psycopg.connect(pg_module_dsn, autocommit=True) as c:
        assert valeur(c, oid) is False, "rien ne change pour une org d'avant"
        c.execute("UPDATE orgs SET claude_plans_only = TRUE WHERE id = %s", (oid,))
    command.stamp(_alembic(), _PRECEDENTE)
    command.upgrade(_alembic(), _REVISION)   # rejouée : rien ne bouge
    with psycopg.connect(pg_module_dsn) as c:
        assert valeur(c, oid) is True
    command.downgrade(_alembic(), _PRECEDENTE)
    with psycopg.connect(pg_module_dsn) as c:
        assert not _presente(c)
        assert c.execute("SELECT 1 FROM orgs WHERE id = %s", (oid,)).fetchone()
    command.upgrade(_alembic(), _REVISION)
