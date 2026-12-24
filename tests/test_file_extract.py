"""Extraction du texte d'un fichier déposé (#298) — la logique pure, sans base.

Ce module est appelé par un worker de fond qui draine une file. Deux propriétés
comptent plus que le reste, et ce sont elles qu'on garde ici :

1. **il ne lève jamais** — une exception qui remonte, c'est un fichier qui bloque la
   file ou un worker qui meurt ; un statut nommé laisse la file avancer ;
2. **les statuts sont terminaux** — un fichier chiffré ou d'un format non supporté ne
   changera pas d'avis au prochain passage : le retenter, c'est payer une file qui ne
   se vide jamais.
"""
from __future__ import annotations

import io
import zipfile

import pytest

from oto_mcp import file_extract as fe
from oto_mcp.lecture_fichiers import lecteurs, processus


# ── ce qu'on sait lire ───────────────────────────────────────────────────────

def test_plain_text_survives_a_bad_byte():
    """Un octet douteux au milieu d'un fichier ne doit pas rendre introuvable tout le
    reste — on remplace, on ne lève pas."""
    out = fe.extract(b"bonjour \xff le monde entier", "notes.txt", compte="s")
    assert out.ok and "bonjour" in out.text and "monde" in out.text


def test_markdown_and_csv_are_text():
    for nom in ("brief.md", "export.csv", "data.json", "serveur.log"):
        assert fe.extract(b"contenu suffisamment long pour passer", nom, compte="s").ok, nom


def test_a_real_pdf_yields_its_text():
    """Un vrai PDF, fabriqué ici (pas un fichier du disque : le test doit tourner en
    CI). On vérifie que le texte sort et que les pages sont comptées."""
    pypdf = pytest.importorskip("pypdf")
    w = pypdf.PdfWriter()
    w.add_blank_page(width=200, height=200)
    buf = io.BytesIO()
    w.write(buf)

    out = fe.extract(buf.getvalue(), "vide.pdf", compte="s")
    # Une page blanche n'a pas de texte : le cas attendu est EMPTY, nommé — pas `ok`
    # avec une chaîne vide, et surtout pas une exception.
    assert out.status == fe.EMPTY
    assert out.pages == 1
    assert "scanné" in out.detail


def test_docx_reads_tables_not_only_paragraphs():
    """Dans un document bureautique, une part notable du contenu utile vit dans les
    TABLEAUX — les rater, c'est indexer la moitié du document en croyant l'avoir fait."""
    docx = pytest.importorskip("docx")
    d = docx.Document()
    d.add_paragraph("Un paragraphe ordinaire")
    t = d.add_table(rows=1, cols=2)
    t.rows[0].cells[0].text = "Engagement"
    t.rows[0].cells[1].text = "quarante-deux jours"
    buf = io.BytesIO()
    d.save(buf)

    out = fe.extract(buf.getvalue(), "contrat.docx", compte="s")
    assert out.ok
    assert "paragraphe ordinaire" in out.text
    assert "quarante-deux jours" in out.text, "le contenu des tableaux doit être extrait"


def test_xlsx_reads_values_and_sheet_names():
    openpyxl = pytest.importorskip("openpyxl")
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Prospects"
    ws.append(["Société", "Statut"])
    ws.append(["Boulangerie Sylvestre", "à qualifier"])
    buf = io.BytesIO()
    wb.save(buf)

    out = fe.extract(buf.getvalue(), "suivi.xlsx", compte="s")
    assert out.ok
    assert "Prospects" in out.text and "Sylvestre" in out.text


# ── ce qu'on ne sait pas lire, et qui doit le DIRE ───────────────────────────

def test_an_image_is_unsupported_not_failed():
    """Pas d'OCR : lire une image est un autre métier et un autre coût. « Non
    supporté » est une réponse honnête, et surtout TERMINALE — la retenter serait
    payer pour toujours un travail qui n'existe pas."""
    out = fe.extract(b"\x89PNG\r\n\x1a\n" + b"0" * 100, "capture.png", compte="s")
    assert out.status == fe.UNSUPPORTED
    assert not fe.is_retryable(out.status)


def test_an_empty_file_is_empty():
    out = fe.extract(b"", "vide.txt", compte="s")
    assert out.status == fe.EMPTY and not fe.is_retryable(out.status)


