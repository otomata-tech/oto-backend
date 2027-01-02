"""Les archives froides du journal, réécrites sans l'org effacée (`effacement.archives`).

Un seau en mémoire porte les mois archivés, au format de `deploy/archive_tool_calls.py`
(CSV gzip, en-tête, `NULL` = champ vide) : sans gestion de versions (`Seau`), ou avec
(`FauxS3Versionne`, où une suppression sans versionId ne pose qu'un marqueur). Le
registre `journal_archives` est le vrai.
"""
from __future__ import annotations

import csv
import gzip
import io

import pytest

psycopg = pytest.importorskip("psycopg")
from psycopg.rows import dict_row  # noqa: E402

from _seau_versionne import FauxS3Versionne  # noqa: E402
from oto_mcp.effacement import archives  # noqa: E402

ORG, PARTANT = 42, "compte-qui-part"


class _Absent(Exception):
    response = {"Error": {"Code": "404"}}


class Seau:
    """Un seau dont la gestion de versions n'a jamais été activée."""

    def __init__(self):
        self.objets: dict[str, bytes] = {}

    def get_bucket_versioning(self, Bucket):  # noqa: N803
        return {}

    def get_object(self, Bucket, Key):  # noqa: N803
        return {"Body": io.BytesIO(self.objets[Key])}

    def head_object(self, Bucket, Key):  # noqa: N803
        if Key not in self.objets:
            raise _Absent()
        return {"ContentLength": len(self.objets[Key])}

    def upload_file(self, chemin, Bucket, Key):  # noqa: N803
        with open(chemin, "rb") as f:
            self.objets[Key] = f.read()

    def delete_object(self, Bucket, Key):  # noqa: N803
        self.objets.pop(Key, None)

    def get_paginator(self, nom):
        assert nom == "list_objects_v2"

        class _P:
            def paginate(_, Bucket, Prefix):  # noqa: N803
                return [{"Contents": [{"Key": k}]} for k in self.objets if k.startswith(Prefix)]
        return _P()


def _archive(lignes: list[list[str]]) -> bytes:
    tampon = io.StringIO()
    w = csv.writer(tampon)
    w.writerow(["id", "created_at", "sub", "org_id", "tool", "args"])
    w.writerows(lignes)
    return gzip.compress(tampon.getvalue().encode())


def _relire(seau: Seau, cle: str) -> list[list[str]]:
    with gzip.open(io.BytesIO(seau.objets[cle]), "rt", newline="") as f:
        return list(csv.reader(f))[1:]


@pytest.fixture
def conn(live, pg_module_dsn):
    with psycopg.connect(pg_module_dsn, autocommit=True, row_factory=dict_row) as c:
        c.execute("DELETE FROM journal_archives")
        yield c


def test_les_lignes_de_l_org_et_des_partants_sortent_le_reste_demeure(conn):
    seau = Seau()
    seau.objets["journal/tool_calls/2026-08.csv.gz"] = _archive([
        ["1", "t", "x", str(ORG), "oto_doc", '{"a": "secret de l\'org"}'],
        ["2", "t", PARTANT, "", "oto_whoami", "{}"],
        ["3", "t", "voisin", "7", "oto_doc", "{}"],
        ["4", "t", PARTANT, "7", "oto_doc", "{}"],   # dans une AUTRE org : reste
    ])
    seau.objets["journal/tool_calls/2026-09.csv.gz"] = _archive([["5", "t", "voisin", "7", "x", "{}"]])
    conn.execute("INSERT INTO journal_archives (mois, cle, lignes) VALUES "
                 "('2026-08', 'journal/tool_calls/2026-08.csv.gz', 4), "
                 "('2026-09', 'journal/tool_calls/2026-09.csv.gz', 1)")
    out = archives.reecrire(conn, seau, "seau", id_effacement=9, org_id=ORG,
                            partants=(PARTANT,), depuis_mois="2026-01")
    assert out == {"mois_lus": 2, "mois_reecrits": 1, "lignes_retirees": 2}
    neuve = "journal/tool_calls/2026-08.effacement-9.csv.gz"
    assert "journal/tool_calls/2026-08.csv.gz" not in seau.objets
    assert [r[0] for r in _relire(seau, neuve)] == ["3", "4"]
    reg = {r["mois"]: r for r in conn.execute("SELECT mois, cle, lignes FROM journal_archives")}
    assert (reg["2026-08"]["cle"], reg["2026-08"]["lignes"]) == (neuve, 2)
    # Le mois sans rien de l'org n'est pas touché.
    assert reg["2026-09"]["cle"] == "journal/tool_calls/2026-09.csv.gz"
    # Rejouer ne refait rien.
    assert archives.reecrire(conn, seau, "seau", id_effacement=9, org_id=ORG,
                             partants=(PARTANT,), depuis_mois="2026-01")["mois_reecrits"] == 0


