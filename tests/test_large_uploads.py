"""Gros fichiers de projet déposés par parties, directement au stockage (`large_uploads`).

Sur le VRAI `media_store` (seul le client S3 est faux, il tient l'état multipart) :
- l'ouverture scelle la clé et l'`UploadId` dans le jeton, le client n'en fournit aucun ;
- l'ouverture juge l'EXTENSION du nom rangé (la table des fichiers de projet, réduite aux
  médias : image, audio, vidéo, PDF), jamais le type déclaré ;
- le plafond d'une org (dépôts ouverts, octets actifs) se juge à l'ouverture et à la
  clôture ;
- une partie se demande par son numéro et sa longueur exacte, signée dans l'URL, bornée
  à `part_size`, à 1 000 parties et au plafond ;
- la clôture LISTE les parties côté serveur : trou, taille de partie, plafond refusés
  et réparables avec le même lien ; puis usage unique ;
- un début qui ne passe pas le contrôle d'octets de l'extension : objet retiré, TOUTES
  versions comprises, refus nommé ; tout échec après la consommation du jeton aussi ;
- la longueur d'une partie est signée par le VRAI botocore (`content-length;host`) ;
- un gros fichier ne s'ouvre pas au web ;
- l'identité et l'écriture du projet sont rejugées à chaque étape ;
- la capacité rend le mode d'emploi, la page porte la taille des parties, la CSP
  autorise son script et l'origine du stockage ;
- l'extraction de texte ne télécharge pas un fichier trop gros pour elle.
"""
from __future__ import annotations

import contextlib
import io
import threading
import time
from datetime import datetime, timedelta, timezone

import pytest
from botocore.exceptions import ClientError

from oto_mcp import large_uploads, media_store, upload_tokens

MIB = 1024 * 1024


class _S3:
    """Faux client S3 multipart : objets posés, dépôts ouverts et leurs parties."""

    def __init__(self):
        self.objets: dict[str, dict] = {}
        self.versions: dict[str, list[str]] = {}   # seau versionné : clé → versions
        self.depots: dict[str, dict] = {}
        self.supprimes: list[str] = []

    def create_multipart_upload(self, *, Bucket, Key, **entetes):
        uid = f"up-{len(self.depots) + 1}"
        self.depots[uid] = {"key": Key, "parts": {}, "entetes": entetes,
                            "initie": datetime.now(timezone.utc)}
        return {"UploadId": uid}

    def list_multipart_uploads(self, *, Bucket, Prefix, KeyMarker="", UploadIdMarker=""):
        tous = sorted((d["key"], uid, d["initie"]) for uid, d in self.depots.items()
                      if d["key"].startswith(Prefix))
        tous = [t for t in tous if (t[0], t[1]) > (KeyMarker, UploadIdMarker)]
        page, reste = tous[:2], tous[2:]          # pages de deux : la pagination se lit
        return {"Uploads": [{"Key": k, "UploadId": u, "Initiated": i} for k, u, i in page],
                "IsTruncated": bool(reste),
                "NextKeyMarker": page[-1][0] if page else "",
                "NextUploadIdMarker": page[-1][1] if page else ""}

    def generate_presigned_url(self, op, *, Params, ExpiresIn):
        return (f"https://s3.exemple/{Params['Key']}?op={op}"
                f"&n={Params.get('PartNumber')}&len={Params.get('ContentLength')}"
                f"&X-Amz-Expires={ExpiresIn}")

    def poser_partie(self, uid, n, data):
        self.depots[uid]["parts"][n] = data

    def list_parts(self, *, Bucket, Key, UploadId, PartNumberMarker, MaxParts):
        if UploadId not in self.depots:
            raise ClientError({"Error": {"Code": "NoSuchUpload"}}, "ListParts")
        parts = sorted(self.depots[UploadId]["parts"].items())
        parts = [(n, d) for n, d in parts if n > PartNumberMarker]
        page, reste = parts[:MaxParts], parts[MaxParts:]
        return {"Parts": [{"PartNumber": n, "ETag": f'"e{n}"', "Size": len(d)}
                          for n, d in page],
                "IsTruncated": bool(reste),
                "NextPartNumberMarker": page[-1][0] if page else 0}

    def complete_multipart_upload(self, *, Bucket, Key, UploadId, MultipartUpload):
        d = self.depots.pop(UploadId)
        corps = b"".join(d["parts"][p["PartNumber"]] for p in MultipartUpload["Parts"])
        self.objets[Key] = {"Body": corps, **d["entetes"]}
        vid = f"v{sum(map(len, self.versions.values())) + 1}"
        self.versions.setdefault(Key, []).append(vid)
        return {"VersionId": vid}

    def abort_multipart_upload(self, *, Bucket, Key, UploadId):
        self.depots.pop(UploadId, None)

    def get_object(self, *, Bucket, Key, Range=None):
        corps = self.objets[Key]["Body"]
        if Range:
            debut, fin = Range.removeprefix("bytes=").split("-")
            corps = corps[int(debut):int(fin) + 1]
        return {"Body": io.BytesIO(corps)}

    def delete_object(self, *, Bucket, Key, VersionId=None):
        """Sans version : un marqueur, le contenu reste dans l'historique. Avec : la
        version part pour de bon."""
        self.supprimes.append(Key)
        self.objets.pop(Key, None)
        if VersionId is not None:
            self.versions[Key].remove(VersionId)

    def list_object_versions(self, *, Bucket, Prefix, KeyMarker="", VersionIdMarker=""):
        return {"Versions": [{"Key": k, "VersionId": v}
                             for k, vs in sorted(self.versions.items())
                             if k.startswith(Prefix) for v in vs],
                "DeleteMarkers": [], "IsTruncated": False}

    def get_paginator(self, nom):
        assert nom == "list_object_versions"
        faux = self

        class _P:
            def paginate(self, *, Bucket, Prefix):  # noqa: N803
                return [faux.list_object_versions(Bucket=Bucket, Prefix=Prefix)]
        return _P()

    def head_object(self, *, Bucket, Key):
        if Key not in self.objets:
            raise ClientError({"Error": {"Code": "404"}}, "HeadObject")
        return {"ContentLength": len(self.objets[Key]["Body"])}


@pytest.fixture
def s3(monkeypatch):
    faux = _S3()
    monkeypatch.setattr(media_store, "_get_client", lambda: faux)
    monkeypatch.setattr(media_store, "_bucket", lambda: "media-test")
    monkeypatch.setenv("OTO_MCP_OAUTH_STATE_SECRET", "secret-de-test")
    monkeypatch.setenv("OTO_MCP_LARGE_UPLOAD_PART_BYTES", str(5 * MIB))
    # Le plafond d'org a ses propres tests ; ailleurs, il ne gêne pas.
    monkeypatch.setenv("OTO_MCP_LARGE_UPLOAD_ORG_MAX_OPEN", "100")
    return faux


@pytest.fixture
def monde(monkeypatch, s3):
    """La base et les gardes, faites à la main : on observe ce que la clôture écrit."""
    etat = {"consommes": set(), "fichiers": [], "refus": None, "acces": True,
            "orgs": {}, "actifs": [], "sans_droit": set(), "verrous": [], "places": {}}

    def consommer(jti):
        if jti in etat["consommes"]:
            return False
        etat["consommes"].add(jti)
        return True

    def ajouter(pid, key, filename, **kw):
        row = {"id": 41, "project_id": pid, "s3_key": key, "filename": filename, **kw}
        etat["fichiers"].append(row)
        return row

    def acces(sub, target):
        if not etat["acces"]:
            raise upload_tokens.UploadError(403, "forbidden", "Écriture refusée.")

    monkeypatch.setattr("oto_mcp.db.consume_upload_token", consommer)
    monkeypatch.setattr("oto_mcp.db.add_project_file", ajouter)
    monkeypatch.setattr("oto_mcp.db.log_project_activity", lambda *a, **k: None)
    monkeypatch.setattr("oto_mcp.garde_identite.refus", lambda sub: etat["refus"])
    monkeypatch.setattr(upload_tokens, "check_target_access", acces)
    monkeypatch.setattr("oto_mcp.capabilities.apps_manifeste.org_du_projet",
                        lambda pid: etat["orgs"].get(pid, 1))
    monkeypatch.setattr("oto_mcp.db.project_files_large_active",
                        lambda org: etat["actifs"])
    monkeypatch.setattr("oto_mcp.db.cles_de_fichiers_projet",
                        lambda cles: {f["s3_key"] for f in etat["fichiers"]} & set(cles))

    def droit(org, cle):
        assert cle == "large_project_files"
        return org not in etat["sans_droit"]

    @contextlib.contextmanager
    def verrou(perimetre):
        etat["verrous"].append(perimetre)
        yield

    # Les dépôts ouverts (`large_upload_slots`), faits à la main : clé → (périmètre, âge).
    def ouverts(perimetre, vie_s):
        limite = datetime.now(timezone.utc) - timedelta(seconds=vie_s)
        return sum(1 for p, at in etat["places"].values() if p == perimetre and at > limite)

    def reserver(pid, perimetre, key):
        etat["places"][key] = (perimetre, datetime.now(timezone.utc))
        return len(etat["places"])

    def echus(vie_s):
        limite = datetime.now(timezone.utc) - timedelta(seconds=vie_s)
        return [k for k, (_p, at) in etat["places"].items() if at <= limite]

    monkeypatch.setattr("oto_mcp.db.gros_depots_ouverts", ouverts)
    monkeypatch.setattr("oto_mcp.db.reserver_gros_depot", reserver)
    monkeypatch.setattr("oto_mcp.db.liberer_gros_depot",
                        lambda key: etat["places"].pop(key, None))
    monkeypatch.setattr("oto_mcp.db.gros_depots_echus", echus)
    monkeypatch.setattr("oto_mcp.access.org_has", droit)
    monkeypatch.setattr("oto_mcp.db.verrou_gros_fichiers", verrou)
    return etat


