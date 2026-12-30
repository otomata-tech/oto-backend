"""Contenu et durée des archives du journal (`deploy/archive_tool_calls.py`).

Deux règles, chacune sur un réglage, sans défaut : aucune posée, une archive porte tout et
n'expire jamais. Vrai PostgreSQL, DDL réel, stockage factice versionné.
"""
from __future__ import annotations

import csv
import gzip
import importlib.util
import io
import json
import pathlib
import re
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

import pytest

from _seau_versionne import FauxS3Versionne
from oto_mcp.db import _schema, usage
from oto_mcp.effacement import archives
from oto_mcp.export_perimetre import purge_archives

psycopg = pytest.importorskip("psycopg")
from psycopg.rows import dict_row  # noqa: E402

TABLES = ("tool_calls", "journal_archives", "journal_archive_passages",
          "journal_jours_consolides")
JOUR = "2025-03-01"
SANS_CONTENU = "OTO_JOURNAL_ARCHIVES_SANS_CONTENU"
DUREE = "OTO_JOURNAL_ARCHIVES_JOURS"
RETIRER = "OTO_JOURNAL_ARCHIVES_RETIRER"


def _script():
    chemin = pathlib.Path(__file__).resolve().parents[2] / "deploy" / "archive_tool_calls.py"
    spec = importlib.util.spec_from_file_location("archive_tool_calls_duree", chemin)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _cle(periode: str) -> str:
    return f"journal/tool_calls/{periode}.csv.gz"


def _jour(il_y_a: int) -> str:
    return f"{datetime.now(timezone.utc) - timedelta(days=il_y_a):%Y-%m-%d}"


@pytest.fixture
def base(pg_module_dsn, monkeypatch):
    for nom in (SANS_CONTENU, DUREE, RETIRER, "OTO_JOURNAL_RETENTION_DAYS"):
        monkeypatch.delenv(nom, raising=False)
    monkeypatch.setenv("DATABASE_URL", pg_module_dsn)
    monkeypatch.setenv("OTO_MCP_S3_BUCKET", "seau")
    with psycopg.connect(pg_module_dsn, row_factory=dict_row, autocommit=True) as c:
        c.execute(f"DROP TABLE IF EXISTS {', '.join(TABLES)}")
        for t in TABLES:
            c.execute(re.search(rf"^CREATE TABLE IF NOT EXISTS {t} \(.*?^\);",
                                _schema._SCHEMA, re.S | re.M).group(0))

        @contextmanager
        def _connect_test():
            yield c

        monkeypatch.setattr(usage, "_connect", _connect_test)
        yield c


@pytest.fixture(params=["Enabled", "Suspended", None])
def s3(request):
    return FauxS3Versionne(request.param)


def _lancer(monkeypatch, s3, *options) -> None:
    arch = _script()
    monkeypatch.setattr(arch, "_s3_client", lambda: s3)
    monkeypatch.setattr("sys.argv", ["archive_tool_calls.py", "--pause", "0", *options])
    assert arch.main() == 0


def _un_jour_ancien(c) -> None:
    for i, (ok, erreur) in enumerate([(True, None), (False, "refus : texte inventé")]):
        c.execute(
            "INSERT INTO tool_calls (created_at, sub, tool, args, ok, error, error_kind, "
            "duration_ms, org_id) VALUES (%s, 'u1', 'outil_x', %s, %s, %s, %s, 12, 7)",
            (f"{JOUR} 0{i + 1}:00+00", json.dumps({"q": "argument inventé"}), ok, erreur,
             None if ok else "not_found"))
    c.execute("INSERT INTO journal_jours_consolides (jour, lignes) VALUES (%s, 2)", (JOUR,))


def _lire(s3, cle) -> list[dict]:
    donnees = s3.get_object("seau", cle)["Body"].read()
    with gzip.open(io.BytesIO(donnees), "rt", newline="") as f:
        return list(csv.DictReader(f))


def _poser(c, s3, periode: str, cle: str | None = None, lignes: int = 3) -> str:
    cle = cle or _cle(periode)
    s3.poser(cle, b"archive")
    c.execute("INSERT INTO journal_archives (mois, cle, lignes) VALUES (%s, %s, %s)",
              (periode, cle, lignes))
    return cle


