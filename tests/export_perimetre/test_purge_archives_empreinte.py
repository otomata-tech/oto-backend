"""La réécriture d'une archive compare le CONTENU gardé, pas seulement son nombre de lignes
(`purge_archives.Releve.empreinte`) : à la réécriture, aux deux reprises, et jusqu'au
constat du passage. Le stockage est factice et suit la gestion de versions de S3.
"""
from __future__ import annotations

import fcntl
import gzip
import hashlib
import importlib.util
import json
import os
import pathlib
import types
import unicodedata

import pytest

psycopg = pytest.importorskip("psycopg")
from psycopg.rows import dict_row  # noqa: E402

from oto_mcp.export_perimetre import purge_archives  # noqa: E402
from oto_mcp.export_perimetre.purge_archives import ArchiveDiscordante  # noqa: E402
from _seau_versionne import FauxS3Versionne  # noqa: E402

MOIS, MOIS_2 = "2003-01", "2003-02"
SEAU, ORG = "seau", 970001
TENANT = purge_archives.Tenant(("org_id",), lambda e: e["org_id"] == str(ORG))

ENTETE = "id,sub,effective_sub,org_id,args\n"
PART = [f'1,a,,{ORG},"{{""k"":\r\n1}}"\n', f"4,a,,{ORG},\n"]
# Les pièges d'un CSV de `COPY` : NULL à côté de la chaîne vide, accents et emoji, retours
# à la ligne des trois formes dans un champ, séparateur de ligne Unicode, guillemets doublés.
AUTRES = ['2,b,,8,""\n', "3,b,,8,\n", '5,b,,8,"été 🌿"\n', '6,b,,8,"x\r\ny\nz\rt"\n',
          '7,b,,8,"p\u2028q ""r"""\n']
ORIGINE = (ENTETE + PART[0] + "".join(AUTRES[:2]) + PART[1] + "".join(AUTRES[2:])).encode()
GARDE = (ENTETE + "".join(AUTRES)).encode()
EMPREINTE = hashlib.sha256(GARDE).hexdigest()

# Aucune ne change le nombre d'enregistrements.
ALTERATIONS = {
    "une ligne d'un autre espace": lambda b: b.replace(b"3,b,,8,\n", b"3,b,,9,\n"),
    "vide au lieu d'absent": lambda b: b.replace(b"3,b,,8,\n", b'3,b,,8,""\n'),
    "fin de ligne dans un champ": lambda b: b.replace(b"x\r\ny", b"x\ny"),
    "fins de ligne d'enregistrement": lambda b: b.replace(b'8,""\n', b'8,""\r\n'),
    "accent recompose": lambda b: b.replace(
        "été".encode(), unicodedata.normalize("NFD", "été").encode()),
    "autre encodage": lambda b: b.replace("été".encode(), "été".encode("latin-1")),
    "ordre": lambda b: b.replace(b'2,b,,8,""\n3,b,,8,\n', b'3,b,,8,\n2,b,,8,""\n'),
    "en-tete": lambda b: b.replace(b",args\n", b",arguments\n"),
}
alteration = pytest.mark.parametrize("alterer", ALTERATIONS.values(), ids=ALTERATIONS)


def _cle(mois: str) -> str:
    return f"journal/tool_calls/{mois}.csv.gz"


CLE = _cle(MOIS)


class Seau(FauxS3Versionne):
    """Altère un dépôt (`alterer`, sur le texte décompressé) ; note les suppressions ;
    `panne_a_la_suppression` : la clé dont la prochaine suppression tombe en panne."""

    def __init__(self, statut="Enabled"):
        super().__init__(statut)
        self.alterer = None
        self.supprimees: list[tuple[str, str | None]] = []
        self.panne_a_la_suppression: str | None = None

    def put_object(self, Bucket, Key, Body):  # noqa: N803
        lu = Body.read()
        if self.alterer is not None:
            avant = gzip.decompress(lu)
            apres = self.alterer(avant)
            assert apres != avant
            lu = gzip.compress(apres)
        return super().put_object(Bucket, Key, lu)

    def delete_object(self, Bucket, Key, VersionId=None):  # noqa: N803
        if self.panne_a_la_suppression == Key:
            self.panne_a_la_suppression = None
            raise RuntimeError("panne avant la suppression")
        self.supprimees.append((Key, VersionId))
        super().delete_object(Bucket, Key, VersionId)


