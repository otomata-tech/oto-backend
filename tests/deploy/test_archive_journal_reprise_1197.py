"""L'archive du journal se reprend sans jamais réécrire une archive, et purge par l'index (#1197).

`deploy/archive_tool_calls.py` exporte au froid puis supprime les jours sortis de la
rétention (les mois avant le 30/11/2026 : les bancs portent sur UN jour, celui du
fixture, qui tient tout entier dans le 1er mars). Deux défauts, corrigés ici et verrouillés par ces bancs (vrai PostgreSQL, DDL
réel, Object Storage factice qui répond comme boto3) :

- **la reprise détruisait l'archive** : un passage interrompu pendant la suppression
  laissait un reste ; le passage suivant RÉÉCRIVAIT l'objet du mois avec ce seul reste et
  l'inscription avec son compte — les lignes déjà supprimées n'étaient plus nulle part.
  Désormais l'objet n'est jamais écrasé, une reprise ne fait que finir la suppression
  après avoir prouvé que chaque ligne restante est dans l'archive, et tout état
  incohérent lève `ArchiveIncoherente` sans rien supprimer ;
- **la suppression ne passait pas à l'échelle** : son prédicat `to_char(date_trunc(...))`
  ne servait aucun index ; elle vise maintenant, par la clé primaire, les seuls `id` relus
  dans l'archive (la preuve, elle, lit le jour par sa plage de `created_at`).
"""
from __future__ import annotations

import gzip
import importlib.util
import io
import pathlib
import re
import csv
from datetime import datetime, timedelta, timezone

import pytest
from botocore.exceptions import ClientError

from oto_mcp.db import _schema

JOUR = "2025-03-01"
CLE = f"journal/tool_calls/{JOUR}.csv.gz"
ORDINAIRES = 30


def _script():
    chemin = pathlib.Path(__file__).resolve().parents[2] / "deploy" / "archive_tool_calls.py"
    spec = importlib.util.spec_from_file_location("archive_tool_calls_1197", chemin)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _ddl_reel() -> list[str]:
    table = re.search(r"^CREATE TABLE IF NOT EXISTS tool_calls \(.*?^\);", _schema._SCHEMA,
                      re.S | re.M).group(0)
    index = re.search(r"CREATE INDEX IF NOT EXISTS idx_tool_calls_created_at [^;]*;",
                      _schema._SCHEMA).group(0)
    registre = re.search(r"^CREATE TABLE IF NOT EXISTS journal_archives \(.*?^\);",
                         _schema._SCHEMA, re.S | re.M).group(0)
    # Chaque passage y laisse sa trace (`test_archive_passages.py`).
    passages = re.search(r"^CREATE TABLE IF NOT EXISTS journal_archive_passages \(.*?^\);",
                         _schema._SCHEMA, re.S | re.M).group(0)
    # Le registre des jours consolidés : l'archive ne purge qu'un jour qui y figure.
    consolides = re.search(r"^CREATE TABLE IF NOT EXISTS journal_jours_consolides \(.*?^\);",
                           _schema._SCHEMA, re.S | re.M).group(0)
    return [table, index, registre, passages, consolides]


class FauxS3:
    """Ce que le script demande à boto3, avec ses erreurs : `ClientError` au code 404."""

    def __init__(self):
        self.objets: dict[str, bytes] = {}
        self.ecritures: list[str] = []
        self.refus_head = False

    def head_object(self, Bucket, Key):
        if self.refus_head:
            raise ClientError({"Error": {"Code": "403", "Message": "Forbidden"}}, "HeadObject")
        if Key not in self.objets:
            raise ClientError({"Error": {"Code": "404", "Message": "Not Found"}}, "HeadObject")
        return {"ContentLength": len(self.objets[Key])}

    def upload_file(self, path, Bucket, Key):
        self.ecritures.append(Key)
        self.objets[Key] = pathlib.Path(path).read_bytes()

    def get_object(self, Bucket, Key):
        if Key not in self.objets:
            raise ClientError({"Error": {"Code": "NoSuchKey", "Message": "absent"}}, "GetObject")
        return {"Body": io.BytesIO(self.objets[Key])}


def _lire(objet: bytes) -> tuple[list[str], list[list[str]]]:
    lignes = list(csv.reader(io.StringIO(gzip.decompress(objet).decode())))
    return lignes[0], lignes[1:]


