"""Un effacement refusé est signalé et repris ; un fichier retiré est d'abord remis en privé.

Sur une vraie base et un faux stockage VERSIONNÉ (`_seau_versionne`), où l'accès appartient à
chaque version et où chaque droit se refuse à part. Ce qu'on observe : ce qu'un inconnu peut
encore lire, ce que la base garde, et ce que la personne lit.
"""
from __future__ import annotations

import uuid
from datetime import timedelta

import pytest

from _seau_versionne import FauxS3Versionne
from oto_mcp import (db, fichiers_echus, large_uploads, maintenance, media_store,
                     objets_a_retirer, org_store)
from oto_mcp.capabilities import media_and_files as mf
from oto_mcp.capabilities import project_files as pf
from oto_mcp.capabilities._types import AuthzDenied, ResolvedCtx
from oto_mcp.db._conn import _connect

SUB = "sub-retrait"
TOUJOURS = 10 ** 6
_BASE = "https://media.invalid"


@pytest.fixture
def s3(live, monkeypatch):
    faux = FauxS3Versionne()
    monkeypatch.setattr(media_store, "_get_client", lambda: faux)
    monkeypatch.setattr(media_store, "_bucket", lambda: "b")
    monkeypatch.setenv("OTO_MCP_S3_PUBLIC_BASE_URL", _BASE)
    monkeypatch.delenv("OTO_EFFACEMENTS_ANCIENS", raising=False)
    monkeypatch.setattr(mf, "_org_context", lambda *a, **k: None)
    monkeypatch.setattr("oto_mcp.ownership.can_access", lambda *a, **k: True)
    monkeypatch.setattr("oto_mcp.ownership.can_publish", lambda *a, **k: True)
    with _connect() as conn:
        for t in ("objets_a_retirer", "objets_a_retirer_debut", "project_files", "app_files",
                  "copilot_attachments", "large_upload_slots"):
            conn.execute(f"DELETE FROM {t}")
    db.upsert_user(SUB, email=f"{SUB}@example.test")
    return faux


@pytest.fixture
def pid(s3):
    return int(db.create_project("user", SUB, "P " + uuid.uuid4().hex[:6], created_by=SUB))


def _fichier(s3, pid, *, versions=1, publiques=(), cle=None, jours=None, public=False):
    """Un fichier de projet dont l'objet a `versions` versions ; `publiques` : leurs rangs."""
    cle = cle or f"project-files/{pid}/{uuid.uuid4().hex}/f.pdf"
    for i in range(versions if cle not in s3.versions else 0):
        v = s3.poser(cle, b"x")
        if i in publiques:
            s3.publiques.add((cle, v))
    f = db.add_project_file(pid, cle, "f.pdf", created_by=SUB)
    with _connect() as conn:
        if public:
            conn.execute("UPDATE project_files SET public = TRUE, public_url = 'u' WHERE id = %s",
                         (f["id"],))
        if jours is not None:
            conn.execute("UPDATE project_files SET expires_at = now() - make_interval(days => %s)"
                         " WHERE id = %s", (jours, f["id"]))
    return db.get_project_file(f["id"])


def _supprimer(pid, f):
    return mf._file_delete(ResolvedCtx(sub=SUB, org_id=1),
                           mf.ProjectFileInput(project_id=pid, file_id=f["id"]))


def _partager(pid, f, public):
    return mf._file_public(ResolvedCtx(sub=SUB, org_id=1),
                           mf.ProjectFilePublicInput(project_id=pid, file_id=f["id"],
                                                     public=public))


def _file() -> list[dict]:
    with _connect() as conn:
        return conn.execute("SELECT * FROM objets_a_retirer ORDER BY id").fetchall()


def _echeance():
    """L'heure du prochain essai est venue."""
    with _connect() as conn:
        conn.execute("UPDATE objets_a_retirer SET prochain_essai = now() - INTERVAL '1 second'")


def _servi(s3, cle) -> bool:
    return bool(s3.versions.get(cle)) and s3.versions[cle][-1][1] is not None


# ── Supprimer un fichier ────────────────────────────────────────────────────────────