def test_les_lignes_gardees_sont_recopiees_octet_pour_octet(conn):
    """NULL (champ vide) et chaîne vide (`""`) ne se confondent pas, et un champ sur
    plusieurs lignes reste entier : la ligne gardée est celle de la source, telle quelle."""
    seau = Seau()
    garde = 'g1,t,voisin,7,oto_doc,"multi\nligne ""guillemets"""\r\n' \
            'g2,t,,7,"",\r\n'
    brut = ("id,created_at,sub,org_id,tool,args\r\n" + garde +
            f'x1,t,x,{ORG},oto_doc,"secret"\r\n').encode()
    seau.objets["journal/tool_calls/2026-08.csv.gz"] = gzip.compress(brut)
    conn.execute("INSERT INTO journal_archives (mois, cle, lignes) VALUES "
                 "('2026-08', 'journal/tool_calls/2026-08.csv.gz', 3)")
    archives.reecrire(conn, seau, "seau", id_effacement=9, org_id=ORG, partants=(),
                      depuis_mois="2026-01")
    neuf = gzip.decompress(seau.objets["journal/tool_calls/2026-08.effacement-9.csv.gz"])
    assert neuf.decode() == "id,created_at,sub,org_id,tool,args\r\n" + garde


def test_un_compte_qui_ne_tombe_pas_juste_ne_reecrit_rien(conn):
    seau = Seau()
    seau.objets["journal/tool_calls/2026-08.csv.gz"] = _archive([["1", "t", "x", str(ORG), "t", "{}"]])
    conn.execute("INSERT INTO journal_archives (mois, cle, lignes) VALUES "
                 "('2026-08', 'journal/tool_calls/2026-08.csv.gz', 3)")
    with pytest.raises(archives.ArchiveNonReecrite):
        archives.reecrire(conn, seau, "seau", id_effacement=9, org_id=ORG, partants=(),
                          depuis_mois="2026-01")
    assert list(seau.objets) == ["journal/tool_calls/2026-08.csv.gz"]


class _Refus(Exception):
    response = {"Error": {"Code": "AccessDenied"}}


class SeauQuiRefuseUneSuppression(Seau):
    """La suppression de l'ancien objet lève une fois (refus d'accès, panne réseau),
    APRÈS le dépôt de la neuve et le repointage du registre."""

    def __init__(self):
        super().__init__()
        self.refus = 1

    def delete_object(self, Bucket, Key):  # noqa: N803
        if self.refus:
            self.refus -= 1
            raise _Refus()
        super().delete_object(Bucket, Key)


def _passage(conn, seau, recu: dict, *, id_effacement: int, org_id: int) -> None:
    """Le geste de `travail` : le reçu `archives` n'est noté que si `reecrire` rend."""
    recu["archives"] = archives.reecrire(conn, seau, "seau", id_effacement=id_effacement,
                                         org_id=org_id, partants=(), depuis_mois="2026-01")


