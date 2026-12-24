"""La lecture d'un document dans son processus jetable (`oto_mcp/lecture_fichiers/`) :
même résultat qu'une lecture directe, et chaque borne rend un verdict nommé."""
from __future__ import annotations

import io
import re
import threading
import time
import zipfile
from pathlib import Path

import docx
import openpyxl
import pytest

from _pdf_texte import jpeg_minimal, pdf_sans_texte, pdf_scanne, pdf_texte
from oto_mcp import file_content, file_extract as fe, media_store
from oto_mcp.lecture_fichiers import images_de_page, lecteurs, places, processus

RACINE = Path(__file__).resolve().parent.parent


def _docx(paragraphes: list[str]) -> bytes:
    d = docx.Document()
    for p in paragraphes:
        d.add_paragraph(p)
    d.add_table(rows=1, cols=1).rows[0].cells[0].text = "une cellule — « été » 😀"
    buf = io.BytesIO()
    d.save(buf)
    return buf.getvalue()


def _docx_aere(paragraphes: int) -> bytes:
    """Des paragraphes vides, posés dans le XML : l'API de `docx` les ajoute un à un."""
    buf = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(_docx([]))) as z, \
            zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as sortie:
        for nom in z.namelist():
            partie = z.read(nom)
            if nom == "word/document.xml":
                partie = partie.replace(b"<w:body>", b"<w:body>" + b"<w:p/>" * paragraphes)
            sortie.writestr(nom, partie)
    return buf.getvalue()


def _xlsx(lignes: int = 3) -> bytes:
    wb = openpyxl.Workbook()
    wb.active.title = "Été"
    for i in range(lignes):
        wb.active.append([i, "société", 1.5, None, True])
    wb.create_sheet("Vide")
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


@pytest.fixture
def fils(monkeypatch, tmp_path):
    """Remplace le programme du processus par `corps`."""
    def poser(corps: str) -> None:
        script = tmp_path / "fils.py"
        script.write_text(corps, encoding="utf-8")
        monkeypatch.setattr(processus, "_FILS", script)
    return poser


@pytest.fixture
def depot(monkeypatch):
    monkeypatch.setattr(media_store, "upload_private", lambda *a, **k: "https://signed/x")
    monkeypatch.setattr(media_store, "presign_expiry", lambda: 3600)


@pytest.fixture
def sans_place(monkeypatch):
    """Toutes les places prises, et une attente courte."""
    monkeypatch.setattr(places, "ATTENTE_S", 0.05)
    with places.place("x"), places.place("y"):
        yield


# ── la lecture ordinaire ─────────────────────────────────────────────────────

@pytest.mark.parametrize("ext,data", [
    ("pdf", pdf_texte(["Facture 42", "Total 1 200,00 é"])),
    ("pdf", pdf_sans_texte()),
    ("pdf", b"pas un pdf"),
    ("docx", _docx(["un paragraphe", "un autre"])),
    ("xlsx", _xlsx()),
], ids=["texte", "scan", "corrompu", "word", "excel"])
def test_le_verdict_est_celui_du_lecteur(ext, data):
    assert fe._document(data, ext, "s") == lecteurs.LECTEURS[ext](data)


def test_le_rendu_d_un_tableur_est_celui_du_lecteur():
    data = _xlsx()
    assert fe.render_xlsx_csv(data, compte="s") == lecteurs.rendre_en_csv(
        data, sheet=None, max_rows=fe.DEFAULT_SHEET_ROWS, max_chars=fe.MAX_TEXT_CHARS)


def test_les_images_de_page_sont_celles_du_lecteur():
    data = pdf_scanne([("/DCTDecode", jpeg_minimal())])
    assert fe.page_images(data, compte="s", max_pages=5, max_bytes=1000) == \
        images_de_page.jpeg_des_pages(data, max_pages=5, max_octets=1000) == \
        ([jpeg_minimal()], None)


def test_le_processus_n_herite_d_aucune_variable(fils, monkeypatch):
    monkeypatch.setenv("OTO_ESSAI_SECRET", "x")
    fils("import json, os; print(json.dumps({'valeur': sorted(os.environ)}))")
    assert "OTO_ESSAI_SECRET" not in processus.lire("texte", b"x", compte="s")
    assert set(processus.lire("texte", b"x", compte="s")) <= {"LC_CTYPE"}    # posée par Python


