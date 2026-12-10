"""`drive_act(op="replace_content")` : remplacer le contenu d'un fichier Drive en gardant son
id (nouvelle révision).

Le besoin : un agent modifie un .docx du Drive d'une personne et le redépose sans casser son
lien — `drive_file(op="upload")` crée toujours un NOUVEAU fichier. L'outil est un acteur à
part (`<ns>_act`, `lecture.ACTE`), à blanc par défaut, et refuse un fichier Google natif (un
upload de média réimporterait tout son contenu). Avant d'écrire, il épingle la révision
courante : la version remplacée est conservée sans limite de durée, et si l'épinglage est
refusé rien n'est écrit. Un refus de Google ne rend que son statut et sa raison. Service
Google mocké, aucun réseau.
"""
import asyncio
import json
from types import SimpleNamespace
from unittest.mock import MagicMock

import httplib2
import pytest
from googleapiclient.errors import HttpError

from oto_mcp.mcp_errors import McpError

_DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
_SOURCE = {"kind": "project_file", "project_id": 1, "file_id": "pf-1"}
_META = {
    "id": "f1", "name": "contrat.docx", "mimeType": _DOCX, "size": "1200",
    "modifiedTime": "2026-12-01T10:00:00Z", "webViewLink": "https://drive/f1",
    "headRevisionId": "r1", "shared": True,
    "owners": [{"displayName": "Jane Doe", "emailAddress": "jane@example.com"}],
    "permissionIds": ["p1", "anyoneWithLink"],
    "permissions": [{"type": "user", "role": "owner"}, {"type": "anyone", "role": "reader"}]}


def _register():
    from fastmcp import FastMCP
    from oto_mcp.tools import drive as D

    m = FastMCP("t")
    D.register(m)
    return m


def _tool():
    return asyncio.run(_register().get_tool("drive_act"))


def _call(**kwargs):
    return asyncio.run(_tool().fn(**kwargs))


def _http_error(status: int, reason: str) -> HttpError:
    content = json.dumps({"error": {"code": status, "message": "Refused.",
                                    "errors": [{"reason": reason}]}}).encode()
    return HttpError(httplib2.Response({"status": status}), content,
                     uri="https://www.googleapis.com/upload/drive/v3/files/f1"
                         "?uploadType=resumable&upload_id=ADPycdu-not-a-real-id")


@pytest.fixture
def client(monkeypatch):
    """Faux `DriveClient` (son `service` Google) ; chaque appel Google s'inscrit dans
    `client.journal`, dans l'ordre."""
    from oto_mcp.tools import drive as D

    inst = MagicMock()
    inst.journal = []
    monkeypatch.setattr(D, "_client_for_user", lambda account=None: inst)
    monkeypatch.setattr(D, "_resolve_upload", lambda source: SimpleNamespace(
        data=b"nouveau contenu", filename="contrat-v2.docx", mime=_DOCX))
    files = inst.service.files.return_value
    revisions = inst.service.revisions.return_value

    def _etape(nom, rendu):
        def _execute():
            inst.journal.append(nom)
            if isinstance(rendu, Exception):
                raise rendu
            return dict(rendu)
        return _execute

    inst.etape = _etape
    files.get.return_value.execute.side_effect = _etape("lire", _META)
    revisions.update.return_value.execute.side_effect = _etape(
        "epingler", {"id": "r1", "keepForever": True})
    files.update.return_value.execute.side_effect = _etape(
        "remplacer", {"id": "f1", "name": "contrat.docx", "mimeType": _DOCX,
                      "headRevisionId": "r2"})
    return inst


def _files(client):
    return client.service.files.return_value


def _revisions(client):
    return client.service.revisions.return_value


def test_l_outil_agit_et_le_client_le_fait_confirmer():
    a = _tool().annotations
    assert (a.readOnlyHint, a.destructiveHint, a.openWorldHint) == (False, True, True)


