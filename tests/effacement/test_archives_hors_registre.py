"""Aucun effacement ne se dit fait tant que le préfixe des archives porte un objet que le
registre `journal_archives` ne cite pas (`effacement.archives.refuser_hors_registre`)."""
from __future__ import annotations

import gzip

import pytest

psycopg = pytest.importorskip("psycopg")
from psycopg.rows import dict_row  # noqa: E402

from _seau_versionne import FauxS3Versionne  # noqa: E402
from oto_mcp.effacement import archives  # noqa: E402

PREFIXE = "journal/tool_calls/"
CLE = f"{PREFIXE}2026-08.csv.gz"
PAR_5, PAR_9 = (f"{PREFIXE}2026-08.effacement-{n}.csv.gz" for n in (5, 9))
ORPHELIN = f"{PREFIXE}2026-07-14.csv.gz"
SECRET = "contenu-qui-ne-se-cite-pas"
TROIS = gzip.compress(f"id,sub,org_id,args\n1,a,42,{SECRET}\n2,b,77,{SECRET}\n3,c,8,\n".encode())


class Seau(FauxS3Versionne):
    """`apres_depot(cle)` s'exécute à la fin de chaque dépôt."""

    apres_depot = None

    def upload_file(self, chemin, Bucket, Key):  # noqa: N803
        super().upload_file(chemin, Bucket, Key)
        if self.apres_depot is not None:
            self.apres_depot(Key)

    @property
    def objets(self) -> list[str]:
        return sorted(self.versions)


@pytest.fixture
def conn(live, pg_module_dsn):
    with psycopg.connect(pg_module_dsn, autocommit=True, row_factory=dict_row) as c:
        c.execute("DELETE FROM journal_archives")
        yield c


@pytest.fixture(params=["Enabled", "Suspended", None])
def s3(request, conn):
    seau = Seau(request.param)
    seau.poser(CLE, TROIS)
    conn.execute("INSERT INTO journal_archives (mois, cle, lignes) VALUES ('2026-08', %s, 3)",
                 (CLE,))
    return seau


def _effacer(conn, s3, id_effacement: int, org_id: int) -> dict:
    return archives.reecrire(conn, s3, "seau", id_effacement=id_effacement, org_id=org_id,
                             partants=(), depuis_mois="2026-08")


def _registre(conn) -> str:
    return conn.execute("SELECT cle FROM journal_archives WHERE mois = '2026-08'"
                        ).fetchone()["cle"]


def _couper_au_depot(conn, s3) -> None:
    """L'effacement 5 (org 42) s'arrête entre le dépôt de sa neuve et le registre."""
    def panne(_cle):
        raise RuntimeError("panne après le dépôt")

    s3.apres_depot = panne
    with pytest.raises(RuntimeError, match="panne après le dépôt"):
        _effacer(conn, s3, 5, 42)
    s3.apres_depot = None
    assert s3.objets == [CLE, PAR_5] and _registre(conn) == CLE


def _refuse(conn, s3, *cles: str, id_effacement: int = 9) -> str:
    """L'effacement lève en nommant `cles`, sans rien réécrire ni retirer."""
    avant, registre = {k: list(v) for k, v in s3.versions.items()}, _registre(conn)
    with pytest.raises(archives.ObjetsHorsRegistre) as e:
        _effacer(conn, s3, id_effacement, 77)
    assert s3.versions == avant and _registre(conn) == registre
    message = str(e.value)
    assert f"{len(cles)} objet(s)" in message and all(c in message for c in cles)
    assert SECRET not in message
    return message


def test_un_depot_coupe_arrete_l_effacement_suivant_puis_s_adopte(conn, s3):
    _couper_au_depot(conn, s3)
    message = _refuse(conn, s3, PAR_5)
    assert "déposé et jamais inscrit par l'effacement 5" in message
    assert _effacer(conn, s3, 5, 42)["lignes_retirees"] == 1        # le premier finit
    assert s3.objets == [PAR_5]
    assert _effacer(conn, s3, 9, 77)["lignes_retirees"] == 1        # puis le second
    assert s3.objets == [archives.cle_neuve(PAR_5, 9)]


def test_une_neuve_dont_le_mois_a_ete_reecrit_depuis_n_est_pas_dite_faite(conn, s3):
    """L'état qu'un second effacement laissait avant ce relevé : ni l'un ni l'autre ne se dit
    fait, y compris celui qui l'a déposée."""
    s3.versions[PAR_9] = s3.versions.pop(CLE)
    conn.execute("UPDATE journal_archives SET cle = %s", (PAR_9,))
    s3.poser(PAR_5, TROIS)
    _refuse(conn, s3, PAR_5)
    _refuse(conn, s3, PAR_5, id_effacement=5)


def test_un_objet_jamais_inscrit_arrete_avant_de_reecrire(conn, s3):
    s3.poser(ORPHELIN, TROIS)
    s3.poser(f"{PREFIXE}autre-chose", b"")
    assert "(jamais inscrit)" in _refuse(conn, s3, ORPHELIN, f"{PREFIXE}autre-chose")