def _cible(**kw):
    return {"kind": "project_file", "project_id": 7, "filename": "film.mp4",
            "title": None, "description": None, "content_type": None, **kw}


def _ouvrir(**kw):
    jeton, _exp, scelle = large_uploads.ouvrir("sub-a", 3, _cible(**kw))
    return large_uploads.verifier(jeton), scelle


MP4 = b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 100


def test_ouverture_scelle_la_cle_et_le_depot(s3, monde):
    payload, scelle = _ouvrir()
    t = payload["target"]
    assert t["key"].startswith("project-files/7/") and t["key"].endswith("/film.mp4")
    assert t["upload_id"] in s3.depots and t["kind"] == "project_file_large"
    assert t["served_type"] == "video/mp4" and t["ext"] == ".mp4"   # la table, par l'extension
    assert s3.depots[t["upload_id"]]["entetes"] == {"ContentType": "video/mp4"}
    assert t["part_size"] == 5 * MIB
    # un jeton d'upload ordinaire ne s'ouvre pas ici, ni l'inverse
    assert upload_tokens.verify(large_uploads.upload_tokens.sign(
        "sub-a", 3, t, typ="upload_large")[0]) is None


@pytest.mark.parametrize("filename", [
    "page.html", "logo.svg", "a.zip", "x.tar", "setup.exe", "blob", "disque.vhdx",
    "rapport.docx",          # un conteneur s'atteste en entier : dépôt ordinaire
    "courrier.eml", "script.py",
    "export.csv", "notes.txt", "data.json",   # le texte passe par le dépôt ordinaire
    "film.mp4.exe", "rapport.pdf.js",    # la dernière extension du nom rangé compte
])
def test_ouverture_hors_liste_refusee_415(s3, monde, filename):
    with pytest.raises(media_store.MediaError) as e:
        _ouvrir(filename=filename, content_type="video/mp4")
    assert (e.value.status, e.value.code) == (415, "file_type")
    assert not s3.depots                  # rien n'est ouvert au stockage


def test_le_type_declare_n_entre_pas_en_compte(s3, monde):
    payload, _ = _ouvrir(filename="page.mp4", content_type="text/html")
    assert payload["target"]["served_type"] == "video/mp4"   # rejugé sur les octets à la clôture
    payload, _ = _ouvrir(filename="film.mp4. ", content_type=None)
    assert payload["target"]["ext"] == ".mp4"                # comme le nom rangé


def test_gros_fichiers_sous_la_table():
    """Chaque extension d'un gros fichier est un MÉDIA de la table (servi en ligne :
    image, audio, vidéo, PDF), aucune n'est refusée."""
    assert media_store.GROS_FICHIER_EXTENSIONS <= set(media_store.PROJECT_FILE_EXTENSIONS)
    assert not media_store.GROS_FICHIER_EXTENSIONS & media_store.EXTENSIONS_REFUSEES
    for ext in media_store.GROS_FICHIER_EXTENSIONS:
        admis = media_store.PROJECT_FILE_EXTENSIONS[ext]
        assert admis.en_ligne and (admis.type == "application/pdf" or
                                   admis.type.split("/")[0] in ("image", "audio", "video")), ext


@pytest.mark.parametrize("ext,debut,ok", [
    (".mp4", MP4, True),
    (".mov", b"\x00\x00\x00\x14ftypqt  " + b"\x00" * 40, True),
    (".mov", b"\x00\x00\x00\x08wide\x00\x00\x00\x10mdat", False),  # la table exige `ftyp`
    (".webm", b"\x1a\x45\xdf\xa3" + b"\x00" * 40, True),
    (".mp3", b"ID3\x04" + b"\x00" * 40, True),
    (".pdf", b"%PDF-1.7\n", True),
    (".png", b"\x89PNG\r\n\x1a\n" + b"\x00" * 40, True),
    (".mp4", b"<!doctype html><script>alert(1)</script>", False),
    (".mp4", b"PK\x03\x04" + b"\x00" * 40, False),
    (".pdf", b"MZ\x90\x00", False),
    (".csv", b"id;nom\n1;A\n", False),        # hors des gros fichiers
    (".docx", b"PK\x03\x04" + b"\x00" * 40, False),   # hors des gros fichiers
])
def test_debut_atteste_le_type(ext, debut, ok):
    assert media_store.debut_atteste(ext, debut) is ok


def test_parcours_complet_deux_parties(s3, monde):
    payload, _ = _ouvrir()
    t = payload["target"]
    url = large_uploads.url_de_partie(payload, 2, 3)
    assert "op=upload_part" in url and "n=2" in url and "len=3" in url   # longueur signée
    s3.poser_partie(t["upload_id"], 1, MP4 + b"\x00" * (5 * MIB - len(MP4)))
    s3.poser_partie(t["upload_id"], 2, b"fin")
    avant = datetime.now(timezone.utc)
    accuse = large_uploads.terminer(payload)
    echeance = accuse.pop("expires_at")
    assert "14 days" in accuse.pop("notice")
    assert accuse == {"ok": True, "kind": "project_file", "filename": "film.mp4",
                      "bytes": 5 * MIB + 3, "parts": 2}
    assert s3.objets[t["key"]]["Body"][:len(MP4)] == MP4
    (row,) = monde["fichiers"]
    assert row["size_bytes"] == 5 * MIB + 3 and row["mime"] == "video/mp4"
    # Rangé avec son échéance : 14 jours après le dépôt, dite dans l'accusé.
    assert timedelta(days=14) - timedelta(minutes=1) < row["expires_at"] - avant \
        < timedelta(days=14, minutes=1)
    assert datetime.fromisoformat(echeance) == row["expires_at"].replace(microsecond=0)
    # usage unique : une seconde clôture est refusée
    with pytest.raises(upload_tokens.UploadError) as e:
        large_uploads.terminer(payload)
    assert e.value.code == "token_already_used"


def test_partie_manquante_se_reprend_avec_le_meme_lien(s3, monde):
    payload, _ = _ouvrir()
    uid = payload["target"]["upload_id"]
    s3.poser_partie(uid, 1, MP4 + b"\x00" * (5 * MIB - len(MP4)))
    s3.poser_partie(uid, 3, b"x")
    with pytest.raises(upload_tokens.UploadError) as e:
        large_uploads.terminer(payload)
    assert e.value.code == "missing_parts" and "[2]" in e.value.message
    assert not monde["consommes"]                    # le lien sert encore
    s3.poser_partie(uid, 2, b"\x00" * (5 * MIB))
    assert large_uploads.terminer(payload)["parts"] == 3


def test_partie_de_mauvaise_taille_refusee(s3, monde):
    payload, _ = _ouvrir()
    uid = payload["target"]["upload_id"]
    s3.poser_partie(uid, 1, MP4)
    s3.poser_partie(uid, 2, b"x")
    with pytest.raises(upload_tokens.UploadError) as e:
        large_uploads.terminer(payload)
    assert e.value.code == "bad_part_size"