def test_une_suppression_coupee_se_rejoue_et_le_recu_attend(conn):
    seau = SeauQuiRefuseUneSuppression()
    origine = "journal/tool_calls/2026-08.csv.gz"
    neuve = "journal/tool_calls/2026-08.effacement-9.csv.gz"
    seau.objets[origine] = _archive([["1", "t", "x", str(ORG), "t", "{}"],
                                     ["2", "t", "voisin", "7", "t", "{}"]])
    conn.execute("INSERT INTO journal_archives (mois, cle, lignes) VALUES "
                 "('2026-08', %s, 2)", (origine,))
    recu: dict = {}
    with pytest.raises(_Refus):
        _passage(conn, seau, recu, id_effacement=9, org_id=ORG)
    # Le registre pointe déjà la neuve, l'origine est restée, rien n'est noté.
    assert conn.execute("SELECT cle FROM journal_archives").fetchone()["cle"] == neuve
    assert origine in seau.objets and recu == {}
    _passage(conn, seau, recu, id_effacement=9, org_id=ORG)
    assert sorted(seau.objets) == [neuve]
    assert [r[0] for r in _relire(seau, neuve)] == ["2"]
    assert "archives" in recu


def test_une_origine_qui_reste_leve_nommee(conn):
    """La suppression rend sans erreur mais l'objet reste : l'étape n'est pas faite."""
    class SeauSourd(Seau):
        def delete_object(self, Bucket, Key):  # noqa: N803
            pass

    seau = SeauSourd()
    origine = "journal/tool_calls/2026-08.csv.gz"
    seau.objets[origine] = _archive([["1", "t", "x", str(ORG), "t", "{}"],
                                     ["2", "t", "voisin", "7", "t", "{}"]])
    conn.execute("INSERT INTO journal_archives (mois, cle, lignes) VALUES "
                 "('2026-08', %s, 2)", (origine,))
    for _ in range(2):   # le passage suivant ne se dit pas fait non plus
        with pytest.raises(archives.ArchiveNonReecrite, match=origine.replace(".", r"\.")):
            archives.reecrire(conn, seau, "seau", id_effacement=9, org_id=ORG, partants=(),
                              depuis_mois="2026-01")


def test_deux_effacements_enchaines_sur_le_meme_mois(conn):
    seau = SeauQuiRefuseUneSuppression()
    seau.refus = 0
    origine = "journal/tool_calls/2026-08.csv.gz"
    seau.objets[origine] = _archive([["1", "t", "x", str(ORG), "t", "{}"],
                                     ["2", "t", "y", "77", "t", "{}"],
                                     ["3", "t", "voisin", "7", "t", "{}"]])
    conn.execute("INSERT INTO journal_archives (mois, cle, lignes) VALUES "
                 "('2026-08', %s, 3)", (origine,))
    archives.reecrire(conn, seau, "seau", id_effacement=9, org_id=ORG, partants=(),
                      depuis_mois="2026-01")
    apres_9 = "journal/tool_calls/2026-08.effacement-9.csv.gz"
    apres_11 = "journal/tool_calls/2026-08.effacement-9.effacement-11.csv.gz"
    assert archives.origines(apres_11) == [(11, apres_9), (9, origine)]
    # Le second effacement voit sa suppression coupée, puis la rejoue : il retire SON
    # origine (la sortie du premier), pas celle du premier.
    seau.refus = 1
    with pytest.raises(_Refus):
        archives.reecrire(conn, seau, "seau", id_effacement=11, org_id=77, partants=(),
                          depuis_mois="2026-01")
    assert sorted(seau.objets) == [apres_9, apres_11]
    out = archives.reecrire(conn, seau, "seau", id_effacement=11, org_id=77, partants=(),
                            depuis_mois="2026-01")
    assert out["mois_lus"] == 1
    assert sorted(seau.objets) == [apres_11]
    assert [r[0] for r in _relire(seau, apres_11)] == ["3"]
    reg = conn.execute("SELECT cle, lignes FROM journal_archives").fetchone()
    assert (reg["cle"], reg["lignes"]) == (apres_11, 1)


