"""Une archive réécrite sans l'org n'en remplace une autre que sur preuve de CONTENU
(`effacement.archives._prouver`) : au premier passage comme à la reprise, sur un seau avec
ou sans gestion de versions. Preuve impossible : rien n'est retiré.
"""
from __future__ import annotations

import contextlib
import gzip
import pathlib
import re
import textwrap

import pytest

psycopg = pytest.importorskip("psycopg")
from psycopg.rows import dict_row  # noqa: E402

from _seau_versionne import FauxS3Versionne  # noqa: E402
from oto_mcp.effacement import archives  # noqa: E402

ORG, PARTANT, ID = 42, "compte-qui-part", 9
CLE = "journal/tool_calls/2026-08.csv.gz"
NEUVE = "journal/tool_calls/2026-08.effacement-9.csv.gz"

ENTETE = "id,sub,org_id,args\n"
RETIREES = [f'1,a,{ORG},"{{""k"":\r\n1}}"\n', f"4,{PARTANT},,\n"]
GARDEES = ['2,b,8,""\n', "3,b,8,\n", '5,b,8,"été 🌿"\n', '6,b,8,"x\r\ny\nz"\n']
ORIGINE = (ENTETE + RETIREES[0] + "".join(GARDEES[:2]) + RETIREES[1]
           + "".join(GARDEES[2:])).encode()
GARDE = (ENTETE + "".join(GARDEES)).encode()

# Aucune ne change le nombre d'enregistrements.
ALTERATIONS = {
    "une autre valeur": lambda b: b.replace(b"3,b,8,\n", b"3,b,9,\n"),
    "vide au lieu d'absent": lambda b: b.replace(b"3,b,8,\n", b'3,b,8,""\n'),
    "fin de ligne dans un champ": lambda b: b.replace(b"x\r\ny", b"x\ny"),
    "ordre": lambda b: b.replace(b'2,b,8,""\n3,b,8,\n', b'3,b,8,\n2,b,8,""\n'),
    "en-tete": lambda b: b.replace(b",args\n", b",arguments\n"),
    "une ligne de l'org": lambda b: b.replace(b"3,b,8,\n", b"3,b,42,\n"),
    "autre encodage": lambda b: b.replace("été".encode(), "été".encode("latin-1")),
}
alteration = pytest.mark.parametrize("alterer", ALTERATIONS.values(), ids=ALTERATIONS)


class Seau(FauxS3Versionne):
    """`alterer` s'applique au texte d'un dépôt ; `a_la_lecture(cle, version)` s'exécute à
    chaque lecture."""

    alterer = a_la_lecture = None

    def upload_file(self, chemin, Bucket, Key):  # noqa: N803
        with open(chemin, "rb") as f:
            donnees = f.read()
        if self.alterer is not None:
            avant = gzip.decompress(donnees)
            apres = type(self).alterer(avant)
            assert apres != avant
            donnees = gzip.compress(apres)
        self.poser(Key, donnees)

    def get_object(self, Bucket, Key, VersionId=None):  # noqa: N803
        lu = super().get_object(Bucket, Key, VersionId)
        if self.a_la_lecture is not None:
            self.a_la_lecture(Key, VersionId)
        return lu


@pytest.fixture
def conn(live, pg_module_dsn):
    with psycopg.connect(pg_module_dsn, autocommit=True, row_factory=dict_row) as c:
        c.execute("DELETE FROM journal_archives")
        yield c


@pytest.fixture(params=["Enabled", "Suspended", None])
def s3(request, conn):
    class _Seau(Seau):
        pass
    seau = _Seau(request.param)
    seau.poser(CLE, gzip.compress(ORIGINE))
    conn.execute("INSERT INTO journal_archives (mois, cle, lignes) VALUES ('2026-08', %s, 6)",
                 (CLE,))
    return seau


def _jouer(conn, s3, id_effacement=ID) -> dict:
    return archives.reecrire(conn, s3, "seau", id_effacement=id_effacement, org_id=ORG,
                             partants=(PARTANT,), depuis_mois="2026-01")


def _registre(conn) -> tuple[str, int]:
    r = conn.execute("SELECT cle, lignes FROM journal_archives").fetchone()
    return r["cle"], r["lignes"]


def _refuse(conn, s3, motif: str, erreur=archives.ArchiveNonReecrite) -> None:
    """Le passage lève, sans rien retirer ni changer au registre."""
    origine, registre = list(s3.versions[CLE]), _registre(conn)
    with pytest.raises(erreur, match=motif):
        _jouer(conn, s3)
    assert s3.versions[CLE] == origine and _registre(conn) == registre