@pytest.fixture
def conn(dsn_role_applicatif):
    with psycopg.connect(dsn_role_applicatif, autocommit=True, row_factory=dict_row) as c:
        c.execute("DELETE FROM journal_archives")
        yield c
        if not c.closed:
            c.execute("DELETE FROM journal_archives")


@pytest.fixture(params=["Enabled", "Suspended"])
def s3(request):
    return Seau(request.param)


def _poser(conn, s3, mois: str = MOIS) -> str:
    statut, s3.statut = s3.statut, "Enabled"
    vid = s3.poser(_cle(mois), gzip.compress(ORIGINE))
    s3.statut = statut
    conn.execute("INSERT INTO journal_archives (mois, cle, lignes) VALUES (%s, %s, 7)",
                 (mois, _cle(mois)))
    return vid


def _lignes(conn, mois: str = MOIS) -> int:
    return conn.execute("SELECT lignes FROM journal_archives WHERE mois = %s",
                        (mois,)).fetchone()["lignes"]


def _jouer(conn, s3, dossier, noter=None) -> dict:
    mois = purge_archives.compter(conn, s3, SEAU, TENANT, str(dossier))
    purge_archives.extraire(s3, SEAU, TENANT, [m for m in mois if m.tenant], str(dossier))
    return purge_archives.reecrire(conn, s3, SEAU, TENANT, mois, str(dossier),
                                   *([noter] if noter else []))


def _ids(s3, cle: str = CLE) -> list[str]:
    return [v for v, _ in s3.versions[cle]]


# ── la réécriture ────────────────────────────────────────────────────────────────────

@alteration
def test_un_contenu_garde_different_ne_remplace_pas_l_archive(conn, s3, tmp_path, alterer):
    ancienne = _poser(conn, s3)
    avant = list(s3.versions[CLE])
    s3.alterer = alterer
    with pytest.raises(ArchiveDiscordante, match="redevient courante"):
        _jouer(conn, s3, tmp_path)
    assert s3.versions[CLE] == avant and _lignes(conn) == 7
    assert (CLE, ancienne) not in s3.supprimees


def test_la_preuve_est_notee_avant_la_suppression_et_se_refait_a_la_main(conn, s3, tmp_path):
    ancienne = _poser(conn, s3)
    vu = []
    fait = _jouer(conn, s3, tmp_path,
                  lambda mois, f: vu.append((mois, dict(f), _ids(s3), _lignes(conn))))
    ((mois, note, versions, lignes),) = vu
    assert (mois, note, lignes) == (MOIS, fait[MOIS], 5)
    assert versions == [ancienne, note["version_nouvelle"]]           # rien de supprimé
    assert note["empreinte"] == EMPREINTE
    assert _ids(s3) == [note["version_nouvelle"]]
    # `gunzip | sha256sum` de l'archive en place rend l'empreinte.
    assert hashlib.sha256(gzip.decompress(s3.versions[CLE][0][1])).hexdigest() == EMPREINTE


def test_une_connexion_perdue_ne_supprime_rien(conn, s3, tmp_path):
    """Le verrou de l'archivage vit avec la connexion : sans elle, plus de suppression."""
    ancienne = _poser(conn, s3)
    with pytest.raises(psycopg.OperationalError):
        _jouer(conn, s3, tmp_path, lambda *_: conn.close())
    assert ancienne in _ids(s3) and s3.supprimees == []


# ── les deux reprises ────────────────────────────────────────────────────────────────

def _en_reprise(conn, s3, dossier, reprise: str) -> tuple[str, str]:
    """(ancienne, nouvelle) d'un passage arrêté après le dépôt (`registre`) ou après
    l'inscription (`versions`)."""
    ancienne = _poser(conn, s3)
    if reprise == "registre":
        s3.panne_apres_depot = True
    else:
        s3.panne_a_la_suppression = CLE
    with pytest.raises(RuntimeError, match="panne"):
        _jouer(conn, s3, dossier)
    assert _lignes(conn) == (7 if reprise == "registre" else 5)
    assert len(s3.versions[CLE]) == 2 and s3.supprimees == []
    return ancienne, s3.versions[CLE][-1][0]


