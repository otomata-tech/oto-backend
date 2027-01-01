"""Pièces jointes d'un mail Gmail composé (`gmail` op=draft, `gmail_act` op=send) (#206/#226/#235).

Le GmailClient attend des CHEMINS locaux ; le serveur MCP n'a pas le disque de
l'utilisateur → `_resolve_attachments` résout des refs `file_source` (drive/gmail/
url, ex. une URL signée d'oto_upload_url) en fichiers temporaires, passés au client,
puis nettoyés. On teste l'écriture temp, le cleanup, la défense path-traversal et la
propagation d'erreur (sans fuite de temp).
"""
from __future__ import annotations

import inspect
import os
import time

import pytest

from oto_mcp import server
from oto_mcp.file_source import FileSourceError, ResolvedFile
from oto_mcp.tools import gmail


def test_no_attachments_is_noop():
    for val in (None, []):
        paths, cleanup = gmail._resolve_attachments(val)
        assert paths == []
        cleanup()  # ne lève pas


def test_resolves_to_temp_files_then_cleans_up(monkeypatch):
    files = iter([
        ResolvedFile(b"PDF-BYTES-1", "plaquette.pdf", "application/pdf"),
        ResolvedFile(b"DATA-2", "notes.txt", "text/plain"),
    ])
    monkeypatch.setattr(gmail.file_source, "resolve", lambda s: next(files))
    srcs = [{"kind": "url", "url": "https://x/signed"}, {"kind": "drive", "file_id": "y"}]
    paths, cleanup = gmail._resolve_attachments(srcs)
    assert len(paths) == 2
    assert os.path.basename(paths[0]) == "plaquette.pdf"
    with open(paths[0], "rb") as f:
        assert f.read() == b"PDF-BYTES-1"
    with open(paths[1], "rb") as f:
        assert f.read() == b"DATA-2"
    cleanup()
    assert not os.path.exists(paths[0]) and not os.path.exists(paths[1])


def test_filename_is_basename_only(monkeypatch):
    # anti path-traversal : un filename « ../../evil » ne sort jamais du tmpdir
    monkeypatch.setattr(gmail.file_source, "resolve",
                        lambda s: ResolvedFile(b"x", "../../evil.sh", "text/plain"))
    paths, cleanup = gmail._resolve_attachments([{"kind": "url", "url": "u"}])
    try:
        assert os.path.basename(paths[0]) == "evil.sh"
        assert ".." not in os.path.relpath(paths[0], os.path.dirname(os.path.dirname(paths[0])))
    finally:
        cleanup()


def test_bad_ref_raises_and_cleans_up(monkeypatch):
    def _resolve(s):
        if s["kind"] == "url":
            return ResolvedFile(b"ok", "a.pdf", "application/pdf")
        raise FileSourceError("ref illisible")
    monkeypatch.setattr(gmail.file_source, "resolve", _resolve)
    with pytest.raises(FileSourceError, match="illisible"):
        gmail._resolve_attachments([{"kind": "url", "url": "u"}, {"kind": "drive", "file_id": "bad"}])


# ── le ménage au démarrage : ce qu'un arrêt brutal a laissé, et rien d'autre ─────

@pytest.fixture
def tmp_du_service(tmp_path, monkeypatch):
    racine = tmp_path / "tmp"
    racine.mkdir()
    monkeypatch.setattr(gmail.tempfile, "gettempdir", lambda: str(racine))
    return racine


def _dossier(racine, nom, *, age_s):
    d = racine / nom
    d.mkdir()
    (d / "piece.pdf").write_bytes(b"x")
    quand = time.time() - age_s
    os.utime(d, (quand, quand))
    return d


_VIEUX = gmail._ATTACHMENTS_ORPHAN_AGE_S + 60


def test_menage_efface_un_dossier_orphelin(tmp_du_service):
    d = _dossier(tmp_du_service, "oto-gmail-att-vieux", age_s=_VIEUX)
    assert gmail.purge_orphan_attachments() == 1
    assert not d.exists()


def test_menage_garde_un_envoi_peut_etre_en_cours(tmp_du_service):
    """Pendant une bascule, l'ancienne instance envoie encore."""
    d = _dossier(tmp_du_service, "oto-gmail-att-recent", age_s=_VIEUX - 120)
    assert gmail.purge_orphan_attachments() == 0
    assert (d / "piece.pdf").exists()


def test_menage_garde_un_autre_prefixe(tmp_du_service):
    d = _dossier(tmp_du_service, "oto-autre-vieux", age_s=_VIEUX)
    assert gmail.purge_orphan_attachments() == 0
    assert d.exists()


def test_menage_garde_le_dossier_d_un_autre_utilisateur(tmp_du_service, monkeypatch):
    d = _dossier(tmp_du_service, "oto-gmail-att-autrui", age_s=_VIEUX)
    monkeypatch.setattr(gmail.os, "geteuid", lambda: d.stat().st_uid + 1)
    assert gmail.purge_orphan_attachments() == 0
    assert d.exists()


def test_menage_ne_suit_pas_un_lien_symbolique(tmp_du_service, tmp_path):
    cible = _dossier(tmp_path, "ailleurs", age_s=_VIEUX)
    lien = tmp_du_service / "oto-gmail-att-lien"
    lien.symlink_to(cible, target_is_directory=True)
    os.utime(lien, (1, 1), follow_symlinks=False)
    # Un lien DANS un dossier effacé : le lien part, sa cible reste.
    d = _dossier(tmp_du_service, "oto-gmail-att-vieux", age_s=0)
    (d / "lien").symlink_to(cible, target_is_directory=True)
    os.utime(d, (1, 1))
    assert gmail.purge_orphan_attachments() == 1
    assert lien.is_symlink() and not d.exists()
    assert (cible / "piece.pdf").exists()


def test_menage_garde_un_simple_fichier(tmp_du_service):
    f = tmp_du_service / "oto-gmail-att-fichier"
    f.write_bytes(b"x")
    os.utime(f, (1, 1))
    assert gmail.purge_orphan_attachments() == 0
    assert f.exists()


def test_menage_un_echec_est_journalise_et_n_arrete_pas_les_suivants(
        tmp_du_service, monkeypatch, caplog):
    _dossier(tmp_du_service, "oto-gmail-att-a", age_s=_VIEUX)
    _dossier(tmp_du_service, "oto-gmail-att-b", age_s=_VIEUX)
    vrai = gmail.shutil.rmtree

    def rmtree(path, *a, **k):
        if path.endswith("-a"):
            raise PermissionError("refusé")
        return vrai(path, *a, **k)
    monkeypatch.setattr(gmail.shutil, "rmtree", rmtree)
    with caplog.at_level("WARNING", logger=gmail.__name__):
        assert gmail.purge_orphan_attachments() == 1
    assert "oto-gmail-att-a not deleted: PermissionError" in caplog.text


def test_menage_dossier_temporaire_illisible_ne_leve_pas(tmp_path, monkeypatch, caplog):
    monkeypatch.setattr(gmail.tempfile, "gettempdir", lambda: str(tmp_path / "absent"))
    with caplog.at_level("WARNING", logger=gmail.__name__):
        assert gmail.purge_orphan_attachments() == 0
    assert "temporary folder unreadable" in caplog.text


def test_le_demarrage_fait_le_menage_apres_la_base():
    source = inspect.getsource(server.main)
    assert (source.index("_prepare_database()")
            < source.index("gmail.purge_orphan_attachments()")
            < source.index("uvicorn.run("))