@pytest.fixture()
def base(pg_module_dsn, monkeypatch):
    psycopg = pytest.importorskip("psycopg")
    from psycopg.rows import dict_row
    with psycopg.connect(pg_module_dsn, row_factory=dict_row, autocommit=True) as c:
        c.execute("DROP TABLE IF EXISTS journal_archive_passages, journal_archives, tool_calls, "
                  "journal_jours_consolides")
        for ddl in _ddl_reel():
            c.execute(ddl)
        debut = datetime(2025, 3, 1, tzinfo=timezone.utc)
        for i in range(ORDINAIRES):
            c.execute("INSERT INTO tool_calls (created_at, sub, tool, args) VALUES (%s, 'u1', "
                      "'fr_search', %s)", (debut + timedelta(minutes=i * 20),
                                           '{"q": "a\\nb", "n": %d}' % i))
        for tool in ("run_start", "run_finish"):
            c.execute("INSERT INTO tool_calls (created_at, sub, tool) VALUES (%s, 'u1', %s)",
                      (debut + timedelta(days=2), tool))
        c.execute("INSERT INTO tool_calls (sub, tool) VALUES ('u1', 'fr_search')")  # aujourd'hui
        c.execute("INSERT INTO journal_jours_consolides (jour, lignes) VALUES (%s, %s)",
                  (JOUR, ORDINAIRES))
        monkeypatch.setenv("DATABASE_URL", pg_module_dsn)
        monkeypatch.setenv("OTO_MCP_S3_BUCKET", "seau")
        yield c


@pytest.fixture()
def s3():
    return FauxS3()


def _lancer(arch, s3, monkeypatch, *options):
    monkeypatch.setattr(arch, "_s3_client", lambda: s3)
    monkeypatch.setattr("sys.argv", ["archive_tool_calls.py", "--pause", "0", *options])
    return arch.main()


def _ordinaires_du_mois(c) -> list[int]:
    return [r["id"] for r in c.execute(
        "SELECT id FROM tool_calls WHERE created_at < '2025-04-01' "
        "AND tool NOT IN ('run_start', 'run_finish') ORDER BY id").fetchall()]


def _registre(c):
    return c.execute("SELECT mois, cle, lignes, archived_at FROM journal_archives").fetchall()


class _Interrompu(Exception):
    pass


def _interrompre_apres_le_premier_lot(arch, monkeypatch):
    """La suppression est tuée après son premier lot (délai du service, crash)."""
    monkeypatch.setattr(arch, "DELETE_BATCH", 7)

    class _Temps:
        @staticmethod
        def sleep(_s):
            raise _Interrompu()

    monkeypatch.setattr(arch, "time", _Temps)


# ── Le cas nominal ne change pas : même objet, même format, même registre ──────────────

def test_nominal_exporte_inscrit_et_purge_le_mois_sans_toucher_aux_faits(base, s3, monkeypatch):
    arch = _script()
    ids = _ordinaires_du_mois(base)
    colonnes = [r["column_name"] for r in base.execute(
        "SELECT column_name FROM information_schema.columns WHERE table_name = 'tool_calls' "
        "ORDER BY ordinal_position").fetchall()]
    monkeypatch.setattr(arch, "DELETE_BATCH", 7)
    assert _lancer(arch, s3, monkeypatch) == 0
    assert s3.ecritures == [CLE]
    entete, lignes = _lire(s3.objets[CLE])
    assert entete == colonnes
    assert sorted(int(l[entete.index("id")]) for l in lignes) == ids
    assert [(r["mois"], r["cle"], r["lignes"]) for r in _registre(base)] == [(JOUR, CLE, ORDINAIRES)]
    assert _ordinaires_du_mois(base) == []
    restes = base.execute("SELECT tool FROM tool_calls ORDER BY id").fetchall()
    assert sorted(r["tool"] for r in restes) == ["fr_search", "run_finish", "run_start"]


