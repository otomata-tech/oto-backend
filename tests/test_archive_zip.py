"""Le type d'un document bureautique se juge sur les noms de son archive : un sommaire
trop long n'est jamais lu (`oto_mcp/archive_zip.py`)."""
from __future__ import annotations

import io
import zipfile

import pytest

from oto_mcp import archive_zip, media_store

ODT = "application/vnd.oasis.opendocument.text"
DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
OFFICE = {"[Content_Types].xml": "<Types/>", "word/document.xml": "<w:document/>"}
LIBRE = {"mimetype": ODT, "content.xml": "<office:document-content/>"}


def _archive(entrees: dict, parties: int = 0, long: int = 0) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for nom, contenu in entrees.items():
            z.writestr(nom, contenu)
        for i in range(parties):
            z.writestr(zipfile.ZipInfo(f"{i:x}".rjust(long, "p")), b"")
    return buf.getvalue()


@pytest.fixture
def lectures(monkeypatch):
    """La plus grosse lecture d'un seul tenant faite dans l'archive."""
    vues = []

    class Source(archive_zip._Source):
        def read(self, taille=-1, /):
            lu = super().read(taille)
            vues.append(len(lu))
            return lu
    monkeypatch.setattr(archive_zip, "_Source", Source)
    return vues


@pytest.mark.parametrize("nom,declare,entrees", [("a.docx", DOCX, OFFICE), ("a.odt", ODT, LIBRE)],
                         ids=["office", "libre"])
@pytest.mark.parametrize("fabriquer", [
    lambda e: _archive(e, 25_000, 60),                                   # sommaire ordinaire
    lambda e: _archive(e, 70_000),                                       # fin d'archive étendue
], ids=["long", "etendu"])
def test_un_sommaire_trop_long_n_est_pas_lu(lectures, nom, declare, entrees, fabriquer):
    data = fabriquer(entrees)
    assert archive_zip.sommaire_trop_long(data)
    with pytest.raises(media_store.MediaError, match="too many parts.*split it") as e:
        media_store.type_de_fichier_projet(data, declare, nom)
    assert (e.value.status, e.value.code) == (415, "file_type")
    assert max(lectures) < archive_zip.SOMMAIRE_MAX


@pytest.mark.parametrize("nom,declare,entrees", [("a.docx", DOCX, OFFICE), ("a.odt", ODT, LIBRE)],
                         ids=["office", "libre"])
def test_un_document_de_dix_mille_parties_passe(nom, declare, entrees):
    data = _archive(entrees, 10_000, 60)
    assert media_store.type_de_fichier_projet(data, declare, nom) == declare
    assert not archive_zip.sommaire_trop_long(data)
    assert not archive_zip.sommaire_trop_long(b"PK\x03\x04 pas une archive")
