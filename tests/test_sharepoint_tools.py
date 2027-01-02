"""Tools `sharepoint_*` du connecteur.

Ce que ce fichier verrouille :
- la SURFACE (4 tools : site, fichier, lecture et écriture des cellules Excel) et le routage vers la bonne méthode de `FilesClient` ;
- le jeton : celui de la personne appelante pour le service `sharepoint`
  (`auth/microsoft.access_token_for`), seul passé au client ; pas de compte connecté → refus qui dit le geste, avant de
  construire le client ;
- le drive : le OneDrive de la personne par défaut, une bibliothèque par
  `drive_id`, le OneDrive d'un collaborateur par `user`, jamais les deux ;
- la lecture : Word/PowerPoint convertis en PDF, le reste tel quel, rendu par
  `file_content.render_for_agent` ; un dossier ou un fichier trop gros refusé ;
- le dépôt : texte ou base64 (un seul), `conflict` transmis, type deviné ;
- la vue resserrée par défaut, l'objet Graph brut avec `full=True` ;
- un 403 de Graph → refus nommé « droits », un 429 laissé réessayable.
"""
import asyncio
import base64
import sys
import types
from unittest.mock import MagicMock

import pytest
from oto_mcp.fichier_borne import SHAREPOINT_PDF_MAX
from oto_mcp.mcp_errors import McpError


@pytest.fixture
def construits(monkeypatch):
    """Les arguments de chaque construction de `FilesClient`, et le faux client.
    La personne appelante a un compte qui a autorisé SharePoint (jeton « AT-sub-1 »).

    Le cœur est MOQUÉ à sa frontière (`oto.tools.microsoft` posé dans `sys.modules`) :
    ce banc vérifie l'adaptateur, pas la lib."""
    inst, calls = MagicMock(), []

    def fabrique(*args, session, **kw):
        assert not kw, "le client se construit avec le jeton et la session gardée"
        calls.append(args)
        return inst

    coeur = types.ModuleType("oto.tools.microsoft")
    coeur.FilesClient = fabrique
    coeur.WorkbookClient = MagicMock(name="WorkbookClient")

    class MicrosoftAuthError(ValueError):
        status_code = 401

    coeur.MicrosoftAuthError = MicrosoftAuthError
    monkeypatch.setitem(sys.modules, "oto.tools.microsoft", coeur)
    monkeypatch.setattr("oto_mcp.access.current_user_sub_or_raise", lambda: "sub-1")

    def jeton(sub, service):
        assert service == "sharepoint", "le jeton se demande pour CE service"
        return f"AT-{sub}"

    monkeypatch.setattr("oto_mcp.auth.microsoft.access_token_for", jeton)
    return inst, calls


def _mcp():
    from fastmcp import FastMCP
    from oto_mcp.tools import sharepoint as X

    m = FastMCP("t")
    X.register(m)
    return m


def _tool(name: str):
    return asyncio.run(_mcp().get_tool(name)).fn


def _render_capture(monkeypatch):
    vus = []

    def render(data, filename, mime, *, sub, prefix, **kw):
        vus.append({"data": data, "filename": filename, "mime": mime, "sub": sub,
                    "prefix": prefix, **kw})
        return {"encoding": "text", "content": "…"}

    monkeypatch.setattr("oto_mcp.file_content.render_for_agent", render)
    return vus


def _upstream(status, body=None):
    from oto.tools.common.errors import UpstreamHTTPError
    return UpstreamHTTPError(status, body or {"error": {"message": "nope"}},
                             service="microsoft")


# --- surface & jeton ------------------------------------------------------------

def test_surface(construits):
    names = {t.name for t in asyncio.run(_mcp().list_tools())}
    assert names == {"sharepoint_site", "sharepoint_file", "sharepoint_excel",
                     "sharepoint_excel_act"}


def test_le_client_porte_le_jeton_de_l_appelant(construits):
    inst, calls = construits
    inst.search_sites.return_value = []
    _tool("sharepoint_site")(query="rh")
    assert calls == [("AT-sub-1",)]


def test_pas_de_compte_connecte_refus_qui_dit_le_geste(construits, monkeypatch):
    def refus(sub, service):
        raise RuntimeError("No Microsoft account connected. Sign in from your "
                           "connectors page")

    monkeypatch.setattr("oto_mcp.auth.microsoft.access_token_for", refus)
    with pytest.raises(McpError, match="Sign in"):
        _tool("sharepoint_site")(query="rh")
    assert construits[1] == []