# ── les bornes ───────────────────────────────────────────────────────────────

def _illisible(out: fe.Extraction, raison: str) -> None:
    assert out.status == fe.UNREADABLE and raison in out.detail
    assert "fichier d'origine" in out.detail, "le refus dit quoi faire à la place"
    assert not fe.is_retryable(out.status)


def test_trop_de_memoire_est_un_verdict_definitif(monkeypatch):
    monkeypatch.setattr(processus, "MEMOIRE_MAX", 128 * 1024 * 1024)
    _illisible(fe.extract(_docx(["mot " * 2_000_000] * 5), "long.docx", compte="s"), "mémoire")
    _illisible(fe.extract(_docx_aere(3_000_000), "aere.docx", compte="s"), "mémoire")
    monkeypatch.undo()
    assert fe.extract(_docx(["un document ordinaire"]), "suivant.docx", compte="s").ok


def test_trop_long_est_un_verdict_definitif(fils, monkeypatch):
    monkeypatch.setattr(processus, "DUREE_MAX_S", 1)
    fils("import time; time.sleep(60)")
    debut = time.monotonic()
    _illisible(fe.extract(b"%PDF", "lent.pdf", compte="s"), "dépasse 1 s")
    assert time.monotonic() - debut < 10


def test_le_temps_de_calcul_epuise_se_dit_comme_une_lecture_trop_longue(fils):
    """La limite souple arrête le processus par son propre signal, avant la dure."""
    fils(f"""
import resource, runpy
borner = runpy.run_path({str(processus._FILS)!r})["_borner"]
borner(512 * 1024 * 1024, 0)
assert resource.getrlimit(resource.RLIMIT_CPU) == (1, 2)
while True: pass
""")
    _illisible(fe.extract(b"%PDF", "a.pdf", compte="s"), "sa lecture dépasse")


def test_une_reponse_trop_grosse_est_refusee(fils, monkeypatch):
    monkeypatch.setattr(processus, "SORTIE_MAX", 1000)
    fils("print('x' * 100_000)")
    _illisible(fe.extract(b"%PDF", "a.pdf", compte="s"), "trop volumineux")


def test_un_fichier_trop_lourd_n_est_pas_lance(fils, monkeypatch):
    monkeypatch.setattr(processus, "ENTREE_MAX", 1024 * 1024)
    fils("raise SystemExit(3)")
    _illisible(fe.extract(b"x" * (2 * 1024 * 1024), "a.pdf", compte="s"), "2 Mo")


@pytest.mark.parametrize("signal,statut", [("SIGSEGV", fe.UNREADABLE),
                                           ("SIGKILL", fe.FAILED), ("SIGTERM", fe.FAILED)])
def test_un_processus_arrete_rend_un_statut(fils, signal, statut):
    """Tombé sur le fichier : définitif. Arrêté du dehors : reprenable."""
    fils(f"import os, signal; os.kill(os.getpid(), signal.{signal})")
    out = fe.extract(b"%PDF", "a.pdf", compte="s")
    assert out.status == statut and out.detail and not out.text
    with pytest.raises(fe.SpreadsheetError) as e:
        fe.render_xlsx_csv(b"PK", compte="s")
    assert e.value.status == statut


def test_un_long_pdf_rend_le_debut_et_dit_ou_il_s_arrete(monkeypatch):
    data = pdf_texte(["une ligne de texte assez longue"])
    monkeypatch.setattr(lecteurs, "DUREE_DES_PAGES_S", -1)
    _illisible(lecteurs._extract_pdf(data), "premières pages")
    instants = iter([0, 0, 10])
    monkeypatch.setattr(lecteurs.time, "monotonic", lambda: next(instants))
    monkeypatch.setattr(lecteurs, "DUREE_DES_PAGES_S", 5)
    import pypdf
    w = pypdf.PdfWriter()
    for _ in range(2):
        w.append(io.BytesIO(data))
    buf = io.BytesIO()
    w.write(buf)
    out = lecteurs._extract_pdf(buf.getvalue())
    assert out.tronque and out.pages == 2 and "page 1 sur 2" in out.detail
    assert "une ligne de texte" in out.text