def _en_reprise(conn, s3) -> None:
    """Un passage arrêté au retrait de l'origine : le registre porte déjà la neuve."""
    s3.refus["DeleteObjectVersion" if s3.statut else "DeleteObject"] = 1
    with pytest.raises(Exception, match="AccessDenied"):
        _jouer(conn, s3)
    assert _registre(conn) == (NEUVE, 4) and CLE in s3.versions


def _remplacer(s3, cle: str, donnees: bytes) -> None:
    s3.versions[cle][-1] = (s3.versions[cle][-1][0], donnees)


def test_le_contenu_garde_est_celui_de_l_origine(conn, s3):
    assert _jouer(conn, s3)["lignes_retirees"] == 2
    assert sorted(s3.versions) == [NEUVE] and _registre(conn) == (NEUVE, 4)
    assert gzip.decompress(s3.versions[NEUVE][-1][1]) == GARDE


@alteration
def test_un_depot_au_bon_compte_mais_different_ne_remplace_rien(conn, s3, alterer):
    type(s3).alterer = staticmethod(alterer)
    _refuse(conn, s3, "rien n'est retiré")


@alteration
def test_un_objet_deja_depose_ne_s_adopte_que_sur_preuve(conn, s3, alterer):
    s3.poser(NEUVE, gzip.compress(alterer(GARDE)))
    _refuse(conn, s3, "rien n'est retiré")


def test_un_objet_deja_depose_et_juste_s_adopte(conn, s3):
    s3.poser(NEUVE, gzip.compress(GARDE, 1))       # compressé autrement : même contenu
    _jouer(conn, s3)
    assert sorted(s3.versions) == [NEUVE] and len(s3.versions[NEUVE]) == 1


@alteration
def test_la_reprise_refait_la_preuve(conn, s3, alterer):
    _en_reprise(conn, s3)
    juste = s3.versions[NEUVE][-1][1]
    _remplacer(s3, NEUVE, gzip.compress(alterer(GARDE)))
    _refuse(conn, s3, "rien n'est retiré")
    _remplacer(s3, NEUVE, juste)
    _jouer(conn, s3)
    assert sorted(s3.versions) == [NEUVE]


@pytest.mark.parametrize("cle, donnees, motif", [
    (NEUVE, None, "illisible"),
    (NEUVE, gzip.compress(GARDE)[:-12], "illisible"),
    (CLE, gzip.compress(ORIGINE)[:-12], "illisible"),
    (CLE, b"pas du gzip", "illisible"),
    (CLE, gzip.compress(ORIGINE.replace(b"3,b,8,", b"3,b,9,")), "ne porte pas exactement"),
], ids=["neuve absente", "neuve tronquee", "origine tronquee", "origine pas compressee",
        "origine differente"])
def test_une_reprise_sans_preuve_possible_ne_retire_rien(conn, s3, cle, donnees, motif):
    _en_reprise(conn, s3)
    if donnees is None:
        del s3.versions[cle]
    else:
        _remplacer(s3, cle, donnees)
    _refuse(conn, s3, motif)


def test_une_reprise_dont_le_registre_a_un_autre_compte_ne_retire_rien(conn, s3):
    _en_reprise(conn, s3)
    conn.execute("UPDATE journal_archives SET lignes = 5")
    _refuse(conn, s3, "n'inscrit pas les 4 lignes")


def test_une_connexion_perdue_ne_retire_rien(conn, s3):
    """Le verrou de l'archivage vit avec la connexion : sans elle, plus de retrait."""
    _en_reprise(conn, s3)
    origine = list(s3.versions[CLE])
    s3.a_la_lecture = lambda *_: conn.close()
    with pytest.raises(psycopg.OperationalError):
        _jouer(conn, s3)
    assert s3.versions[CLE] == origine


def test_une_archive_reecrite_depuis_par_un_autre_ne_prouve_plus_l_origine(conn, s3):
    _en_reprise(conn, s3)
    suivante = archives.cle_neuve(NEUVE, 11)
    s3.versions[suivante] = s3.versions.pop(NEUVE)
    conn.execute("UPDATE journal_archives SET cle = %s", (suivante,))
    _refuse(conn, s3, "réécrite depuis par un autre")


# ── plusieurs versions de l'origine ──────────────────────────────────────────────────

@pytest.fixture
def versionne(conn):
    seau = Seau("Enabled")
    seau.poser(CLE, gzip.compress(ORIGINE))
    conn.execute("INSERT INTO journal_archives (mois, cle, lignes) VALUES ('2026-08', %s, 6)",
                 (CLE,))
    return seau


