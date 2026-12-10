"""La révision `20261204_1600_lignes_par_run` pose `idx_datastore_rows_claimed_run`.

Un index CONCURRENTLY que le démarrage pose aussi (même déclaration, `INDEX_PAR_RUN`) :
la révision doit le poser VALIDE sur une base d'avant, ne rien faire sur une base que le
démarrage a déjà servie, et le retirer au retour arrière. Son seuil est bas (10 000
lignes) : au-delà, elle refuse de construire et renvoie au geste manuel, sans
s'estampiller ; un appelant qui relève le plafond (`OTO_MIGRATION_INDEX_MAX_LIGNES`) la
laisse construire. Joué sur une vraie base.
"""
from __future__ import annotations

import uuid
from pathlib import Path

import pytest

RACINE = Path(__file__).resolve().parent.parent
_PRECEDENTE = "20261202_1800_large_upload_slots"
_REVISION = "20261204_1600_lignes_par_run"


def _alembic():
    from alembic.config import Config
    cfg = Config(str(RACINE / "alembic.ini"))
    cfg.set_main_option("script_location", str(RACINE / "oto_mcp" / "db" / "migrations"))
    return cfg


def _validite(dsn):
    """`None` si l'index est absent, sinon sa validité."""
    import psycopg

    from oto_mcp.db.rowlock import INDEX_PAR_RUN
    with psycopg.connect(dsn) as c:
        return c.execute(INDEX_PAR_RUN.sql_validite).fetchone()


def _estampille(dsn) -> str:
    import psycopg
    with psycopg.connect(dsn) as c:
        return c.execute("SELECT version_num FROM alembic_version").fetchone()[0]


def test_la_revision_est_declaree_au_registre_des_index_concurrents():
    from oto_mcp.db import index_concurrent as ic
    from oto_mcp.db.rowlock import INDEX_PAR_RUN, REVISION_LIGNES_PAR_RUN

    assert REVISION_LIGNES_PAR_RUN == _REVISION and len(_REVISION) <= 32
    assert ic.index_de_revision(_REVISION) == (INDEX_PAR_RUN,)
    assert f"index-concurrents {_REVISION}" in INDEX_PAR_RUN.procedure
    assert INDEX_PAR_RUN.max_lignes == 10_000


def test_le_predicat_de_l_index_est_implique_par_les_lectures_d_un_run():
    """Un index partiel ne sert que la requête qui IMPLIQUE son prédicat :
    `claimed_run = %s` implique `claimed_run IS NOT NULL`."""
    from oto_mcp.db.rowlock import INDEX_PAR_RUN

    assert INDEX_PAR_RUN.table == "datastore_rows"
    assert INDEX_PAR_RUN.forme == "(claimed_run) WHERE claimed_run IS NOT NULL"


@pytest.fixture(scope="module")
def base_d_avant(live, pg_module_dsn):
    """Une base bootée, ramenée à l'état d'avant : index retiré, estampillée à la
    révision précédente."""
    import psycopg
    from alembic import command

    with psycopg.connect(pg_module_dsn, autocommit=True) as c:
        c.execute("DROP INDEX idx_datastore_rows_claimed_run")
    command.stamp(_alembic(), _PRECEDENTE)
    return pg_module_dsn


@pytest.fixture
def sans_plafond_impose(monkeypatch):
    from oto_mcp.db import index_concurrent as ic
    monkeypatch.delenv(ic.PLAFOND_ENV, raising=False)


def test_la_revision_pose_l_index_valide_et_le_retour_arriere_le_retire(
        base_d_avant, sans_plafond_impose):
    from alembic import command

    assert _validite(base_d_avant) is None
    command.upgrade(_alembic(), _REVISION)
    assert _validite(base_d_avant) == (True,)
    command.downgrade(_alembic(), _PRECEDENTE)
    assert _validite(base_d_avant) is None
    command.upgrade(_alembic(), _REVISION)
    assert _validite(base_d_avant) == (True,)


def test_rejouee_sur_une_base_que_le_demarrage_a_servie_elle_ne_fait_rien(
        base_d_avant, sans_plafond_impose):
    """Ordre indifférent avec le code : le démarrage a pu poser l'index avant."""
    from alembic import command

    command.upgrade(_alembic(), _REVISION)
    command.stamp(_alembic(), _PRECEDENTE)
    command.upgrade(_alembic(), _REVISION)    # l'index est là, valide : rien à faire
    assert _validite(base_d_avant) == (True,)


@pytest.fixture
def base_servie(base_d_avant):
    """La base d'avant, avec plus de lignes que le seuil (10 000) : index retiré par le
    retour arrière, 12 000 lignes, statistiques à jour (le verdict lit `reltuples`)."""
    import psycopg
    from alembic import command

    from oto_mcp import db

    command.downgrade(_alembic(), _PRECEDENTE)
    ns_id = db.create_datastore("user", "sub-agent", "par-run-" + uuid.uuid4().hex[:6])
    with psycopg.connect(base_d_avant, autocommit=True) as c:
        c.execute(
            "INSERT INTO datastore_rows (ns_id, row_id, data) "
            "SELECT %s, 'r' || lpad(g::text, 6, '0'), jsonb_build_object('n', g) "
            "FROM generate_series(1, 12000) g", (ns_id,))
        c.execute("ANALYZE datastore_rows")
    return base_d_avant


def test_au_dela_du_seuil_elle_renvoie_au_geste_manuel_sans_s_estampiller(
        base_servie, sans_plafond_impose):
    from alembic import command

    from oto_mcp.db import index_concurrent as ic
    from oto_mcp.db.rowlock import INDEX_PAR_RUN

    assert _validite(base_servie) is None
    with pytest.raises(ic.ConstructionManuelleRequise) as e:
        command.upgrade(_alembic(), _REVISION)
    assert e.value.index == INDEX_PAR_RUN
    assert f"index-concurrents {_REVISION}" in str(e.value)
    assert _validite(base_servie) is None
    assert _estampille(base_servie) == _PRECEDENTE


def test_un_plafond_releve_par_l_appelant_la_laisse_construire(base_servie, monkeypatch):
    """La porte d'une instance cible relève le plafond (`OTO_MIGRATION_INDEX_MAX_LIGNES`) :
    la même base, au-delà du seuil de l'index, reçoit l'index valide."""
    from alembic import command

    from oto_mcp.db import index_concurrent as ic

    monkeypatch.setenv(ic.PLAFOND_ENV, "100000")
    assert _validite(base_servie) is None
    command.upgrade(_alembic(), _REVISION)
    assert _validite(base_servie) == (True,)
    assert _estampille(base_servie) == _REVISION
