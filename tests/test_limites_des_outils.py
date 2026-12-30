"""Chaque outil qui rend un fichier passe SA limite (`oto_mcp/fichier_borne.py`) à la
bibliothèque, et rend un refus qui dit la taille, la limite et quoi faire à la place. La
lecture elle-même est couverte par `test_fichier_borne.py` et par la bibliothèque."""
from __future__ import annotations

import asyncio
import importlib
import inspect
import io
from unittest.mock import MagicMock

import pytest
import requests

from oto_mcp import fichier_borne as F
from oto_mcp.mcp_errors import McpError

MO = 1024 * 1024
IMG_CHAT = "/chats/19:x@unq.gbl.spaces/messages/1/hostedContents/a/$value"
MOIS = {"periode": "2026-05"}
CHARGES = {"numero_dossier": "001", "report": "charges_table"}

CAS = [
    ("drive", "drive_file", {"op": "download", "file_id": "f1"}, "get_file_bytes",
     "DRIVE_FICHIER_MAX", "Google Drive"),
    ("threecx", "threecx_recording", {"rec_id": 4}, "download_recording",
     "THREECX_ENREGISTREMENT_MAX", "3CX console"),
    ("teams", "teams", {"op": "image", "image": IMG_CHAT}, "get_hosted_content",
     "TEAMS_IMAGE_MAX", "webUrl"),
    ("yousign", "yousign_document_signe", {"demande_id": "d", "document_id": "x"},
     "download_document", "YOUSIGN_DOCUMENT_MAX", "in Yousign"),
    ("zohosign", "zohosign", {"op": "download_pdf", "request_id": "R1"}, "download_pdf",
     "ZOHOSIGN_DOCUMENT_MAX", "in Zoho Sign"),
    ("zohosign", "zohosign", {"op": "download_certificate", "request_id": "R1"},
     "download_completion_certificate", "ZOHOSIGN_DOCUMENT_MAX", "in Zoho Sign"),
    ("payfit_paie", "payfit_payslip", {"op": "download", "collaborator_id": "k",
     "contract_id": "c", "payslip_id": "p"}, "get_payslip", "PAYFIT_DOCUMENT_MAX", "in PayFit"),
    ("payfit_paie", "payfit_payslip", {"op": "overtime", "collaborator_id": "k"},
     "get_payslip", "PAYFIT_DOCUMENT_MAX", "one by one"),
    ("payfit_paie", "payfit_payroll", {"op": "accounting_export", "date": "202605"},
     "get_accounting_export", "PAYFIT_DOCUMENT_MAX", "op='accounting'"),
    ("payfit_paie", "payfit_payroll", {"op": "payment_file", "date": "202605"},
     "get_payment_file", "PAYFIT_DOCUMENT_MAX", "in PayFit"),
    ("payfit_social", None, {"op": "download", "document_id": "d"}, "get_document",
     "PAYFIT_DOCUMENT_MAX", "in PayFit"),
    ("silae_documents", "silae_report", {**CHARGES, "op": "status", "task_id": "t"},
     "statut_edition", "SILAE_DOCUMENT_MAX", "shorter range"),
    ("silae_documents", "silae_report", {**CHARGES, **MOIS}, "edition_tableau_charges",
     "SILAE_DOCUMENT_MAX", "shorter range"),
    ("silae_documents", "silae_report", {**CHARGES, **MOIS, "report": "contributions_detail"},
     "edition_detail_cotisations", "SILAE_DOCUMENT_MAX", "shorter range"),
    ("silae_documents", "silae_report", {**CHARGES, **MOIS, "report": "declaration_summaries"},
     "recap_declarations", "SILAE_DOCUMENT_MAX", "in Silae"),
    ("zeendoc", "zeendoc", {"op": "text", "binder": "coll_2", "res_id": 9},
     "get_document_text", "ZEENDOC_TEXTE_MAX", "op='file'"),
    ("silae_documents", "silae_declaration", {"numero_dossier": "001", "op": "dsn_content",
     **MOIS, "etablissement": "E", "type_dsn": 0, "fraction": 1}, "contenu_partiel_dsn",
     "SILAE_DOCUMENT_MAX", "segments"),
]


def _outil(module, nom):
    from fastmcp import FastMCP
    m = FastMCP("t")
    module.register(m)
    if nom is None:  # le seul outil du module qui rend un document
        nom = next(o.name for o in asyncio.run(m._list_tools()) if "document_id" in
                   inspect.signature(o.fn).parameters)
    fn = asyncio.run(m.get_tool(nom)).fn

    def joue(**kw):
        rendu = fn(**kw)
        return asyncio.run(rendu) if inspect.iscoroutine(rendu) else rendu
    return joue


@pytest.fixture
def pose(monkeypatch):
    """`pose(module, client)` : l'outil parle à `client`, documents ouverts."""
    monkeypatch.setattr("oto_mcp.access.current_user_sub_or_raise", lambda: "s")

    def _pose(nom, client):
        module = importlib.import_module(f"oto_mcp.tools.{nom}")
        client.__enter__.return_value = client
        client.list_payslips.return_value = {"payslips": [
            {"year": 2026, "month": 5, "contractId": "c", "payslipId": "p"}]}

        async def attendu(account=None):
            return client

        for attribut, valeur in {
                "_client": lambda: client, "client": lambda: client,
                "client_for": lambda *a, **k: client, "_client_for_user_async": attendu,
                "documents_unlocked": lambda: True, "_documents_allowed": lambda: None}.items():
            if hasattr(module, attribut):
                monkeypatch.setattr(module, attribut, valeur)
        monkeypatch.setattr("oto_mcp.tools.payfit_garde.documents_unlocked", lambda: True)
        monkeypatch.setattr("oto.tools.zeendoc.ZeendocClient", lambda **k: client)
        monkeypatch.setattr("oto_mcp.access.resolve_credential_fields", lambda *a, **k: {})
        return module
    return _pose