def test_un_document_illisible_garde_son_lien(fils, depot):
    """L'original reste servi, avec la raison — PDF comme tableur."""
    fils("import os, signal; os.kill(os.getpid(), signal.SIGSEGV)")
    for nom in ("a.pdf", "a.xlsx"):
        out = file_content.render_for_agent(b"x", nom, "", sub="s", prefix="p")
        assert out["encoding"] == "url" and out["url"] == "https://signed/x"
        assert out["text_unavailable"].startswith("unreadable : ")


# ── les places ───────────────────────────────────────────────────────────────

def test_sans_place_rien_n_est_lu_et_l_erreur_dit_de_relancer(sans_place, depot):
    out = fe.extract(pdf_texte(["x"]), "a.pdf", compte="s")
    assert out.status == fe.BUSY and "relance" in out.detail and fe.is_retryable(out.status)
    for nom in ("a.pdf", "a.xlsx"):
        with pytest.raises(file_content.MediaUnavailable, match="relance"):
            file_content.render_for_agent(b"x", nom, "", sub="s", prefix="p")
    assert fe.extract(b"un texte brut n'attend personne", "a.txt", compte="s").ok


class _Lecture(threading.Thread):
    """Une lecture dans son fil, comme un outil synchrone."""

    def __init__(self, compte: str) -> None:
        super().__init__()
        self.compte, self.lu = compte, None
        self.start()

    def run(self) -> None:
        self.lu = fe.extract(PDF, "a.pdf", compte=self.compte)

    def en_attente(self) -> bool:
        time.sleep(0.2)
        return self.lu is None

    def fini(self) -> fe.Extraction:
        self.join(timeout=30)
        return self.lu


PDF = pdf_texte(["une ligne de texte assez longue"])


def test_un_compte_tient_sa_place_un_autre_passe():
    with places.place("a"):
        meme = _Lecture("a")
        assert meme.en_attente(), "le même compte attend son tour"
        assert fe.extract(PDF, "a.pdf", compte="b").ok, "un autre compte passe"
        assert meme.en_attente()
    assert meme.fini().ok


def test_une_seconde_demande_en_attente_du_meme_compte_est_refusee():
    with places.place("a"):
        premiere = _Lecture("a")
        assert premiere.en_attente()
        debut = time.monotonic()
        out = fe.extract(PDF, "a.pdf", compte="a")
        assert out.status == fe.BUSY and "un par un" in out.detail and "relance" in out.detail
        assert time.monotonic() - debut < 5, "refusée tout de suite"
        assert fe.extract(PDF, "a.pdf", compte="b").ok
    assert premiere.fini().ok


def test_l_ordre_d_arrivee_est_tenu():
    """Une place rendue va au premier qui attend, pas à celui qui arrive ensuite."""
    with places.place("a"):
        with places.place("b"):
            c = _Lecture("c")
            assert c.en_attente()
            with places._etat:
                assert not places._son_tour("d")
        assert c.fini().ok
    assert places._file == [] and places._servis == set()


def test_la_file_d_attente_est_bornee(monkeypatch, sans_place):
    monkeypatch.setattr(places, "ATTENTE_S", 30)
    monkeypatch.setattr(places, "FILE_MAX", 0)
    debut = time.monotonic()
    assert fe.extract(b"%PDF", "a.pdf", compte="s").status == fe.BUSY
    assert time.monotonic() - debut < 5


def test_un_echec_rend_sa_place(fils):
    fils("raise SystemExit(3)")
    for _ in range(places.SIMULTANEES + 1):
        assert fe.extract(b"%PDF", "a.pdf", compte="s").status == fe.FAILED


# ── la porte ─────────────────────────────────────────────────────────────────

def test_aucune_bibliotheque_de_lecture_hors_du_processus():
    motif = re.compile(r"^\s*(?:from|import)\s+(?:pypdf|docx|openpyxl)\b", re.M)
    trouves = {str(f.relative_to(RACINE)) for f in (RACINE / "oto_mcp").rglob("*.py")
               if motif.search(f.read_text(encoding="utf-8"))}
    assert trouves == {"oto_mcp/lecture_fichiers/lecteurs.py",
                       "oto_mcp/lecture_fichiers/images_de_page.py"}