@pytest.mark.parametrize("publiques", [(2,), (0,), (0, 1, 2)])
def test_toutes_les_versions_sont_refermees_puis_l_objet_est_efface(s3, pid, publiques):
    f = _fichier(s3, pid, versions=3, publiques=publiques, public=True)
    assert _supprimer(pid, f) == {"ok": True}
    assert s3.lisibles_sans_compte(f["s3_key"]) == [] and not _servi(s3, f["s3_key"])
    assert sum(d is not None for _, d in s3.versions[f["s3_key"]]) == 3, \
        "les versions, privées, restent récupérables"
    assert db.get_project_file(f["id"]) is None and _file() == []


def test_effacement_refuse_le_fichier_est_deja_prive_et_repris(s3, pid):
    f = _fichier(s3, pid, versions=2, publiques=(0, 1), public=True)
    s3.refus["DeleteObject"] = 1
    with pytest.raises(AuthzDenied) as e:
        _supprimer(pid, f)
    assert (e.value.status, e.value.code) == (500, "delete_failed")
    assert "NOT deleted yet" in str(e.value) and "It is private" in str(e.value)
    assert db.get_project_file(f["id"]) is None, "il ne se voit plus"
    assert s3.lisibles_sans_compte(f["s3_key"]) == []
    (r,) = _file()
    assert (r["s3_key"], r["refus"], r["encore_public"]) == (f["s3_key"], "AccessDenied", False)
    objets_a_retirer.reprendre()
    assert len(_file()) == 1, "pas avant l'heure du prochain essai"
    _echeance()
    fichiers_echus.reprendre()
    assert _file() == [] and not _servi(s3, f["s3_key"])


def test_changement_d_acces_refuse_l_effacement_est_tente_et_le_refus_dit_public(s3, pid):
    """Deux droits distincts : l'adresse publique s'éteint, l'ancienne version reste lisible."""
    f = _fichier(s3, pid, versions=2, publiques=(0, 1), public=True)
    s3.refus["PutObjectAcl"] = TOUJOURS
    with pytest.raises(AuthzDenied) as e:
        _supprimer(pid, f)
    assert "STILL BE READ" in str(e.value)
    assert not _servi(s3, f["s3_key"]) and len(s3.lisibles_sans_compte(f["s3_key"])) == 2
    assert _file()[0]["encore_public"] is True
    s3.refus.clear()
    _echeance()
    objets_a_retirer.reprendre()
    assert _file() == [] and s3.lisibles_sans_compte(f["s3_key"]) == []


def test_les_deux_refuses_rien_n_est_annonce(s3, pid):
    f = _fichier(s3, pid, publiques=(0,), public=True)
    s3.refus.update(PutObjectAcl=TOUJOURS, DeleteObject=TOUJOURS)
    with pytest.raises(AuthzDenied):
        _supprimer(pid, f)
    for _ in range(3):
        _echeance()
        objets_a_retirer.reprendre()
    (r,) = _file()
    assert r["essais"] == 4 and r["encore_public"] is True and _servi(s3, f["s3_key"])
    s3.refus.clear()
    _echeance()
    objets_a_retirer.reprendre()
    assert _file() == [] and s3.lisibles_sans_compte(f["s3_key"]) == []


@pytest.mark.parametrize("droit", ["ListBucketVersions", "GetObjectAcl"])
def test_sans_droit_de_verifier_rien_n_est_dit_supprime(s3, pid, droit):
    f = _fichier(s3, pid, publiques=(0,), public=True)
    s3.refus[droit] = TOUJOURS
    with pytest.raises(AuthzDenied) as e:
        _supprimer(pid, f)
    assert "could not be checked" in str(e.value) and _file()[0]["encore_public"] is None
    assert s3.lisibles_sans_compte(f["s3_key"]) == [], "la version courante, au mieux"


def test_un_acces_qui_ne_change_pas_malgre_l_accord_se_voit(s3, pid, monkeypatch):
    """L'accès est RELU : un stockage qui accepte sans rien faire n'est pas cru."""
    f = _fichier(s3, pid, publiques=(0,), public=True)
    monkeypatch.setattr(s3, "put_object_acl", lambda **kw: None)
    with pytest.raises(AuthzDenied) as e:
        _supprimer(pid, f)
    assert "STILL BE READ" in str(e.value) and _file()[0]["refus"] == "StillPublic"