def test_l_origine_laissee_par_un_effacement_anterieur_bloque_sans_etre_retiree(conn):
    """Un effacement antérieur a laissé son origine (suppression coupée avant ce
    correctif) : elle porte aussi les lignes de l'org courante. Le second ne la retire
    pas — elle n'est pas la sienne — mais ne se dit pas fait : il la nomme, avant d'avoir
    réécrit quoi que ce soit (l'archive à laquelle elle se compare doit rester en place)."""
    seau = Seau()
    origine = "journal/tool_calls/2026-08.csv.gz"
    apres_9 = "journal/tool_calls/2026-08.effacement-9.csv.gz"
    seau.objets[origine] = _archive([["1", "t", "x", str(ORG), "t", "{}"],
                                     ["2", "t", "y", "77", "t", "{}"]])
    seau.objets[apres_9] = _archive([["2", "t", "y", "77", "t", "{}"]])
    conn.execute("INSERT INTO journal_archives (mois, cle, lignes) VALUES "
                 "('2026-08', %s, 1)", (apres_9,))
    with pytest.raises(archives.ArchiveNonReecrite, match=r"effacement 9"):
        archives.reecrire(conn, seau, "seau", id_effacement=11, org_id=77, partants=(),
                          depuis_mois="2026-01")
    assert sorted(seau.objets) == [origine, apres_9]
    assert conn.execute("SELECT cle FROM journal_archives").fetchone()["cle"] == apres_9


# ── Seau versionné : retirer, c'est supprimer chaque version et chaque marqueur ──────

def _versionne_avec(conn, lignes: list[list[str]]) -> tuple[FauxS3Versionne, str]:
    seau = FauxS3Versionne("Enabled")
    origine = "journal/tool_calls/2026-08.csv.gz"
    seau.poser(origine, _archive(lignes))
    conn.execute("INSERT INTO journal_archives (mois, cle, lignes) VALUES "
                 "('2026-08', %s, %s)", (origine, len(lignes)))
    return seau, origine


def _lignes_de(seau: FauxS3Versionne, cle: str) -> list[str]:
    with gzip.open(io.BytesIO(seau.versions[cle][-1][1]), "rt", newline="") as f:
        return [r[0] for r in list(csv.reader(f))[1:]]


def test_seau_versionne_l_origine_part_avec_toutes_ses_versions(conn):
    seau, origine = _versionne_avec(conn, [["1", "t", "x", str(ORG), "t", "{}"],
                                           ["2", "t", "voisin", "7", "t", "{}"]])
    out = archives.reecrire(conn, seau, "seau", id_effacement=9, org_id=ORG, partants=(),
                            depuis_mois="2026-01")
    assert out["mois_reecrits"] == 1
    neuve = "journal/tool_calls/2026-08.effacement-9.csv.gz"
    # Ni version ni marqueur : la clé d'origine n'existe plus du tout.
    assert sorted(seau.versions) == [neuve]
    assert _lignes_de(seau, neuve) == ["2"]


def test_seau_versionne_une_suppression_de_version_coupee_se_rejoue(conn):
    seau, origine = _versionne_avec(conn, [["1", "t", "x", str(ORG), "t", "{}"],
                                           ["2", "t", "voisin", "7", "t", "{}"]])
    seau.refus["DeleteObjectVersion"] = 1
    recu: dict = {}
    with pytest.raises(Exception, match="AccessDenied"):
        _passage(conn, seau, recu, id_effacement=9, org_id=ORG)
    assert origine in seau.versions and recu == {}
    _passage(conn, seau, recu, id_effacement=9, org_id=ORG)
    assert origine not in seau.versions and "archives" in recu


