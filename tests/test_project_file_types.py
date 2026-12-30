"""Les fichiers qu'un PROJET accepte — table explicite par extension, chaque extension
liée au contrôle de ses octets (CASA 5.2.1).

Trois chemins rangent un fichier dans un projet ; tous passent par
`media_store.type_de_fichier_projet` et refusent 415 `file_type` une extension hors de
`media_store.PROJECT_FILE_EXTENSIONS`, ou des octets qui ne sont pas ceux de l'extension :

1. le dépôt du tableau de bord, `POST /api/me/projects/{id}/files` ;
2. le lien signé, `PUT|POST /api/upload/{token}` target=project_file — jugé AVANT la
   consommation du jeton (un refus ne brûle pas le lien) ;
3. `oto_import` target=project_file, par `upload_tokens.deposer_fichier_projet`.

Ce qui est tenu : le type déclaré n'entre jamais dans la décision ; une extension admise
dont les octets sont les siens passe sur chaque surface ; ce qu'un double-clic lance
sous Windows et le SVG sont refusés quels que soient les octets ; hors image, PDF, audio
et vidéo, un fichier est écrit ET signé `application/octet-stream` en téléchargement,
y compris un fichier rangé avant cette règle.
"""
from __future__ import annotations

import io
import zipfile
from urllib.parse import unquote

import pytest
from starlette.applications import Starlette
from starlette.routing import Route
from starlette.testclient import TestClient

from oto_mcp import access, db, garde_identite, media_store, ownership, upload_tokens as ut
from oto_mcp.api import base, projects
from oto_mcp.api import uploads as api_uploads

DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
PPTX = "application/vnd.openxmlformats-officedocument.presentationml.presentation"
OCTETS = "application/octet-stream"


def _zip(entrees: dict) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for nom, contenu in entrees.items():
            # Date FIGÉE : sinon les octets (donc les ids de test) changent d'un
            # worker xdist à l'autre et la collecte diverge.
            z.writestr(zipfile.ZipInfo(nom, date_time=(2026, 1, 1, 0, 0, 0)), contenu)
    return buf.getvalue()


VRAI_DOCX = _zip({"[Content_Types].xml": "<Types/>", "word/document.xml": "<w:document/>"})
VRAI_XLSX = _zip({"[Content_Types].xml": "<Types/>", "xl/workbook.xml": "<workbook/>"})
VRAI_PPTX = _zip({"[Content_Types].xml": "<Types/>",
                  "ppt/presentation.xml": "<p:presentation/>"})
VRAI_ODT = _zip({"mimetype": "application/vnd.oasis.opendocument.text",
                 "content.xml": "<office:document-content/>"})
JAR = _zip({"META-INF/MANIFEST.MF": "Main-Class: X\n", "X.class": b"\xca\xfe\xba\xbe"})
ZIP_AVEC_EXE = _zip({"setup.exe": b"MZ\x90\x00" + b"\x00" * 60})
OLE = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
VRAI_DOC = OLE + b"\x00" * 64 + "WordDocument".encode("utf-16-le") + b"\x00" * 32
MSI = OLE + b"\x00" * 64 + "SummaryInformation".encode("utf-16-le") + b"\x00" * 32
MSG = OLE + b"\x00" * 64 + "__properties_version1.0".encode("utf-16-le") + b"\x00" * 32
EML = (b"Return-Path: <a@exemple.invalid>\r\nFrom: A <a@exemple.invalid>\r\n"
       b"To: b@exemple.invalid\r\nSubject: Compte rendu\r\n\tde la reunion\r\n"
       b"Date: Tue, 1 Dec 2026 10:00:00 +0100\r\nMIME-Version: 1.0\r\n"
       b"Content-Type: text/html; charset=utf-8\r\n\r\n<html><body>Bonjour</body></html>\r\n")

