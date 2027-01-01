"""La révision `20261227_1200_app_share_lends`, jouée sur une vraie base : la colonne
`apps.acts_as_off` et le CHECK d'`app_reads.access` élargi à `lent`, sous le nom et la
forme qu'une base neuve reçoit ; le retour arrière verse les compteurs `lent` dans `own`
sans en perdre — puis la révision se rejoue."""
from __future__ import annotations

from pathlib import Path

import pytest

RACINE = Path(__file__).resolve().parent.parent
_PRECEDENTE = "20261222_1200_lect_purge_definer"
_REVISION = "20261227_1200_app_share_lends"
_NOM = "app_reads_access_check"
_AVANT = "CHECK ((access = ANY (ARRAY['own'::text, 'app'::text, 'run'::text])))"
_ELARGI = ("CHECK ((access = ANY (ARRAY['own'::text, 'app'::text, 'run'::text, "
           "'lent'::text])))")
SUB = "usr_migr_share_lends"


def _alembic():
    from alembic.config import Config
    cfg = Config(str(RACINE / "alembic.ini"))
    cfg.set_main_option("script_location", str(RACINE / "oto_mcp" / "db" / "migrations"))
    return cfg


def _connexion(dsn):
    import psycopg
    from psycopg.rows import dict_row
    return psycopg.connect(dsn, autocommit=True, row_factory=dict_row)


def _check(c) -> tuple[str, bool]:
    (r,) = c.execute(
        "SELECT pg_get_constraintdef(oid) AS d, convalidated AS v FROM pg_constraint "
        "WHERE conrelid = 'app_reads'::regclass AND conname = %s", (_NOM,)).fetchall()
    return r["d"], r["v"]


def _colonne(c) -> bool:
    return bool(c.execute(
        "SELECT 1 FROM information_schema.columns WHERE table_name = 'apps' "
        "AND column_name = 'acts_as_off'").fetchall())


def _noms(c) -> int:
    """Les colonnes de `db/app_ecrivains.py`, toutes nullables et sans défaut."""
    return c.execute(
        "SELECT count(*) AS n FROM information_schema.columns "
        "WHERE table_name IN ('apps', 'app_revisions') AND is_nullable = 'YES' "
        "AND column_default IS NULL AND column_name IN ('manifest_by', 'html_by', "
        "'writers_at', 'draft_manifest_by', 'draft_html_by', 'draft_writers_at')"
        ).fetchone()["n"]


def _lecture(c, app, ns, access, n, jour="2026-12-27") -> None:
    c.execute("INSERT INTO app_reads (app_id, day, ns_id, sub, access, row_reads, "
              "aggregate_reads, rows_served) VALUES (%s, %s, %s, %s, %s, %s, 1, %s)",
              (app, jour, ns, SUB, access, n, 10 * n))


def _compteurs(c, app) -> dict:
    return {(str(r["day"]), r["access"]): (r["row_reads"], r["aggregate_reads"],
                                           r["rows_served"])
            for r in c.execute("SELECT * FROM app_reads WHERE app_id = %s", (app,)).fetchall()}


def test_aller_retour_puis_rejeu(live, pg_module_dsn):
    import psycopg
    from alembic import command

    from oto_mcp import db, org_store
    db.upsert_user(SUB, email=f"{SUB}@t.invalid", name=SUB)
    org = org_store.create_org("Migration partage", created_by=SUB)
    ns = db.create_datastore("user", SUB, "t", context_org_id=org)
    app = int(db.apps.create(("user", SUB), org, title="A", manifest={"tables": {}},
                             html="", thumbnail=None, by=SUB)["id"])
    command.stamp(_alembic(), _REVISION)
    with _connexion(pg_module_dsn) as c:
        assert _check(c) == (_ELARGI, True) and _colonne(c) and _noms(c) == 8      # une base neuve
        _lecture(c, app, ns, "own", 1)
        _lecture(c, app, ns, "lent", 2)
        _lecture(c, app, ns, "app", 4)
        _lecture(c, app, ns, "lent", 3, jour="2026-12-26")       # sans ligne `own`

    command.downgrade(_alembic(), _PRECEDENTE)
    apres = {("2026-12-27", "own"): (3, 2, 30), ("2026-12-27", "app"): (4, 1, 40),
             ("2026-12-26", "own"): (3, 1, 30)}
    with _connexion(pg_module_dsn) as c:
        assert _check(c) == (_AVANT, True) and not _colonne(c) and _noms(c) == 0
        assert _compteurs(c, app) == apres
        with pytest.raises(psycopg.errors.CheckViolation):
            _lecture(c, app, ns, "lent", 1)

    command.upgrade(_alembic(), _REVISION)
    with _connexion(pg_module_dsn) as c:
        assert _check(c) == (_ELARGI, True) and _colonne(c) and _noms(c) == 8
        assert _compteurs(c, app) == apres                       # rien n'est réécrit
        _lecture(c, app, ns, "lent", 1)