def test_a_blanc_par_defaut_decrit_sans_rien_ecrire(client):
    out = _call(op="replace_content", file_id="f1", source=_SOURCE)
    assert out["dry_run"] is True
    assert out["file"] == {"id": "f1", "name": "contrat.docx", "mimeType": _DOCX,
                           "size": "1200", "modifiedTime": "2026-12-01T10:00:00Z",
                           "webViewLink": "https://drive/f1"}
    assert out["incoming"] == {"filename": "contrat-v2.docx", "mimeType": _DOCX,
                               "size": len(b"nouveau contenu")}
    assert "kept with no time limit" in out["replaced_version"]
    assert client.journal == ["lire"]
    _revisions(client).update.assert_not_called()
    _files(client).update.assert_not_called()


def test_l_apercu_dit_le_proprietaire_et_le_partage(client):
    out = _call(op="replace_content", file_id="f1", source=_SOURCE)
    assert out["sharing"] == {
        "owners": [{"name": "Jane Doe", "email": "jane@example.com"}], "shared": True,
        "shared_drive": None, "link_access": "anyone with the link can read it"}
    fields = _files(client).get.call_args.kwargs["fields"]
    for champ in ("headRevisionId", "owners(", "shared", "driveId", "permissions("):
        assert champ in fields


def test_l_apercu_dit_le_drive_partage_et_se_tait_sans_lien_public(client):
    meta = {**_META, "driveId": "0AShared", "shared": False,
            "permissionIds": ["p1"], "permissions": [{"type": "user", "role": "owner"}]}
    _files(client).get.return_value.execute.side_effect = client.etape("lire", meta)
    sharing = _call(op="replace_content", file_id="f1", source=_SOURCE)["sharing"]
    assert sharing["shared_drive"] == "0AShared" and sharing["shared"] is False
    assert "link_access" not in sharing


def test_le_remplacement_epingle_la_tete_puis_ecrit_en_gardant_l_id(client):
    out = _call(op="replace_content", file_id="f1", source=_SOURCE, dry_run=False)
    # Ordre exact : relecture, épinglage de la révision remplacée, puis l'écriture.
    assert client.journal == ["lire", "epingler", "remplacer"]
    rev = _revisions(client).update.call_args.kwargs
    assert (rev["fileId"], rev["revisionId"], rev["body"]) == ("f1", "r1",
                                                               {"keepForever": True})
    kw = _files(client).update.call_args.kwargs
    assert kw["fileId"] == "f1" and kw["supportsAllDrives"] is True
    # La nouvelle révision n'est pas épinglée : chaque épinglage compte sur les 200.
    assert "keepRevisionForever" not in kw
    # Aucune métadonnée : nom, dossier et partages restent ceux du fichier.
    assert "body" not in kw
    media = kw["media_body"]
    assert media.mimetype() == _DOCX
    assert media.getbytes(0, media.size()) == b"nouveau contenu"
    assert out["id"] == "f1" and out["kept_revision_id"] == "r1"
    assert "kept with no time limit" in out["replaced_version"]
    client.upload_bytes.assert_not_called()
    _files(client).create.assert_not_called()


def test_un_epinglage_refuse_n_ecrit_rien(client):
    _revisions(client).update.return_value.execute.side_effect = client.etape(
        "epingler", _http_error(403, "revisionsNotSupported"))
    with pytest.raises(McpError, match="nothing was replaced") as e:
        _call(op="replace_content", file_id="f1", source=_SOURCE, dry_run=False)
    assert "HTTP 403, revisionsNotSupported" in str(e.value)
    assert client.journal == ["lire", "epingler"]
    _files(client).update.assert_not_called()


def test_sans_revision_courante_rien_n_est_ecrit(client):
    meta = {k: v for k, v in _META.items() if k != "headRevisionId"}
    _files(client).get.return_value.execute.side_effect = client.etape("lire", meta)
    with pytest.raises(McpError, match="no current version to keep"):
        _call(op="replace_content", file_id="f1", source=_SOURCE, dry_run=False)
    _revisions(client).update.assert_not_called()
    _files(client).update.assert_not_called()