def _registre(c) -> dict:
    return {r["mois"]: (r["cle"], r["lignes"])
            for r in c.execute("SELECT mois, cle, lignes FROM journal_archives")}


def _detail(c) -> str:
    return c.execute("SELECT detail FROM journal_archive_passages ORDER BY id DESC "
                     "LIMIT 1").fetchone()["detail"]


# ── Le contenu ───────────────────────────────────────────────────────────────────────


def test_sans_reglage_l_archive_porte_tout(base, monkeypatch):
    s3 = FauxS3Versionne()
    _un_jour_ancien(base)
    _lancer(monkeypatch, s3)
    lignes = _lire(s3, _cle(JOUR))
    assert json.loads(lignes[0]["args"]) == {"q": "argument inventé"}
    assert lignes[1]["error"] == "refus : texte inventé"


def test_sans_contenu_l_archive_garde_qui_quoi_quand_et_l_issue(base, monkeypatch):
    s3 = FauxS3Versionne()
    _un_jour_ancien(base)
    entete = [d.name for d in base.execute("SELECT * FROM tool_calls LIMIT 0").description]
    monkeypatch.setenv(SANS_CONTENU, "1")
    _lancer(monkeypatch, s3)
    lignes = _lire(s3, _cle(JOUR))
    assert list(lignes[0]) == entete                       # les lecteurs n'y voient rien
    assert [(li["args"], li["error"]) for li in lignes] == [("", ""), ("", "")]
    assert [(li["sub"], li["tool"], li["ok"], li["error_kind"], li["duration_ms"], li["org_id"])
            for li in lignes] == [("u1", "outil_x", "t", "", "12", "7"),
                                  ("u1", "outil_x", "f", "not_found", "12", "7")]
    assert all(li["created_at"].startswith(JOUR) for li in lignes)
    # Relue et comptée comme une autre : la base est purgée, le registre inscrit.
    assert base.execute("SELECT count(*) AS n FROM tool_calls").fetchone()["n"] == 0
    assert _registre(base) == {JOUR: (_cle(JOUR), 2)}


def test_une_colonne_non_classee_part_vide(base, monkeypatch):
    s3 = FauxS3Versionne()
    _un_jour_ancien(base)
    base.execute("ALTER TABLE tool_calls ADD COLUMN neuve TEXT DEFAULT 'contenu inventé'")
    monkeypatch.setenv(SANS_CONTENU, "1")
    _lancer(monkeypatch, s3)
    assert {li["neuve"] for li in _lire(s3, _cle(JOUR))} == {""}


def test_toute_colonne_du_journal_est_classee(base):
    """Une colonne nouvelle se range : gardée, ou contenu."""
    colonnes = {d.name for d in base.execute("SELECT * FROM tool_calls LIMIT 0").description}
    assert colonnes - _script().COLONNES_GARDEES == {"args", "error"}


# ── La durée ─────────────────────────────────────────────────────────────────────────


def test_sans_duree_aucune_archive_n_est_touchee(base, s3, monkeypatch):
    monkeypatch.setenv(RETIRER, "1")
    cle = _poser(base, s3, "2020-01-01")
    _lancer(monkeypatch, s3)
    assert _registre(base) == {"2020-01-01": (cle, 3)} and s3.versions[cle]
    assert _detail(base) == "aucun jour éligible"


def test_la_duree_seule_compte_et_ne_retire_rien(base, s3, monkeypatch):
    monkeypatch.setenv(DUREE, "90")
    cle = _poser(base, s3, "2020-01-01")
    _lancer(monkeypatch, s3)
    assert _registre(base) == {"2020-01-01": (cle, 3)} and s3.versions[cle]
    assert _detail(base) == ("aucun jour éligible ; archives de plus de 90 j : 1 (3 appels), "
                             "comptées")


@pytest.mark.parametrize("option", ["--dry-run", "--export-only"])
def test_un_exercice_a_la_main_ne_retire_rien(base, s3, monkeypatch, option):
    monkeypatch.setenv(RETIRER, "1")
    cle = _poser(base, s3, "2020-01-01")
    _lancer(monkeypatch, s3, option, "--archives-jours", "90")
    assert _registre(base) == {"2020-01-01": (cle, 3)} and s3.versions[cle]


