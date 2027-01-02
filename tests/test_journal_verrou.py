"""Une ligne du journal ne se réécrit pas pendant qu'on l'archive (`journal_verrou`) : son
ancien contenu partirait au froid. L'écriture ordinaire d'un appel, elle, n'attend personne."""
from __future__ import annotations

import gzip
import importlib.util
import pathlib
from concurrent.futures import ThreadPoolExecutor

import pytest

psycopg = pytest.importorskip("psycopg")
from psycopg.rows import dict_row  # noqa: E402

from _seau_versionne import FauxS3Versionne  # noqa: E402
from oto_mcp import journal_verrou, maintenance  # noqa: E402
from oto_mcp.db import journal_purge, usage, users  # noqa: E402
from oto_mcp.journal_verrou import ArchivageEnCours  # noqa: E402
from scripts import repointer_residus_alias as residus  # noqa: E402

ROUTES = [("/api/upload/", "/api/upload/:token", [])]
CHAMPS = {"oto_org": frozenset({"token"})}
JOUR = "2025-03-01"
ANCIEN, CANONIQUE = "compte-ancien", "compte-canonique"


@pytest.fixture
def base(live, pg_module_dsn):
    with psycopg.connect(pg_module_dsn, autocommit=True, row_factory=dict_row) as c:
        for t in ("tool_calls", "journal_archives", "journal_jours_consolides"):
            c.execute(f"DELETE FROM {t}")
        c.execute("INSERT INTO tool_calls (created_at, kind, sub, view_as_sub, tool, args) VALUES "
                  "(%(j)s, 'rest', %(s)s, %(s)s, 'PUT /api/upload/clair', NULL), "
                  "(%(j)s, 'mcp', %(s)s, %(s)s, 'oto_org', '{\"token\": \"clair\"}')",
                  {"j": f"{JOUR} 12:00+00", "s": ANCIEN})
        c.execute("INSERT INTO journal_jours_consolides (jour, lignes) VALUES (%s, 2)", (JOUR,))
        yield c


@pytest.fixture
def archivage(base, pg_module_dsn):
    """Une autre connexion, qui tient le verrou comme le fait l'archivage."""
    with psycopg.connect(pg_module_dsn, autocommit=True, row_factory=dict_row) as c:
        c.execute("SELECT pg_advisory_lock(%s)", (journal_verrou.CLE,))
        yield c
        c.execute("SELECT pg_advisory_unlock_all()")


def _fusion() -> None:
    with usage._connect() as conn:
        users.repointer_patrimoine(conn, ANCIEN, CANONIQUE)


def _lot() -> None:
    try:
        residus.lots([(ANCIEN, CANONIQUE)], apply=True, dire=lambda *_: None)
    except residus.LotEnEchec as e:
        raise e.__cause__


REECRITURES = {
    "routes": lambda: journal_purge.purge_route_tokens(ROUTES, dry_run=False),
    "arguments": lambda: journal_purge.purge_arg_tokens(CHAMPS, lambda v: "#x", dry_run=False),
    "fusion de comptes": _fusion,
    "reprise par lots": _lot,
}


def _lignes(base) -> list[dict]:
    return base.execute("SELECT sub, view_as_sub, tool, args FROM tool_calls ORDER BY id"
                        ).fetchall()


@pytest.mark.parametrize("reecrire", REECRITURES.values(), ids=REECRITURES)
def test_une_reecriture_se_refuse_pendant_l_archivage_puis_se_rejoue(base, archivage, reecrire):
    avant = _lignes(base)
    with pytest.raises(ArchivageEnCours):
        reecrire()
    assert _lignes(base) == avant
    archivage.execute("SELECT pg_advisory_unlock(%s)", (journal_verrou.CLE,))
    reecrire()
    assert _lignes(base) != avant


def test_une_passe_a_blanc_ne_prend_pas_le_verrou(base, archivage):
    assert journal_purge.purge_route_tokens(ROUTES) == {"/api/upload/:token": 1}
    assert journal_purge.purge_arg_tokens(CHAMPS, lambda v: "#x") == {"rows": 1}


def test_l_operateur_voit_que_la_reparation_n_est_pas_faite(base, archivage):
    assert maintenance.run(["journal-tokens"], dry_run=False) == 1


def test_l_ecriture_d_un_appel_n_attend_pas_l_archivage(base, archivage):
    tour = {"kind": "settlement", "tool": "tour", "call_uid": "u1", "org_id": 1, "ok": True}
    with ThreadPoolExecutor(1) as fil:
        try:
            for ecrire in (lambda: usage.insert_tool_call({"tool": "run_start", "ok": True}),
                           lambda: usage.insert_tool_call({"tool": "run_finish", "ok": True}),
                           lambda: usage.inserer_tour_en_jetons(tour, 1)):
                fil.submit(ecrire).result(timeout=10)
        finally:
            archivage.execute("SELECT pg_advisory_unlock_all()")   # un fil bloqué se libère
    assert base.execute("SELECT count(*) AS n FROM tool_calls").fetchone()["n"] == 5


def test_deux_reecritures_se_suivent_l_archivage_attend(base, pg_module_dsn):
    essai = ("SELECT pg_try_advisory_lock(%s) AS ok", (journal_verrou.CLE,))
    with psycopg.connect(pg_module_dsn, row_factory=dict_row) as une, \
            psycopg.connect(pg_module_dsn, row_factory=dict_row) as autre:
        journal_verrou.ecarter_l_archivage(une)
        journal_verrou.ecarter_l_archivage(autre)
        assert not base.execute(*essai).fetchone()["ok"]
        une.commit()
        assert not base.execute(*essai).fetchone()["ok"]
        autre.rollback()
        assert base.execute(*essai).fetchone()["ok"]
        base.execute("SELECT pg_advisory_unlock(%s)", (journal_verrou.CLE,))


def test_l_archive_ne_part_pas_avec_un_texte_reecrit_entre_temps(base, pg_module_dsn,
                                                                 monkeypatch):
    """Le vrai archivage : une réécriture tentée entre son export et sa suppression est
    refusée, donc jamais annoncée faite sur une ligne partie avec son ancien texte."""
    chemin = pathlib.Path(__file__).resolve().parents[1] / "deploy" / "archive_tool_calls.py"
    spec = importlib.util.spec_from_file_location("archive_tool_calls_verrou", chemin)
    script = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(script)
    refus: list[str] = []

    class Seau(FauxS3Versionne):
        def upload_file(self, *a, **kw):
            super().upload_file(*a, **kw)
            for nom in ("routes", "arguments"):
                try:
                    REECRITURES[nom]()
                except ArchivageEnCours:
                    refus.append(nom)

    s3 = Seau()
    monkeypatch.setattr(script, "_s3_client", lambda: s3)
    monkeypatch.setenv("OTO_MCP_S3_BUCKET", "seau")
    monkeypatch.setenv("DATABASE_URL", pg_module_dsn)
    monkeypatch.setattr("sys.argv", ["archive_tool_calls.py", "--pause", "0"])
    assert script.main() == 0
    assert refus == ["routes", "arguments"] and _lignes(base) == []
    (_, archive), = s3.versions[f"journal/tool_calls/{JOUR}.csv.gz"]
    assert gzip.decompress(archive).count(b"clair") == 2