def test_rien_recu(s3, monde):
    payload, _ = _ouvrir()
    with pytest.raises(upload_tokens.UploadError) as e:
        large_uploads.terminer(payload)
    assert e.value.code == "empty_body"


def test_plafond_tenu_aux_parties_et_a_la_cloture(s3, monde, monkeypatch):
    monkeypatch.setenv("OTO_MCP_LARGE_UPLOAD_MAX_BYTES", str(8 * MIB))
    payload, _ = _ouvrir()
    with pytest.raises(upload_tokens.UploadError) as e:
        large_uploads.url_de_partie(payload, 3, 1)    # commencerait à 10 Mio
    assert e.value.code == "content_too_large"
    with pytest.raises(upload_tokens.UploadError) as e:
        large_uploads.url_de_partie(payload, 2, 4 * MIB)  # finirait à 9 Mio
    assert e.value.code == "content_too_large"
    assert "len=3145728" in large_uploads.url_de_partie(payload, 2, 3 * MIB)
    with pytest.raises(upload_tokens.UploadError) as e:
        large_uploads.url_de_partie(payload, 0, 1)
    assert e.value.code == "bad_part_number"
    uid = payload["target"]["upload_id"]
    s3.poser_partie(uid, 1, MP4 + b"\x00" * (5 * MIB - len(MP4)))
    s3.poser_partie(uid, 2, b"\x00" * (4 * MIB))
    with pytest.raises(upload_tokens.UploadError) as e:
        large_uploads.terminer(payload)
    assert e.value.code == "content_too_large"


@pytest.mark.parametrize("taille", [None, 0, 5 * MIB + 1])
def test_partie_sans_longueur_ou_trop_longue_refusee(s3, monde, taille):
    payload, _ = _ouvrir()
    with pytest.raises(upload_tokens.UploadError) as e:
        large_uploads.url_de_partie(payload, 1, taille)
    assert (e.value.status, e.value.code) == (400, "bad_part_size")


def test_echec_apres_consommation_retire_l_objet(s3, monde, monkeypatch):
    payload, _ = _ouvrir()
    t = payload["target"]
    s3.poser_partie(t["upload_id"], 1, MP4)

    def base_tombe(*a, **k):
        raise RuntimeError("base injoignable")

    monkeypatch.setattr("oto_mcp.db.add_project_file", base_tombe)
    with pytest.raises(RuntimeError):
        large_uploads.terminer(payload)
    # Le jeton est consommé, plus rien ne rangerait l'objet : il est retiré, versions
    # comprises.
    assert t["key"] not in s3.objets and s3.versions[t["key"]] == []


def test_debut_qui_n_atteste_pas_le_type_est_retire(s3, monde):
    payload, _ = _ouvrir()
    t = payload["target"]
    s3.poser_partie(t["upload_id"], 1, b"<!doctype html><script>alert(1)</script>")
    with pytest.raises(upload_tokens.UploadError) as e:
        large_uploads.terminer(payload)
    assert (e.value.status, e.value.code) == (415, "file_type")
    assert t["key"] not in s3.objets and not monde["fichiers"]
    # La VERSION que la clôture a créée part aussi : rien du contenu refusé ne reste
    # dans l'historique du seau.
    assert s3.versions[t["key"]] == []


def test_acces_rejuge_a_chaque_etape(s3, monde):
    payload, _ = _ouvrir()
    monde["acces"] = False
    for geste in (lambda: large_uploads.url_de_partie(payload, 1, 5 * MIB),
                  lambda: large_uploads.terminer(payload),
                  lambda: large_uploads.abandonner(payload)):
        with pytest.raises(upload_tokens.UploadError) as e:
            geste()
        assert e.value.code == "forbidden"
    monde["acces"], monde["refus"] = True, ("account_paused", "Compte en pause.")
    with pytest.raises(upload_tokens.UploadError) as e:
        large_uploads.url_de_partie(payload, 1, 5 * MIB)
    assert e.value.status == 403 and e.value.code == "account_paused"


def test_abandon_libere_le_depot(s3, monde):
    payload, _ = _ouvrir()
    uid = payload["target"]["upload_id"]
    assert large_uploads.abandonner(payload)["aborted"] is True
    assert uid not in s3.depots
    with pytest.raises(upload_tokens.UploadError) as e:
        large_uploads.terminer(payload)
    assert e.value.code == "token_already_used"


def test_liste_des_parties_paginee(s3):
    uid = media_store.ouvrir_multipart("project-files/7/x/f.bin",
                                       media_store.servi_fichier_projet("video/mp4"), "f.bin")
    for n in range(1, 1001):
        s3.poser_partie(uid, n, b"a")
    s3_list = s3.list_parts
    s3.list_parts = lambda **kw: s3_list(**{**kw, "MaxParts": 300})
    parties = media_store.parties_recues("project-files/7/x/f.bin", uid)
    assert [p["n"] for p in parties] == list(range(1, 1001))


def test_bornes_des_reglages(monkeypatch):
    monkeypatch.delenv("OTO_MCP_LARGE_UPLOAD_MAX_BYTES", raising=False)
    monkeypatch.delenv("OTO_MCP_LARGE_UPLOAD_ORG_MAX_BYTES", raising=False)
    assert large_uploads.max_bytes() == 10 * 1024 * MIB      # 10 Gio par défaut
    assert large_uploads.max_active_bytes_per_org() == 20 * 1024 * MIB
    monkeypatch.setenv("OTO_MCP_LARGE_UPLOAD_PART_BYTES", str(1024))
    assert large_uploads.part_size() == 5 * MIB          # minimum du stockage
    monkeypatch.setenv("OTO_MCP_LARGE_UPLOAD_PART_BYTES", str(100 * MIB + 7))
    assert large_uploads.part_size() == 100 * MIB         # en Mio entiers
    monkeypatch.setenv("OTO_MCP_LARGE_UPLOAD_MAX_BYTES", str(10 ** 15))
    assert large_uploads.max_bytes() == 1000 * 100 * MIB  # 1 000 parties au plus
    monkeypatch.setenv("OTO_MCP_LARGE_UPLOAD_TTL_S", str(10 ** 6))
    assert large_uploads.ttl() == 86400


def test_capacite_rend_le_mode_d_emploi(s3, monde, monkeypatch):
    from oto_mcp.capabilities import uploads as cap
    from oto_mcp.capabilities._types import AuthzDenied
    monkeypatch.setattr("oto_mcp.config.public_base_url", lambda: "https://mcp.exemple")

    class Ctx:
        sub, org_id = "sub-a", 3

    out = cap._upload_url(Ctx(), cap.UploadUrlInput(
        target="project_file", project_id=7, filename="film.mp4", large=True))
    assert out["url"].startswith("https://mcp.exemple/api/upload/large/")
    assert out["part_url"] == out["url"] + "/part/{n}?size={size}"
    assert out["complete_url"] == out["url"] + "/complete"
    assert out["part_size"] == 5 * MIB and out["max_parts"] == 1000
    assert "key" not in out["target"] and "upload_id" not in out["target"]
    assert "dd if=" in out["hint"] and "count=5" in out["hint"]
    cap.UploadUrlOutput(**out)                            # le contrat publié tient
    with pytest.raises(AuthzDenied) as e:
        cap._upload_url(Ctx(), cap.UploadUrlInput(
            target="doc", project_id=7, title="x", large=True))
    assert e.value.code == "large_needs_project_file"


def test_page_et_csp(monkeypatch):
    from oto_mcp.api.upload_page import SCRIPT_UPLOAD_LARGE, upload_page_html
    from oto_mcp.entetes_securite import csp_upload_large, empreinte_script
    page = upload_page_html("file “film.mp4”", "en", part_size=5 * MIB)
    assert f'data-ps="{5 * MIB}"' in page and f"<script>{SCRIPT_UPLOAD_LARGE}</script>" in page
    csp = csp_upload_large(SCRIPT_UPLOAD_LARGE, ["https://s3.fr-par.scw.cloud"])
    assert empreinte_script(SCRIPT_UPLOAD_LARGE) in csp
    assert "connect-src 'self' https://s3.fr-par.scw.cloud" in csp
    # la page ordinaire n'a pas changé
    assert "data-ps" not in upload_page_html("x", "en")


def test_origines_de_depot(monkeypatch):
    monkeypatch.setenv("OTO_MCP_S3_ENDPOINT", "https://s3.fr-par.scw.cloud")
    monkeypatch.setenv("OTO_MCP_S3_BUCKET", "media-test")
    monkeypatch.delenv("OTO_MCP_S3_PUBLIC_BASE_URL", raising=False)
    assert media_store.origines_de_depot() == [
        "https://media-test.s3.fr-par.scw.cloud", "https://s3.fr-par.scw.cloud"]