PDF = b"%PDF-1.7\n1 0 obj\n"
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16
JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 16
MP4 = b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 16
HEIC = b"\x00\x00\x00\x18ftypheic" + b"\x00" * 16
MP3 = b"ID3\x04\x00" + b"\x00" * 16
AAC = b"\xff\xf1\x50\x80\x02\x1f\xfc" + b"\x00" * 32  # trame ADTS
GZ = b"\x1f\x8b\x08\x00" + b"\x00" * 16
DWG = b"AC1032" + b"\x00" * 32
HTML = b"<!doctype html><html><script>alert(1)</script></html>"
SVG = b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>'
ELF = b"\x7fELF\x02\x01\x01" + b"\x00" * 32
PE = b"MZ\x90\x00\x03\x00\x00\x00" + b"\x00" * 32
CSV = b"a,b\n1,2\n"


# ── le juge, seul ───────────────────────────────────────────────────────────────

@pytest.mark.parametrize("data,declare,nom,attendu", [
    (PDF, "application/pdf", "r.pdf", "application/pdf"),
    (PDF, None, "r.pdf", "application/pdf"),
    (CSV, "text/csv", "t.csv", "text/csv"),
    (CSV, OCTETS, "t.csv", "text/csv"),
    (b"# Titre\n", None, "notes.md", "text/markdown"),
    (b'{"a": 1}', OCTETS, "d.json", "application/json"),   # un .json déclaré octet-stream
    (b"a\tb\n", None, "t.tsv", "text/tab-separated-values"),
    (VRAI_DOCX, DOCX, "c.docx", DOCX),
    (VRAI_DOCX, OCTETS, "c.docx", DOCX),
    (VRAI_XLSX, XLSX, "c.xlsx", XLSX),
    (VRAI_ODT, None, "c.odt", "application/vnd.oasis.opendocument.text"),
    (VRAI_DOC, "application/msword", "c.doc", "application/msword"),
    (PNG, OCTETS, "capture.png", "image/png"),
    (PNG, "image/jpeg", "capture.PNG", "image/png"),         # le déclaré ne compte pas
    (JPEG, None, "photo.jpeg", "image/jpeg"),
    (HEIC, None, "photo.heic", "image/heic"),
    (MP4, "video/mp4", "film.mp4", "video/mp4"),
    (MP4, OCTETS, "film.mov", "video/quicktime"),
    (b"\x00\x00\x00\x18ftypM4A " + b"\x00" * 16, None, "a.m4a", "audio/mp4"),
    (MP3, None, "appel.mp3", "audio/mpeg"),
    # Les encodages qu'`oto_import` lit déjà (`csv_tolerant.decode`) : export Excel
    # Windows (cp1252) et UTF-16 avec BOM.
    ("nom;ville\nRené;Besançon\n".encode("cp1252"), "text/csv", "export.csv", "text/csv"),
    ("﻿nom\tville\nRené\tLyon\n".encode("utf-16-le"), None, "e.tsv",
     "text/tab-separated-values"),
])
def test_un_fichier_attendu_passe(data, declare, nom, attendu):
    assert media_store.type_de_fichier_projet(data, declare, nom) == attendu


@pytest.mark.parametrize("data,nom,attendu", [
    (HTML, "page.html", "text/html"),
    (HTML, "page.htm", "text/html"),
    (HTML, "notes.txt", "text/plain"),
    (b"<?xml version='1.0'?><a/>", "flux.xml", "application/xml"),
    (b"import os\nprint(os.getcwd())\n", "outil.py", "text/x-python"),
    (b"SELECT 1;\n", "requete.sql", "application/sql"),
    (b"Get-ChildItem | Select-Object Name\r\n", "liste.ps1", "text/x-powershell"),
    (b"#!/bin/sh\necho ok\n", "x.sh", "application/x-sh"),
    (b"--- a/x\n+++ b/x\n@@ -1 +1 @@\n-a\n+b\n", "x.patch", "text/x-diff"),
    ("é".encode("utf-8") * 10, "accents.txt", "text/plain"),
])
def test_le_texte_et_le_code_passent_neutres(data, nom, attendu):
    assert media_store.type_de_fichier_projet(data, OCTETS, nom) == attendu
    assert not media_store.servi_en_ligne(attendu)


