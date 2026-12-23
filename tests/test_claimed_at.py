"""`runner_jobs.claimed_at` : l'instant de la DERNIÈRE réservation d'un travail.

Sans lui, l'attente d'un travail ne se mesurait que jusqu'à `runs.started_at`, et
`due_at` bouge à chaque relance. La colonne naît au démarrage et par la révision
`20261222_1800_jobs_claimed_at` ; les deux réservations l'écrivent (la réservation
ordinaire et la prise d'un repli, `test_repli_plafond_api.py` couvre son chemin). Joué
sur une vraie base.
"""
from __future__ import annotations

from pathlib import Path

import pytest

RACINE = Path(__file__).resolve().parent.parent
_PRECEDENTE = "20261222_1200_lect_purge_definer"
_REVISION = "20261222_1800_jobs_claimed_at"


def _alembic():
    from alembic.config import Config
    cfg = Config(str(RACINE / "alembic.ini"))
    cfg.set_main_option("script_location", str(RACINE / "oto_mcp" / "db" / "migrations"))
    return cfg


def _colonne(dsn) -> list:
    import psycopg
    with psycopg.connect(dsn) as c:
        return [r[0] for r in c.execute(
            "SELECT data_type FROM information_schema.columns WHERE "
            "table_name = 'runner_jobs' AND column_name = 'claimed_at'").fetchall()]


def _claimed_at(job_id):
    from oto_mcp.db._conn import _connect
    with _connect() as conn:
        # Comparé en SQL : les dates reviennent en chaînes (`_str_dict_row`).
        return conn.execute(
            "SELECT claimed_at, claimed_at >= created_at AND claimed_at <= NOW() "
            "AND claimed_at > NOW() - interval '1 minute' AS recent "
            "FROM runner_jobs WHERE id = %s", (job_id,)).fetchone()


def test_un_travail_en_file_n_a_pas_d_instant_de_reservation(live):
    from oto_mcp import db as d
    jid = d.enqueue_job(9501, "start", payload={"procedure": "p"})["id"]
    assert _claimed_at(jid)["claimed_at"] is None


def test_la_reservation_note_son_instant_et_la_suivante_le_reecrit(live):
    from oto_mcp import db as d
    from oto_mcp.db._conn import _connect
    org = 9502
    jid = d.enqueue_job(org, "start", payload={"procedure": "p"})["id"]
    job = d.claim_next_job(org, "w-claim", lease_seconds=60)
    assert job and job["id"] == jid
    assert _claimed_at(jid)["recent"], "la réservation note son instant"

    d.complete_job(jid, "w-claim", False, error="boom")
    with _connect() as conn:
        conn.execute("UPDATE runner_jobs SET due_at = NOW(), "
                     "claimed_at = claimed_at - interval '1 hour' WHERE id = %s", (jid,))
    assert d.claim_next_job(org, "w-claim", lease_seconds=60)["id"] == jid
    assert _claimed_at(jid)["recent"], \
        "la nouvelle réservation réécrit l'instant (la dernière fait foi)"


def test_le_demarrage_pose_la_colonne(live, pg_module_dsn):
    assert _colonne(pg_module_dsn) == ["timestamp with time zone"]


@pytest.fixture(scope="module")
def base_d_avant(live, pg_module_dsn):
    from alembic import command
    command.stamp(_alembic(), _REVISION)
    command.downgrade(_alembic(), _PRECEDENTE)
    return pg_module_dsn


def test_la_revision_pose_et_le_retour_arriere_retire(base_d_avant):
    from alembic import command
    assert _colonne(base_d_avant) == []
    command.upgrade(_alembic(), _REVISION)
    assert _colonne(base_d_avant) == ["timestamp with time zone"]
    command.downgrade(_alembic(), _PRECEDENTE)
    assert _colonne(base_d_avant) == []
    command.upgrade(_alembic(), _REVISION)
    command.stamp(_alembic(), _PRECEDENTE)
    command.upgrade(_alembic(), _REVISION)
    assert _colonne(base_d_avant) == ["timestamp with time zone"]