def test_un_objet_apparu_pendant_le_passage_empeche_de_se_dire_fait(conn, s3):
    s3.apres_depot = lambda _cle: s3.poser(ORPHELIN, TROIS)
    with pytest.raises(archives.ObjetsHorsRegistre, match="2026-07-14"):
        _effacer(conn, s3, 9, 77)
    assert s3.objets == [ORPHELIN, PAR_9] and _registre(conn) == PAR_9


def test_un_mois_echu_ne_couvre_pas_l_objet_qui_reste(conn, s3):
    s3.poser(ORPHELIN, TROIS)
    conn.execute("INSERT INTO journal_archives (mois, cle, lignes) VALUES ('2026-07-14', '', 0)")
    _refuse(conn, s3, ORPHELIN)


def test_toutes_les_pages_sont_lues(conn, s3):
    s3.par_page = 1
    derniers = [f"{PREFIXE}2026-09-0{n}.csv.gz" for n in (1, 2)]
    for cle in derniers:
        s3.poser(cle, TROIS)
    _refuse(conn, s3, *derniers)


# ── ce qui ne compte pas ─────────────────────────────────────────────────────────────

def test_ce_qui_n_est_pas_une_archive_oubliee_ne_bloque_pas(conn, s3):
    """Un mois plus ancien que l'org, inscrit ; le témoin vide d'une sonde refusée ; un
    voisin du préfixe."""
    ancien = f"{PREFIXE}2025-01.csv.gz"
    conn.execute("INSERT INTO journal_archives (mois, cle, lignes) VALUES ('2025-01', %s, 3)",
                 (ancien,))
    reste = [ancien, f"{PREFIXE}sonde-effacement-5", "journal/tool_calls-bis/x.csv.gz"]
    for cle in reste:
        s3.poser(cle, b"")
    assert _effacer(conn, s3, 9, 77)["mois_reecrits"] == 1
    assert s3.objets == sorted([*reste, PAR_9])


@pytest.mark.parametrize("statut", ["Enabled", "Suspended"])
def test_une_version_sous_un_marqueur_compte_un_marqueur_seul_non(conn, statut):
    s3 = Seau("Enabled")
    s3.poser(ORPHELIN, None)
    s3.statut = statut
    assert _effacer(conn, s3, 9, 77)["mois_lus"] == 0
    s3.poser(ORPHELIN, TROIS)
    s3.statut = "Enabled"
    s3.poser(ORPHELIN, None)
    with pytest.raises(archives.ObjetsHorsRegistre, match="2026-07-14"):
        _effacer(conn, s3, 9, 77)


def test_un_depot_de_l_archivage_en_cours_n_est_pas_releve(conn, s3, pg_module_dsn):
    """L'archivage tient son verrou du dépôt à l'inscription : l'effacement est remis, sans
    relever ce qui n'est pas encore inscrit. Une fois inscrit, il passe."""
    s3.poser(ORPHELIN, TROIS)
    with psycopg.connect(pg_module_dsn, autocommit=True) as archivage:
        archivage.execute("SELECT pg_advisory_lock(%s)", (archives.LOCK_KEY,))
        with pytest.raises(archives.ArchiveNonReecrite, match="l'archivage du journal tourne"):
            _effacer(conn, s3, 9, 77)
        archivage.execute("INSERT INTO journal_archives (mois, cle, lignes) "
                          "VALUES ('2026-07-14', %s, 3)", (ORPHELIN,))
        archivage.execute("SELECT pg_advisory_unlock(%s)", (archives.LOCK_KEY,))
    assert _effacer(conn, s3, 9, 77)["mois_reecrits"] == 1


def test_un_listage_refuse_n_est_pas_un_seau_en_ordre(conn, s3):
    s3.refus["ListBucketVersions" if s3.statut else "ListBucket"] = 1
    with pytest.raises(Exception, match="AccessDenied"):
        _effacer(conn, s3, 9, 77)
    assert s3.objets == [CLE] and _registre(conn) == CLE


# ── le même relevé, au départ de l'effacement ────────────────────────────────────────

def _depart(conn, s3, id_effacement: int = 9) -> dict:
    return archives.verifier_au_depart(conn, s3, "seau", id_effacement)


def _verrou_libre(dsn) -> bool:
    with psycopg.connect(dsn, autocommit=True) as c:
        libre = c.execute("SELECT pg_try_advisory_lock(%s)", (archives.LOCK_KEY,)).fetchone()[0]
        # Rendu ici : à la fermeture, le serveur ne le rend qu'un peu plus tard.
        if libre:
            c.execute("SELECT pg_advisory_unlock(%s)", (archives.LOCK_KEY,))
        return libre