@pytest.mark.parametrize("data,nom,attendu", [
    (ZIP_AVEC_EXE, "lot.zip", "application/zip"),
    (VRAI_DOCX, "archive.zip", "application/zip"),
    (GZ, "sauvegarde.gz", "application/gzip"),
    (GZ, "sources.tgz", "application/gzip"),
    (DWG, "plan.dwg", "image/vnd.dwg"),
    (MSG, "m.msg", "application/vnd.ms-outlook"),
    (MSG, "M.MSG", "application/vnd.ms-outlook"),
    (EML, "m.eml", "message/rfc822"),
    (b"From - Tue Dec 01 10:00:00 2026\n" + EML.replace(b"\r\n", b"\n"), "m.eml",
     "message/rfc822"),
])
def test_archives_plans_et_messages_passent_neutres(data, nom, attendu):
    assert media_store.type_de_fichier_projet(data, OCTETS, nom) == attendu
    assert not media_store.servi_en_ligne(attendu)


@pytest.mark.parametrize("declare", ["audio/aac", None, OCTETS])
def test_l_aac_passe_et_est_servi_en_ligne(declare):
    assert media_store.type_de_fichier_projet(AAC, declare, "a.aac") == "audio/aac"
    assert media_store.servi_en_ligne("audio/aac")


@pytest.mark.parametrize("data,nom,attendu", [
    (VRAI_PPTX, "deck.pptx", PPTX),
    (VRAI_DOCX, "contrat.docx", DOCX),
    (VRAI_XLSX, "budget.xlsx", XLSX),
])
def test_un_office_declare_zip_passe_par_son_extension_et_ses_octets(data, nom, attendu):
    assert media_store.type_de_fichier_projet(data, "application/zip", nom) == attendu


@pytest.mark.parametrize("data,declare,nom", [
    (SVG, "image/svg+xml", "logo.svg"),          # SVG : refus de principe
    (SVG, "image/png", "logo.png"),              # pas les octets d'un PNG
    (ELF, "application/pdf", "rapport.pdf"),
    (PE, OCTETS, "setup.exe"),
    (PE, "application/pdf", "facture.pdf"),
    (JAR, DOCX, "contrat.docx"),                 # ZIP quelconque nommé docx
    (JAR, "application/zip", "deck.pptx"),
    (VRAI_DOCX, "application/zip", "deck.pptx"),  # un docx nommé pptx
    (ZIP_AVEC_EXE, DOCX, "contrat.docx"),
    (JAR, "application/zip", "app.jar"),         # un ZIP, mais refus de principe
    (MSI, "application/msword", "c.doc"),        # OLE sans flux WordDocument
    (MSI, OCTETS, "setup.msi"),
    (MSG, "application/vnd.ms-outlook", "m.doc"),
    (HTML, "message/rfc822", "page.eml"),        # un HTML n'est pas un message
    (SVG, "application/vnd.ms-outlook", "logo.msg"),
    (b"Bonjour\n", "message/rfc822", "m.eml"),   # aucun en-tête
    (b"a,b\n\xe9\x01\x02\x03\x04binaire\x7f", "text/csv", "x.csv"),  # ni UTF-8 ni texte propre
    (b"\x01\x02\x03\x04\x05\x06\x07\x08" * 8 + b"ok", "text/plain", "x.txt"),  # peu imprimable
    (ELF, "text/plain", "x.txt"),
    (PDF, "application/pdf", "rapport.html"),    # un PDF n'est pas du texte
    (PNG, "image/png", "logo.txt"),
    (GZ, "application/gzip", "x.zip"),
    (MP4, "video/mp4", "film.mp3"),
    (MP4, "video/mp4", "photo.heic"),
    (HEIC, "image/heic", "film.mp4"),
    (b"AC10xx" + b"\x00" * 8, None, "plan.dwg"),
    (PDF, "application/pdf", "rapport"),         # sans extension
    (PNG, OCTETS, "x.bin"),
    (VRAI_DOCX, DOCX, "c.docm"),
    (CSV, "text/csv", "t.csv.exe"),
    (b"console.log('x');\n", "text/javascript", "app.js"),  # lancé par Windows Script Host
])
def test_un_fichier_non_attendu_est_refuse_415(data, declare, nom):
    with pytest.raises(media_store.MediaError) as e:
        media_store.type_de_fichier_projet(data, declare, nom)
    assert (e.value.status, e.value.code) == (415, "file_type")