def test_extraction_ne_telecharge_pas_un_gros_fichier(monkeypatch):
    from oto_mcp import file_extract, file_extract_worker
    ecrits = []
    monkeypatch.setattr("oto_mcp.db.save_extracted_text",
                        lambda fid, **kw: ecrits.append((fid, kw)))
    monkeypatch.setattr(media_store, "fetch_object",
                        lambda *a, **k: pytest.fail("ne doit pas télécharger"))
    statut = file_extract_worker._extract_one({"id": 5, "s3_key": "k", "filename": "f.mp4",
                                            "mime": "video/mp4",
                                            "size_bytes": 3 * 1024 ** 3})
    assert statut == file_extract.UNSUPPORTED
    assert ecrits == [(5, {"status": file_extract.UNSUPPORTED,
                           "detail": "too large to read"})]


def test_cloture_reprise_si_la_base_tombe_juste_apres_la_fermeture(s3, monde, monkeypatch):
    payload, _ = _ouvrir()
    t = payload["target"]
    s3.poser_partie(t["upload_id"], 1, MP4)
    consommer = __import__("oto_mcp.db", fromlist=["x"]).consume_upload_token

    def base_tombe(jti):
        raise RuntimeError("base injoignable")

    monkeypatch.setattr("oto_mcp.db.consume_upload_token", base_tombe)
    with pytest.raises(RuntimeError):
        large_uploads.terminer(payload)
    assert t["key"] in s3.objets and t["upload_id"] not in s3.depots   # déjà fermé
    # la base revient : le MÊME lien range le fichier, sans dépôt à fermer
    monkeypatch.setattr("oto_mcp.db.consume_upload_token", consommer)
    s3.head_object = lambda *, Bucket, Key: {"ContentLength": len(s3.objets[Key]["Body"])}
    accuse = large_uploads.terminer(payload)
    assert accuse["bytes"] == len(MP4) and "parts" not in accuse
    assert len(monde["fichiers"]) == 1


def test_cloture_apres_abandon_refusee(s3, monde):
    payload, _ = _ouvrir()
    s3.abort_multipart_upload(Bucket="b", Key=payload["target"]["key"],
                              UploadId=payload["target"]["upload_id"])
    s3.head_object = lambda *, Bucket, Key: (_ for _ in ()).throw(
        ClientError({"Error": {"Code": "404"}}, "HeadObject"))
    with pytest.raises(upload_tokens.UploadError) as e:
        large_uploads.terminer(payload)
    assert e.value.code == "token_already_used" and not monde["fichiers"]


def test_le_mode_d_emploi_shell_se_lit(s3, monde, monkeypatch):
    from oto_mcp.capabilities import uploads as cap
    monkeypatch.setattr("oto_mcp.config.public_base_url", lambda: "https://mcp.exemple")

    class Ctx:
        sub, org_id = "sub-a", 3

    hint = cap._upload_url(Ctx(), cap.UploadUrlInput(
        target="project_file", project_id=7, filename="film.mp4", large=True))["hint"]
    assert "-H 'Content-Type:'" in hint and '"$(curl -sf "$B/part/$n?size=$L")"' in hint
    assert 'dd if="$F" bs=1M skip=$(( (n-1)*5 )) count=5' in hint
    assert f"L=$(( S - (n-1)*{5 * MIB} )); [ $L -gt {5 * MIB} ] && L={5 * MIB};" in hint


def test_duree_de_garde_reglable_et_bornee(monkeypatch):
    monkeypatch.setenv("OTO_MCP_LARGE_UPLOAD_KEEP_DAYS", "3")
    assert large_uploads.keep_days() == 3
    assert "3 days" in large_uploads.retention_notice()
    assert "3 jours" in large_uploads.retention_notice("fr")
    assert "kept 3 days" in large_uploads.libelle({"filename": "f.mp4"})
    monkeypatch.setenv("OTO_MCP_LARGE_UPLOAD_KEEP_DAYS", "0")
    assert large_uploads.keep_days() == 1
    monkeypatch.delenv("OTO_MCP_LARGE_UPLOAD_KEEP_DAYS")
    assert large_uploads.keep_days() == 14


def test_page_d_upload_dit_la_duree_de_garde():
    from oto_mcp.api.upload_page import upload_page_html
    html = upload_page_html("fichier", "fr", part_size=5 * MIB,
                            notice=large_uploads.retention_notice("fr"))
    # Avant le dépôt ET dans l'accusé affiché après.
    assert html.count("gardés 14 jours") == 2
    assert 'class="avis"' not in upload_page_html("fichier", "fr")


def test_fichiers_echus_retire_objet_puis_ligne(monkeypatch):
    from oto_mcp import fichiers_echus
    ordre = []
    monkeypatch.setattr("oto_mcp.db.project_files_expired", lambda n: [
        {"id": 5, "project_id": 7, "s3_key": "project-files/7/x/film.mp4",
         "filename": "film.mp4", "title": None,
         "expires_at": datetime.now(timezone.utc) - timedelta(days=1)}])
    monkeypatch.setattr("oto_mcp.media_store.supprimer_toutes_versions",
                        lambda k: ordre.append(("objet", k)) or 1)
    monkeypatch.setattr("oto_mcp.db.delete_project_file",
                        lambda i: ordre.append(("ligne", i)) or {"project_id": 7})
    monkeypatch.setattr("oto_mcp.db.log_project_activity",
                        lambda pid, sub, action, detail: ordre.append((action, detail)))
    assert fichiers_echus.purger() == 1
    assert ordre == [("objet", "project-files/7/x/film.mp4"), ("ligne", 5),
                     ("project.file_expired", "film.mp4")]


def test_un_depot_que_plus_aucun_lien_ne_clot_est_abandonne(s3, monde):
    vieux = [_ouvrir()[0]["target"]["upload_id"] for _ in range(3)]
    frais, _ = _ouvrir()
    for uid in vieux:
        s3.depots[uid]["initie"] -= timedelta(seconds=large_uploads.ttl()
                                              + large_uploads.PART_URL_TTL + 3601)
    # Un dépôt hors des fichiers de projet n'est pas le nôtre.
    autre = media_store._get_client().create_multipart_upload(Bucket="b", Key="avatars/x")
    s3.depots[autre["UploadId"]]["initie"] -= timedelta(days=30)
    assert large_uploads.abandonner_depots_echus() == 3
    assert set(s3.depots) == {frais["target"]["upload_id"], autre["UploadId"]}


def test_un_objet_clos_jamais_range_part_avec_sa_place_echue(s3, monde):
    """Une clôture arrêtée entre la fermeture et la ligne laisse un objet clos : passée
    la vie du dépôt, la boucle le retire avec sa place — sauf si un fichier de projet le
    référence."""
    orphelin, _ = _ouvrir()
    range_, _ = _ouvrir()
    for p in (orphelin, range_):
        t = p["target"]
        s3.poser_partie(t["upload_id"], 1, MP4)
        media_store.clore_multipart(t["key"], t["upload_id"],
                                    media_store.parties_recues(t["key"], t["upload_id"]))
    monde["fichiers"].append({"s3_key": range_["target"]["key"]})
    for key in list(monde["places"]):
        per, at = monde["places"][key]
        monde["places"][key] = (per, at - timedelta(seconds=large_uploads._vie_d_un_depot() + 1))
    large_uploads.abandonner_depots_echus()
    assert monde["places"] == {}
    assert orphelin["target"]["key"] not in s3.objets
    assert range_["target"]["key"] in s3.objets


def test_la_place_echue_reste_si_l_objet_n_a_pas_pu_partir(s3, monde, monkeypatch):
    """La boucle retire l'objet D'ABORD : le stockage refuse, la place reste pour la
    passe suivante, qui la libère une fois l'objet parti."""
    payload, _ = _ouvrir()
    t = payload["target"]
    s3.poser_partie(t["upload_id"], 1, MP4)
    media_store.clore_multipart(t["key"], t["upload_id"],
                                media_store.parties_recues(t["key"], t["upload_id"]))
    per, at = monde["places"][t["key"]]
    monde["places"][t["key"]] = (per, at - timedelta(seconds=large_uploads._vie_d_un_depot() + 1))
    retirer = media_store.supprimer_toutes_versions

    def refuse(key):
        raise media_store.MediaError(500, "delete_failed", "refusé")

    monkeypatch.setattr(media_store, "supprimer_toutes_versions", refuse)
    large_uploads.abandonner_depots_echus()
    assert t["key"] in monde["places"] and t["key"] in s3.objets
    monkeypatch.setattr(media_store, "supprimer_toutes_versions", retirer)
    large_uploads.abandonner_depots_echus()
    assert monde["places"] == {} and t["key"] not in s3.objets