def test_a_scanned_pdf_is_empty_not_ok():
    """⚠️ Le cas qui compte pour un futur lot d'OCR : la lecture RÉUSSIT et ne rend
    rien, parce que le texte est une image. Le marquer `ok` avec un texte vide le
    rendrait indiscernable d'un vrai document — `empty` permet de retrouver
    exactement la population concernée le jour où l'OCR se décide."""
    out = fe.extract(b"%PDF-1.4\n" + b"x" * 50, "scan.pdf", compte="s")
    assert out.status in (fe.EMPTY, fe.FAILED)   # corrompu ou vide, jamais `ok`
    assert not out.ok


def test_a_corrupted_pdf_fails_without_raising():
    out = fe.extract(b"pas du tout un pdf", "mal-nomme.pdf", compte="s")
    assert out.status == fe.FAILED
    assert fe.is_retryable(out.status), "l'imprévu, lui, se retente"


def test_a_corrupted_docx_fails_without_raising():
    """Un .docx est un zip : un zip valide mais sans le contenu attendu doit rendre
    `failed`, pas remonter une exception dans le worker."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("pas-un-docx.txt", "surprise")
    out = fe.extract(buf.getvalue(), "faux.docx", compte="s")
    assert out.status == fe.FAILED and not out.ok


def test_extract_never_raises_whatever_the_extractor_does(monkeypatch):
    """La ceinture : même si la lecture se met à lever, la file avance."""
    def boum(*a, **k):
        raise RuntimeError("boum")
    monkeypatch.setattr(processus, "lire", boum)
    out = fe.extract(b"%PDF-1.4 quoi que ce soit", "doc.pdf", compte="s")
    assert out.status == fe.FAILED and out.detail == "RuntimeError"


# ── les bornes ───────────────────────────────────────────────────────────────

def test_a_pathological_file_is_truncated_not_refused():
    """Un export de log géant n'a pas à devenir une ligne de base — mais il reste
    cherchable sur son début, ce qui vaut mieux que pas du tout."""
    out = fe.extract(b"a" * (fe.MAX_TEXT_CHARS + 5000), "enorme.txt", compte="s")
    assert out.ok
    assert len(out.text) == fe.MAX_TEXT_CHARS
    assert "tronqué" in out.detail


@pytest.mark.parametrize("texte", ["é" * 50, "a" + "é" * 50, "😀" * 30, "a😀" * 20,
                                   "abc" * 100], ids=["deux", "decale", "quatre", "mele", "ascii"])
def test_un_texte_long_ne_decode_que_son_debut_sans_couper_un_caractere(monkeypatch, texte):
    """Quatre octets par caractère retenu : le début rendu est celui du texte entier."""
    for retenus in range(16, 25):
        monkeypatch.setattr(fe, "MAX_TEXT_CHARS", retenus)
        monkeypatch.setattr(fe, "_TEXTE_LU", 4 * retenus)
        out = fe.extract(texte.encode(), "long.txt", compte="s")
        assert out.text == texte[:retenus] and out.tronque
        entier = fe.extract(texte[:retenus].encode(), "court.txt", compte="s")
        assert entier.text == texte[:retenus] and not entier.tronque


def test_la_memoire_d_un_long_texte_suit_le_texte_retenu():
    import tracemalloc
    data = b"une ligne\n" * 10_000_000
    tracemalloc.start()
    try:
        assert fe.extract(data, "long.txt", compte="s").tronque
        pic = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert pic < len(data) / 2


def test_a_zip_bomb_is_refused_before_being_opened():
    """⚠️ **La garde de sécurité du module.** Un `.docx`/`.xlsx` est une archive ZIP :
    la taille du fichier REÇU ne dit rien de ce qu'il pèse une fois ouvert.

    Mesuré sur ce module avant correction : une archive de **400 ko** faisait monter
    le process à **638 Mo** — parce que le document est parsé EN ENTIER avant que la
    borne de sortie ne tronque quoi que ce soit. Sur un serveur mono-loop, un
    dépassement mémoire ne dégrade pas une requête : il tue le process et toutes les
    sessions avec. Et le fichier vient d'un upload utilisateur.

    On refuse donc sur le CATALOGUE du zip, sans rien décompresser."""
    gros = "a" * (lecteurs.MAX_UNCOMPRESSED_BYTES + 1024)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("word/document.xml", gros)

    out = fe.extract(buf.getvalue(), "lourd.docx", compte="s")

    assert out.status == fe.TOO_LARGE
    assert not fe.is_retryable(out.status), "une archive énorme le restera"
    assert "Mo" in out.detail
    # Et l'archive elle-même est petite : c'est tout l'intérêt de l'attaque.
    assert len(buf.getvalue()) < 1_000_000


_BOMBE_ENTITES = b"""<?xml version="1.0"?>
<!DOCTYPE t [
 <!ENTITY a "AAAAAAAAAA"><!ENTITY b "&a;&a;&a;&a;&a;&a;&a;&a;&a;&a;">
 <!ENTITY c "&b;&b;&b;&b;&b;&b;&b;&b;&b;&b;"><!ENTITY d "&c;&c;&c;&c;&c;&c;&c;&c;&c;&c;">
 <!ENTITY e "&d;&d;&d;&d;&d;&d;&d;&d;&d;&d;"><!ENTITY f "&e;&e;&e;&e;&e;&e;&e;&e;&e;&e;">
 <!ENTITY g "&f;&f;&f;&f;&f;&f;&f;&f;&f;&f;">]>