# ── l'extension du nom RANGÉ ───────────────────────────────────────────────────

@pytest.mark.parametrize("nom", ["x.js.", "x.js ", "x.js. . ", "x.exe..", "logo.svg "])
def test_les_points_et_espaces_de_fin_ne_masquent_pas_l_extension(nom):
    with pytest.raises(media_store.MediaError) as e:
        media_store.type_de_fichier_projet(b"console.log(1)\n", "text/plain", nom)
    assert (e.value.status, e.value.code) == (415, "file_type")


@pytest.mark.parametrize("nom", ["rapport.pdf.", "rapport.pdf ", "rapport.pdf. "])
def test_un_pdf_au_nom_suivi_de_points_ou_d_espaces_est_juge_en_pdf(nom):
    assert media_store.type_de_fichier_projet(PDF, None, nom) == "application/pdf"
    assert media_store.nom_sur(nom) == "rapport.pdf"


@pytest.mark.parametrize("nom", ["X.JS", "x.Js", "SETUP.EXE", "Logo.SVG"])
def test_la_casse_ne_masque_pas_l_extension(nom):
    with pytest.raises(media_store.MediaError) as e:
        media_store.type_de_fichier_projet(b"echo ok\n", "text/plain", nom)
    assert (e.value.status, e.value.code) == (415, "file_type")


@pytest.mark.parametrize("nom", ["rapport.pdf.js", "facture.pdf.exe", "notes.txt.url",
                                 "photo.png.scf"])
def test_seule_la_derniere_extension_compte(nom):
    with pytest.raises(media_store.MediaError) as e:
        media_store.type_de_fichier_projet(b"echo ok\n", "text/plain", nom)
    assert (e.value.status, e.value.code) == (415, "file_type")
    assert media_store.extension_finale(nom) == "." + nom.rsplit(".", 1)[1]


def test_l_extension_jugee_est_celle_du_nom_range():
    for nom in ["x.js.", "a b.PDF ", "rapport.pdf.js", "../x.HTML", "c\u202egnp.js"]:
        assert media_store.extension_finale(nom) == \
            media_store.os.path.splitext(media_store.nom_sur(nom))[1].lower()


@pytest.mark.parametrize("ext", sorted(media_store.EXTENSIONS_REFUSEES))
def test_un_executable_windows_est_refuse_quels_que_soient_ses_octets(ext):
    with pytest.raises(media_store.MediaError) as e:
        media_store.type_de_fichier_projet(b"echo ok\r\n", "text/plain", f"x{ext}")
    assert (e.value.status, e.value.code) == (415, "file_type")


def test_aucune_extension_refusee_n_est_aussi_admise():
    assert not (media_store.EXTENSIONS_REFUSEES & set(media_store.PROJECT_FILE_EXTENSIONS))


def test_les_refus_de_principe_couvrent_ce_qu_un_double_clic_lance():
    assert {".exe", ".msi", ".bat", ".cmd", ".com", ".scr", ".hta", ".vbs", ".vbe", ".js",
            ".jse", ".wsf", ".wsh", ".pif", ".lnk", ".reg", ".jar", ".cpl", ".msc",
            ".svg", ".wsc", ".sct", ".scf", ".url", ".inf", ".ins", ".isp",
            ".settingcontent-ms", ".appref-ms", ".application", ".library-ms",
            ".search-ms", ".desktop", ".command", ".terminal", ".vhdx"} <= \
        media_store.EXTENSIONS_REFUSEES
    # Les scripts texte qu'un double-clic ouvre dans un éditeur restent admis.
    assert {".py", ".sh", ".ps1", ".sql"} <= set(media_store.PROJECT_FILE_EXTENSIONS)


