"""La limite de taille d'un fichier lu chez un fournisseur (`oto_mcp/fichier_borne.py`) est
appliquée pendant la lecture : contre les vrais clients de la bibliothèque, sur un transport
simulé qui compte les octets servis. Aucun appel réseau, aucun nom réel."""
from __future__ import annotations

import asyncio
import base64
import json

import httplib2
import pytest
import requests
from googleapiclient.discovery import build

from oto_mcp import file_source as fs
from oto_mcp import fichier_borne
from oto_mcp.capabilities import transcription
from oto_mcp.capabilities._types import AuthzDenied
from oto_mcp.mcp_errors import McpError
from oto_mcp.tools import sharepoint

MO = 1024 * 1024
LIEN = "https://drive.example/f1"
WEB = "https://sharepoint.example/f1"


class Google:
    """Un fichier Drive servi par morceaux et un message Gmail avec sa pièce. `annonce` : la
    taille que donnent leurs métadonnées ; None, aucune."""

    def __init__(self, contenu, annonce):
        self.contenu, self.annonce, self.servis = contenu, annonce, 0

    def request(self, uri, method="GET", body=None, headers=None, **_):
        if "attachments/" in uri:
            self.servis += len(self.contenu)
            return self._json({"data": base64.urlsafe_b64encode(self.contenu).decode()})
        if "/messages/" in uri:
            taille = {} if self.annonce is None else {"size": self.annonce}
            return self._json({"id": "m1", "threadId": "t1", "payload": {"parts": [{
                "filename": "scan.pdf", "mimeType": "application/pdf",
                "body": {"attachmentId": "a", **taille}}]}})
        if "alt=media" not in uri:
            taille = {} if self.annonce is None else {"size": str(self.annonce)}
            return self._json({"id": "f1", "name": "scan.pdf", "mimeType": "application/pdf",
                               "webViewLink": LIEN, **taille})
        entetes = {k.lower(): v for k, v in headers.items()}
        debut, fin = map(int, entetes["range"].removeprefix("bytes=").split("-"))
        bout = self.contenu[debut:fin + 1]
        self.servis += len(bout)
        return httplib2.Response({
            "status": "206", "content-length": str(len(bout)), "content-range":
            f"bytes {debut}-{debut + len(bout) - 1}/{len(self.contenu)}"}), bout

    @staticmethod
    def _json(corps):
        return httplib2.Response({"status": "200", "content-type": "application/json"}), \
            json.dumps(corps).encode()


@pytest.fixture
def google(monkeypatch):
    """`google(contenu, annonce)` : ce que servent Drive et Gmail pendant l'essai."""
    from oto.tools.google.drive.lib import drive_client
    from oto.tools.google.gmail.lib import gmail_client

    def pose(contenu, annonce):
        http = Google(contenu, annonce)
        for module, classe, api in ((drive_client, "DriveClient", ("drive", "v3")),
                                    (gmail_client, "GmailClient", ("gmail", "v1"))):
            client = object.__new__(getattr(module, classe))
            client.service = build(*api, http=http, static_discovery=True)
            monkeypatch.setattr(module, classe, lambda credentials, client=client: client)
        return http

    monkeypatch.setattr(fs, "_google_creds", lambda account, service: object())
    return pose


SOURCES = {"drive": {"kind": "drive", "file_id": "f1"},
           "gmail": {"kind": "gmail", "message_id": "m1", "filename": "scan.pdf"}}


@pytest.mark.parametrize("annonce", [True, False], ids=["annoncee", "absente"])
@pytest.mark.parametrize("kind", SOURCES)
def test_une_source_a_la_limite_est_lue_entiere(google, kind, annonce):
    contenu = bytes(range(256)) * 8
    google(contenu, len(contenu) if annonce else None)
    lu = fs.resolve(SOURCES[kind], max_bytes=len(contenu))
    assert (lu.data, lu.filename, lu.mime) == (contenu, "scan.pdf", "application/pdf")


@pytest.mark.parametrize("kind,suite", [("drive", LIEN), ("gmail", "Open the message in Gmail")])
def test_une_source_annoncee_trop_grosse_n_est_pas_telechargee(google, kind, suite):
    http = google(b"x" * (3 * MO), 3 * MO)
    with pytest.raises(fs.FileSourceError) as e:
        fs.resolve(SOURCES[kind], max_bytes=2 * MO)
    assert http.servis == 0
    for attendu in ("scan.pdf", "3.0 MB (3145728 bytes)", "2.0 MB (2097152 bytes)", suite):
        assert attendu in str(e.value)


def test_drive_sans_taille_annoncee_s_arrete_a_la_limite(google):
    http = google(b"x" * (40 * MO), None)
    with pytest.raises(fs.FileSourceError, match=LIEN):
        fs.resolve(SOURCES["drive"], max_bytes=2 * MO)
    assert http.servis <= 2 * MO + 1


def test_gmail_sans_taille_annoncee_est_refuse_quand_meme(google):
    google(b"x" * (3 * MO), None)
    with pytest.raises(fs.FileSourceError, match="Open the message in Gmail"):
        fs.resolve(SOURCES["gmail"], max_bytes=2 * MO)


def test_le_refus_garde_le_code_declare_de_la_capacite(google, monkeypatch):
    google(b"x" * (3 * MO), 3 * MO)
    monkeypatch.setattr("oto_mcp.capabilities.docs.common.can", lambda *a: True)
    with pytest.raises(AuthzDenied) as e:
        transcription.deposer("s", 1, lambda: fs.resolve(SOURCES["drive"], max_bytes=MO))
    assert (e.value.status, e.value.code) == (400, "invalid_source")
    assert LIEN in e.value.message