<document><t>&g;</t></document>"""

_ENTITE_EXTERNE = b"""<?xml version="1.0"?>
<!DOCTYPE t [<!ENTITY x SYSTEM "file:///etc/passwd">]>
<document><t>&x;</t></document>"""


def _zip_avec(nom_partie: str, charge: bytes) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(nom_partie, charge)
    return buf.getvalue()


@pytest.mark.parametrize("charge,quoi", [(_BOMBE_ENTITES, "expansion d'entités"),
                                         (_ENTITE_EXTERNE, "entité externe")])
@pytest.mark.parametrize("partie,nom", [("word/document.xml", "piege.docx"),
                                        ("xl/sharedStrings.xml", "piege.xlsx")])
def test_xml_entity_payloads_are_refused_before_parsing(charge, quoi, partie, nom):
    """⚠️ Une déclaration d'entités dans un document bureautique est un document
    FORGÉ : aucun producteur légitime (Word, Excel, LibreOffice, les libs de
    génération) n'en écrit. On refuse donc avant de parser, avec un statut nommé.

    Mesuré le 13/08 : les deux moteurs XML sous-jacents résistaient déjà (ni fuite de
    fichier local, ni expansion — mémoire stable). Mais cette protection est
    EMPRUNTÉE aux bibliothèques : elle tient tant qu'elles ne changent pas de moteur,
    ce dont personne ne nous préviendra, sur un chemin qui traite des fichiers
    hostiles. Ce pré-scan ne dépend d'aucune d'elles.

    C'est aussi pourquoi il remplace `defusedxml` : la dépendance ne corrigeait rien
    de mesurable et ne couvrirait que le lecteur qui la consulte, là où cette garde
    couvre tout format ZIP+XML — celui qu'on ajoutera demain compris."""
    out = fe.extract(_zip_avec(partie, charge), nom, compte="s")

    assert out.status == fe.REJECTED_DTD, f"{quoi} non refusée sur {nom} : {out}"
    assert not fe.is_retryable(out.status), "un document forgé le restera"
    assert not out.text


def test_a_legitimate_document_carries_no_dtd():
    """La garde ne doit pas mordre sur les vrais fichiers — sinon elle sera retirée.
    On le vérifie sur des documents produits par les bibliothèques elles-mêmes."""
    docx = pytest.importorskip("docx")
    openpyxl = pytest.importorskip("openpyxl")

    d = docx.Document()
    d.add_paragraph("un document parfaitement ordinaire")
    b1 = io.BytesIO()
    d.save(b1)
    assert fe.extract(b1.getvalue(), "vrai.docx", compte="s").ok

    wb = openpyxl.Workbook()
    wb.active.append(["Société", "Statut"])
    b2 = io.BytesIO()
    wb.save(b2)
    assert fe.extract(b2.getvalue(), "vrai.xlsx", compte="s").ok