@pytest.mark.parametrize("ext", [
    # lanceurs binaires
    ".iso", ".img", ".vhd", ".vhdx", ".dll", ".chm", ".msix", ".appx", ".dmg", ".pkg",
    # Office avec macros
    ".docm", ".xlsm", ".pptm", ".dotm", ".xltm", ".xlam", ".ppam",
])
def test_lanceurs_binaires_et_office_a_macros_ne_sont_pas_admis(ext):
    assert ext not in media_store.PROJECT_FILE_EXTENSIONS
    for data in (VRAI_DOCX, VRAI_XLSX, VRAI_PPTX, ZIP_AVEC_EXE, PE, b"texte\n"):
        with pytest.raises(media_store.MediaError):
            media_store.type_de_fichier_projet(data, None, f"x{ext}")


def test_la_table_est_explicite_et_seuls_image_pdf_audio_video_sont_en_ligne():
    for ext, admis in media_store.PROJECT_FILE_EXTENSIONS.items():
        assert ext.startswith(".") and ext == ext.lower()
        assert callable(admis.octets)
        if admis.en_ligne:
            assert admis.type == "application/pdf" or admis.type.split("/")[0] in (
                "image", "audio", "video"), ext
    assert not media_store.servi_en_ligne("text/html")
    assert not media_store.servi_en_ligne("image/vnd.dwg")
    assert media_store.PROJECT_FILE_TYPES == frozenset(
        a.type for a in media_store.PROJECT_FILE_EXTENSIONS.values())


# ── ce qui est écrit, ce qui est signé ──────────────────────────────────────────

class _S3:
    def __init__(self):
        self.ecrits, self.signes = [], []

    def put_object(self, **kw):
        self.ecrits.append(kw)

    def generate_presigned_url(self, op, Params, ExpiresIn):
        self.signes.append(Params)
        return "https://seau.invalid/signe"


@pytest.fixture
def s3(monkeypatch):
    faux = _S3()
    monkeypatch.setattr(media_store, "_get_client", lambda: faux)
    monkeypatch.setenv("OTO_MCP_S3_BUCKET", "seau")
    return faux


def test_un_html_neuf_est_ecrit_neutre_en_telechargement(s3):
    media_store.upload_fichier_projet(42, HTML, "text/html", "page.html", max_bytes=10**6)
    ecrit = s3.ecrits[0]
    assert ecrit["ContentType"] == OCTETS
    assert ecrit["ContentDisposition"].startswith("attachment;")


def test_une_image_neuve_est_ecrite_sous_son_type(s3):
    media_store.upload_fichier_projet(42, PNG, "image/png", "capture.png", max_bytes=10**6)
    ecrit = s3.ecrits[0]
    assert ecrit["ContentType"] == "image/png" and "ContentDisposition" not in ecrit


@pytest.mark.parametrize("mime", ["text/html", OCTETS, "image/svg+xml", "text/plain", None])
def test_un_fichier_deja_range_est_signe_neutre_en_telechargement(s3, mime):
    """Un fichier rangé AVANT la règle garde ses en-têtes d'écriture : la signature
    porte le type servi et le téléchargement, quels qu'ils soient."""
    ligne = {"id": 7, "s3_key": "project-files/42/abc/page.html", "filename": "page.html",
             "mime": mime}
    signee = projects._signed(dict(ligne))
    assert signee["download_url"] == "https://seau.invalid/signe"
    params = s3.signes[0]
    assert params["ResponseContentType"] == OCTETS
    assert params["ResponseContentDisposition"].startswith("attachment;")
    assert unquote(params["ResponseContentDisposition"]).endswith("page.html")


def test_une_image_deja_rangee_est_signee_sous_son_type(s3):
    media_store.presign_fichier_projet("project-files/42/abc/c.png", "image/png", "c.png")
    params = s3.signes[0]
    assert params["ResponseContentType"] == "image/png"
    assert "ResponseContentDisposition" not in params


# ── surface 1 : le dépôt du tableau de bord ─────────────────────────────────────

class _Claims:
    def __init__(self, sub):
        self.claims = {"sub": sub, "email": f"{sub}@projets.invalid", "name": sub}


class _Verifier:
    async def verify_token(self, token):
        return _Claims(token)