def test_panne_entre_la_base_et_le_stockage(s3, pid, monkeypatch):
    """Le processus meurt après la transaction : la clé est dans la file."""
    f = _fichier(s3, pid, versions=2, publiques=(0,), public=True)

    class Mort(BaseException):
        pass

    def meurt(*a, **k):
        raise Mort
    with monkeypatch.context() as m:
        m.setattr(objets_a_retirer, "retirer", meurt)
        with pytest.raises(Mort):
            _supprimer(pid, f)
    assert db.get_project_file(f["id"]) is None and len(_file()) == 1
    _echeance()                                     # le bail de l'essai mort est passé
    objets_a_retirer.reprendre()
    assert _file() == [] and s3.lisibles_sans_compte(f["s3_key"]) == []


def test_la_base_qui_tombe_ne_touche_pas_au_stockage(s3, pid, monkeypatch):
    f = _fichier(s3, pid)
    monkeypatch.setattr(db.objets_a_retirer, "_ECRIRE", "PAS DU SQL {source}")
    with pytest.raises(Exception):
        _supprimer(pid, f)
    assert db.get_project_file(f["id"]) and _servi(s3, f["s3_key"])


def test_un_objet_absent_compte_comme_efface(s3, pid):
    f = _fichier(s3, pid, versions=0)
    assert _supprimer(pid, f) == {"ok": True} and _file() == []


def test_un_stockage_injoignable_est_un_refus(s3, pid, monkeypatch):
    f = _fichier(s3, pid)

    def tombe(**kw):
        raise ConnectionError(f"injoignable : {f['s3_key']}")
    monkeypatch.setattr(s3, "delete_object", tombe)
    with pytest.raises(AuthzDenied):
        _supprimer(pid, f)
    assert _file()[0]["refus"] == "ConnectionError", "le type seul : le texte porte la clé"


# ── Une clé que deux lignes désignent ───────────────────────────────────────────────

def test_l_objet_reste_tant_qu_une_autre_ligne_le_designe(s3, pid):
    a = _fichier(s3, pid, versions=2, publiques=(0, 1), public=True)
    b = _fichier(s3, pid, cle=a["s3_key"])                      # celle-ci se dit privée
    assert _supprimer(pid, a) == {"ok": True}
    assert _servi(s3, a["s3_key"]) and s3.lisibles_sans_compte(a["s3_key"]) == []
    assert _supprimer(pid, b) == {"ok": True}
    assert not _servi(s3, a["s3_key"]) and _file() == []


def test_l_acces_suit_l_objet_sur_toutes_ses_lignes(s3, pid):
    a = _fichier(s3, pid)
    b = _fichier(s3, pid, cle=a["s3_key"])
    _partager(pid, a, True)
    assert db.get_project_file(b["id"])["public"] is True
    _supprimer(pid, a)
    assert _servi(s3, b["s3_key"]) and s3.lisibles_sans_compte(b["s3_key"]), "b le dit public"
    _partager(pid, b, False)
    assert s3.lisibles_sans_compte(b["s3_key"]) == []


def test_deux_depots_du_meme_contenu_ont_chacun_leur_objet(s3, pid, monkeypatch):
    monkeypatch.setattr(s3, "put_object", lambda *, Bucket, Key, Body, **kw: s3.poser(Key, Body))
    cles = {media_store.upload_fichier_projet(pid, b"meme", "text/plain", "f.txt", max_bytes=99)
            for _ in range(2)}
    assert len(cles) == 2


def _par_l_outil(pid, f):
    return pf._project_files(ResolvedCtx(sub=SUB, org_id=1),
                             pf.ProjectFilesInput(op="delete", project_id=pid, file_id=f["id"]))


def _a_l_echeance(pid, f):
    with _connect() as conn:
        conn.execute("UPDATE project_files SET expires_at = now() WHERE id = %s", (f["id"],))
    assert fichiers_echus.purger() == 1


@pytest.mark.parametrize("retirer", [_supprimer, _par_l_outil, _a_l_echeance])
def test_chaque_voie_de_suppression_garde_l_objet_d_une_autre_ligne(s3, pid, monkeypatch,
                                                                    retirer):
    monkeypatch.setattr(pf._projects, "_require_active_org_visible", lambda *a, **k: None)
    a = _fichier(s3, pid)
    b = _fichier(s3, pid, cle=a["s3_key"])
    retirer(pid, a)
    assert db.get_project_file(a["id"]) is None and db.get_project_file(b["id"])
    assert _servi(s3, a["s3_key"]) and _file() == []
    retirer(pid, b)
    assert not _servi(s3, a["s3_key"]) and _file() == []