@pytest.mark.parametrize("panne", ["liberer", "ligne"])
def test_seule_la_ligne_refusee_retire_l_objet(s3, monde, monkeypatch, panne):
    """Une erreur APRÈS l'écriture de la ligne (validation à l'issue incertaine) ne
    retire rien ; la ligne refusée retire l'objet."""
    payload, _ = _ouvrir()
    t = payload["target"]
    s3.poser_partie(t["upload_id"], 1, MP4)

    def tombe(*a, **k):
        raise RuntimeError("base injoignable")

    cible = ("oto_mcp.db.liberer_gros_depot" if panne == "liberer"
             else "oto_mcp.db.add_project_file")
    monkeypatch.setattr(cible, tombe)
    with pytest.raises(RuntimeError):
        large_uploads.terminer(payload)
    assert (t["key"] in s3.objets) is (panne == "liberer")


def test_abandonner_retire_l_objet_deja_clos(s3, monde):
    payload, _ = _ouvrir()
    t = payload["target"]
    s3.poser_partie(t["upload_id"], 1, MP4)
    media_store.clore_multipart(t["key"], t["upload_id"],
                                media_store.parties_recues(t["key"], t["upload_id"]))
    assert large_uploads.abandonner(payload)["aborted"] is True
    assert t["key"] not in s3.objets and monde["places"] == {}
    with pytest.raises(upload_tokens.UploadError) as e:
        large_uploads.abandonner(payload)
    assert e.value.code == "token_already_used"


def _lecture_en_panne(s3, monkeypatch):
    lire = s3.get_object

    def panne(*, Bucket, Key, Range=None):
        if Range:
            raise RuntimeError("stockage injoignable")
        return lire(Bucket=Bucket, Key=Key, Range=Range)

    monkeypatch.setattr(s3, "get_object", panne, raising=False)
    return lambda: monkeypatch.setattr(s3, "get_object", lire, raising=False)


def test_lecture_du_debut_en_panne_ne_supprime_rien(s3, monde, monkeypatch):
    """Une panne passagère du stockage pendant la lecture du début : rien n'est
    consommé ni retiré, le même lien reprend et range le fichier."""
    payload, _ = _ouvrir()
    t = payload["target"]
    s3.poser_partie(t["upload_id"], 1, MP4)
    retablir = _lecture_en_panne(s3, monkeypatch)
    with pytest.raises(upload_tokens.UploadError) as e:
        large_uploads.terminer(payload)
    assert (e.value.status, e.value.code) == (500, "fetch_failed")
    assert not monde["consommes"] and t["key"] in s3.objets and monde["places"]
    retablir()
    assert large_uploads.terminer(payload)["bytes"] == len(MP4)
    assert len(monde["fichiers"]) == 1


def test_lecture_en_panne_sur_une_cloture_rejouee_ne_supprime_rien(s3, monde, monkeypatch):
    """Une clôture REJOUÉE après succès, pendant une panne de lecture : le fichier rangé
    et son objet restent."""
    payload, _ = _ouvrir()
    t = payload["target"]
    s3.poser_partie(t["upload_id"], 1, MP4)
    large_uploads.terminer(payload)
    s3.head_object = lambda *, Bucket, Key: {"ContentLength": len(s3.objets[Key]["Body"])}
    _lecture_en_panne(s3, monkeypatch)
    with pytest.raises(upload_tokens.UploadError) as e:
        large_uploads.terminer(payload)
    assert e.value.code == "fetch_failed"
    assert t["key"] in s3.objets and len(monde["fichiers"]) == 1


def test_la_boucle_abandonne_les_depots_echus(monkeypatch):
    import asyncio
    from oto_mcp import fichiers_echus
    appels = []
    monkeypatch.setattr(fichiers_echus, "purger", lambda lot: 0)
    monkeypatch.setattr(large_uploads, "abandonner_depots_echus",
                        lambda: appels.append("abandon") or 0)

    async def stop(_):
        raise asyncio.CancelledError

    monkeypatch.setattr(fichiers_echus.asyncio, "sleep", stop)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(fichiers_echus.run_fichiers_echus_loop())
    assert appels == ["abandon"]


def test_fichier_echu_dont_le_stockage_refuse_garde_sa_ligne(monkeypatch):
    from oto_mcp import fichiers_echus
    monkeypatch.setattr("oto_mcp.db.project_files_expired", lambda n: [
        {"id": 5, "project_id": 7, "s3_key": "k", "filename": "f.mp4", "title": None,
         "expires_at": datetime.now(timezone.utc) - timedelta(days=1)}])

    def refuse(k):
        raise media_store.MediaError(500, "delete_failed", "refusé")

    monkeypatch.setattr("oto_mcp.media_store.supprimer_toutes_versions", refuse)
    monkeypatch.setattr("oto_mcp.db.delete_project_file",
                        lambda i: pytest.fail("la ligne doit rester pour le tour suivant"))
    assert fichiers_echus.purger() == 0      # rien de retiré : la boucle dort, puis reprend


def test_supprimer_toutes_versions_retire_versions_et_marqueurs(s3):
    s3.versions = {"project-files/7/a/f.mp4": ["v1", "v2"],
                   "project-files/7/a/f.mp4.bak": ["v9"]}         # même préfixe, autre clé
    s3.objets["project-files/7/a/f.mp4"] = {"Body": b"x"}
    assert media_store.supprimer_toutes_versions("project-files/7/a/f.mp4") == 2
    assert s3.versions == {"project-files/7/a/f.mp4": [],
                           "project-files/7/a/f.mp4.bak": ["v9"]}


# ── Le plafond d'une org ────────────────────────────────────────────────────────────

def test_plafond_des_depots_ouverts_par_org(s3, monde, monkeypatch):
    monkeypatch.delenv("OTO_MCP_LARGE_UPLOAD_ORG_MAX_OPEN")
    assert large_uploads.max_open_per_org() == 3          # le défaut
    monde["orgs"] = {7: 1, 8: 1, 9: 2}
    for pid in (7, 8, 7):
        _ouvrir(project_id=pid)
    with pytest.raises(upload_tokens.UploadError) as e:
        _ouvrir(project_id=8)
    assert (e.value.status, e.value.code) == (429, "too_many_large_uploads")
    assert len(s3.depots) == 3                       # rien de plus n'est ouvert
    _ouvrir(project_id=9)                            # une autre org a son propre plafond
    # Un dépôt que plus aucun lien ne peut clore ne compte plus.
    vieux = next(iter(monde["places"]))
    perimetre, at = monde["places"][vieux]
    monde["places"][vieux] = (perimetre,
                              at - timedelta(seconds=large_uploads._vie_d_un_depot() + 1))
    _ouvrir(project_id=8)
    monkeypatch.setenv("OTO_MCP_LARGE_UPLOAD_ORG_MAX_OPEN", "10")
    _ouvrir(project_id=7)


def test_plafond_des_octets_actifs_a_l_ouverture(s3, monde, monkeypatch):
    monkeypatch.setenv("OTO_MCP_LARGE_UPLOAD_ORG_MAX_BYTES", str(20 * MIB))
    monde["orgs"] = {7: 1, 3: 1, 4: 2}
    monde["actifs"] = [{"project_id": 3, "size_bytes": 12 * MIB},
                       {"project_id": 4, "size_bytes": 50 * MIB}]   # une autre org
    _ouvrir()                                         # 12 Mio < 20 Mio
    monde["actifs"].append({"project_id": 3, "size_bytes": 8 * MIB})
    with pytest.raises(upload_tokens.UploadError) as e:
        _ouvrir()
    assert (e.value.status, e.value.code) == (413, "large_files_quota_exceeded")