@pytest.fixture
def ecrits(monkeypatch):
    journal = {"objets": [], "servis": [], "lignes": []}
    monkeypatch.setattr(db, "get_suspension", lambda sub: None)
    monkeypatch.setattr(base, "alias_drain_armed", lambda: False)
    monkeypatch.setattr(db, "upsert_user", lambda *a, **k: None)
    monkeypatch.setattr(access, "current_org", lambda sub: 3)
    monkeypatch.setattr(db, "get_project_by_id", lambda pid: {"id": pid, "name": "P"})
    monkeypatch.setattr(ownership, "visible_in_org", lambda *a: True)
    monkeypatch.setattr(ownership, "can_access", lambda *a, **k: True)

    def _upload_object(prefix, owner_id, data, content_type, filename, *, max_bytes=None,
                       propre_au_depot=False, servi=None):
        journal["objets"].append(content_type)
        journal["servis"].append(servi)
        return f"{prefix}/{owner_id}/k/{filename}"

    def _add(pid, key, filename, **kw):
        journal["lignes"].append(kw)
        return {"id": 1, "project_id": pid, "s3_key": key, "filename": filename,
                "mime": kw.get("mime")}

    monkeypatch.setattr(media_store, "upload_object", _upload_object)
    monkeypatch.setattr(media_store, "presign_get", lambda key, **kw: "https://m.invalid/x")
    monkeypatch.setattr(db, "add_project_file", _add)
    monkeypatch.setattr(db, "log_project_activity", lambda *a, **k: None)
    monkeypatch.setattr(db, "consume_upload_token", lambda jti: journal.setdefault(
        "consommes", []).append(jti) or True)
    monkeypatch.setattr(garde_identite, "refus", lambda sub, *a, **k: None)
    monkeypatch.setenv("OTO_MCP_OAUTH_STATE_SECRET", "secret-de-test-" + "x" * 32)
    return journal


@pytest.fixture
def tableau_de_bord(ecrits):
    v = _Verifier()
    return TestClient(Starlette(routes=[Route(
        "/api/me/projects/{project_id:int}/files",
        base.bind(projects.project_files_upload, verifier=v), methods=["POST"])]))


def _deposer(client, nom, data, declare):
    return client.post("/api/me/projects/42/files", files={"file": (nom, data, declare)},
                       headers={"Authorization": "Bearer u1"})


def test_tableau_de_bord_accepte_un_pdf_servi_en_ligne(tableau_de_bord, ecrits):
    r = _deposer(tableau_de_bord, "r.pdf", PDF, "application/pdf")
    assert r.status_code == 200, r.text
    assert ecrits["objets"] == ["application/pdf"]
    assert ecrits["servis"] == [media_store.TypeServi("application/pdf", False)]


@pytest.mark.parametrize("nom,data,declare,attendu", [
    ("page.html", HTML, OCTETS, "text/html"),
    ("m.msg", MSG, "application/vnd.ms-outlook", "application/vnd.ms-outlook"),
    ("m.eml", EML, "message/rfc822", "message/rfc822"),
    ("deck.pptx", VRAI_PPTX, "application/zip", PPTX),
])
def test_tableau_de_bord_accepte_un_fichier_neutre(tableau_de_bord, ecrits, nom, data,
                                                   declare, attendu):
    r = _deposer(tableau_de_bord, nom, data, declare)
    assert r.status_code == 200, r.text
    assert ecrits["objets"] == [attendu]
    assert ecrits["lignes"][0]["mime"] == attendu
    assert ecrits["servis"] == [media_store.TypeServi(OCTETS, True)]


@pytest.mark.parametrize("nom,data,declare", [
    ("logo.svg", SVG, "image/svg+xml"),
    ("logo.png", SVG, "image/png"),
    ("rapport.pdf", ELF, "application/pdf"),
    ("setup.exe", PE, OCTETS),
    ("contrat.docx", JAR, DOCX),
    ("rapport.html", PDF, "application/pdf"),
])
def test_tableau_de_bord_refuse_415_sans_rien_ecrire(tableau_de_bord, ecrits, nom, data,
                                                     declare):
    r = _deposer(tableau_de_bord, nom, data, declare)
    assert r.status_code == 415, r.text
    assert r.json()["error"] == "file_type"
    assert ecrits["objets"] == [] and ecrits["lignes"] == []