def test_un_passage_sans_mois_eligible_ne_fait_rien(base, s3, monkeypatch):
    """Le travail tourne chaque jour : le lendemain d'une purge complète, rien ne bouge."""
    arch = _script()
    assert _lancer(arch, s3, monkeypatch) == 0
    objet, registre = s3.objets[CLE], _registre(base)
    assert _lancer(arch, s3, monkeypatch) == 0
    assert s3.ecritures == [CLE] and s3.objets[CLE] == objet and _registre(base) == registre


# ── La reprise : elle finit la suppression, elle ne réexporte rien ─────────────────────

def test_reprise_apres_interruption_au_milieu_du_delete(base, s3, monkeypatch):
    arch = _script()
    ids = _ordinaires_du_mois(base)
    _interrompre_apres_le_premier_lot(arch, monkeypatch)
    with pytest.raises(_Interrompu):
        _lancer(arch, s3, monkeypatch)
    assert len(_ordinaires_du_mois(base)) == ORDINAIRES - 7
    objet, registre = s3.objets[CLE], _registre(base)

    arch = _script()  # le passage du lendemain
    assert _lancer(arch, s3, monkeypatch) == 0
    assert s3.ecritures == [CLE], "la reprise a réécrit l'archive"
    assert s3.objets[CLE] == objet
    assert _registre(base) == registre  # même compte, même date de première inscription
    assert _ordinaires_du_mois(base) == []
    entete, lignes = _lire(s3.objets[CLE])
    assert sorted(int(l[entete.index("id")]) for l in lignes) == ids  # rien n'est perdu


def test_un_objet_depose_sans_inscription_est_adopte_s_il_porte_exactement_le_mois(
        base, s3, monkeypatch):
    """Passage coupé entre dépôt et inscription, ou `--export-only` : l'objet couvre
    chaque ligne encore en base, au compte près — il est inscrit, pas réécrit."""
    arch = _script()
    assert _lancer(arch, s3, monkeypatch, "--export-only") == 0
    assert _registre(base) == [] and len(_ordinaires_du_mois(base)) == ORDINAIRES
    objet = s3.objets[CLE]
    assert _lancer(arch, s3, monkeypatch) == 0
    assert s3.ecritures == [CLE] and s3.objets[CLE] == objet
    assert [(r["cle"], r["lignes"]) for r in _registre(base)] == [(CLE, ORDINAIRES)]
    assert _ordinaires_du_mois(base) == []


# ── Le cas ordinaire : seule une ligne relue dans l'archive se supprime ────────────────

class S3QuiAgitAuDepot(FauxS3):
    """`au_depot(contenu)` s'exécute au dépôt et rend ce qui est réellement gardé, annoncé à
    la taille déposée : le contrôle de taille, distinct, ne masque pas celui du contenu."""

    def __init__(self, au_depot):
        super().__init__()
        self.au_depot, self.tailles = au_depot, {}

    def upload_file(self, path, Bucket, Key):
        super().upload_file(path, Bucket, Key)
        self.tailles[Key] = len(self.objets[Key])
        self.objets[Key] = self.au_depot(self.objets[Key])

    def head_object(self, Bucket, Key):
        return {**super().head_object(Bucket, Key), "ContentLength": self.tailles.get(Key, 0)}


def _entrer(c) -> int:
    """Une ligne de plus dans le jour, en fin de plage."""
    return c.execute("INSERT INTO tool_calls (created_at, sub, tool) VALUES "
                     "('2025-03-01 23:00+00', 'u1', 'fr_search') RETURNING id").fetchone()["id"]


def _remplacer_un_id(contenu: bytes, neuf: int | None) -> bytes:
    """Le même nombre d'enregistrements, l'un sous un autre `id` (`None` : en double)."""
    entete, lignes = _lire(contenu)
    col = entete.index("id")
    lignes[0][col] = str(neuf) if neuf is not None else lignes[1][col]
    tampon = io.StringIO()
    csv.writer(tampon, lineterminator="\n").writerows([entete, *lignes])
    return gzip.compress(tampon.getvalue().encode())


@pytest.mark.parametrize("neuf", [999_999, None], ids=["autre id", "id en double"])
def test_une_archive_au_bon_compte_sans_toutes_les_lignes_ne_supprime_rien(
        base, monkeypatch, neuf):
    arch = _script()
    ids = _ordinaires_du_mois(base)
    s3 = S3QuiAgitAuDepot(lambda contenu: _remplacer_un_id(contenu, neuf))
    with pytest.raises(arch.ArchiveIncoherente, match="sans inscription|id distincts"):
        _lancer(arch, s3, monkeypatch)
    assert _ordinaires_du_mois(base) == ids and _registre(base) == []