def _remplacer(s3, rang: int, donnees: bytes) -> None:
    s3.versions[CLE][rang] = (s3.versions[CLE][rang][0], donnees)


REPRISES = pytest.mark.parametrize("reprise", ["registre", "versions"])


def _refuse_sans_rien_toucher(conn, s3, dossier, motif: str) -> None:
    avant, lignes = list(s3.versions[CLE]), _lignes(conn)
    with pytest.raises(ArchiveDiscordante, match=motif):
        _jouer(conn, s3, dossier)
    assert s3.versions[CLE] == avant and _lignes(conn) == lignes and s3.supprimees == []


@REPRISES
def test_une_reprise_refait_la_preuve_puis_finit(conn, s3, tmp_path, reprise):
    ancienne, nouvelle = _en_reprise(conn, s3, tmp_path, reprise)
    # Compressée autrement, en deux membres : le contenu est le même.
    _remplacer(s3, -1, gzip.compress(GARDE[:40], 1) + gzip.compress(GARDE[40:], 9))
    assert _jouer(conn, s3, tmp_path) == {MOIS: {
        "retirees": 2, "reste": 5, "empreinte": EMPREINTE, "version_nouvelle": nouvelle,
        "versions_supprimees": [ancienne], "reprise": reprise}}
    assert _ids(s3) == [nouvelle] and _lignes(conn) == 5


@REPRISES
@alteration
def test_une_reprise_compare_le_contenu_garde(conn, s3, tmp_path, reprise, alterer):
    _en_reprise(conn, s3, tmp_path, reprise)
    if alterer is ALTERATIONS["autre encodage"]:
        # Illisible dès le compte ; ici, c'est l'ancienne version qui ne se relit pas.
        _remplacer(s3, 0, gzip.compress(alterer(ORIGINE)))
        motif = "illisible"
    else:
        _remplacer(s3, -1, gzip.compress(alterer(GARDE)))
        motif = "ne gardent pas le même contenu"
    _refuse_sans_rien_toucher(conn, s3, tmp_path, motif)


@REPRISES
@pytest.mark.parametrize("ancienne, motif", [
    (gzip.compress(ORIGINE)[:-12], "illisible"),
    (b"pas du gzip", "illisible"),
    (gzip.compress(GARDE), "ne gardent pas le même contenu"),      # pas les lignes extraites
], ids=["tronquee", "pas compressee", "sans la part extraite"])
def test_une_reprise_sans_ancienne_comparable_ne_supprime_rien(conn, s3, tmp_path, reprise,
                                                               ancienne, motif):
    _en_reprise(conn, s3, tmp_path, reprise)
    _remplacer(s3, 0, ancienne)
    _refuse_sans_rien_toucher(conn, s3, tmp_path, motif)


def test_une_reprise_sans_version_ancienne_laisse_le_registre(conn, s3, tmp_path):
    _en_reprise(conn, s3, tmp_path, "registre")
    del s3.versions[CLE][0]
    _refuse_sans_rien_toucher(conn, s3, tmp_path, "aucune version ancienne")


@REPRISES
def test_une_reprise_prouve_chaque_version_avant_d_en_supprimer_une(conn, s3, tmp_path,
                                                                    reprise):
    _en_reprise(conn, s3, tmp_path, reprise)
    autre = ALTERATIONS["une ligne d'un autre espace"](ORIGINE)
    s3.versions[CLE].insert(1, ("v99", gzip.compress(autre)))
    _refuse_sans_rien_toucher(conn, s3, tmp_path, "version ancienne v99")


# ── le passage ───────────────────────────────────────────────────────────────────────

