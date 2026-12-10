"""La révision `20261202_1148_cause_blocages` donne sa CAUSE à chaque blocage de dépense.

Sur une base d'AVANT (sans la colonne, un blocage posé) : la colonne arrive, le blocage
d'avant est une limite du jour (`daily_limit`), une cause inconnue est refusée par la
base ; rejouée, elle ne fait rien ; le retour arrière retire la colonne et garde les
blocages. Joué sur une vraie base.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

RACINE = Path(__file__).resolve().parent.parent
_PRECEDENTE = "20261202_1132_file_expiry"
_REVISION = "20261202_1148_cause_blocages"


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


def _colonne(c) -> bool:
    return c.execute(
        "SELECT 1 FROM information_schema.columns "
        "WHERE table_name = 'spend_blocks' AND column_name = 'cause'").fetchone() is not None


@pytest.fixture(scope="module")
def base_d_avant(live, pg_module_dsn):
    """Une base bootée, ramenée à l'état d'avant : sans la colonne, un blocage posé,
    estampillée à la révision précédente."""
    import psycopg
    from alembic import command

    fin = datetime.now(timezone.utc) + timedelta(hours=10)
    with psycopg.connect(pg_module_dsn, autocommit=True) as c:
        c.execute("ALTER TABLE spend_blocks DROP COLUMN cause")
        oid = c.execute("INSERT INTO orgs (name) VALUES ('org d''avant') RETURNING id"
                        ).fetchone()[0]
        c.execute("INSERT INTO spend_blocks (org_id, sub, scope, until) "
                  "VALUES (%s, '', 'org', %s)", (oid, fin))
    command.stamp(_alembic(), _PRECEDENTE)
    return pg_module_dsn, oid


def test_le_blocage_d_avant_est_une_limite_du_jour_et_le_retour_arriere_le_garde(
        base_d_avant, monkeypatch):
    import psycopg
    from alembic import command

    dsn, oid = base_d_avant
    with psycopg.connect(dsn) as c:
        assert not _colonne(c)
    command.upgrade(_alembic(), _REVISION)
    with psycopg.connect(dsn, autocommit=True) as c:
        assert c.execute("SELECT cause FROM spend_blocks WHERE org_id = %s",
                         (oid,)).fetchone()[0] == "daily_limit"
        with pytest.raises(psycopg.errors.CheckViolation):
            c.execute("UPDATE spend_blocks SET cause = 'autre' WHERE org_id = %s", (oid,))
        c.execute("UPDATE spend_blocks SET cause = 'credits_exhausted' WHERE org_id = %s",
                  (oid,))
    command.stamp(_alembic(), _PRECEDENTE)
    command.upgrade(_alembic(), _REVISION)   # rejouée : rien ne bouge
    with psycopg.connect(dsn) as c:
        assert c.execute("SELECT cause FROM spend_blocks WHERE org_id = %s",
                         (oid,)).fetchone()[0] == "credits_exhausted"
    command.downgrade(_alembic(), _PRECEDENTE)
    with psycopg.connect(dsn) as c:
        assert not _colonne(c)
        assert c.execute("SELECT count(*) FROM spend_blocks WHERE org_id = %s",
                         (oid,)).fetchone()[0] == 1, "le blocage reste posé"
    # Le code de ce lot sur la base sans la colonne (retour arrière joué trop tôt) : la
    # liste est illisible, un processus qui n'en a jamais lu refuse les appels payants —
    # et le dit (compteur `jamais_lue`). C'est pourquoi la révision ne se défait qu'après
    # le retour du code d'avant.
    from oto_mcp import limite_refus_top
    from oto_mcp.access import limite_du_jour
    vu = []
    monkeypatch.setattr(limite_refus_top, "noter_blocages_illisibles",
                        lambda classe, t: vu.append(classe))
    monkeypatch.setattr(limite_du_jour, "_cache",
                        {"par_org": {}, "lu_a": None, "lue": False, "alerte_a": None})
    assert limite_du_jour.blocage("u-1", oid)["cause"] == limite_du_jour.LISTE_INCONNUE
    assert vu == ["jamais_lue"]
    command.upgrade(_alembic(), _REVISION)
    limite_du_jour.invalider()
    assert limite_du_jour.blocage("u-1", oid)["cause"] == "daily_limit", "relue, la colonne là"