def test_seau_versionne_un_marqueur_seul_ne_vaut_pas_suppression(conn):
    """L'ancien geste (`delete_object` sans versionId) n'a posé qu'un marqueur : la clé ne
    se lit plus, ses versions si. Le passage suivant les retire, marqueur compris."""
    seau, origine = _versionne_avec(conn, [["1", "t", "x", str(ORG), "t", "{}"],
                                           ["2", "t", "voisin", "7", "t", "{}"]])
    neuve = "journal/tool_calls/2026-08.effacement-9.csv.gz"
    seau.poser(neuve, _archive([["2", "t", "voisin", "7", "t", "{}"]]))
    conn.execute("UPDATE journal_archives SET cle = %s, lignes = 1", (neuve,))
    seau.delete_object(Bucket="seau", Key=origine)          # un marqueur, données gardées
    assert len(seau.versions[origine]) == 2
    archives.reecrire(conn, seau, "seau", id_effacement=9, org_id=ORG, partants=(),
                      depuis_mois="2026-01")
    assert sorted(seau.versions) == [neuve]


def test_seau_versionne_une_version_qui_reste_leve_nommee(conn):
    """La suppression d'une version rend sans erreur mais la version reste : l'étape
    n'est pas faite."""
    class Sourd(FauxS3Versionne):
        def delete_object(self, Bucket, Key, VersionId=None):  # noqa: N803
            if VersionId is None:
                super().delete_object(Bucket, Key)

    seau = Sourd("Enabled")
    origine = "journal/tool_calls/2026-08.csv.gz"
    seau.poser(origine, _archive([["1", "t", "x", str(ORG), "t", "{}"],
                                  ["2", "t", "voisin", "7", "t", "{}"]]))
    conn.execute("INSERT INTO journal_archives (mois, cle, lignes) VALUES "
                 "('2026-08', %s, 2)", (origine,))
    with pytest.raises(archives.ArchiveNonReecrite, match="objet ou version"):
        archives.reecrire(conn, seau, "seau", id_effacement=9, org_id=ORG, partants=(),
                          depuis_mois="2026-01")


# ── La sonde : les droits de suppression éprouvés avant tout geste irréversible ─────

@pytest.mark.parametrize("statut", ["Enabled", "Suspended", None])
def test_la_sonde_ne_laisse_rien(statut):
    seau = FauxS3Versionne(statut)
    out = archives.sonder(seau, "seau", 9)
    assert out == {"versionnement": statut, "seau_versionne": statut is not None}
    assert seau.versions == {}


@pytest.mark.parametrize("statut,refus,droit", [
    ("Enabled", "DeleteObject", "DeleteObject"),
    ("Enabled", "DeleteObjectVersion", "DeleteObjectVersion"),
    ("Enabled", "GetObject", "GetObject"),
    (None, "DeleteObject", "DeleteObject"),
    (None, "GetObject", "GetObject"),
    # Seau non versionné : le contrôle final est un HEAD sur une clé absente, qui rend
    # 403 sans le droit de lister.
    (None, "HeadObject", "ListBucket"),
])
def test_la_sonde_nomme_le_droit_refuse(statut, refus, droit):
    seau = FauxS3Versionne(statut)
    seau.refus[refus] = 1
    with pytest.raises(archives.DroitManquant, match=f"droit {droit} manquant"):
        archives.sonder(seau, "seau", 9)


def test_la_sonde_vise_le_prefixe_des_archives():
    import importlib.util
    import pathlib
    chemin = pathlib.Path(__file__).resolve().parents[2] / "deploy" / "archive_tool_calls.py"
    spec = importlib.util.spec_from_file_location("archive_tool_calls_effacement", chemin)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert (archives.PREFIXE, archives.LOCK_KEY) == (mod.S3_PREFIX, mod.LOCK_KEY)