# ── surface 2 : le lien signé ───────────────────────────────────────────────────

@pytest.fixture
def lien_signe(ecrits, monkeypatch):
    monkeypatch.setattr(ut, "check_target_access", lambda sub, target: None)
    app = Starlette(routes=[Route("/api/upload/{token}", api_uploads.upload_receive,
                                  methods=["PUT", "POST"])])
    return TestClient(app)


def _jeton(filename, content_type=None):
    target = {"kind": "project_file", "project_id": 42, "filename": filename,
              "title": None, "description": None, "content_type": content_type}
    return ut.sign("u1", 3, target)[0]


def test_lien_signe_accepte_un_csv_pousse_par_curl(lien_signe, ecrits):
    r = lien_signe.put(f"/api/upload/{_jeton('t.csv')}", content=CSV,
                       headers={"Content-Type": "application/x-www-form-urlencoded"})
    assert r.status_code == 200, r.text
    assert ecrits["objets"] == ["text/csv"]


def test_lien_signe_accepte_un_docx_en_multipart(lien_signe, ecrits):
    r = lien_signe.post(f"/api/upload/{_jeton('c.docx')}",
                        files={"file": ("c.docx", VRAI_DOCX, DOCX)})
    assert r.status_code == 200, r.text
    assert ecrits["objets"] == [DOCX]


def test_lien_signe_accepte_un_pptx_declare_zip(lien_signe, ecrits):
    r = lien_signe.put(f"/api/upload/{_jeton('deck.pptx')}", content=VRAI_PPTX,
                       headers={"Content-Type": "application/zip"})
    assert r.status_code == 200, r.text
    assert ecrits["objets"] == [PPTX]


@pytest.mark.parametrize("nom,mint_ct,data,ct", [
    ("logo.svg", "image/svg+xml", SVG, "image/svg+xml"),
    ("rapport.pdf", "application/pdf", ELF, "application/pdf"),
    ("setup.exe", None, PE, OCTETS),
    ("contrat.docx", DOCX, ZIP_AVEC_EXE, DOCX),
    ("rapport.html", "application/pdf", PDF, "application/pdf"),
])
def test_lien_signe_refuse_415_avant_de_bruler_le_jeton(lien_signe, ecrits, nom, mint_ct,
                                                        data, ct):
    r = lien_signe.put(f"/api/upload/{_jeton(nom, mint_ct)}", content=data,
                       headers={"Content-Type": ct})
    assert r.status_code == 415, r.text
    assert r.json()["error"] == "file_type"
    assert ecrits["objets"] == [] and ecrits["lignes"] == []
    assert not ecrits.get("consommes"), "un fichier refusé ne doit pas consommer le lien"


def test_lien_signe_refuse_aussi_en_multipart(lien_signe, ecrits):
    r = lien_signe.post(f"/api/upload/{_jeton('logo.png')}",
                        files={"file": ("logo.png", SVG, "image/png")})
    assert r.status_code == 415, r.text
    assert ecrits["objets"] == []


# ── surface 3 : le dépôt partagé (`oto_import`, `materialize`) ─────────────────

def test_deposer_fichier_projet_refuse_meme_appele_directement(ecrits):
    target = {"kind": "project_file", "project_id": 42, "filename": "r.pdf"}
    with pytest.raises(ut.UploadError) as e:
        ut.deposer_fichier_projet("u1", target, ELF, "application/pdf")
    assert (e.value.status, e.value.code) == (415, "file_type")
    assert ecrits["objets"] == []
    row = ut.deposer_fichier_projet("u1", target, PDF, "application/pdf")
    assert row["mime"] == "application/pdf"


def test_deposer_fichier_projet_refuse_un_nom_incoherent(ecrits):
    target = {"kind": "project_file", "project_id": 42, "filename": "r.html"}
    with pytest.raises(ut.UploadError) as e:
        ut.deposer_fichier_projet("u1", target, PDF, "application/pdf")
    assert (e.value.status, e.value.code) == (415, "file_type")
    assert ecrits["objets"] == [] and ecrits["lignes"] == []


