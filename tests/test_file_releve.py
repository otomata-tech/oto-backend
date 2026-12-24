"""Une instance relevée par une autre ne commence plus de fichier (`releve.py`)."""
from __future__ import annotations

import os
import re
import subprocess
import sys
import time
from pathlib import Path

import pytest

from _pdf_texte import pdf_texte
from oto_mcp import file_extract as fe, file_extract_worker, media_store
from oto_mcp.lecture_fichiers import memoire, places, releve

PDF = pdf_texte(["une ligne de texte assez longue"])


@pytest.fixture
def temoin(tmp_path, monkeypatch):
    monkeypatch.setattr(releve, "racine_de_l_arbre", lambda: tmp_path)
    return tmp_path / releve.TEMOIN


def _poser(temoin: Path, decalage: float = 5) -> None:
    temoin.write_text("relevée")
    os.utime(temoin, (time.time() + decalage,) * 2)


def test_sans_temoin_tout_se_lit(temoin):
    assert not releve.relevee()
    assert fe.extract(PDF, "a.pdf", compte="a").ok


def test_relevee_elle_ne_commence_plus_rien_et_dit_de_relancer(temoin):
    _poser(temoin)
    out = fe.extract(PDF, "a.pdf", compte="a")
    assert out.status == fe.BUSY and "relance" in out.detail and "illisible" not in out.detail
    with pytest.raises(places.LectureOccupee, match="mise à jour"):
        with memoire.fichier("a", 1):
            pass
    assert not memoire._tenus and not memoire._attentes
    temoin.unlink()
    assert fe.extract(PDF, "a.pdf", compte="a").ok, "remise en service"


def test_ce_qui_est_commence_finit(temoin):
    with memoire.fichier("a", 1), places.place("a"):
        _poser(temoin)
        memoire.ajuster(2)
    assert not memoire._tenus


def test_un_temoin_plus_ancien_que_le_processus_ne_bloque_rien(temoin):
    _poser(temoin, decalage=-86400)
    assert fe.extract(PDF, "a.pdf", compte="a").ok


def test_un_temoin_illisible_ne_bloque_rien(temoin, monkeypatch):
    def refuser(self, **k):
        raise PermissionError("refusé")
    monkeypatch.setattr(type(temoin), "stat", refuser)
    assert not releve.relevee()


def test_la_boucle_de_fond_laisse_ses_fichiers_a_la_nouvelle_instance(temoin, monkeypatch):
    _poser(temoin)
    ecrits, lus = [], []
    monkeypatch.setattr(file_extract_worker.db, "save_extracted_text",
                        lambda *a, **k: ecrits.append(a))
    monkeypatch.setattr(media_store, "fetch_object", lambda *a, **k: lus.append(a))
    f = {"id": 1, "project_id": 1, "s3_key": "k", "filename": "a.pdf", "size_bytes": 10}
    assert file_extract_worker._extract_one(f) == fe.BUSY
    assert (ecrits, lus) == ([], []), "ni téléchargé, ni essai compté"


def test_le_serveur_seul_charge_le_module():
    """Il date le processus à son import : il vient avec le serveur, nommé par lui, pas au
    premier fichier lu."""
    source = Path(fe.__file__).with_name("server.py").read_text("utf-8")
    assert re.search(r"(?m)^from \.lecture_fichiers import releve\b", source)
    subprocess.run([sys.executable, "-c", "import sys, oto_mcp.server; "
                    "sys.exit('oto_mcp.lecture_fichiers.releve' not in sys.modules)"],
                   check=True, timeout=120)


def test_le_deploiement_ecrit_ce_nom_la_dans_l_arbre():
    script = (Path(fe.__file__).parents[1] / "deploy/oto-mcp-bluegreen.sh").read_text("utf-8")
    assert re.findall(r"(?m)^BG_TEMOIN=(.+)$", script) == [releve.TEMOIN]