@pytest.mark.parametrize("mime", ["application/vnd.google-apps.document",
                                  "application/vnd.google-apps.spreadsheet",
                                  "application/vnd.google-apps.folder"])
@pytest.mark.parametrize("dry_run", [True, False])
def test_un_fichier_google_natif_est_refuse(client, mime, dry_run):
    _files(client).get.return_value.execute.side_effect = client.etape(
        "lire", {"id": "f1", "name": "Note", "mimeType": mime, "headRevisionId": "r1"})
    with pytest.raises(McpError) as e:
        _call(op="replace_content", file_id="f1", source=_SOURCE, dry_run=dry_run)
    msg = str(e.value)
    assert "Google-native" in msg and "Docs" in msg and "Sheets" in msg
    assert client.journal == ["lire"]


def test_une_source_d_un_autre_type_est_refusee(client, monkeypatch):
    from oto_mcp.tools import drive as D

    monkeypatch.setattr(D, "_resolve_upload", lambda source: SimpleNamespace(
        data=b"%PDF", filename="contrat.pdf", mime="application/pdf"))
    with pytest.raises(McpError, match="keeps its type"):
        _call(op="replace_content", file_id="f1", source=_SOURCE, dry_run=False)
    assert client.journal == ["lire"]


def test_une_source_sans_type_prend_celui_du_fichier(client, monkeypatch):
    from oto_mcp.tools import drive as D

    monkeypatch.setattr(D, "_resolve_upload", lambda source: SimpleNamespace(
        data=b"x", filename="sans-extension", mime="application/octet-stream"))
    _call(op="replace_content", file_id="f1", source=_SOURCE, dry_run=False)
    assert _files(client).update.call_args.kwargs["media_body"].mimetype() == _DOCX


def test_un_refus_de_google_ne_rend_que_son_statut_et_sa_raison(client):
    _files(client).update.return_value.execute.side_effect = client.etape(
        "remplacer", _http_error(403, "insufficientFilePermissions"))
    with pytest.raises(McpError) as e:
        _call(op="replace_content", file_id="f1", source=_SOURCE, dry_run=False)
    msg = str(e.value)
    assert "HTTP 403, insufficientFilePermissions" in msg
    assert "upload_id" not in msg and "googleapis.com" not in msg


def test_un_refus_a_la_lecture_ne_rend_pas_l_adresse_appelee(client):
    _files(client).get.return_value.execute.side_effect = client.etape(
        "lire", _http_error(404, "notFound"))
    with pytest.raises(McpError) as e:
        _call(op="replace_content", file_id="f1", source=_SOURCE)
    assert "HTTP 404, notFound" in str(e.value)
    assert "upload_id" not in str(e.value)


def test_une_panne_sans_reponse_ne_rend_que_sa_classe(client):
    _files(client).update.return_value.execute.side_effect = client.etape(
        "remplacer", TimeoutError("https://www.googleapis.com/upload?upload_id=x"))
    with pytest.raises(McpError, match=r"did not answer \(TimeoutError\)") as e:
        _call(op="replace_content", file_id="f1", source=_SOURCE, dry_run=False)
    assert "upload_id" not in str(e.value)


def test_un_compte_sans_drive_est_refuse(monkeypatch):
    from oto_mcp.tools import drive as D

    monkeypatch.setattr("oto_mcp.access.current_user_sub_or_raise", lambda: "sub-1")

    def _refus(sub, account=None, service=None):
        raise RuntimeError("jane@example.com has not authorized Google Drive")

    monkeypatch.setattr(D.google_oauth, "credentials_for", _refus)
    with pytest.raises(McpError, match="has not authorized Google Drive"):
        _call(op="replace_content", file_id="f1", source=_SOURCE, dry_run=False)