def test_plafond_des_octets_actifs_a_la_cloture(s3, monde, monkeypatch):
    monkeypatch.setenv("OTO_MCP_LARGE_UPLOAD_ORG_MAX_BYTES", str(20 * MIB))
    payload, _ = _ouvrir()
    t = payload["target"]
    s3.poser_partie(t["upload_id"], 1, MP4 + b"\x00" * (5 * MIB - len(MP4)))
    s3.poser_partie(t["upload_id"], 2, b"\x00" * MIB)
    monde["actifs"] = [{"project_id": 7, "size_bytes": 15 * MIB}]   # 15 + 6 > 20
    with pytest.raises(upload_tokens.UploadError) as e:
        large_uploads.terminer(payload)
    assert (e.value.status, e.value.code) == (413, "large_files_quota_exceeded")
    # Rien n'est clos ni consommé : le même lien reprend quand la place se libère.
    assert t["upload_id"] in s3.depots and not monde["consommes"]
    monde["actifs"] = []
    assert large_uploads.terminer(payload)["bytes"] == 6 * MIB


def test_le_mint_rend_le_refus_du_plafond(s3, monde, monkeypatch):
    from oto_mcp.capabilities import uploads as cap
    from oto_mcp.capabilities._types import AuthzDenied
    monkeypatch.setattr("oto_mcp.config.public_base_url", lambda: "https://mcp.exemple")
    monkeypatch.setenv("OTO_MCP_LARGE_UPLOAD_ORG_MAX_OPEN", "1")

    class Ctx:
        sub, org_id = "sub-a", 3

    entree = cap.UploadUrlInput(target="project_file", project_id=7, filename="film.mp4",
                                large=True)
    cap._upload_url(Ctx(), entree)
    with pytest.raises(AuthzDenied) as e:
        cap._upload_url(Ctx(), entree)
    assert (e.value.status, e.value.code) == (429, "too_many_large_uploads")


# ── La longueur signée, sur le VRAI botocore (hors ligne : une présignature n'appelle
#    personne) ────────────────────────────────────────────────────────────────────────

def test_la_longueur_de_la_partie_est_dans_la_signature(monkeypatch):
    from urllib.parse import parse_qs, urlsplit
    monkeypatch.setenv("OTO_MCP_S3_ENDPOINT", "https://s3.fr-par.scw.cloud")
    monkeypatch.setenv("OTO_MCP_S3_ACCESS_KEY", "SCWEXEMPLEEXEMPLE000")
    monkeypatch.setenv("OTO_MCP_S3_SECRET_KEY", "secret-de-test-" + "x" * 25)
    monkeypatch.setenv("OTO_MCP_S3_BUCKET", "media-test")
    monkeypatch.setattr(media_store, "_client", None)
    url = media_store.presign_partie("project-files/7/a/film.mp4", "up-1", 3, 4096,
                                     expiry=large_uploads.PART_URL_TTL)
    q = parse_qs(urlsplit(url).query)
    assert q["X-Amz-SignedHeaders"] == ["content-length;host"]
    assert q["X-Amz-Expires"] == [str(large_uploads.PART_URL_TTL)]
    assert q["partNumber"] == ["3"] and q["uploadId"] == ["up-1"]
    assert "X-Amz-Signature" in q


# ── Un gros fichier ne s'ouvre pas au web ────────────────────────────────────────────

def test_un_gros_fichier_ne_s_ouvre_pas_au_web(monkeypatch):
    from oto_mcp.capabilities import media_and_files as M
    from oto_mcp.capabilities._types import AuthzDenied, ResolvedCtx
    import oto_mcp.ownership as ownership
    fichier = {"id": 1, "project_id": 7, "s3_key": "project-files/7/a/film.mp4",
               "title": None, "filename": "film.mp4",
               "expires_at": datetime.now(timezone.utc) + timedelta(days=3)}
    monkeypatch.setattr(M, "_org_context", lambda *a, **k: None)
    monkeypatch.setattr(M.db, "get_project_file", lambda fid: dict(fichier))
    monkeypatch.setattr(ownership, "can_access", lambda *a, **k: True)
    monkeypatch.setattr(ownership, "can_publish", lambda *a, **k: True)
    monkeypatch.setattr(media_store, "make_public",
                        lambda k: pytest.fail("aucune ACL publique sur un gros fichier"))
    with pytest.raises(AuthzDenied) as e:
        M._file_public(ResolvedCtx(sub="u1", org_id=42),
                       M.ProjectFilePublicInput(project_id=7, file_id=1, public=True))
    assert (e.value.status, e.value.code) == (409, "large_file_not_public")
    # Refermer reste possible.
    monkeypatch.setattr(media_store, "make_private", lambda k: None)
    monkeypatch.setattr(M.db, "set_project_file_public", lambda *a, **k: dict(fichier))
    monkeypatch.setattr(M, "fichier_signe", lambda r: r)
    monkeypatch.setattr(M.db, "log_project_activity", lambda *a, **k: None)
    assert M._file_public(ResolvedCtx(sub="u1", org_id=42), M.ProjectFilePublicInput(
        project_id=7, file_id=1, public=False))["ok"] is True


# ── Le droit déclaré `large_project_files` (fermé par défaut, ouvert org par org) ──────

def test_le_droit_est_ferme_par_defaut():
    import importlib.util
    from pathlib import Path

    from oto_mcp import access, entitlements_catalogue as catalogue
    chemin = Path(__file__).resolve().parents[1] / "scripts" / "defauts_des_droits.py"
    spec = importlib.util.spec_from_file_location("defauts_des_droits", chemin)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    defauts = module.defauts
    assert catalogue.droit("large_project_files").genre is catalogue.Genre.OUI_NON
    assert access.defaut_du_droit("large_project_files") == 0       # banc (conftest)
    assert defauts()["large_project_files"] == 0                    # instance historique


def test_sans_le_droit_rien_n_est_ouvert(s3, monde):
    monde["orgs"] = {7: 5}
    monde["sans_droit"] = {5}
    with pytest.raises(upload_tokens.UploadError) as e:
        _ouvrir()
    assert (e.value.status, e.value.code) == (403, "large_files_not_enabled")
    assert not s3.depots
    # Le droit est jugé sur l'org OÙ VIT LE PROJET, pas sur celle de l'appel (3).
    monde["sans_droit"] = {3}
    _ouvrir()


def test_un_projet_sans_org_n_a_jamais_le_droit(s3, monde):
    monde["orgs"] = {7: None}
    with pytest.raises(upload_tokens.UploadError) as e:
        _ouvrir()
    assert (e.value.status, e.value.code) == (403, "large_files_not_enabled")
    assert not s3.depots


def test_le_mint_rend_le_refus_du_droit(s3, monde, monkeypatch):
    from oto_mcp.capabilities import uploads as cap
    from oto_mcp.capabilities._types import AuthzDenied
    monkeypatch.setattr("oto_mcp.config.public_base_url", lambda: "https://mcp.exemple")
    monde["sans_droit"] = {1}

    class Ctx:
        sub, org_id = "sub-a", 3

    with pytest.raises(AuthzDenied) as e:
        cap._upload_url(Ctx(), cap.UploadUrlInput(
            target="project_file", project_id=7, filename="film.mp4", large=True))
    assert (e.value.status, e.value.code) == (403, "large_files_not_enabled")


def test_droit_retire_pendant_le_depot(s3, monde):
    payload, _ = _ouvrir()
    t = payload["target"]
    s3.poser_partie(t["upload_id"], 1, MP4)
    monde["sans_droit"] = {1}
    with pytest.raises(upload_tokens.UploadError) as e:
        large_uploads.terminer(payload)
    assert (e.value.status, e.value.code) == (403, "large_files_not_enabled")
    # Le dépôt s'arrête là : jeton consommé, parties libérées, rien de rangé.
    assert payload["jti"] in monde["consommes"]
    assert t["upload_id"] not in s3.depots and not monde["fichiers"]
    assert t["key"] not in s3.objets


def test_le_verrou_de_l_org_tient_ouverture_et_cloture(s3, monde):
    monde["orgs"] = {7: 5}
    payload, _ = _ouvrir()
    assert monde["verrous"] == ["org:5"]
    assert [p for p, _at in monde["places"].values()] == ["org:5"]   # dépôt compté
    s3.poser_partie(payload["target"]["upload_id"], 1, MP4)
    large_uploads.terminer(payload)
    assert monde["verrous"] == ["org:5", "org:5"]
    assert monde["places"] == {}                     # clos : il ne compte plus


def test_abandon_et_refus_liberent_la_place(s3, monde):
    payload, _ = _ouvrir()
    assert len(monde["places"]) == 1
    large_uploads.abandonner(payload)
    assert monde["places"] == {}
    payload, _ = _ouvrir()
    s3.poser_partie(payload["target"]["upload_id"], 1, b"<!doctype html>")
    with pytest.raises(upload_tokens.UploadError):
        large_uploads.terminer(payload)
    assert monde["places"] == {}


