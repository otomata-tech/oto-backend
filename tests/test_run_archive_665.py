"""Un run archivé garde ses bornes, et sa page DIT que son contenu est archivé (#665).

Arbitrage d'Alexis du 23/09/2026, option B. L'archive du journal (`deploy/
archive_tool_calls.py`) exporte au froid puis supprime les mois entiers au-delà de la
rétention, en EXEMPTANT `run_start`/`run_finish` : passé la rétention, un run garde ses
bornes et perd son corps. Sans rien de plus, sa page servait deux lignes sous une issue
« done » — la page vide de #289 revenue à une autre borne.

Ce que ces tests verrouillent :
- **le registre** : l'archive inscrit le mois dans `journal_archives` APRÈS la relecture
  et AVANT la suppression, et ne supprime RIEN si l'inscription échoue ;
- **la lecture** (vrai PostgreSQL, DDL réel) : la page d'un run dont un mois est inscrit
  porte `content_archived` avec sa date et sa phrase ; un run sans corps mais dont aucun
  mois n'est inscrit n'est PAS dit archivé (lu, jamais déduit) ; le scope d'org tient ;
- **les deux faces** servent le champ (vue d'org et vue plateforme).
"""
from __future__ import annotations

import importlib.util
import pathlib
import re
from contextlib import contextmanager
from datetime import datetime, timezone

import pytest

from oto_mcp.db import _schema, usage


def _real_ddl(table: str) -> str:
    m = re.search(rf"^CREATE TABLE IF NOT EXISTS {table} \(.*?^\);",
                  _schema._SCHEMA, re.S | re.M)
    assert m, f"DDL de `{table}` introuvable dans _schema.py"
    return m.group(0)


@pytest.fixture()
def conn(pg_module_dsn, monkeypatch):
    psycopg = pytest.importorskip("psycopg")
    from psycopg.rows import dict_row
    with psycopg.connect(pg_module_dsn, row_factory=dict_row, autocommit=True) as c:
        for t in ("journal_archives", "tool_calls"):
            c.execute(f"DROP TABLE IF EXISTS {t}")
            c.execute(_real_ddl(t))

        @contextmanager
        def _connect_test():
            yield c

        monkeypatch.setattr(usage, "_connect", _connect_test)
        yield c


def _fait(conn, run_id, tool, quand, org=7):
    conn.execute("INSERT INTO tool_calls (created_at, sub, tool, run_id, org_id) "
                 "VALUES (%s, 'u1', %s, %s, %s)", (quand, tool, run_id, org))


def _run_de_juin(conn, run_id="r-juin", *, clos=True, org=7):
    """Un run ouvert et clos en juin 2026 ; son corps a été archivé (supprimé)."""
    _fait(conn, run_id, "run_start", datetime(2026, 6, 10, 9, tzinfo=timezone.utc), org)
    if clos:
        _fait(conn, run_id, "run_finish", datetime(2026, 6, 10, 11, tzinfo=timezone.utc), org)


def _inscrire(conn, mois, quand):
    conn.execute("INSERT INTO journal_archives (mois, cle, lignes, archived_at) "
                 "VALUES (%s, %s, 42, %s)", (mois, f"journal/tool_calls/{mois}.csv.gz", quand))


def test_un_run_dont_le_mois_est_archive_le_DIT_avec_sa_date(conn):
    _run_de_juin(conn)
    _inscrire(conn, "2026-06", datetime(2026, 10, 3, 4, 45, tzinfo=timezone.utc))
    etat = usage.run_content_archived("r-juin")
    assert etat["months"] == ["2026-06"]
    assert etat["message"].startswith("Contenu archivé le 03/10/2026")
    assert "bornes" in etat["message"]


def test_un_run_sans_corps_mais_non_inscrit_nest_pas_dit_archive(conn):
    """Lu, jamais déduit : un run vide entre ses bornes n'est pas un run archivé."""
    _run_de_juin(conn)
    _inscrire(conn, "2026-05", datetime(2026, 9, 3, tzinfo=timezone.utc))
    assert usage.run_content_archived("r-juin") is None


def test_un_run_reste_ouvert_consulte_les_mois_jusqua_aujourdhui(conn):
    """Sans `run_finish`, le corps a pu continuer après la dernière ligne restante."""
    _run_de_juin(conn, "r-ouvert", clos=False)
    _inscrire(conn, "2026-07", datetime(2026, 11, 3, tzinfo=timezone.utc))
    assert usage.run_content_archived("r-ouvert")["months"] == ["2026-07"]


def test_le_scope_dorg_tient(conn):
    _run_de_juin(conn, org=7)
    _inscrire(conn, "2026-06", datetime(2026, 10, 3, tzinfo=timezone.utc))
    assert usage.run_content_archived("r-juin", org_id=8) is None
    assert usage.run_content_archived("r-juin", org_id=7) is not None


def test_une_inscription_du_jour_ne_vaut_que_pour_son_jour(conn):
    """Grain du jour (30/11/2026) : le registre porte `AAAA-MM-JJ` à côté des `AAAA-MM`
    d'avant. Une inscription du 03/06 ne dit pas archivé un run du 10/06 — comparée au
    seul mois, elle le dirait."""
    _run_de_juin(conn)  # le 10/06
    _inscrire(conn, "2026-06-03", datetime(2026, 7, 4, tzinfo=timezone.utc))
    assert usage.run_content_archived("r-juin") is None
    _inscrire(conn, "2026-06-10", datetime(2026, 7, 11, 4, 50, tzinfo=timezone.utc))
    etat = usage.run_content_archived("r-juin")
    assert etat["months"] == ["2026-06-10"]
    assert etat["message"].startswith("Contenu archivé le 11/07/2026")