def test_la_seconde_suppression_passe_pendant_l_essai_de_la_premiere(s3, pid, monkeypatch):
    """La première a lu « une autre ligne s'en sert » quand la seconde retire cette ligne."""
    a = _fichier(s3, pid)
    b = _fichier(s3, pid, cle=a["s3_key"])
    lire, lus = db.objets_a_retirer.references, []

    def lit_puis_l_autre_passe(cle):
        vu = lire(cle)
        lus.append(vu)
        if len(lus) == 1:
            assert _supprimer(pid, b) == {"ok": True}
        return vu
    monkeypatch.setattr(db.objets_a_retirer, "references", lit_puis_l_autre_passe)
    assert _supprimer(pid, a) == {"ok": True}
    assert lus == [[False], []]
    assert not _servi(s3, a["s3_key"]) and _file() == []


def test_redeposer_le_meme_fichier_pendant_un_effacement_en_attente(s3, pid, monkeypatch):
    monkeypatch.setattr(s3, "put_object", lambda *, Bucket, Key, Body, **kw: s3.poser(Key, Body))

    def deposer():
        cle = media_store.upload_fichier_projet(pid, b"meme", "text/plain", "f.txt", max_bytes=99)
        return db.add_project_file(pid, cle, "f.txt", created_by=SUB)
    ancien = deposer()
    s3.refus["DeleteObject"] = 1
    with pytest.raises(AuthzDenied):
        _supprimer(pid, ancien)
    neuf = deposer()
    _echeance()
    objets_a_retirer.reprendre()
    assert not _servi(s3, ancien["s3_key"]) and _servi(s3, neuf["s3_key"]) and _file() == []


def test_une_ligne_arrivee_sur_une_cle_en_attente_garde_l_objet(s3, pid):
    a = _fichier(s3, pid)
    s3.refus["DeleteObject"] = 1
    with pytest.raises(AuthzDenied):
        _supprimer(pid, a)
    b = _fichier(s3, pid, cle=a["s3_key"])
    _echeance()
    objets_a_retirer.reprendre()
    assert _servi(s3, a["s3_key"]) and db.get_project_file(b["id"]) and _file() == []


def test_partager_un_fichier_supprime_pendant_le_geste_le_referme(s3, pid, monkeypatch):
    f = _fichier(s3, pid)
    ouvrir = media_store.make_public

    def ouvre_apres_la_suppression(cle):
        with _connect() as conn:
            conn.execute("DELETE FROM project_files WHERE id = %s", (f["id"],))
        return ouvrir(cle)
    monkeypatch.setattr(media_store, "make_public", ouvre_apres_la_suppression)
    with pytest.raises(AuthzDenied) as e:
        _partager(pid, f, True)
    assert e.value.code == "unknown_file"
    assert s3.lisibles_sans_compte(f["s3_key"]) == [] and not _servi(s3, f["s3_key"])


# ── Couper le partage ───────────────────────────────────────────────────────────────

def test_couper_le_partage_referme_aussi_les_anciennes_versions(s3, pid):
    f = _fichier(s3, pid, versions=3, publiques=(0, 2), public=True)
    assert _partager(pid, f, False)["file"]["public"] is False
    assert s3.lisibles_sans_compte(f["s3_key"]) == [] and _servi(s3, f["s3_key"])


def test_un_partage_croise_ne_laisse_pas_ouvert_un_fichier_dit_prive(s3, pid, monkeypatch):
    f = _fichier(s3, pid, public=True, publiques=(0,))
    ecrire = db.set_project_file_public

    def rouvert_juste_avant(file_id, public, url):
        if not public:
            media_store.make_public(f["s3_key"])
        return ecrire(file_id, public, url)
    monkeypatch.setattr(db, "set_project_file_public", rouvert_juste_avant)
    _partager(pid, f, False)
    assert s3.lisibles_sans_compte(f["s3_key"]) == []
    assert db.get_project_file(f["id"])["public"] is False


@pytest.mark.parametrize("droit, dit", [("PutObjectAcl", "STILL BE READ"),
                                        ("ListBucketVersions", "could not be checked")])