def test_une_ligne_entree_pendant_l_export_n_est_pas_perdue(base, monkeypatch):
    """Entrée après la lecture de la base, avant la preuve : rien n'est supprimé."""
    arch = _script()
    ids = _ordinaires_du_mois(base)
    entrees = []

    def au_depot(contenu):
        entrees.append(_entrer(base))
        return contenu

    with pytest.raises(arch.ArchiveIncoherente, match="1 lignes en base absentes de l'objet"):
        _lancer(arch, S3QuiAgitAuDepot(au_depot), monkeypatch)
    assert _ordinaires_du_mois(base) == sorted(ids + entrees) and _registre(base) == []


@pytest.mark.parametrize("moment", ["inscription", "suppression"])
def test_une_ligne_entree_apres_la_preuve_reste_en_base(base, s3, monkeypatch, moment):
    """Ce que l'archive porte part ; la ligne tardive reste, et le passage le dit. Le
    suivant la refuse de même, sans rien supprimer."""
    arch = _script()
    ids, entrees = _ordinaires_du_mois(base), []
    if moment == "inscription":
        inscrire = arch._record_archive

        def _inscrire(*a):
            inscrire(*a)
            entrees.append(_entrer(base))

        monkeypatch.setattr(arch, "_record_archive", _inscrire)
    else:
        monkeypatch.setattr(arch, "DELETE_BATCH", 7)

        class _Temps:
            @staticmethod
            def sleep(_s):
                if not entrees:
                    entrees.append(_entrer(base))

        monkeypatch.setattr(arch, "time", _Temps)
    with pytest.raises(arch.ArchiveIncoherente, match="pendant la suppression ne sont PAS"):
        _lancer(arch, s3, monkeypatch)
    assert len(entrees) == 1 and _ordinaires_du_mois(base) == entrees
    entete, lignes = _lire(s3.objets[CLE])
    assert sorted(int(l[entete.index("id")]) for l in lignes) == ids
    assert [r["lignes"] for r in _registre(base)] == [ORDINAIRES]
    trace = base.execute("SELECT ok, detail FROM journal_archive_passages").fetchall()
    assert [t["ok"] for t in trace] == [False] and str(entrees[0]) in trace[0]["detail"]

    arch = _script()
    with pytest.raises(arch.ArchiveIncoherente, match="ne sont PAS dans"):
        _lancer(arch, s3, monkeypatch)
    assert _ordinaires_du_mois(base) == entrees


def test_une_ligne_entree_avant_l_export_part_avec_les_autres(base, s3, monkeypatch):
    """Comptée ou non au départ, elle est dans l'archive : c'est ce qui l'autorise."""
    arch = _script()
    ids = _ordinaires_du_mois(base)
    export = arch._export_jour

    def _export(*a):
        ids.append(_entrer(base))
        return export(*a)

    monkeypatch.setattr(arch, "_export_jour", _export)
    assert _lancer(arch, s3, monkeypatch) == 0
    entete, lignes = _lire(s3.objets[CLE])
    assert sorted(int(l[entete.index("id")]) for l in lignes) == ids
    assert _ordinaires_du_mois(base) == []


# ── Les incohérences : une erreur nommée, et rien de supprimé ni d'écrasé ──────────────

def _objet_csv(ids: list[int]) -> bytes:
    tampon = io.StringIO()
    ecrivain = csv.writer(tampon)
    ecrivain.writerow(["id", "created_at", "tool"])
    for i in ids:
        ecrivain.writerow([i, "2025-03-01", "fr_search"])
    return gzip.compress(tampon.getvalue().encode())


def test_un_objet_present_sans_inscription_qui_differe_leve(base, s3, monkeypatch):
    arch = _script()
    etranger = _objet_csv(_ordinaires_du_mois(base)[:5])
    s3.objets[CLE] = etranger
    with pytest.raises(arch.ArchiveIncoherente, match="sans inscription"):
        _lancer(arch, s3, monkeypatch)
    assert s3.ecritures == [] and s3.objets[CLE] == etranger
    assert _registre(base) == [] and len(_ordinaires_du_mois(base)) == ORDINAIRES