def test_autorisation_morte_refus_qui_dit_le_geste(construits, monkeypatch):
    from oto_mcp.auth.microsoft import MicrosoftReauthRequired

    def morte(sub, service):
        raise MicrosoftReauthRequired("Microsoft no longer accepts this sign-in. "
                                      "Reconnect")

    monkeypatch.setattr("oto_mcp.auth.microsoft.access_token_for", morte)
    with pytest.raises(McpError, match="Reconnect"):
        _tool("sharepoint_file")()


# --- sites ----------------------------------------------------------------------

def test_site_par_url(construits, monkeypatch):
    inst, _ = construits
    inst.get_site_by_path.return_value = {"id": "s1", "displayName": "Marketing",
                                          "extra": "x"}
    out = _tool("sharepoint_site")(op="get",
                                   url="https://contoso.sharepoint.com/sites/Marketing/")
    inst.get_site_by_path.assert_called_once_with("contoso.sharepoint.com", "sites/Marketing")
    assert out["id"] == "s1" and "extra" not in out


def test_site_racine_par_url(construits, monkeypatch):
    inst, _ = construits
    inst.get_site.return_value = {"id": "root"}
    _tool("sharepoint_site")(op="get", url="https://contoso.sharepoint.com")
    inst.get_site.assert_called_once_with("contoso.sharepoint.com")


def test_drives_d_un_site(construits, monkeypatch):
    inst, _ = construits
    inst.list_site_drives.return_value = [{"id": "d1", "name": "Documents",
                                           "driveType": "documentLibrary"}]
    out = _tool("sharepoint_site")(op="drives", site_id="s1")
    assert out["drives"][0]["id"] == "d1" and out["count"] == 1


def test_site_get_exige_un_seul_designateur(construits, monkeypatch):
    with pytest.raises(McpError, match="only one"):
        _tool("sharepoint_site")(op="get", site_id="s1", url="https://a.sharepoint.com")


# --- drive ----------------------------------------------------------------------

def test_drive_id_et_user_s_excluent(construits, monkeypatch):
    with pytest.raises(McpError, match="not both"):
        _tool("sharepoint_file")(drive_id="d1", user="a@b.fr")


def test_mon_onedrive_par_defaut(construits, monkeypatch):
    inst, _ = construits
    inst.get_my_drive.return_value = {"id": "moi"}
    inst.list_children.return_value = []
    out = _tool("sharepoint_file")()
    inst.list_children.assert_called_once_with("moi", item_id=None, path=None, limit=200)
    inst.get_user_drive.assert_not_called()
    assert out["drive_id"] == "moi"


def test_onedrive_par_user(construits, monkeypatch):
    inst, _ = construits
    inst.get_user_drive.return_value = {"id": "od1"}
    inst.list_children.return_value = [{
        "id": "i1", "name": "Contrats", "folder": {"childCount": 3},
        "parentReference": {"driveId": "od1", "path": "/drive/root:"}}]
    out = _tool("sharepoint_file")(user="marie@contoso.com", path="Docs")
    inst.get_user_drive.assert_called_once_with("marie@contoso.com")
    inst.list_children.assert_called_once_with("od1", item_id=None, path="Docs", limit=200)
    item = out["items"][0]
    assert item["kind"] == "folder" and item["childCount"] == 3
    assert item["folder_path"] == "/" and out["drive_id"] == "od1"


def test_chemin_du_dossier_parent(construits, monkeypatch):
    inst, _ = construits
    inst.get_item.return_value = {"id": "i1", "name": "nda.pdf", "file": {"mimeType": "x"},
                                  "parentReference": {"path": "/drives/d1/root:/Contrats/2026"}}
    assert _tool("sharepoint_file")(op="get", drive_id="d1",
                                    item_id="i1")["folder_path"] == "/Contrats/2026"


# --- lecture --------------------------------------------------------------------

def test_word_lu_en_pdf(construits, monkeypatch):
    inst, _ = construits
    inst.get_item.return_value = {"id": "i1", "name": "NDA v2.docx", "size": 10,
                                  "file": {"mimeType": "application/vnd.openxml"}}
    inst.download.return_value = b"%PDF"
    vus = _render_capture(monkeypatch)
    out = _tool("sharepoint_file")(op="download", drive_id="d1", path="Contrats/NDA v2.docx")
    inst.get_item.assert_called_once_with("d1", item_id=None, path="Contrats/NDA v2.docx")
    inst.download.assert_called_once_with("d1", item_id="i1", format="pdf",
                                          max_bytes=SHAREPOINT_PDF_MAX)
    assert vus[0]["filename"] == "NDA v2.pdf" and vus[0]["mime"] == "application/pdf"
    assert vus[0]["prefix"] == "sharepoint-files" and vus[0]["sub"] == "sub-1"
    assert out["converted_from"] == "docx"