def test_couper_le_partage_refuse_laisse_la_ligne_publique(s3, pid, droit, dit):
    f = _fichier(s3, pid, versions=2, publiques=(0,), public=True)
    s3.refus[droit] = TOUJOURS
    with pytest.raises(AuthzDenied) as e:
        _partager(pid, f, False)
    assert e.value.code == "acl_failed" and dit in str(e.value)
    assert db.get_project_file(f["id"])["public"] is True


# ── Images de profil et logos ───────────────────────────────────────────────────────

def _image(s3, prefixe) -> tuple[str, str]:
    cle = f"{prefixe}/{uuid.uuid4().hex}.png"
    s3.publiques.add((cle, s3.poser(cle, b"img")))
    return cle, f"{_BASE}/{cle}"


def test_un_avatar_remplace_est_referme_et_le_refus_ne_bloque_pas(s3):
    (vieille, url), (_, neuve) = _image(s3, "avatars"), _image(s3, "avatars")
    db.set_avatar_url(SUB, url)
    s3.refus.update(PutObjectAcl=1, DeleteObject=1)
    bilan = objets_a_retirer.reprendre(objets_a_retirer.poser_avatar(SUB, neuve))
    assert bilan.refuses == 1 and db.get_user(SUB)["avatar_url"] == neuve
    assert [(r["s3_key"], r["sub"]) for r in _file()] == [(vieille, SUB)]
    _echeance()
    objets_a_retirer.reprendre()
    assert _file() == [] and s3.lisibles_sans_compte(vieille) == []


def test_un_logo_retire_est_referme(s3):
    org = int(org_store.create_org("o " + uuid.uuid4().hex[:6], created_by=SUB))
    cle, url = _image(s3, "org-logos")
    org_store.set_org_logo(org, url)
    objets_a_retirer.reprendre(objets_a_retirer.poser_logo(org, None, par=SUB))
    assert s3.lisibles_sans_compte(cle) == [] and not _servi(s3, cle) and _file() == []


@pytest.mark.parametrize("quoi", ["avatars", "org-logos"])
def test_deux_remplacements_croises_ne_perdent_pas_l_image_du_milieu(s3, monkeypatch, quoi):
    """Le second attend la fin du premier, et retire l'image que celui-ci vient de poser."""
    import threading
    images = [_image(s3, quoi) for _ in range(3)]
    if quoi == "avatars":
        db.set_avatar_url(SUB, images[0][1])
        module, nom, poser = db, "set_avatar_url", lambda u: objets_a_retirer.poser_avatar(SUB, u)
        lue = lambda: db.get_user(SUB)["avatar_url"]
    else:
        org = int(org_store.create_org("o " + uuid.uuid4().hex[:6], created_by=SUB))
        org_store.set_org_logo(org, images[0][1])
        module, nom = org_store, "set_org_logo"
        poser = lambda u: objets_a_retirer.poser_logo(org, u, par=SUB)
        lue = lambda: org_store.get_org(org)["logo_url"]
    ecrire, dedans, continuer = getattr(module, nom), threading.Event(), threading.Event()

    def ecrit_apres_l_autre(qui, url):
        if url == images[1][1]:
            dedans.set()
            continuer.wait(5)
        return ecrire(qui, url)
    monkeypatch.setattr(module, nom, ecrit_apres_l_autre)
    premier = threading.Thread(target=poser, args=(images[1][1],))
    second = threading.Thread(target=poser, args=(images[2][1],))
    premier.start()
    assert dedans.wait(5)
    second.start()
    second.join(0.5)                    # sans verrou, il aurait déjà fini
    continuer.set()
    premier.join(10), second.join(10)
    objets_a_retirer.reprendre()
    assert lue() == images[2][1] and _file() == []
    assert [_servi(s3, cle) for cle, _ in images] == [False, False, True]


def test_une_image_reprise_par_un_autre_compte_reste(s3):
    """La fusion de deux comptes peut porter la même image sur les deux."""
    autre = SUB + "-autre"
    db.upsert_user(autre, email=f"{autre}@example.test")
    cle, url = _image(s3, "avatars")
    db.set_avatar_url(SUB, url)
    db.set_avatar_url(autre, url)
    objets_a_retirer.reprendre(objets_a_retirer.poser_avatar(SUB, None))
    assert _servi(s3, cle) and s3.lisibles_sans_compte(cle) and _file() == []
    objets_a_retirer.reprendre(objets_a_retirer.poser_avatar(autre, None))
    assert not _servi(s3, cle)