def test_un_compte_different_de_l_inscription_leve(base, s3, monkeypatch):
    arch = _script()
    _interrompre_apres_le_premier_lot(arch, monkeypatch)
    with pytest.raises(_Interrompu):
        _lancer(arch, s3, monkeypatch)
    base.execute("UPDATE journal_archives SET lignes = lignes + 1")
    arch = _script()
    with pytest.raises(arch.ArchiveIncoherente, match="le registre en inscrit 31"):
        _lancer(arch, s3, monkeypatch)
    assert s3.ecritures == [CLE] and len(_ordinaires_du_mois(base)) == ORDINAIRES - 7


def test_un_mois_inscrit_dont_l_objet_a_disparu_leve(base, s3, monkeypatch):
    arch = _script()
    _interrompre_apres_le_premier_lot(arch, monkeypatch)
    with pytest.raises(_Interrompu):
        _lancer(arch, s3, monkeypatch)
    del s3.objets[CLE]
    arch = _script()
    with pytest.raises(arch.ArchiveIncoherente, match="ABSENT"):
        _lancer(arch, s3, monkeypatch)
    assert s3.ecritures == [CLE] and CLE not in s3.objets  # pas réexporté
    assert len(_ordinaires_du_mois(base)) == ORDINAIRES - 7


def test_une_ligne_restante_absente_de_l_archive_leve(base, s3, monkeypatch):
    """Une ligne entrée dans le jour après l'export : la supprimer la perdrait."""
    arch = _script()
    _interrompre_apres_le_premier_lot(arch, monkeypatch)
    with pytest.raises(_Interrompu):
        _lancer(arch, s3, monkeypatch)
    base.execute("INSERT INTO tool_calls (created_at, sub, tool) "
                 "VALUES ('2025-03-01 12:00+00', 'u1', 'fr_search')")
    arch = _script()
    with pytest.raises(arch.ArchiveIncoherente, match="ne sont PAS dans"):
        _lancer(arch, s3, monkeypatch)
    assert len(_ordinaires_du_mois(base)) == ORDINAIRES - 7 + 1


def test_l_export_refuse_d_ecraser_un_objet(base, s3):
    arch = _script()
    s3.objets[CLE] = b"existant"
    with pytest.raises(arch.ArchiveIncoherente, match="jamais écrasée"):
        arch._export_jour(base, s3, "seau", JOUR)
    assert s3.objets[CLE] == b"existant" and s3.ecritures == []


def test_un_refus_d_acces_n_est_pas_une_absence(base, s3, monkeypatch):
    """Prendre un 403 pour « absent » ferait réexporter, donc écraser."""
    arch = _script()
    s3.refus_head = True
    with pytest.raises(ClientError):
        _lancer(arch, s3, monkeypatch)
    assert s3.ecritures == [] and len(_ordinaires_du_mois(base)) == ORDINAIRES


# ── La suppression se sert de l'index, sur le même découpage de jours que le compte ────

def test_la_preuve_et_l_export_lisent_par_created_at_le_lot_supprime_par_la_cle(base):
    arch = _script()
    debut, fin = arch._bornes(base, JOUR)
    params = {"facts": list(arch.RUN_FACTS), "debut": debut, "fin": fin, "ids": [1, 2]}
    base.execute("SET enable_seqscan = off")
    try:
        for requete, index in ((f"SELECT * FROM tool_calls WHERE {arch._DU_JOUR}",
                                r"idx_tool_calls_created_at[\s\S]*Index Cond: \(\(created_at >="),
                               (arch._SQL_LOT, r"tool_calls_pkey[\s\S]*Index Cond: \(id = ANY")):
            base.execute("BEGIN")
            plan = "\n".join(r["QUERY PLAN"] for r in base.execute(
                "EXPLAIN (COSTS OFF) " + requete, params).fetchall())
            base.execute("ROLLBACK")
            assert re.search(index, plan), plan
    finally:
        base.execute("RESET enable_seqscan")