def test_un_echec_du_stockage_a_l_ouverture_libere_la_place(s3, monde, monkeypatch):
    def panne(*a, **k):
        raise media_store.MediaError(500, "upload_failed", "panne")

    monkeypatch.setattr(media_store, "ouvrir_multipart", panne)
    with pytest.raises(media_store.MediaError):
        _ouvrir()
    assert monde["places"] == {}


def test_verrou_occupe_refus_nomme_et_le_meme_lien_reprend(s3, monde, monkeypatch):
    from oto_mcp import db
    occupe = {"fois": 1}

    @contextlib.contextmanager
    def verrou(perimetre):
        if occupe["fois"]:
            occupe["fois"] -= 1
            raise db.VerrouOccupe(perimetre)
        yield

    payload, _ = _ouvrir()
    t = payload["target"]
    s3.poser_partie(t["upload_id"], 1, MP4)
    monkeypatch.setattr("oto_mcp.db.verrou_gros_fichiers", verrou)
    with pytest.raises(upload_tokens.UploadError) as e:
        large_uploads.terminer(payload)
    assert (e.value.status, e.value.code) == (429, "large_upload_busy")
    # Rien n'est consommé ni retiré : l'objet clos attend la reprise.
    assert not monde["consommes"] and t["key"] in s3.objets and not monde["fichiers"]
    assert large_uploads.terminer(payload)["bytes"] == len(MP4)
    assert len(monde["fichiers"]) == 1


def test_place_prise_entre_le_jugement_et_l_ecriture(s3, monde, monkeypatch):
    """Le plafond se rejuge sous le verrou : la place prise entre-temps par une autre
    clôture de l'org, ce dépôt n'est pas rangé et son objet ne reste pas."""
    monkeypatch.setenv("OTO_MCP_LARGE_UPLOAD_ORG_MAX_BYTES", str(20 * MIB))
    payload, _ = _ouvrir()
    t = payload["target"]
    s3.poser_partie(t["upload_id"], 1, MP4 + b"\x00" * (5 * MIB - len(MP4)))

    @contextlib.contextmanager
    def verrou(perimetre):
        monde["actifs"] = [{"project_id": 7, "size_bytes": 18 * MIB}]
        yield

    monkeypatch.setattr("oto_mcp.db.verrou_gros_fichiers", verrou)
    with pytest.raises(upload_tokens.UploadError) as e:
        large_uploads.terminer(payload)
    assert (e.value.status, e.value.code) == (413, "large_files_quota_exceeded")
    assert "discarded" in e.value.message
    assert payload["jti"] in monde["consommes"] and not monde["fichiers"]
    assert s3.versions.get(t["key"]) in (None, []) and t["key"] not in s3.objets


def test_la_reprise_rejuge_le_plafond(s3, monde, monkeypatch):
    monkeypatch.setenv("OTO_MCP_LARGE_UPLOAD_ORG_MAX_BYTES", str(20 * MIB))
    payload, _ = _ouvrir()
    t = payload["target"]
    s3.poser_partie(t["upload_id"], 1, MP4 + b"\x00" * (5 * MIB - len(MP4)))
    # Une clôture précédente a fermé le dépôt sans ranger la ligne.
    media_store.clore_multipart(t["key"], t["upload_id"],
                                media_store.parties_recues(t["key"], t["upload_id"]))
    monde["actifs"] = [{"project_id": 7, "size_bytes": 18 * MIB}]
    with pytest.raises(upload_tokens.UploadError) as e:
        large_uploads.terminer(payload)
    assert (e.value.status, e.value.code) == (413, "large_files_quota_exceeded")
    monde["actifs"] = []
    assert large_uploads.terminer(payload)["bytes"] == 5 * MIB


def test_le_refus_du_plafond_ne_dit_que_le_plafond(s3, monde, monkeypatch):
    monkeypatch.setenv("OTO_MCP_LARGE_UPLOAD_ORG_MAX_BYTES", str(20 * MIB))
    monde["actifs"] = [{"project_id": 7, "size_bytes": 20 * MIB + 12345}]
    with pytest.raises(upload_tokens.UploadError) as e:
        _ouvrir()
    assert str(20 * MIB) in e.value.message
    assert str(20 * MIB + 12345) not in e.value.message


def test_un_depot_compte_tant_qu_un_lien_peut_le_clore(s3, monde, monkeypatch):
    """La même borne pour compter et pour abandonner : la vie d'un jeton, d'une URL de
    partie et une heure de marge (26 h par défaut), pas 24 h."""
    monkeypatch.setenv("OTO_MCP_LARGE_UPLOAD_ORG_MAX_OPEN", "1")
    vieux = _ouvrir()[0]["target"]["key"]

    def vieillir(heures):
        p, at = monde["places"][vieux]
        monde["places"][vieux] = (p, at - timedelta(hours=heures))

    vieillir(25)
    with pytest.raises(upload_tokens.UploadError) as e:
        _ouvrir()
    assert e.value.code == "too_many_large_uploads"
    vieillir(2)                                      # 27 h : plus clôturable
    _ouvrir()


# ── Toutes les voies de suppression d'un fichier de projet passent par UNE fonction ─────

def test_retirer_fichier_projet_selon_le_genre(s3, monkeypatch):
    s3.versions = {"project-files/7/a/film.mp4": ["v1", "v2"]}
    s3.objets["project-files/7/a/film.mp4"] = {"Body": b"x"}
    gros = {"id": 1, "s3_key": "project-files/7/a/film.mp4",
            "expires_at": datetime.now(timezone.utc)}
    assert media_store.retirer_fichier_projet(gros) is True
    assert s3.versions["project-files/7/a/film.mp4"] == []
    cles = []
    monkeypatch.setattr(media_store, "delete_by_key", cles.append)
    assert media_store.retirer_fichier_projet(
        {"id": 2, "s3_key": "project-files/7/b/doc.pdf", "expires_at": None}) is True
    assert cles == ["project-files/7/b/doc.pdf"]

    def refuse(k):
        raise media_store.MediaError(500, "delete_failed", "refusé")

    monkeypatch.setattr(media_store, "supprimer_toutes_versions", refuse)
    assert media_store.retirer_fichier_projet(gros) is False


def test_un_gros_fichier_part_objet_d_abord_puis_ligne(monkeypatch):
    ordre = []
    monkeypatch.setattr(media_store, "retirer_fichier_projet",
                        lambda f: ordre.append("objet") or True)
    monkeypatch.setattr("oto_mcp.db.delete_project_file",
                        lambda i: ordre.append("ligne") or {"project_id": 7})
    gros = {"id": 1, "s3_key": "k", "expires_at": datetime.now(timezone.utc)}
    assert large_uploads.supprimer_fichier_projet(gros) is True
    assert ordre == ["objet", "ligne"]
    ordre.clear()
    assert large_uploads.supprimer_fichier_projet({**gros, "expires_at": None}) is True
    assert ordre == ["ligne", "objet"]
    # Le stockage refuse : la ligne d'un gros fichier reste.
    ordre.clear()
    monkeypatch.setattr(media_store, "retirer_fichier_projet", lambda f: False)
    assert large_uploads.supprimer_fichier_projet(gros) is False and ordre == []


def test_la_route_de_suppression_passe_par_la_voie_commune(monkeypatch):
    from oto_mcp.capabilities import media_and_files as M
    from oto_mcp.capabilities._types import AuthzDenied, ResolvedCtx
    fichier = {"id": 1, "project_id": 7, "s3_key": "project-files/7/a/film.mp4",
               "title": None, "filename": "film.mp4",
               "expires_at": datetime.now(timezone.utc)}
    voie = []
    monkeypatch.setattr(M, "_fichier", lambda ctx, pid, fid: dict(fichier))
    monkeypatch.setattr(M.db, "log_project_activity", lambda *a, **k: None)
    monkeypatch.setattr(large_uploads, "supprimer_fichier_projet",
                        lambda f: voie.append(f["s3_key"]) or True)
    assert M._file_delete(ResolvedCtx(sub="u1", org_id=42),
                          M.ProjectFileInput(project_id=7, file_id=1)) == {"ok": True}
    assert voie == [fichier["s3_key"]]
    monkeypatch.setattr(large_uploads, "supprimer_fichier_projet", lambda f: False)
    with pytest.raises(AuthzDenied) as e:
        M._file_delete(ResolvedCtx(sub="u1", org_id=42),
                       M.ProjectFileInput(project_id=7, file_id=1))
    assert (e.value.status, e.value.code) == (500, "delete_failed")