def test_une_url_qui_n_est_pas_la_notre_n_efface_rien():
    assert media_store.cles_de_l_url("https://ailleurs.example/photo.png") == []
    for dossier in ("project-files", "images"):
        assert media_store.cles_de_l_url(f"{_BASE}/{dossier}/1/a/f") == []
    assert media_store.cles_de_l_url("https://b.s3.example/avatars/u%2540x/a.png") == [
        "avatars/u%2540x/a.png", "avatars/u%40x/a.png"]


# ── La reprise : ni bloquée, ni sans fin ────────────────────────────────────────────

def test_dix_refus_d_affilee_arretent_le_passage(s3, pid, caplog):
    cles = [f"app-files/1/{i}/f" for i in range(15)]
    for c in cles:
        s3.poser(c, b"x")
    db.objets_a_retirer.noter(cles, sub=SUB)
    s3.refus["DeleteObject"] = TOUJOURS
    bilan = objets_a_retirer.reprendre()
    assert (bilan.refuses, bilan.non_essayes) == (10, 5) and not bilan.tout
    assert not any(c in caplog.text for c in cles), "le journal ne porte aucune clé"
    # Les refusés attendent leur heure : le passage suivant commence par les autres.
    s3.refus["DeleteObject"] = 0
    assert objets_a_retirer.reprendre().retires == 5
    assert db.objets_a_retirer.compter() == {"en_attente": 10, "deja_refuses": 10,
                                             "encore_publics": 0}


def test_l_attente_double_jusqu_a_un_jour(s3):
    db.objets_a_retirer.noter(["app-files/1/a/f"])
    s3.refus["DeleteObject"] = TOUJOURS
    attentes = []
    for _ in range(7):
        _echeance()
        objets_a_retirer.reprendre()
        with _connect() as conn:
            attentes.append(round(float(conn.execute(
                "SELECT EXTRACT(EPOCH FROM prochain_essai - now()) / 3600 AS h "
                "FROM objets_a_retirer").fetchone()["h"])))
    assert attentes == [1, 2, 4, 8, 16, 24, 24]


def test_un_essai_en_cours_n_est_pas_double(s3):
    db.objets_a_retirer.noter(["app-files/1/a/f"])
    assert db.objets_a_retirer.prendre("app-files/1/a/f")
    assert db.objets_a_retirer.prendre("app-files/1/a/f") is None
    assert not objets_a_retirer.reprendre(["app-files/1/a/f"]).tout, "pas dit retiré"


def test_une_demande_arrivee_pendant_l_essai_n_est_pas_perdue(s3):
    db.objets_a_retirer.noter(["app-files/1/a/f"])
    prise = db.objets_a_retirer.prendre("app-files/1/a/f")
    db.objets_a_retirer.noter(["app-files/1/a/f"])
    db.objets_a_retirer.conclure(prise)
    assert len(_file()) == 1


# ── Les purges ──────────────────────────────────────────────────────────────────────

def _fichier_d_app(s3, jours: int) -> str:
    app = db.apps.create(("user", SUB), None, title="A", manifest={"files": True}, html="",
                         thumbnail=None, by=SUB)
    cle = f"app-files/{app['id']}/{uuid.uuid4().hex}/f"
    s3.poser(cle, b"x")
    f = db.apps.file_add(app["id"], SUB, cle, "f", "text/plain", 1,
                         max_app_bytes=9, max_viewer_bytes=99)
    with _connect() as conn:
        conn.execute("UPDATE app_files SET created_at = now() - make_interval(days => %s) "
                     "WHERE id = %s", (jours, f["id"]))
    return cle


def _piece(s3, jours: int) -> str:
    from oto_mcp.db import copilot
    org = int(org_store.create_org("c " + uuid.uuid4().hex[:6], created_by=SUB))
    i = f"att_{uuid.uuid4().hex}"
    cle = f"copilot-attachments/{SUB}/{i}/f"
    s3.poser(cle, b"x")
    copilot.creer_piece(i, SUB, org, cle, "f", "image/png", 1)
    with _connect() as conn:
        conn.execute("UPDATE copilot_attachments SET created_at = now() - "
                     "make_interval(days => %s) WHERE id = %s", (jours, i))
    return cle


