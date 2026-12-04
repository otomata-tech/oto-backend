"""La révision `20261128_2210_favoris_apps`, jouée sur une vraie base : elle élargit le
CHECK de `org_favorites.kind` à `app`, sous le nom et la forme qu'une base neuve reçoit du
`CREATE TABLE` ; le retour arrière retire les favoris d'app et remet le CHECK d'avant —
puis la révision se rejoue."""
from __future__ import annotations

from pathlib import Path

import pytest

RACINE = Path(__file__).resolve().parent.parent
_PRECEDENTE = "20261125_1700_responsables"
_REVISION = "20261128_2210_favoris_apps"
_NOM = "org_favorites_kind_check"
_ELARGI = "CHECK ((kind = ANY (ARRAY['doc'::text, 'table'::text, 'app'::text])))"
_AVANT = "CHECK ((kind = ANY (ARRAY['doc'::text, 'table'::text])))"
SUB = "usr_migr_fav_apps"


def _alembic():
    from alembic.config import Config
    cfg = Config(str(RACINE / "alembic.ini"))
    cfg.set_main_option("script_location", str(RACINE / "oto_mcp" / "db" / "migrations"))
    return cfg


def _connexion(dsn):
    import psycopg
    from psycopg.rows import dict_row
    return psycopg.connect(dsn, autocommit=True, row_factory=dict_row)


def _check(c) -> str:
    (r,) = c.execute(
        "SELECT pg_get_constraintdef(oid) AS d FROM pg_constraint "
        "WHERE conrelid = 'org_favorites'::regclass AND conname = %s", (_NOM,)).fetchall()
    return r["d"]


def _favori(c, org: int, kind: str, ref: int) -> None:
    c.execute("INSERT INTO org_favorites (org_id, owner_sub, kind, ref_id, added_by) "
              "VALUES (%s, NULL, %s, %s, %s)", (org, kind, ref, SUB))


def _kinds(c, org: int) -> list[str]:
    return [r["kind"] for r in c.execute(
        "SELECT kind FROM org_favorites WHERE org_id = %s ORDER BY kind", (org,)).fetchall()]


@pytest.fixture(scope="module")
def base(live, pg_module_dsn):
    from alembic import command

    from oto_mcp import db, org_store
    db.upsert_user(SUB, email=f"{SUB}@t.invalid", name=SUB)
    org = org_store.create_org("Migration favoris apps", created_by=SUB)
    command.stamp(_alembic(), _REVISION)
    return pg_module_dsn, org


def test_une_base_neuve_porte_deja_le_check_elargi_sous_son_nom(base):
    dsn, _ = base
    with _connexion(dsn) as c:
        assert _check(c) == _ELARGI


def test_aller_retour_puis_rejeu(base):
    import psycopg
    from alembic import command
    dsn, org = base
    with _connexion(dsn) as c:
        c.execute("DELETE FROM org_favorites WHERE org_id = %s", (org,))
        _favori(c, org, "app", 1)
        _favori(c, org, "doc", 1)

    command.downgrade(_alembic(), _PRECEDENTE)
    with _connexion(dsn) as c:
        assert _check(c) == _AVANT
        # Les favoris d'app partent ; les autres restent.
        assert _kinds(c, org) == ["doc"]
        with pytest.raises(psycopg.errors.CheckViolation):
            _favori(c, org, "app", 2)

    command.upgrade(_alembic(), _REVISION)
    with _connexion(dsn) as c:
        # La base remise à niveau porte le CHECK d'une base neuve, au catalogue près.
        assert _check(c) == _ELARGI
        _favori(c, org, "app", 2)
        assert _kinds(c, org) == ["app", "doc"]
        c.execute("DELETE FROM org_favorites WHERE org_id = %s", (org,))