def test_la_plage_du_jour_est_le_jour_compte_quel_que_soit_le_fuseau(base):
    """Les bornes viennent de la base, dans le fuseau de la session — comme le
    `date_trunc` qui compte les jours : aux limites, les deux voient les mêmes lignes."""
    arch = _script()
    base.execute("SET TIME ZONE 'Europe/Paris'")
    try:
        for instant in ("2025-03-31 22:30+00", "2025-02-28 23:30+00"):  # 1er à 00:30, Paris
            base.execute("INSERT INTO tool_calls (created_at, sub, tool) VALUES (%s, 'u1', 'x')",
                         (instant,))
        comptes = dict(arch._jours_a_archiver(base, 90))
        for jour, lignes in comptes.items():
            debut, fin = arch._bornes(base, jour)
            dans_la_plage = base.execute(
                f"SELECT count(*) AS n FROM tool_calls WHERE {arch._DU_JOUR}",
                {"facts": list(arch.RUN_FACTS), "debut": debut, "fin": fin}).fetchone()["n"]
            assert dans_la_plage == lignes, jour
        assert comptes["2025-03-01"] == ORDINAIRES + 1 and comptes["2025-04-01"] == 1
    finally:
        base.execute("RESET TIME ZONE")


# ── Les gardes du grain du jour ────────────────────────────────────────────────────────

def test_le_passage_tourne_en_utc_quel_que_soit_le_fuseau_de_la_base(
        base, s3, monkeypatch, pg_module_dsn):
    """Le nom d'un jour et sa plage se calculent dans le fuseau de la session ; les
    lecteurs et les totaux par jour sont en UTC. Une base (ou un DSN) réglée sur un autre
    fuseau ne déplace pas le jour du passage."""
    import psycopg
    from psycopg.conninfo import make_conninfo
    dsn = make_conninfo(pg_module_dsn, options="-c TimeZone=Europe/Paris")
    with psycopg.connect(dsn) as temoin:  # le DSN impose bien un autre fuseau
        assert temoin.execute("SHOW TimeZone").fetchone()[0] == "Europe/Paris"
    monkeypatch.setenv("DATABASE_URL", dsn)
    monkeypatch.setenv("PGTZ", "Pacific/Kiritimati")
    arch = _script()
    vus: list[str] = []
    monkeypatch.setattr(arch, "_passage", lambda conn, bucket, args, faits: vus.append(
        conn.execute("SHOW TimeZone").fetchone()[0]))
    assert _lancer(arch, s3, monkeypatch) == 0
    assert vus == ["UTC"]


def test_un_jour_non_consolide_n_est_ni_exporte_ni_supprime(base, s3, monkeypatch):
    """Ses totaux par jour se calculent depuis ces lignes : supprimé avant d'être
    consolidé, il le serait plus tard à zéro, sans erreur."""
    base.execute("DELETE FROM journal_jours_consolides")
    ids = _ordinaires_du_mois(base)
    arch = _script()
    with pytest.raises(arch.ArchiveIncoherente, match="absent de journal_jours_consolides"):
        _lancer(arch, s3, monkeypatch)
    assert s3.ecritures == [] and _registre(base) == []
    assert _ordinaires_du_mois(base) == ids
    # Consolidé, le même jour part normalement.
    base.execute("INSERT INTO journal_jours_consolides (jour, lignes) VALUES (%s, %s)",
                 (JOUR, ORDINAIRES))
    assert _lancer(_script(), s3, monkeypatch) == 0
    assert s3.ecritures == [CLE] and _ordinaires_du_mois(base) == []


def test_un_mois_inscrit_au_grain_du_mois_avec_des_lignes_restantes_leve(base, s3, monkeypatch):
    """Suppression mensuelle interrompue avant le grain du jour : réexporter ses lignes
    dans des objets de jour les doublerait au froid. À reprendre à la main."""
    base.execute("INSERT INTO journal_archives (mois, cle, lignes) "
                 "VALUES ('2025-03', 'journal/tool_calls/2025-03.csv.gz', 100)")
    ids = _ordinaires_du_mois(base)
    arch = _script()
    with pytest.raises(arch.ArchiveIncoherente,
                       match="mois 2025-03 inscrit au grain du mois.*à reprendre à la main"):
        _lancer(arch, s3, monkeypatch)
    assert s3.ecritures == []
    assert [r["mois"] for r in _registre(base)] == ["2025-03"]
    assert _ordinaires_du_mois(base) == ids