def test_les_deux_grains_se_lisent_ensemble(conn):
    """Un run ouvert depuis juin : le mois inscrit à l'ancienne et le jour inscrit au
    nouveau grain sont tous deux dans sa fenêtre."""
    _run_de_juin(conn, "r-ouvert", clos=False)
    _inscrire(conn, "2026-06", datetime(2026, 8, 3, tzinfo=timezone.utc))
    _inscrire(conn, "2026-07-02", datetime(2026, 12, 1, tzinfo=timezone.utc))
    assert usage.run_content_archived("r-ouvert")["months"] == ["2026-06", "2026-07-02"]


def test_un_run_ouvert_depuis_des_mois_a_une_phrase_bornee(conn):
    """Un run resté ouvert consulte jusqu'à aujourd'hui : au grain du jour, sa fenêtre
    porte des dizaines de clés. `months` les garde toutes ; la phrase servie sur la page
    du run n'en dit que la première, la dernière et leur nombre."""
    _run_de_juin(conn, "r-ouvert", clos=False)
    _inscrire(conn, "2026-06", datetime(2026, 8, 3, tzinfo=timezone.utc))
    jours = [f"2026-{m:02d}-{j:02d}" for m in (7, 8, 9) for j in range(1, 29)]
    for jour in jours:
        _inscrire(conn, jour, datetime(2026, 10, 30, tzinfo=timezone.utc))
    etat = usage.run_content_archived("r-ouvert")
    assert etat["months"] == ["2026-06", *jours]
    assert f"({len(jours) + 1} périodes, de 2026-06 à 2026-09-28)" in etat["message"]
    assert "2026-07-15" not in etat["message"]


def test_les_deux_faces_servent_content_archived(conn):
    from oto_mcp.capabilities import org_monitoring, usage as cap_usage
    _run_de_juin(conn)
    _inscrire(conn, "2026-06", datetime(2026, 10, 3, tzinfo=timezone.utc))
    org = org_monitoring._run(None, org_monitoring.OrgRunInput(org_id=7, run_id="r-juin"))
    plateforme = cap_usage._run(None, cap_usage.RunInput(run_id="r-juin"))
    for page in (org, plateforme):
        assert [c["tool"] for c in page["calls"]] == ["run_start", "run_finish"]
        assert page["content_archived"]["months"] == ["2026-06"]


# ── L'archive inscrit AVANT de supprimer, et ne supprime rien sans inscription ──

def _script():
    chemin = pathlib.Path(__file__).resolve().parents[1] / "deploy" / "archive_tool_calls.py"
    spec = importlib.util.spec_from_file_location("archive_tool_calls_665", chemin)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_une_inscription_ne_se_reecrit_jamais(conn):
    """#1197 : la réécrire avec le compte d'une reprise effaçait la trace des lignes déjà
    supprimées. La seconde inscription lève, la première reste entière."""
    arch = _script()
    arch._record_archive(conn, "2026-06", "journal/tool_calls/2026-06.csv.gz", 10)
    premiere = conn.execute("SELECT archived_at FROM journal_archives").fetchone()["archived_at"]
    with pytest.raises(arch.ArchiveIncoherente, match="déjà inscrit"):
        arch._record_archive(conn, "2026-06", "journal/tool_calls/2026-06.csv.gz", 3)
    row = conn.execute("SELECT archived_at, lignes FROM journal_archives").fetchone()
    assert row["archived_at"] == premiere and row["lignes"] == 10


class _ConnVerrou:
    """Connexion factice : ne sert que le verrou consultatif de `main`."""
    def execute(self, sql, *a):
        class _R:
            def fetchone(self_inner):
                return (True,)
        return _R()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


@pytest.mark.parametrize("inscription_ok", [True, False])
def test_main_inscrit_avant_de_supprimer_et_rien_sans_inscription(monkeypatch, inscription_ok):
    arch = _script()
    journal = []
    monkeypatch.setenv("OTO_MCP_S3_BUCKET", "b")
    monkeypatch.setenv("DATABASE_URL", "postgresql://factice")
    monkeypatch.setattr(arch.psycopg, "connect", lambda *a, **k: _ConnVerrou())
    monkeypatch.setattr(arch, "_s3_client", lambda: object())
    monkeypatch.setattr(arch, "_jours_a_archiver", lambda c, r: [("2026-06-10", 5)])
    monkeypatch.setattr(arch, "_inscription", lambda c, m: None)
    monkeypatch.setattr(arch, "_refuser_jour_non_consolide", lambda c, j: None)
    monkeypatch.setattr(arch, "_objet_present", lambda s, b, k: None)
    monkeypatch.setattr(arch, "_export_jour", lambda c, s, b, m: f"k/{m}")
    monkeypatch.setattr(arch, "_prouver", lambda *a: journal.append("relu") or (5, [1]))

    def _record(c, m, k, n):
        if not inscription_ok:
            raise RuntimeError('relation "journal_archives" does not exist')
        journal.append("inscrit")

    monkeypatch.setattr(arch, "_record_archive", _record)
    monkeypatch.setattr(arch, "_delete_jour", lambda c, ids, p: journal.append("supprimé") or 5)
    monkeypatch.setattr(arch, "_refuser_lignes_tardives", lambda *a: None)
    monkeypatch.setattr("sys.argv", ["archive_tool_calls.py"])
    if inscription_ok:
        assert arch.main() == 0
        assert journal == ["relu", "inscrit", "supprimé"]
    else:
        with pytest.raises(RuntimeError):
            arch.main()
        assert journal == ["relu"]