@pytest.mark.parametrize("nom, source, retenu", [
    ("a.docx", 1, 25), ("a.docx", 40, 40), ("a.xlsx", 1, 16)])
def test_un_document_converti_retient_au_moins_25_mo(construits, monkeypatch, nom, source,
                                                     retenu):
    from oto_mcp.lecture_fichiers import memoire
    inst, _ = construits
    mo, vus = 1024 ** 2, []
    inst.get_item.return_value = {"id": "i1", "name": nom, "size": source * mo, "file": {}}
    inst.download.side_effect = lambda *a, **k: vus.append(
        sum(f.octets for f in memoire._tenus) // mo) or b"x"
    _render_capture(monkeypatch)
    _tool("sharepoint_file")(op="download", drive_id="d1", item_id="i1")
    assert vus == [retenu] and not memoire._tenus


def test_tableur_lu_tel_quel_avec_sa_feuille(construits, monkeypatch):
    inst, _ = construits
    mime = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    inst.get_item.return_value = {"id": "i1", "name": "budget.xlsx", "size": 10,
                                  "file": {"mimeType": mime}}
    inst.download.return_value = b"PK"
    vus = _render_capture(monkeypatch)
    out = _tool("sharepoint_file")(op="download", drive_id="d1", item_id="i1", sheet=0)
    inst.download.assert_called_once_with("d1", item_id="i1", format=None,
                                          max_bytes=50 * 1024 ** 2)
    assert vus[0]["mime"] == mime and vus[0]["sheet"] == 0
    assert "converted_from" not in out


def test_as_pdf_false_garde_l_original(construits, monkeypatch):
    inst, _ = construits
    inst.get_item.return_value = {"id": "i1", "name": "a.docx", "size": 1, "file": {}}
    inst.download.return_value = b"PK"
    _render_capture(monkeypatch)
    _tool("sharepoint_file")(op="download", drive_id="d1", item_id="i1", as_pdf=False)
    inst.download.assert_called_once_with("d1", item_id="i1", format=None,
                                          max_bytes=50 * 1024 ** 2)


def test_dossier_et_gros_fichier_refuses(construits, monkeypatch):
    inst, _ = construits
    inst.get_item.return_value = {"id": "i1", "name": "Contrats", "folder": {}}
    with pytest.raises(McpError, match="folder"):
        _tool("sharepoint_file")(op="download", drive_id="d1", item_id="i1")
    inst.get_item.return_value = {"id": "i2", "name": "film.mp4", "size": 60 * 1024 ** 2,
                                  "file": {}}
    with pytest.raises(McpError, match="50 MB"):
        _tool("sharepoint_file")(op="download", drive_id="d1", item_id="i2")
    inst.download.assert_not_called()


def test_options_de_lecture_hors_download_refusees(construits, monkeypatch):
    with pytest.raises(McpError, match="op='download'"):
        _tool("sharepoint_file")(drive_id="d1", as_pdf=True)


# --- dépôt ----------------------------------------------------------------------

def test_depot_texte(construits, monkeypatch):
    inst, _ = construits
    inst.upload.return_value = {"id": "n1", "name": "cr.md", "file": {}}
    out = _tool("sharepoint_file")(op="upload", drive_id="d1", path="CR", name="cr.md",
                                   content_text="# CR é")
    args, kw = inst.upload.call_args
    assert args == ("d1", "cr.md", "# CR é".encode())
    assert kw["parent_path"] == "CR" and kw["parent_id"] is None
    assert kw["conflict"] == "fail" and kw["content_type"] == "text/markdown"
    assert out["id"] == "n1"


def test_depot_base64_et_conflit(construits, monkeypatch):
    inst, _ = construits
    inst.upload.return_value = {"id": "n1"}
    _tool("sharepoint_file")(op="upload", drive_id="d1", name="nda.pdf", conflict="rename",
                             content_base64=base64.b64encode(b"%PDF").decode())
    args, kw = inst.upload.call_args
    assert args[2] == b"%PDF" and kw["conflict"] == "rename"
    assert kw["content_type"] == "application/pdf"


@pytest.mark.parametrize("kw", [{}, {"content_text": "a", "content_base64": "YQ=="},
                                {"content_base64": "pas du base64!"},
                                {"content_text": "a", "source": {"kind": "url", "url": "https://x.test/a"}}])
def test_depot_contenu_invalide(construits, monkeypatch, kw):
    with pytest.raises(McpError):
        _tool("sharepoint_file")(op="upload", drive_id="d1", name="a.txt", **kw)
    construits[0].upload.assert_not_called()


# --- dépôt depuis une source côté serveur (signaux 1382/1385 : des PDF de plusieurs
# Mo qu'un agent ne peut pas porter en base64 dans son contexte) ---------------------

def _source_resolue(monkeypatch, data=b"%PDF-1.7", filename="rapport.pdf",
                    mime="application/pdf"):
    from oto_mcp import file_source
    vus = []

    def resolve(source, *, max_bytes=file_source.DEFAULT_MAX_BYTES, **kw):
        vus.append((source, max_bytes))
        if len(data) > max_bytes:
            raise file_source.FileSourceError(
                f"source {source['kind']}: fichier de {len(data)} octets, limite {max_bytes}.")
        return file_source.ResolvedFile(data, filename, mime)

    monkeypatch.setattr("oto_mcp.file_source.resolve", resolve)
    return vus


def test_depot_depuis_un_fichier_de_projet(construits, monkeypatch):
    inst, _ = construits
    inst.upload.return_value = {"id": "n1"}
    vus = _source_resolue(monkeypatch)
    src = {"kind": "project_file", "project_id": 7, "file_id": 42}
    _tool("sharepoint_file")(op="upload", drive_id="d1", path="Suivi", source=src)
    args, kw = inst.upload.call_args
    # Le nom et le type viennent de la source quand `name` est omis ; la limite
    # passée au résolveur est CELLE du dépôt, pas le défaut de file_source.
    assert args == ("d1", "rapport.pdf", b"%PDF-1.7")
    assert kw["content_type"] == "application/pdf" and kw["parent_path"] == "Suivi"
    assert vus == [(src, X_UPLOAD_MAX())]


def test_depot_depuis_une_url_signee_avec_nom_impose(construits, monkeypatch):
    inst, _ = construits
    inst.upload.return_value = {"id": "n1"}
    _source_resolue(monkeypatch, data=b"col;val\n", filename="export.csv", mime="text/csv")
    _tool("sharepoint_file")(op="upload", drive_id="d1", name="machines.csv",
                             source={"kind": "url", "url": "https://s3.test/x?sig=1"})
    args, kw = inst.upload.call_args
    assert args[1] == "machines.csv" and kw["content_type"] == "text/csv"


def test_depot_source_trop_grosse_refusee_nommement(construits, monkeypatch):
    _source_resolue(monkeypatch, data=b"x" * (X_UPLOAD_MAX() + 1))
    with pytest.raises(McpError, match="source"):
        _tool("sharepoint_file")(op="upload", drive_id="d1",
                                 source={"kind": "project_file", "project_id": 7, "file_id": 1})
    construits[0].upload.assert_not_called()


def test_source_hors_upload_refusee(construits, monkeypatch):
    with pytest.raises(McpError, match="source"):
        _tool("sharepoint_file")(op="list", drive_id="d1",
                                 source={"kind": "url", "url": "https://x.test/a"})
    construits[0].list_children.assert_not_called()


def X_UPLOAD_MAX():
    from oto_mcp.tools import sharepoint as X
    return X._UPLOAD_MAX


# --- refus amont ----------------------------------------------------------------

def test_403_refus_nomme_permission(construits, monkeypatch):
    inst, _ = construits
    inst.list_children.side_effect = _upstream(403)
    with pytest.raises(McpError, match="not have rights"):
        _tool("sharepoint_file")(drive_id="d1")


def test_429_reste_reessayable(construits, monkeypatch):
    from oto.tools.common.errors import UpstreamHTTPError

    inst, _ = construits
    inst.list_children.side_effect = _upstream(429)
    with pytest.raises(UpstreamHTTPError):
        _tool("sharepoint_file")(drive_id="d1")


# --- projection -----------------------------------------------------------------

def test_vue_resserree_par_defaut_brut_avec_full(construits, monkeypatch):
    inst, _ = construits
    brut = {"id": "i1", "name": "a.pdf", "file": {"mimeType": "application/pdf"},
            "@microsoft.graph.downloadUrl": "https://x", "createdBy": {"user": {}}}
    inst.list_children.return_value = [brut]
    court = _tool("sharepoint_file")(drive_id="d1")["items"][0]
    assert "@microsoft.graph.downloadUrl" not in court and court["mimeType"] == "application/pdf"
    assert _tool("sharepoint_file")(drive_id="d1", full=True)["items"] == [brut]
    inst.search_sites.return_value = [{"id": "s1", "siteCollection": {"x": 1}}]
    assert "siteCollection" not in _tool("sharepoint_site")(query="a")["sites"][0]
    assert _tool("sharepoint_site")(query="a", full=True)["sites"][0]["siteCollection"]