def _zip_compresse(entrees: dict) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as z:
        for nom, contenu in entrees.items():
            # Date FIGÉE : sinon les octets (donc les ids de test) changent d'un
            # worker xdist à l'autre et la collecte diverge.
            z.writestr(zipfile.ZipInfo(nom, date_time=(2026, 1, 1, 0, 0, 0)), contenu,
                       compress_type=zipfile.ZIP_DEFLATED)
    return buf.getvalue()


def test_une_bombe_dans_l_entree_mimetype_n_est_jamais_lue_en_entier():
    """Une entrée `mimetype` de 200 Mo (quelques centaines de Ko compressés) : la
    lecture bornée n'en lit que quelques octets, et le fichier est refusé 415."""
    bombe = _zip_compresse({"mimetype": b"\x00" * (200 * 1024 * 1024)})
    assert len(bombe) < 1024 * 1024
    with pytest.raises(media_store.MediaError) as e:
        media_store.type_de_fichier_projet(
            bombe, "application/vnd.oasis.opendocument.text", "c.odt")
    assert (e.value.status, e.value.code) == (415, "file_type")


def test_une_entree_zip_corrompue_est_un_415_pas_un_500():
    sain = _zip_compresse({"mimetype": b"application/vnd.oasis.opendocument.text" * 50})
    # Les octets compressés de l'entrée, abîmés : `zlib.error` à la lecture.
    debut = sain.index(b"mimetype") + len(b"mimetype")
    abime = sain[:debut] + bytes(b ^ 0xFF for b in sain[debut:debut + 40]) + sain[debut + 40:]
    with pytest.raises(media_store.MediaError) as e:
        media_store.type_de_fichier_projet(
            abime, "application/vnd.oasis.opendocument.text", "c.odt")
    assert (e.value.status, e.value.code) == (415, "file_type")


# ── les fichiers PRODUITS par une fonction ──────────────────────────────────────

@pytest.fixture
def rangement(monkeypatch):
    from oto_mcp.capabilities import functions as F
    ranges = []
    monkeypatch.setattr(F.ownership, "can_access", lambda *a, **k: True)

    def _upload_object(prefix, owner_id, data, content_type, filename, *, max_bytes=None,
                       propre_au_depot=False, servi=None):
        ranges.append((filename, content_type, servi))
        return f"{prefix}/{owner_id}/k/{filename}"

    monkeypatch.setattr(media_store, "upload_object", _upload_object)
    monkeypatch.setattr(media_store, "presign_get", lambda key, **kw: "https://signe.invalid")
    monkeypatch.setattr(db, "add_project_file", lambda pid, key, filename, **kw: {
        "id": 9, "project_id": pid, "s3_key": key, "filename": filename, **kw})
    return F, ranges


def _produit(nom, data):
    import base64
    return {"name": nom, "mime": "application/octet-stream",
            "base64": base64.b64encode(data).decode()}


def test_une_fonction_qui_produit_un_pdf_le_range(rangement):
    from oto_mcp.capabilities._types import ResolvedCtx
    F, ranges = rangement
    [fichier] = F._ranger_les_fichiers(ResolvedCtx(sub="u1"), [_produit("devis.pdf", PDF)],
                                       42, "devis")
    assert fichier["mime"] == "application/pdf"
    assert ranges == [("devis.pdf", "application/pdf",
                       media_store.TypeServi("application/pdf", False))]


@pytest.mark.parametrize("fichiers", [
    [("setup.exe", PE)],
    [("page.hta", HTML)],
    [("devis.pdf", PDF), ("outil.exe", PE)],   # un refus : rien n'est rangé
    [("logo.png", SVG)],
])
def test_une_fonction_qui_produit_un_fichier_non_admis_est_refusee(rangement, fichiers):
    from oto_mcp.capabilities._types import AuthzDenied, ResolvedCtx
    F, ranges = rangement
    with pytest.raises(AuthzDenied) as e:
        F._ranger_les_fichiers(ResolvedCtx(sub="u1"),
                               [_produit(n, d) for n, d in fichiers], 42, "outil")
    assert (e.value.status, e.value.code) == (415, "file_type")
    assert ranges == []