def test_les_echues_partent_avec_toutes_leurs_versions(base, s3, monkeypatch):
    monkeypatch.setenv(DUREE, "90")
    monkeypatch.setenv(RETIRER, "1")
    # La durée court depuis le DERNIER appel possible de la période, aux deux grains.
    recente, echue = _jour(90), _jour(92)
    gardee = _poser(base, s3, recente)
    partie = _poser(base, s3, echue)
    s3.poser(partie, b"une version de plus")
    mois_echu = _poser(base, s3, "2024-02")
    mois_courant = f"{datetime.now(timezone.utc) - timedelta(days=60):%Y-%m}"
    mois_garde = _poser(base, s3, mois_courant)
    _lancer(monkeypatch, s3)
    assert set(s3.versions) == {gardee, mois_garde}         # ni version, ni marqueur
    assert mois_echu not in s3.versions
    assert _registre(base) == {recente: (gardee, 3), mois_courant: (mois_garde, 3),
                               echue: ("", 0), "2024-02": ("", 0)}
    assert _detail(base).endswith("archives de plus de 90 j : 2 (6 appels), retirées")
    _lancer(monkeypatch, s3)                               # rejoué : plus rien à faire
    assert _detail(base).endswith("archives de plus de 90 j : 0 (0 appels), retirées")


def test_les_objets_d_une_archive_reecrite_partent_aussi(base, s3, monkeypatch):
    monkeypatch.setenv(DUREE, "90")
    monkeypatch.setenv(RETIRER, "1")
    s3.poser(_cle("2024-02"), b"origine laissee")
    _poser(base, s3, "2024-02", "journal/tool_calls/2024-02.effacement-9.csv.gz")
    _lancer(monkeypatch, s3)
    assert s3.versions == {}


def test_un_retrait_refuse_garde_l_inscription_et_se_rejoue(base, monkeypatch):
    s3 = FauxS3Versionne()
    monkeypatch.setenv(DUREE, "90")
    monkeypatch.setenv(RETIRER, "1")
    cle = _poser(base, s3, "2024-02")
    s3.refus["DeleteObjectVersion"] = 1
    with pytest.raises(Exception, match="AccessDenied"):
        _lancer(monkeypatch, s3)
    assert _registre(base) == {"2024-02": (cle, 3)}
    _lancer(monkeypatch, s3)
    assert _registre(base) == {"2024-02": ("", 0)} and s3.versions == {}


@pytest.mark.parametrize("valeur", ["trente", "30", "0"])
def test_une_duree_impossible_est_refusee(base, monkeypatch, valeur):
    s3 = FauxS3Versionne()
    monkeypatch.setenv(DUREE, valeur)
    monkeypatch.setenv(RETIRER, "1")
    cle = _poser(base, s3, "2020-01-01")
    with pytest.raises(SystemExit):
        _lancer(monkeypatch, s3)
    assert s3.versions[cle]


# ── Ce qui relit les archives ────────────────────────────────────────────────────────


def test_les_lecteurs_sautent_une_archive_retiree(base, s3, monkeypatch):
    base.execute("INSERT INTO tool_calls (created_at, sub, tool, run_id) VALUES "
                 "('2024-02-10', 'u1', 'run_start', 'r1'), "
                 "('2024-02-10', 'u1', 'run_finish', 'r1')")
    _poser(base, s3, "2024-02")
    monkeypatch.setenv(DUREE, "90")
    monkeypatch.setenv(RETIRER, "1")
    _lancer(monkeypatch, s3)
    # La page du déroulé dit toujours pourquoi son contenu n'est plus là.
    assert usage.run_content_archived("r1")["months"] == ["2024-02"]
    assert purge_archives.registre(base) == []
    assert archives.reecrire(base, s3, "seau", id_effacement=9, org_id=7, partants=(),
                             depuis_mois="2024-01")["mois_lus"] == 0


def test_l_effacement_d_une_org_lit_une_archive_sans_contenu(base, monkeypatch):
    s3 = FauxS3Versionne()
    _un_jour_ancien(base)
    monkeypatch.setenv(SANS_CONTENU, "1")
    _lancer(monkeypatch, s3)
    assert archives.reecrire(base, s3, "seau", id_effacement=9, org_id=7, partants=(),
                             depuis_mois="2025-01")["lignes_retirees"] == 2