@pytest.fixture
def passage(conn, dsn_role_applicatif, tmp_path, monkeypatch):
    """Un passage dont la base et le journal sont faits : (jouer, s3, dossier)."""
    chemin = pathlib.Path(__file__).resolve().parents[2] / "scripts" / "purger_tenant.py"
    spec = importlib.util.spec_from_file_location("purger_tenant_empreinte", chemin)
    script = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(script)
    s3, dossier = Seau(), tmp_path / "passage"
    dossier.mkdir()
    monkeypatch.setattr(script, "_archivage", lambda: types.SimpleNamespace(
        LOCK_KEY=0x07C11, _s3_client=lambda: s3, _env=lambda nom: SEAU))
    monkeypatch.setenv("DATABASE_URL", dsn_role_applicatif)
    base = {"total": 0, "dont_appels_de_support": 0}
    (dossier / "etat.json").write_text(json.dumps({
        "tenant": "fictif", "prefixes": [], "cles": [], "cles_d_autrui": [],
        "cles_hors_prefixe": 0, "hors_base": {}, "avant": {"base": base},
        "perimetre": {"orgs_declarees": [ORG], "orgs": [ORG], "groupes": [], "subs": [],
                      "id_tenant": 970001, "tenant_slug": "fictif",
                      "tenant_primaire_source": False, "prefixes_tiers": []},
        "fait": {"base": {"supprime": 0}, "journal": {"supprime": 0}}}))
    return (lambda: script.main(["tout", "--tenant", "fictif", "--dossier", str(dossier),
                                 "--appliquer"])), s3, dossier


def test_un_passage_arrete_entre_deux_mois_garde_toutes_les_empreintes(conn, passage, capsys):
    jouer, s3, dossier = passage
    anciennes = {m: _poser(conn, s3, m) for m in (MOIS, MOIS_2)}
    s3.panne_a_la_suppression = _cle(MOIS_2)
    with pytest.raises(RuntimeError, match="panne"):
        jouer()                                    # le premier mois est entièrement fini
    assert (_cle(MOIS), anciennes[MOIS]) in s3.supprimees
    assert jouer() == 0
    constat = json.loads((dossier / "constat.json").read_text())
    archives = constat["elements"]["archives"]
    assert constat["complet"] and archives["avant"] == {MOIS: 2, MOIS_2: 2}
    assert {m: (f["retirees"], f["empreinte"]) for m, f in archives["fait"].items()} == {
        MOIS: (2, EMPREINTE), MOIS_2: (2, EMPREINTE)}
    assert capsys.readouterr().out.count(f"empreinte {EMPREINTE}") == 2


def test_deux_passages_sur_un_dossier_le_second_refuse_sans_rien_ecrire(conn, passage):
    jouer, s3, dossier = passage
    _poser(conn, s3)
    avant, etat = list(s3.versions[CLE]), (dossier / "etat.json").read_bytes()
    fd = os.open(dossier, os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        assert jouer() == 2
    finally:
        os.close(fd)
    assert (dossier / "etat.json").read_bytes() == etat and s3.versions[CLE] == avant
    assert jouer() == 0                            # libéré avec le premier


def test_le_verrou_de_l_archivage_pris_ailleurs_arrete_le_passage(conn, passage):
    jouer, s3, _ = passage
    _poser(conn, s3)
    avant = list(s3.versions[CLE])
    conn.execute("SELECT pg_advisory_lock(%s)", (0x07C11,))
    try:
        assert jouer() == 2
    finally:
        conn.execute("SELECT pg_advisory_unlock(%s)", (0x07C11,))
    assert s3.versions[CLE] == avant and _lignes(conn) == 7


def test_un_objet_hors_registre_arrete_le_passage_avant_les_archives(conn, passage, capsys):
    """Il peut porter des lignes de l'espace, et ne serait ni compté ni réécrit."""
    jouer, s3, dossier = passage
    _poser(conn, s3)
    oublie = "journal/tool_calls/2026-01-02.csv.gz"
    s3.poser(oublie, gzip.compress(ORIGINE))
    avant = {k: list(v) for k, v in s3.versions.items()}
    assert jouer() == 2
    erreur = capsys.readouterr().err
    assert "ObjetsHorsRegistre : 1 objet(s)" in erreur and oublie in erreur
    assert s3.versions == avant
    assert "archives" not in json.loads((dossier / "etat.json").read_text())["fait"]
    del s3.versions[oublie]
    assert jouer() == 0