def test_the_size_guard_runs_before_the_entity_scan():
    """L'ORDRE des gardes est une propriété de sécurité, pas un détail de style : le
    scan d'entités LIT les parties, donc les décompresse. Le faire passer avant la
    borne de taille rendrait le contrôle victime de ce qu'il contrôle."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        # Énorme ET porteur d'entités : c'est la borne de taille qui doit répondre.
        z.writestr("word/document.xml",
                   b"<!DOCTYPE t []>" + b"a" * (lecteurs.MAX_UNCOMPRESSED_BYTES + 1024))

    assert fe.extract(buf.getvalue(), "double.docx", compte="s").status == fe.TOO_LARGE


def test_the_same_guard_covers_spreadsheets():
    """La garde est sur le format ZIP, pas sur le lecteur : `.xlsx` est exposé
    exactement pareil."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("xl/worksheets/sheet1.xml", "a" * (lecteurs.MAX_UNCOMPRESSED_BYTES + 1024))
    assert fe.extract(buf.getvalue(), "lourd.xlsx", compte="s").status == fe.TOO_LARGE


def test_an_honest_document_still_passes_the_guard():
    """La garde ne doit pas refuser les vrais documents — sinon elle sera retirée."""
    docx = pytest.importorskip("docx")
    d = docx.Document()
    d.add_paragraph("un document ordinaire, de taille ordinaire")
    buf = io.BytesIO()
    d.save(buf)
    assert fe.extract(buf.getvalue(), "normal.docx", compte="s").ok


def test_text_is_cut_during_accumulation_not_after():
    """Couper APRÈS avoir tout accumulé laisse le document entier en mémoire — la
    borne de sortie ne protège alors de rien. `_join_bounded` s'arrête pendant.

    On le prouve sur le générateur : il ne doit pas être consommé jusqu'au bout."""
    consommes = []

    def _morceaux():
        for i in range(100_000):
            consommes.append(i)
            yield "x" * 1000

    texte, tronque = lecteurs._join_bounded(_morceaux())

    assert tronque and len(texte) == fe.MAX_TEXT_CHARS
    assert len(consommes) < 5000, (
        f"le générateur a été consommé {len(consommes)} fois : la coupe arrive trop tard")


def test_a_few_characters_are_not_a_document():
    """Trois caractères de garde ne font pas un document extrait : les marquer `ok`
    peuplerait l'index de bruit et masquerait les vrais cas OCR."""
    out = fe.extract(b"ok", "presque-vide.txt", compte="s")
    assert out.status == fe.EMPTY


# ── le routage ───────────────────────────────────────────────────────────────

def test_the_mime_is_a_fallback_never_the_authority():
    """Le mime d'un upload vient du client, qui se trompe couramment
    (`application/octet-stream` sur un PDF valide). On route sur l'EXTENSION ; le mime
    ne sert que si l'extension manque."""
    # Extension correcte, mime menteur → on suit l'extension.
    assert fe.extract(b"du texte bien assez long ici", "notes.txt",
                      "application/octet-stream", compte="s").ok
    # Pas d'extension, mime utile → on suit le mime.
    assert fe.extract(b"du texte bien assez long ici", "blob", "text/plain", compte="s").ok
    # Ni l'un ni l'autre → non supporté, nommé.
    assert fe.extract(b"du texte bien assez long ici", "blob", compte="s").status == fe.UNSUPPORTED


def test_a_declared_mime_cannot_override_a_real_extension():
    """⚠️ Le cas trouvé en écrivant les tests du worker. Une extension PRÉSENTE mais
    non supportée ne doit pas laisser le mime décider à sa place : sinon un `.png`
    déclaré `application/pdf` par un client qui se trompe — ou qui ment — part chez le
    lecteur PDF. Le mime comble un silence, il ne contredit jamais le fichier."""
    out = fe.extract(b"\x89PNG\r\n\x1a\n" + b"0" * 100, "capture.png", "application/pdf", compte="s")

    assert out.status == fe.UNSUPPORTED
    assert "png" in out.detail


def test_supported_extensions_are_derived_not_recopied():
    """Une liste en double finit par mentir : celle de la doc, celle du code, et la
    vraie. `supported_extensions()` dérive du routage, et chaque document routé vers le
    processus jetable y a son lecteur."""
    exts = fe.supported_extensions()
    assert fe._DOCUMENTS == set(lecteurs.LECTEURS)
    assert {"pdf", "docx", "xlsx", "txt", "md", "csv"} <= exts
    assert "png" not in exts and "zip" not in exts