def test_l_outil_gmail_rend_le_meme_refus(google, monkeypatch):
    from fastmcp import FastMCP

    from oto.tools.google.gmail.lib import gmail_client
    from oto_mcp.tools import gmail

    http = google(b"x" * (3 * MO), 3 * MO)

    async def client(account=None):
        return gmail_client.GmailClient(credentials=None)

    monkeypatch.setattr(gmail, "_client_for_user_async", client)
    monkeypatch.setattr(gmail, "GMAIL_PIECE_MAX", 2 * MO)
    monkeypatch.setattr("oto_mcp.access.current_user_sub_or_raise", lambda: "s")
    m = FastMCP("t")
    gmail.register(m)

    async def joue():
        outil = await m.get_tool("gmail")
        return await outil.fn(op="attachment", message_id="m1", filename="scan.pdf")

    with pytest.raises(McpError, match="3.0 MB.*Open the message in Gmail"):
        asyncio.run(joue())
    assert http.servis == 0


# ── SharePoint : `sharepoint_file(op="download")` ──────────────────────────────

class Corps:
    """Le corps d'une réponse, qui compte ce qui en est lu."""

    def __init__(self, taille):
        self.reste, self.servis = taille, 0

    def read(self, n=-1, **_):
        n = self.reste if n is None or n < 0 else min(n, self.reste)
        self.reste -= n
        self.servis += n
        return b"x" * n

    def close(self):
        pass

    def release_conn(self):
        pass


@pytest.fixture
def telecharge(monkeypatch):
    """`telecharge(nom, taille, annonce=…, meta=…)` : l'outil sur un fichier de `taille`
    octets ; `(réponse ou refus, corps servi)`. Les limites sont ramenées à 2 Mo, 4 Mo pour
    un document converti."""
    from oto.tools.microsoft import FilesClient

    monkeypatch.setattr(sharepoint, "SHAREPOINT_FICHIER_MAX", 2 * MO)
    monkeypatch.setattr(sharepoint, "SHAREPOINT_PDF_MAX", 4 * MO)
    monkeypatch.setattr("oto_mcp.access.current_user_sub_or_raise", lambda: "s")
    monkeypatch.setattr("oto_mcp.file_content.render_for_agent",
                        lambda data, nom, mime, **_: {"filename": nom, "size": len(data)})

    def joue(nom, taille, *, annonce, meta=None):
        corps = Corps(taille)

        class Session:
            def request(self, method, url, *, stream=False, **_):
                r = requests.Response()
                r.status_code = 200
                if "/content" in url:
                    r.raw = corps
                    if annonce:
                        r.headers["Content-Length"] = str(taille)
                    if not stream:
                        r.content
                    return r
                r._content = json.dumps({"id": "f1", "name": nom, "file": {}, "webUrl": WEB,
                                         **({} if meta is None else {"size": meta})}).encode()
                return r

        monkeypatch.setattr(sharepoint, "client_for",
                            lambda classe, service: FilesClient("t", session=Session()))
        from fastmcp import FastMCP
        m = FastMCP("t")
        sharepoint.register(m)
        outil = asyncio.run(m.get_tool("sharepoint_file")).fn
        try:
            return outil(op="download", drive_id="d1", item_id="f1"), corps
        except McpError as e:
            return e, corps

    return joue


@pytest.mark.parametrize("annonce", [True, False], ids=["annoncee", "absente"])
def test_sharepoint_a_la_limite_est_lu_entier(telecharge, annonce):
    rendu, _ = telecharge("a.zip", 2 * MO, annonce=annonce, meta=2 * MO)
    assert (rendu["filename"], rendu["size"]) == ("a.zip", 2 * MO)


def test_sharepoint_taille_annoncee_par_la_reponse_rien_n_est_lu(telecharge):
    refus, corps = telecharge("a.zip", 40 * MO, annonce=True)
    assert corps.servis == 0
    for attendu in ("a.zip", "40.0 MB", "2.0 MB", WEB):
        assert attendu in str(refus)


def test_sharepoint_sans_taille_annoncee_s_arrete_a_la_limite(telecharge):
    refus, corps = telecharge("a.zip", 40 * MO, annonce=False)
    assert isinstance(refus, McpError) and WEB in str(refus)
    assert corps.servis < 3 * MO


def test_sharepoint_un_document_converti_a_sa_propre_limite(telecharge):
    """La conversion en PDF peut peser plus que le document : il reste rendu."""
    rendu, _ = telecharge("a.docx", 3 * MO, annonce=True, meta=MO)
    assert (rendu["filename"], rendu["size"]) == ("a.pdf", 3 * MO)


def test_sharepoint_un_document_converti_au_dela_s_arrete_a_la_limite(telecharge):
    refus, corps = telecharge("a.docx", 40 * MO, annonce=False, meta=MO)
    assert corps.servis < 5 * MO
    for attendu in ("a.docx (as PDF)", "4.0 MB", WEB):
        assert attendu in str(refus)


# ── Le message ─────────────────────────────────────────────────────────────────

def test_sans_lien_ni_conseil_le_refus_dit_quoi_faire():
    from oto.tools.common import FileTooLarge

    def lire():
        raise FileTooLarge("a.bin", 5)

    with pytest.raises(fichier_borne.FichierTropGros) as e:
        fichier_borne.sous_plafond(lire)
    assert "goes beyond" in str(e.value) and "Take a smaller file." in str(e.value)


def test_une_autre_erreur_passe_telle_quelle():
    with pytest.raises(ValueError, match="^autre$"):
        fichier_borne.sous_plafond(lambda: (_ for _ in ()).throw(ValueError("autre")))