@pytest.mark.parametrize("module,outil,args,methode,limite,suite", CAS,
                         ids=[f"{c[0]}-{c[3]}-{i}" for i, c in enumerate(CAS)])
def test_l_outil_passe_sa_limite_et_dit_quoi_faire(pose, module, outil, args, methode,
                                                   limite, suite):
    from oto.tools.common import FileTooLarge

    borne, client = getattr(F, limite), MagicMock()

    def lire(*a, max_bytes, **k):
        assert max_bytes == borne
        raise FileTooLarge("doc.pdf", max_bytes, size=borne + MO)

    getattr(client, methode).side_effect = lire
    with pytest.raises(McpError) as e:
        _outil(pose(module, client), outil)(**args)
    for attendu in ("coll_2_9.txt" if module == "zeendoc" else "doc.pdf", F.poids(borne + MO), F.poids(borne), suite):
        assert attendu in str(e.value)


def test_les_limites_decidees():
    assert {n: v // MO for n, v in vars(F).items() if n.endswith("_MAX")} == {
        "GMAIL_PIECE_MAX": 112, "DRIVE_FICHIER_MAX": 100, "SHAREPOINT_FICHIER_MAX": 50,
        "SHAREPOINT_PDF_MAX": 100, "TEAMS_IMAGE_MAX": 25, "THREECX_ENREGISTREMENT_MAX": 100,
        "GRAIN_ENREGISTREMENT_MAX": 256, "ZOHOSIGN_DOCUMENT_MAX": 100,
        "YOUSIGN_DOCUMENT_MAX": 100, "PAYFIT_DOCUMENT_MAX": 100, "SILAE_DOCUMENT_MAX": 100,
        "INQOM_ZIP_MAX": 200, "ZEENDOC_TEXTE_MAX": 10, "ELEVENLABS_AUDIO_MAX": 128,
        "ELEVENLABS_MINUTAGE_MAX": 64, "ELEVENLABS_APERCUS_MAX": 16}


# ── Grain : la taille, sans le fichier ────────────────────────────────────────

@pytest.fixture
def grain(monkeypatch):
    """`grain(taille, annonce)` : l'outil sur le vrai client ; `(rendu, octets servis)`."""
    from oto_mcp.tools import grain as G

    monkeypatch.setattr("oto_mcp.access.resolve_api_key", lambda *a, **k: ("k", False))
    monkeypatch.setattr(G, "GRAIN_ENREGISTREMENT_MAX", 4 * MO)

    def joue(taille, annonce):
        lus = []

        class Corps(io.BytesIO):
            def read(self, n=-1, **_):
                lus.append(len(bout := super().read(n)))
                return bout

        def request(self, method, url, *, stream=False, **_):
            r = requests.Response()
            r.status_code, r.raw = 200, Corps(b"x" * taille)
            if annonce:
                r.headers["Content-Length"] = str(taille)
            return r

        monkeypatch.setattr(requests.Session, "request", request)
        try:
            rendu = _outil(G, "grain_recording_file")(op="download", recording_id="r1")
        except McpError as e:
            rendu = e
        return rendu, sum(lus)
    return joue


def test_grain_rend_la_taille_annoncee_sans_lire_le_fichier(grain):
    rendu, lus = grain(9 * MO, annonce=True)
    assert rendu == {"recording_id": "r1", "size_bytes": 9 * MO,
                     "note": "Binary content returned as bytes, not shown inline."}
    assert lus == 0


def test_grain_sans_taille_annoncee_compte_le_fichier(grain):
    assert grain(3 * MO, annonce=False)[0]["size_bytes"] == 3 * MO


def test_grain_sans_taille_annoncee_s_arrete_a_la_limite(grain):
    refus, lus = grain(40 * MO, annonce=False)
    assert "4.0 MB" in str(refus) and "in Grain" in str(refus)
    assert lus < 5 * MO


# ── Zeendoc : le texte, jugé à la lecture puis une fois en UTF-8 ───────────────

@pytest.mark.parametrize("taille,passe", [(10, True), (11, False)])
def test_zeendoc_texte_juge_une_fois_en_utf8(monkeypatch, taille, passe):
    from oto_mcp.tools import zeendoc as Z

    client = MagicMock()
    client.get_document_text.return_value = "é" * (taille // 2) + "x" * (taille % 2)
    monkeypatch.setattr("oto.tools.zeendoc.ZeendocClient", lambda **k: client)
    monkeypatch.setattr("oto_mcp.access.resolve_credential_fields", lambda *a, **k: {})
    monkeypatch.setattr(Z, "_render", lambda data, nom, mime: {"size": len(data)})
    monkeypatch.setattr(Z, "ZEENDOC_TEXTE_MAX", 10)
    lire = _outil(Z, "zeendoc")
    if passe:
        assert lire(op="text", binder="coll_2", res_id=9) == {"size": 10}
        client.get_document_text.assert_called_once_with("coll_2", 9, max_bytes=10)
    else:
        with pytest.raises(McpError, match="11 bytes.*10 bytes.*op='file'"):
            lire(op="text", binder="coll_2", res_id=9)