def test_un_second_effacement_attend_que_le_premier_ait_fini_sa_reprise(conn):
    """A (5) réécrit le mois, sa suppression est coupée ; B (9) s'arrête sur l'origine de A
    sans rien réécrire. A reprend : son archive est encore là, la preuve se refait ; B
    passe ensuite."""
    seau = SeauQuiRefuseUneSuppression()
    origine = "journal/tool_calls/2026-08.csv.gz"
    apres_5 = "journal/tool_calls/2026-08.effacement-5.csv.gz"
    apres_9 = "journal/tool_calls/2026-08.effacement-5.effacement-9.csv.gz"
    seau.objets[origine] = _archive([["1", "t", "x", str(ORG), "t", "{}"],
                                     ["2", "t", "y", "77", "t", "{}"],
                                     ["3", "t", "voisin", "7", "t", "{}"]])
    conn.execute("INSERT INTO journal_archives (mois, cle, lignes) VALUES "
                 "('2026-08', %s, 3)", (origine,))
    with pytest.raises(_Refus):
        archives.reecrire(conn, seau, "seau", id_effacement=5, org_id=ORG, partants=(),
                          depuis_mois="2026-01")
    with pytest.raises(archives.ArchiveNonReecrite, match=r"2026-08\.csv\.gz \(remplacé par "
                                                          r"l'effacement 5\)"):
        archives.reecrire(conn, seau, "seau", id_effacement=9, org_id=77, partants=(),
                          depuis_mois="2026-01")
    assert sorted(seau.objets) == [origine, apres_5]
    archives.reecrire(conn, seau, "seau", id_effacement=5, org_id=ORG, partants=(),
                      depuis_mois="2026-01")
    assert sorted(seau.objets) == [apres_5]
    archives.reecrire(conn, seau, "seau", id_effacement=9, org_id=77, partants=(),
                      depuis_mois="2026-01")
    assert sorted(seau.objets) == [apres_9]
    assert [r[0] for r in _relire(seau, apres_9)] == ["3"]


def test_seau_versionne_un_marqueur_sans_version_ne_bloque_pas_un_marqueur_sur_version_si(conn):
    """L'origine laissée par un effacement antérieur : un marqueur SANS version ne porte
    rien et ne bloque pas ; un marqueur posé sur une version, lisible par son versionId,
    arrête l'effacement en cours, nommé."""
    origine = "journal/tool_calls/2026-08.csv.gz"
    apres_9 = "journal/tool_calls/2026-08.effacement-9.csv.gz"
    seau = FauxS3Versionne("Enabled")
    seau.poser(apres_9, _archive([["3", "t", "voisin", "7", "t", "{}"]]))
    seau.poser(origine, None)                                       # marqueur seul
    conn.execute("INSERT INTO journal_archives (mois, cle, lignes) VALUES "
                 "('2026-08', %s, 1)", (apres_9,))
    archives.reecrire(conn, seau, "seau", id_effacement=11, org_id=77, partants=(),
                      depuis_mois="2026-01")
    seau.poser(origine, _archive([["1", "t", "x", str(ORG), "t", "{}"],
                                  ["3", "t", "voisin", "7", "t", "{}"]]))
    seau.poser(origine, None)                                       # marqueur sur version
    with pytest.raises(archives.ArchiveNonReecrite, match=r"effacement 9"):
        archives.reecrire(conn, seau, "seau", id_effacement=11, org_id=77, partants=(),
                          depuis_mois="2026-01")
    assert len(seau.versions[origine]) == 3                         # rien n'est retiré


def test_seau_versionne_le_retrait_traverse_les_pages_pour_la_seule_cle_exacte(conn):
    seau, origine = _versionne_avec(conn, [["1", "t", "x", str(ORG), "t", "{}"],
                                           ["2", "t", "voisin", "7", "t", "{}"]])
    seau.poser(origine, seau.versions[origine][0][1])               # une 2e version
    voisine = origine + ".partiel"            # même préfixe, archive d'un mois plus ancien
    seau.poser(voisine, b"autre")
    conn.execute("INSERT INTO journal_archives (mois, cle, lignes) VALUES ('2025-12', %s, 1)",
                 (voisine,))
    seau.par_page = 1
    archives.reecrire(conn, seau, "seau", id_effacement=9, org_id=ORG, partants=(),
                      depuis_mois="2026-01")
    assert sorted(seau.versions) == [voisine, "journal/tool_calls/2026-08.effacement-9.csv.gz"]