def test_fichier_echu_depuis_plus_d_un_jour_alerte(monkeypatch, caplog):
    import logging
    from oto_mcp import fichiers_echus
    monkeypatch.setattr("oto_mcp.db.project_files_expired", lambda n: [
        {"id": 5, "project_id": 7, "s3_key": "k", "filename": "f.mp4", "title": None,
         "expires_at": datetime.now(timezone.utc) - timedelta(days=2), "en_retard": True}])
    monkeypatch.setattr(large_uploads, "supprimer_fichier_projet", lambda f: False)
    with caplog.at_level(logging.ERROR, logger="oto_mcp.fichiers_echus"):
        assert fichiers_echus.purger() == 0
    assert any("plus de 24 h" in r.getMessage() for r in caplog.records)


def test_une_seule_fonction_retire_la_ligne_d_un_fichier_de_projet():
    """Garde mécanique : `delete_project_file` et `retirer_fichier_projet` ne s'appellent
    que depuis `large_uploads.supprimer_fichier_projet` — une voie neuve de suppression
    ne peut pas oublier l'ordre ni les versions d'un gros fichier."""
    import ast
    from pathlib import Path
    racine = Path(__file__).resolve().parents[1] / "oto_mcp"
    appelants: dict = {"delete_project_file": set(), "retirer_fichier_projet": set(),
                       "supprimer_fichier_projet": set()}
    for chemin in racine.rglob("*.py"):
        arbre = ast.parse(chemin.read_text(encoding="utf-8"))
        for fn in ast.walk(arbre):
            if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            for n in ast.walk(fn):
                if isinstance(n, ast.Call):
                    nom = (n.func.attr if isinstance(n.func, ast.Attribute)
                           else getattr(n.func, "id", None))
                    if nom in appelants:
                        appelants[nom].add(f"{chemin.relative_to(racine)}:{fn.name}")
    seule = {"large_uploads.py:supprimer_fichier_projet"}
    assert appelants["delete_project_file"] == seule
    assert appelants["retirer_fichier_projet"] == seule
    assert appelants["supprimer_fichier_projet"] >= {
        "capabilities/project_files.py:_project_files",
        "capabilities/media_and_files.py:_file_delete",
        "fichiers_echus.py:purger"}


# ── Sur la vraie base : le verrou, la table des dépôts ouverts, le pool ───────────────

@pytest.fixture
def base_reelle(s3, monkeypatch, live):
    """Une org qui a le droit, un projet à elle, les gardes d'identité et d'accès
    ouvertes ; tout le reste (droit, octets, dépôts ouverts, jeton, ligne) est la vraie
    base. Rend `(org, projet)`."""
    import uuid
    from oto_mcp import db
    from oto_mcp.db import _connect
    from oto_mcp.db import entitlements as db_entitlements
    with _connect() as conn:
        org = conn.execute("INSERT INTO orgs (name) VALUES (%s) RETURNING id",
                           ("org " + uuid.uuid4().hex[:6],)).fetchone()["id"]
    db_entitlements.grant(org, "large_project_files", "contract", value=1)
    pid = db.create_project("org", str(org), "Projet " + uuid.uuid4().hex[:6])
    monkeypatch.setattr("oto_mcp.capabilities.apps_manifeste.org_du_projet",
                        lambda p: org)
    monkeypatch.setattr("oto_mcp.garde_identite.refus", lambda sub: None)
    monkeypatch.setattr(upload_tokens, "check_target_access", lambda sub, target: None)
    return org, pid


@contextlib.contextmanager
def _pool_de(n: int, monkeypatch):
    """Un pool NEUF de `n` connexions le temps du bloc ; l'ancien remis à la sortie."""
    from oto_mcp.db import _conn as dbconn
    pool_avant = dbconn._pool
    dbconn._pool = None
    monkeypatch.setenv("OTO_MCP_DB_POOL_MAX", str(n))
    monkeypatch.setenv("OTO_MCP_DB_POOL_TIMEOUT", "3")
    try:
        yield
    finally:
        if dbconn._pool is not None:
            dbconn._pool.close()
        dbconn._pool = pool_avant


def _ensemble(gestes) -> list:
    """Lance les gestes au même instant ; rend l'issue de chacun (« ok », le code du
    refus, ou le nom de l'exception)."""
    depart = threading.Barrier(len(gestes))
    issues: list = []

    def jouer(geste):
        depart.wait()
        try:
            geste()
            issues.append("ok")
        except upload_tokens.UploadError as e:
            issues.append(e.code)
        except Exception as e:  # noqa: BLE001 — le banc nomme ce qui a échoué
            issues.append(type(e).__name__)

    fils = [threading.Thread(target=jouer, args=(g,)) for g in gestes]
    for f in fils:
        f.start()
    for f in fils:
        f.join(60)
    return issues


def test_ouvertures_simultanees_comptees_en_base(s3, base_reelle, monkeypatch):
    """Plafond d'un dépôt ouvert, quatre ouvertures au même instant, et une liste du
    stockage EN RETARD (elle ne montre aucun dépôt) : le compte se fait en base, sous le
    verrou de l'org, avec la ligne du dépôt — une seule ouverture passe."""
    org, pid = base_reelle
    monkeypatch.setenv("OTO_MCP_LARGE_UPLOAD_ORG_MAX_OPEN", "1")
    monkeypatch.setattr(media_store, "depots_multipart", lambda prefix: [])
    issues = _ensemble([lambda i=i: large_uploads.ouvrir(
        "sub-a", org, _cible(project_id=pid, filename=f"film{i}.mp4")) for i in range(4)])
    assert issues.count("ok") == 1, issues
    assert set(issues) <= {"ok", "too_many_large_uploads", "large_upload_busy"}, issues
    assert len(s3.depots) == 1                       # un seul dépôt ouvert au stockage


def test_clotures_concurrentes_avec_un_pool_reduit(s3, base_reelle, monkeypatch):
    """Pool de DEUX connexions, six clôtures simultanées d'une même org : le verrou est
    pris dans la transaction d'écriture, les lectures et l'écriture qu'il couvre la
    réutilisent — aucune clôture n'attend une seconde connexion. Toutes rangent leur
    ligne (ou, au pire, un refus `large_upload_busy` nommé), jamais une attente du pool
    épuisé."""
    from oto_mcp import db
    org, pid = base_reelle
    payloads = []
    for i in range(6):
        jeton, _exp, scelle = large_uploads.ouvrir(
            "sub-a", org, _cible(project_id=pid, filename=f"clip{i}.mp4"))
        payloads.append(large_uploads.verifier(jeton))
        s3.poser_partie(scelle["upload_id"], 1, MP4)
    with _pool_de(2, monkeypatch):
        issues = _ensemble([lambda p=p: large_uploads.terminer(p) for p in payloads])
    assert set(issues) <= {"ok", "large_upload_busy"}, issues
    assert issues.count("ok") >= 1
    assert len(db.list_project_files(pid)) == issues.count("ok")
    # Chaque dépôt rangé ne compte plus parmi les ouverts.
    assert db.gros_depots_ouverts(f"org:{org}", 3600) == 6 - issues.count("ok")


def test_octets_actifs_lus_pour_l_org_seule(s3, base_reelle):
    """Les octets actifs d'une org se lisent en base pour ses projets (org, équipe,
    compte), pas pour tous les gros fichiers de la plateforme."""
    import uuid
    from datetime import datetime as dt, timedelta as td, timezone as tz
    from oto_mcp import db
    from oto_mcp.db import _connect
    org, pid = base_reelle
    with _connect() as conn:
        autre = conn.execute("INSERT INTO orgs (name) VALUES (%s) RETURNING id",
                             ("org " + uuid.uuid4().hex[:6],)).fetchone()["id"]
    pid_autre = db.create_project("org", str(autre), "Projet " + uuid.uuid4().hex[:6])
    demain = dt.now(tz.utc) + td(days=1)
    db.add_project_file(pid, f"project-files/{pid}/a/f.mp4", "f.mp4", size_bytes=10,
                        expires_at=demain)
    db.add_project_file(pid_autre, f"project-files/{pid_autre}/b/g.mp4", "g.mp4",
                        size_bytes=99, expires_at=demain)
    lus = {(int(f["project_id"]), int(f["size_bytes"]))
           for f in db.project_files_large_active(org)}
    assert (pid, 10) in lus and (pid_autre, 99) not in lus