@pytest.mark.parametrize("poser, travail, compte", [
    (_fichier_d_app, "app_files", "purged"), (_piece, "copilot", "attachments")])
def test_une_purge_refusee_garde_les_cles_et_les_compte(s3, poser, travail, compte):
    cles = {poser(s3, 31) for _ in range(3)}
    s3.refus["DeleteObject"] = 2
    out = getattr(maintenance, travail)()
    assert (out[compte], out["refuses"]) == (3, 2)
    restantes = {r["s3_key"] for r in _file()}
    assert len(restantes) == 2 and restantes < cles
    _echeance()
    out = maintenance.app_files()
    assert out["repris"]["retires"] == 2 and out["file"]["en_attente"] == 0
    assert not any(_servi(s3, c) for c in cles)


def test_l_audio_d_une_transcription_ne_fait_pas_echouer_le_travail(s3):
    from oto_mcp import transcription_worker
    cle = "transcription-jobs/1/a/voix.mp3"
    s3.poser(cle, b"x")
    s3.refus["DeleteObject"] = 1
    transcription_worker._purger(cle, 1)
    assert [r["s3_key"] for r in _file()] == [cle] and _servi(s3, cle)
    objets_a_retirer.reprendre()
    assert not _servi(s3, cle) and _file() == []


def test_un_depot_refuse_dont_l_objet_reste_entre_dans_la_file(s3, pid):
    cle = f"project-files/{pid}/a/film.mp4"
    s3.poser(cle, b"x")
    s3.refus["DeleteObjectVersion"] = 1
    db.reserver_gros_depot(pid, "org:1", cle)
    large_uploads._jeter(cle, pid)
    (r,) = _file()
    assert r["toutes_versions"] is True
    objets_a_retirer.reprendre()
    assert cle not in s3.versions and _file() == []


# ── Le stock d'avant ────────────────────────────────────────────────────────────────

def _mise_en_service(il_y_a_jours: int):
    with _connect() as conn:
        conn.execute("INSERT INTO objets_a_retirer_debut (depuis) VALUES "
                     "(now() - make_interval(days => %s))", (il_y_a_jours,))


def test_un_gros_fichier_echu_avant_la_file_reste_meme_si_la_cle_peut_effacer(s3, pid, caplog):
    """La clé reçoit le droit d'effacer : ce qui s'était accumulé ne part pas de lui-même ; un
    fichier échu après suit la règle, toutes versions."""
    vieux = _fichier(s3, pid, versions=2, jours=5)
    _mise_en_service(3)
    neuf = _fichier(s3, pid, versions=2, jours=1)
    assert fichiers_echus.purger() == 1
    fichiers_echus.reprendre()
    assert len(s3.versions[vieux["s3_key"]]) == 2 and db.get_project_file(vieux["id"])
    assert neuf["s3_key"] not in s3.versions and db.get_project_file(neuf["id"]) is None
    assert large_uploads.anciens() == {"fichiers": 1, "depots": 0}
    assert "OTO_EFFACEMENTS_ANCIENS" in caplog.text


def test_le_reglage_ouvre_l_ancien_stock(s3, pid, monkeypatch):
    vieux = _fichier(s3, pid, jours=5)
    assert fichiers_echus.purger() == 0
    monkeypatch.setenv("OTO_EFFACEMENTS_ANCIENS", "1")
    assert fichiers_echus.purger() == 1 and vieux["s3_key"] not in s3.versions


def test_une_base_sans_retard_purge_sans_reglage(s3, pid):
    """Le premier passage traite ce qui vient d'échoir : la marge couvre une heure de boucle."""
    f = _fichier(s3, pid, jours=0)
    assert fichiers_echus.purger() == 1 and f["s3_key"] not in s3.versions
    app, piece = _fichier_d_app(s3, 31), _piece(s3, 31)
    assert maintenance.app_files()["anciens"] == 0
    maintenance.copilot()
    assert not _servi(s3, app) and not _servi(s3, piece)


@pytest.mark.parametrize("poser, travail, anciens", [
    (_fichier_d_app, "app_files", "anciens"), (_piece, "copilot", "attachments_anciens")])