def _ancienne_differente(s3) -> None:
    autre = gzip.compress(ORIGINE.replace(b"3,b,8,", b"3,b,9,"))
    s3.versions[CLE].insert(0, ("v99", autre))


def test_chaque_version_est_comparee_avant_d_en_retirer_une(conn, versionne):
    _ancienne_differente(versionne)
    with pytest.raises(archives.ArchiveNonReecrite, match="version v99"):
        _jouer(conn, versionne)
    assert len(versionne.versions[CLE]) == 2 and _registre(conn) == (CLE, 6)


def test_la_reprise_compare_aussi_chaque_version(conn, versionne):
    _en_reprise(conn, versionne)
    _ancienne_differente(versionne)
    _refuse(conn, versionne, "version v99")


def test_une_version_apparue_apres_la_preuve_n_est_pas_retiree(conn, versionne):
    _en_reprise(conn, versionne)

    def ajouter(cle, _version):
        if cle == CLE and len(versionne.versions[CLE]) == 1:
            versionne.poser(CLE, gzip.compress(b"autre"))

    versionne.a_la_lecture = ajouter
    with pytest.raises(archives.ArchiveNonReecrite, match="ont changé depuis la preuve"):
        _jouer(conn, versionne)
    assert len(versionne.versions[CLE]) == 2


# ── la marche à suivre manuelle ──────────────────────────────────────────────────────

def _geste_de_la_doc() -> str:
    """Le bloc de `docs/effacement-d-org.md` qui prouve puis retire, rempli pour `CLE`."""
    doc = (pathlib.Path(__file__).resolve().parents[2] / "docs" / "effacement-d-org.md"
           ).read_text(encoding="utf-8")
    bloc, = [b for b in re.findall(r"```python\n(.*?)```", doc, re.S) if "_prouver" in b]
    for trou, valeur in {"<mois>": "2026-08", "<clé>": CLE, "<id>": str(ID),
                         "<org>": str(ORG)}.items():
        assert trou in bloc
        bloc = bloc.replace(trou, valeur)
    return textwrap.dedent(bloc)


@pytest.fixture
def geste(conn, s3, pg_module_dsn, monkeypatch):
    @contextlib.contextmanager
    def connexion(**_):
        with psycopg.connect(pg_module_dsn, autocommit=True, row_factory=dict_row) as c:
            yield c

    monkeypatch.setattr("oto_mcp.db._conn._connect_autocommit", connexion)
    monkeypatch.setattr("oto_mcp.media_store.client_et_seau", lambda: (s3, "seau"))
    return lambda: exec(compile(_geste_de_la_doc(), "doc", "exec"), {})


def _laissee(conn, s3, neuve: bytes, sans_partant: bool = True) -> None:
    """Un effacement terminé qui a laissé son origine."""
    if sans_partant:
        _remplacer(s3, CLE, gzip.compress(ORIGINE.replace(RETIREES[1].encode(), b"")))
    s3.poser(NEUVE, gzip.compress(neuve))
    conn.execute("UPDATE journal_archives SET cle = %s, lignes = 4", (NEUVE,))


def test_le_geste_manuel_retire_une_origine_prouvee(conn, s3, geste):
    _laissee(conn, s3, GARDE)
    geste()
    assert sorted(s3.versions) == [NEUVE] and _registre(conn) == (NEUVE, 4)


@alteration
def test_le_geste_manuel_ne_se_contente_pas_du_nombre_de_lignes(conn, s3, geste, alterer):
    _laissee(conn, s3, alterer(GARDE))
    origine = list(s3.versions[CLE])
    with pytest.raises(archives.ArchiveNonReecrite, match="rien n'est retiré"):
        geste()
    assert s3.versions[CLE] == origine


def test_le_geste_manuel_refuse_ce_qu_il_ne_sait_pas_comparer(conn, s3, geste):
    """Un compte parti a laissé des lignes sans org, puis un autre effacement a réécrit le
    mois, puis l'archivage tourne : aucun des trois ne retire l'origine."""
    _laissee(conn, s3, GARDE, sans_partant=False)
    with pytest.raises(archives.ArchiveNonReecrite, match="rien n'est retiré"):
        geste()
    conn.execute("UPDATE journal_archives SET cle = %s", (archives.cle_neuve(NEUVE, 11),))
    with pytest.raises(AssertionError, match="réécrite depuis"):
        geste()
    conn.execute("SELECT pg_advisory_lock(%s)", (archives.LOCK_KEY,))
    try:
        with pytest.raises(AssertionError, match="l'archivage tourne"):
            geste()
    finally:
        conn.execute("SELECT pg_advisory_unlock(%s)", (archives.LOCK_KEY,))
    assert CLE in s3.versions