def test_au_depart_un_objet_hors_registre_arrete_et_rend_le_verrou(conn, s3, pg_module_dsn):
    assert _depart(conn, s3)["hors_registre"] == 0
    s3.poser(ORPHELIN, TROIS)
    avant = {k: list(v) for k, v in s3.versions.items()}
    with pytest.raises(archives.ObjetsHorsRegistre, match="2026-07-14.*jamais inscrit"):
        _depart(conn, s3)
    assert s3.versions == avant
    assert _verrou_libre(pg_module_dsn)


def test_au_depart_ce_que_l_effacement_reprendra_ne_l_arrete_pas(conn, s3):
    """Sa propre neuve coupée ; celle d'un autre l'arrête."""
    _couper_au_depot(conn, s3)
    assert _depart(conn, s3, 5)["hors_registre"] == 0
    with pytest.raises(archives.ObjetsHorsRegistre, match="l'effacement 5"):
        _depart(conn, s3, 9)


def test_au_depart_un_archivage_en_cours_remet_au_passage_suivant(conn, s3, pg_module_dsn):
    s3.poser(ORPHELIN, TROIS)
    with psycopg.connect(pg_module_dsn, autocommit=True) as archivage:
        archivage.execute("SELECT pg_advisory_lock(%s)", (archives.LOCK_KEY,))
        with pytest.raises(archives.ArchiveNonReecrite, match="l'archivage du journal tourne"):
            _depart(conn, s3)
        archivage.execute("SELECT pg_advisory_unlock(%s)", (archives.LOCK_KEY,))


def test_au_depart_le_releve_se_joue_sous_le_verrou(conn, s3, pg_module_dsn, monkeypatch):
    libre = []
    vrai = archives.refuser_hors_registre

    def espion(*a, **kw):
        libre.append(_verrou_libre(pg_module_dsn))
        return vrai(*a, **kw)
    monkeypatch.setattr(archives, "refuser_hors_registre", espion)
    _depart(conn, s3)
    assert libre == [False]


@pytest.mark.parametrize("statut", ["Enabled", "Suspended"])
def test_au_depart_une_archive_inscrite_a_deux_versions_arrete(conn, pg_module_dsn, statut):
    """L'ancienne porte des lignes de l'org, la courante non : rien ne la retirerait."""
    s3 = Seau("Enabled")
    s3.poser(CLE, TROIS)
    s3.statut = statut
    s3.poser(CLE, gzip.compress(b"id,sub,org_id,args\n3,c,8,\n"))
    conn.execute("INSERT INTO journal_archives (mois, cle, lignes) VALUES ('2026-08', %s, 1)",
                 (CLE,))
    avant = {k: list(v) for k, v in s3.versions.items()}
    with pytest.raises(archives.ArchivesAPlusieursVersions) as e:
        _depart(conn, s3)
    assert "1 archive(s)" in str(e.value) and f"{CLE} (2 versions)" in str(e.value)
    assert s3.versions == avant and _verrou_libre(pg_module_dsn)
    # Les deux à la fois : le nombre se lit aussi dans le refus de l'objet hors registre.
    s3.poser(ORPHELIN, TROIS)
    with pytest.raises(archives.ObjetsHorsRegistre, match="et 1 archive.s. inscrite"):
        _depart(conn, s3)


def test_au_depart_un_marqueur_ne_fait_pas_deux_versions(conn, s3):
    s3.poser(f"{PREFIXE}2026-06.csv.gz", TROIS)
    conn.execute("INSERT INTO journal_archives (mois, cle, lignes) VALUES ('2026-06', %s, 3)",
                 (f"{PREFIXE}2026-06.csv.gz",))
    if s3.statut == "Enabled":
        s3.poser(CLE, None)
    assert _depart(conn, s3) == {"hors_registre": 0, "plusieurs_versions": 0}


@pytest.mark.parametrize("statut", ["Enabled", "Suspended"])
def test_une_version_en_trop_nee_apres_le_depart_empeche_de_se_dire_fait(conn, pg_module_dsn,
                                                                         statut):
    """Sur un mois que l'effacement ne réécrit pas : sa version courante n'a rien de l'org,
    l'ancienne si. Rien n'en est retiré, et le passage suivant, une fois l'archive en ordre,
    finit."""
    s3 = Seau("Enabled")
    s3.poser(CLE, TROIS)
    conn.execute("INSERT INTO journal_archives (mois, cle, lignes) VALUES ('2026-08', %s, 3)",
                 (CLE,))
    assert _depart(conn, s3)["plusieurs_versions"] == 0
    s3.statut = statut
    s3.poser(CLE, gzip.compress(b"id,sub,org_id,args\n3,c,8,\n"))
    conn.execute("UPDATE journal_archives SET lignes = 1")
    avant = {k: list(v) for k, v in s3.versions.items()}
    for _ in range(2):
        with pytest.raises(archives.ArchivesAPlusieursVersions, match="2 versions"):
            _effacer(conn, s3, 9, 77)
        assert s3.versions == avant and _registre(conn) == CLE
        assert _verrou_libre(pg_module_dsn)
    s3.versions[CLE] = s3.versions[CLE][-1:]
    assert _effacer(conn, s3, 9, 77)["mois_reecrits"] == 0