def test_un_fichier_echu_bien_avant_la_file_est_compte(s3, monkeypatch, poser, travail, anciens):
    vieux = poser(s3, 60)
    assert getattr(maintenance, travail)()[anciens] == 1 and _servi(s3, vieux)
    monkeypatch.setenv("OTO_EFFACEMENTS_ANCIENS", "1")
    assert getattr(maintenance, travail)()[anciens] == 0 and not _servi(s3, vieux)


def test_a_blanc_rien_n_est_ecrit(s3):
    _fichier_d_app(s3, 31)
    out = maintenance.app_files(dry_run=True)
    assert (out["purgeables"], out["anciens"], out["depuis"]) == (1, 0, None)
    assert maintenance.copilot(dry_run=True)["depuis"] is None
    with _connect() as conn:
        assert conn.execute("SELECT 1 FROM objets_a_retirer_debut").fetchone() is None


def test_a_blanc_dit_tout_ce_qui_partira_dans_la_journee(s3, pid):
    """La veille d'ouvrir le droit d'effacer : chaque origine, et l'ancien stock à part."""
    _mise_en_service(3)
    _fichier(s3, pid, jours=5)                                    # ancien
    _fichier(s3, pid, jours=1)                                    # échu
    demain, plus_tard = _fichier(s3, pid, jours=0), _fichier(s3, pid, jours=0)
    _fichier_d_app(s3, 60), _piece(s3, 60)                        # anciens
    _fichier_d_app(s3, 31), _piece(s3, 31)
    sans_app = _fichier_d_app(s3, 1)
    _fichier_d_app(s3, 1), _piece(s3, 1)                          # à garder
    with _connect() as conn:
        for f, h in ((demain, 23), (plus_tard, 25)):
            conn.execute("UPDATE project_files SET expires_at = now() + make_interval(hours => "
                         "%s) WHERE id = %s", (h, f["id"]))
        conn.execute("UPDATE app_files SET app_id = NULL WHERE s3_key = %s", (sans_app,))
        conn.execute("UPDATE app_files SET created_at = created_at + interval '26 hours' "
                     "WHERE created_at < now() - interval '30 days' "
                     "AND created_at > now() - interval '32 days'")
    db.objets_a_retirer.noter(["app-files/1/x"])
    avant = maintenance.app_files(dry_run=True)
    assert (avant["purgeables"], avant["anciens"]) == (1, 1)
    assert avant["gros_fichiers_anciens"] == {"fichiers": 1, "depots": 0}
    assert avant["dans_24_h"] == {"gros_fichiers": 2, "depots_abandonnes": 0,
                                  "fichiers_d_app": 2, "pieces_de_l_agent": 1, "file": 1,
                                  "copies_d_images": 0}
    assert len(_file()) == 1, "rien n'est écrit"


@pytest.mark.parametrize("reglage", ["0", "1"])
@pytest.mark.parametrize("travail", ["app_files", "copilot"])
def test_la_date_qui_separe_l_ancien_du_neuf_se_lit_dans_le_resultat(
        s3, monkeypatch, reglage, travail):
    from datetime import datetime, timezone
    monkeypatch.setenv("OTO_EFFACEMENTS_ANCIENS", reglage)
    ecrite = getattr(maintenance, travail)()["depuis"]
    lue = datetime.fromisoformat(ecrite)
    assert lue.utcoffset() == timedelta(0)
    assert abs(datetime.now(timezone.utc) - lue) < timedelta(minutes=1)
    assert getattr(maintenance, travail)(dry_run=True)["depuis"] == ecrite


def test_un_depot_par_parties_ancien_attend(s3, monkeypatch):
    from datetime import datetime, timezone
    abandonnes = []
    maintenant = datetime.now(timezone.utc)
    monkeypatch.setattr(media_store, "depots_multipart", lambda prefix: [
        {"key": k, "upload_id": k, "initiated": maintenant - timedelta(days=j)}
        for k, j in (("vieux", 9), ("echu", 2), ("frais", 0))])
    monkeypatch.setattr(media_store, "abandonner_multipart",
                        lambda key, uid: abandonnes.append(key) or True)
    assert media_store.abandonner_depots_anciens(
        "project-files/", 3600, maintenant - timedelta(days=5)) == 1
    assert abandonnes == ["echu"]
