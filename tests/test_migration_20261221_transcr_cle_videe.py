"""La révision `20261221_2330_transcr_cle_videe` rend `transcription_jobs.api_key_enc`
nullable : la fin d'un travail vide sa clé.

Sur une base d'AVANT (colonne NOT NULL, un travail fini qui porte sa clé) : la colonne
accepte NULL, et la révision ne purge RIEN (le travail garde sa clé) ; rejouée, elle ne
fait rien ; le retour arrière repose le NOT NULL tant qu'aucune clé n'est vidée, et
refuse en le nommant sinon. Joué sur une vraie base.
"""
from __future__ import annotations

from pathlib import Path

import pytest

RACINE = Path(__file__).resolve().parent.parent
_PRECEDENTE = "20261219_0130_retrait_ds_bkey"
_REVISION = "20261221_2330_transcr_cle_videe"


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


def _nullable(c) -> bool:
    return c.execute(
        "SELECT is_nullable FROM information_schema.columns "
        "WHERE table_name = 'transcription_jobs' AND column_name = 'api_key_enc'"
    ).fetchone()[0] == "YES"


@pytest.fixture(scope="module")
def base_d_avant(live, pg_module_dsn):
    """Une base bootée, ramenée à l'état d'avant : la colonne NOT NULL, un travail fini
    qui porte sa clé, estampillée à la révision précédente."""
    import psycopg
    from alembic import command

    with psycopg.connect(pg_module_dsn, autocommit=True) as c:
        c.execute("ALTER TABLE transcription_jobs ALTER COLUMN api_key_enc SET NOT NULL")
        pid = c.execute("INSERT INTO projects (owner_type, owner_id, name) "
                        "VALUES ('user', 'u1', 'p') RETURNING id").fetchone()[0]
        jid = c.execute("INSERT INTO transcription_jobs (project_id, sub, status, "
                        "  audio_key, filename, api_key_enc) "
                        "VALUES (%s, 'u1', 'done', 'k', 'a.mp3', 'chiffre') RETURNING id",
                        (pid,)).fetchone()[0]
    command.stamp(_alembic(), _PRECEDENTE)
    return pg_module_dsn, jid


def test_la_colonne_accepte_null_sans_rien_purger_et_le_retour_arriere(base_d_avant):
    import psycopg
    from alembic import command

    dsn, jid = base_d_avant
    with psycopg.connect(dsn) as c:
        assert not _nullable(c)
    command.upgrade(_alembic(), _REVISION)
    with psycopg.connect(dsn) as c:
        assert _nullable(c)
        assert c.execute("SELECT api_key_enc FROM transcription_jobs WHERE id = %s",
                         (jid,)).fetchone() == ("chiffre",), "la révision ne purge rien"
    command.stamp(_alembic(), _PRECEDENTE)
    command.upgrade(_alembic(), _REVISION)   # rejouée : rien ne bouge

    command.downgrade(_alembic(), _PRECEDENTE)   # aucune clé vidée : le NOT NULL revient
    with psycopg.connect(dsn) as c:
        assert not _nullable(c)
    command.upgrade(_alembic(), _REVISION)
    with psycopg.connect(dsn, autocommit=True) as c:
        c.execute("UPDATE transcription_jobs SET api_key_enc = NULL WHERE id = %s", (jid,))
    with pytest.raises(Exception, match="une clé vidée ne se restitue pas"):
        command.downgrade(_alembic(), _PRECEDENTE)
    with psycopg.connect(dsn) as c:
        assert _nullable(c)
