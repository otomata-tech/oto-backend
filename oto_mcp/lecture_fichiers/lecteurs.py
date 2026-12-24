"""Les lecteurs de documents : PDF, Word, Excel. **Joués dans le processus jetable
seulement** (`fils.py`), jamais dans le serveur : la porte est `file_extract`, qui
passe par `processus.lire`.

Des octets entrent, un verdict sort (`Extraction`, `SpreadsheetRender`), sans base ni
réseau. Le manque de mémoire n'est JAMAIS un verdict d'ici : c'est la borne du processus
qui parle, et `fils.py` la rend comme telle. Chaque filet large le laisse donc passer
(`_laisser_passer_la_memoire`)."""
from __future__ import annotations

import io
import sys
import time
from typing import Optional

from ..file_extract import (ENCRYPTED, FAILED, MAX_TEXT_CHARS, MIN_TEXT_CHARS, OK,
                            REJECTED_DTD, SHEET_NAMES_MAX, SHEET_NOT_FOUND, TOO_LARGE,
                            UNREADABLE, Extraction, SheetRender, SpreadsheetError, SpreadsheetRender)
from .processus import LectureIllisible

#: Au-delà, un PDF n'ouvre plus de page neuve et rend le texte déjà lu, en disant où il
#: s'arrête : un long document légitime garde son début au lieu de tout perdre à
#: l'échéance du processus (`processus.DUREE_MAX_S`, plus longue).
DUREE_DES_PAGES_S = 12

# Borne de DÉCOMPRESSION. Un `.docx` comme un `.xlsx` est une archive ZIP : la taille du
# fichier reçu ne dit pas ce qu'il pèse une fois ouvert, et `MAX_TEXT_CHARS` ne borne que
# la sortie. La taille ouverte se lit donc AVANT la lecture, au sommaire de l'archive.
MAX_UNCOMPRESSED_BYTES = 64 * 1024 * 1024


def _laisser_passer_la_memoire(e: Exception) -> None:
    """À appeler en tête de chaque filet large. `lxml` dit le manque de mémoire par une
    erreur de syntaxe qui porte ce code, pas par `MemoryError`."""
    if isinstance(e, MemoryError):
        raise e
    etree = sys.modules.get("lxml.etree")        # chargé par le lecteur, s'il s'en sert
    if (etree and isinstance(e, etree.LxmlSyntaxError)
            and e.code == etree.ErrorTypes.ERR_NO_MEMORY):
        raise MemoryError from None


def _join_bounded(parts) -> tuple:
    """Concaténer en s'ARRÊTANT à la borne, au lieu d'accumuler puis tronquer.

    La nuance n'est pas cosmétique : un document à dix mille pages tient tout entier
    en mémoire avant d'être coupé si l'on accumule d'abord. On coupe donc pendant.
    Rend `(texte, tronqué)`."""
    total, morceaux = 0, []
    for p in parts:
        if not p:
            continue
        morceaux.append(p)
        total += len(p)
        if total > MAX_TEXT_CHARS:
            return "\n".join(morceaux)[:MAX_TEXT_CHARS], True
    return "\n".join(morceaux), False


def _extract_pdf(data: bytes) -> Extraction:
    from pypdf import PdfReader
    from pypdf.errors import FileNotDecryptedError, LimitReachedError, PdfReadError

    try:
        reader = PdfReader(io.BytesIO(data))
        if getattr(reader, "is_encrypted", False):
            # Un PDF « chiffré » sans mot de passe s'ouvre avec une chaîne vide — le
            # cas est courant (protection en écriture seule). On ne renonce donc
            # qu'après avoir essayé.
            try:
                reader.decrypt("")
            # noqa: SILENT — PDF protégé : le verdict ENCRYPTED est rendu à l'appelant
            except Exception as e:
                _laisser_passer_la_memoire(e)
                return Extraction(ENCRYPTED, detail="pdf protégé par mot de passe")
        n_pages = len(reader.pages)
        # Générateur : les pages sont extraites AU FIL de la concaténation, qui
        # s'arrête à la borne — un PDF à dix mille pages ne tient jamais en entier.
        fin, lues = time.monotonic() + DUREE_DES_PAGES_S, 0

        def _pages():
            nonlocal lues
            for p in reader.pages:
                if time.monotonic() > fin:
                    return
                yield p.extract_text() or ""
                lues += 1

        texte, tronque = _join_bounded(_pages())
    except FileNotDecryptedError:
        return Extraction(ENCRYPTED, detail="pdf protégé par mot de passe")
    except LimitReachedError:
        return Extraction(UNREADABLE, detail=str(LectureIllisible(
            "une de ses parties dépasse ce que le lecteur de PDF accepte")))
    # noqa: SILENT — verdict FAILED + type d'exception rendus à l'appelant
    except (PdfReadError, Exception) as e:            # tronqué, corrompu, inattendu
        _laisser_passer_la_memoire(e)
        return Extraction(FAILED, detail=type(e).__name__)
    if tronque:
        return Extraction(OK, texte, pages=n_pages,
                          detail=f"tronqué à {MAX_TEXT_CHARS} caractères")
    if lues == n_pages:
        return Extraction(OK, texte, pages=n_pages)
    if len(texte.strip()) < MIN_TEXT_CHARS:
        return Extraction(UNREADABLE, pages=n_pages, detail=str(LectureIllisible(
            "ses premières pages sont trop longues à lire")))
    return Extraction(OK, texte, pages=n_pages,
                      detail=f"tronqué à la page {lues} sur {n_pages} : lecture trop longue")


# Marqueurs d'une déclaration d'entités XML. Un document bureautique n'en porte pas : les
# producteurs (Word, Excel, LibreOffice, les libs de génération) écrivent du XML sans DTD.
_DTD_MARQUEURS = (b"<!DOCTYPE", b"<!ENTITY", b"<!doctype", b"<!entity")


def _zip_declares_entities(data: bytes) -> Optional[Extraction]:
    """Refuse un document dont une partie XML déclare des entités, avant de le parser.

    La règle est la nôtre et vaut pour tout format ZIP+XML : elle ne dépend pas du
    moteur XML de la bibliothèque qui lit ensuite.

    Vient APRÈS `_zip_too_large` : lire les parties suppose de les décompresser."""
    import zipfile
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            for it in z.infolist():
                if not it.filename.lower().endswith((".xml", ".rels")):
                    continue
                contenu = z.read(it.filename)
                if any(m in contenu for m in _DTD_MARQUEURS):
                    return Extraction(
                        REJECTED_DTD,
                        detail=f"déclaration d'entités XML dans « {it.filename} »")
    # noqa: SILENT — pas un zip lisible : la lib rendra `failed`
    except Exception as e:
        _laisser_passer_la_memoire(e)
        return None                       # pas un zip lisible : la lib dira `failed`
    return None


def _zip_too_large(data: bytes) -> Optional[Extraction]:
    """Refuse, avant de la lire, une archive dont le contenu dépasse la borne une fois
    ouvert : la taille de chaque partie est au sommaire (`infolist`), rien n'est
    décompressé pour le savoir. La mémoire, elle, est tenue par la borne du processus."""
    import zipfile
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            total = sum(i.file_size for i in z.infolist())
    # noqa: SILENT — pas un zip lisible : la lib rendra `failed`
    except Exception as e:
        _laisser_passer_la_memoire(e)
        return None                       # pas un zip lisible : la lib dira `failed`
    if total > MAX_UNCOMPRESSED_BYTES:
        return Extraction(
            TOO_LARGE,
            detail=f"décompresserait {total // 1048576} Mo "
                   f"(borne {MAX_UNCOMPRESSED_BYTES // 1048576} Mo)")
    return None


def _zip_guards(data: bytes) -> Optional[Extraction]:
    """Les contrôles d'une archive ZIP+XML, communs à tous les formats de cette famille
    (un lecteur ajouté demain, `.pptx` ou `.odt`, l'appelle). La taille d'abord : la
    recherche d'entités lit les parties."""
    return _zip_too_large(data) or _zip_declares_entities(data)


def _extract_docx(data: bytes) -> Extraction:
    from docx import Document

    refus = _zip_guards(data)
    if refus is not None:
        return refus
    try:
        doc = Document(io.BytesIO(data))
        # Les paragraphes ET les tableaux : dans un document bureautique, une part
        # notable du contenu utile (chiffres, engagements) vit dans les tableaux, que
        # `doc.paragraphs` seul ne voit pas.
        parts = [p.text for p in doc.paragraphs]
        for t in doc.tables:
            for row in t.rows:
                parts.extend(c.text for c in row.cells)
        texte, tronque = _join_bounded(parts)
    # noqa: SILENT — verdict FAILED + type d'exception rendus à l'appelant
    except Exception as e:
        _laisser_passer_la_memoire(e)
        return Extraction(FAILED, detail=type(e).__name__)
    return Extraction(OK, texte,
                      detail=f"tronqué à {MAX_TEXT_CHARS} caractères" if tronque else "")


def _open_workbook(data: bytes):
    """Le classeur ouvert en VALEURS (`data_only`) et en flux (`read_only`), gardes
    zip passées — ou `SpreadsheetError` nommée.

    `data_only` : la valeur calculée qu'Excel a enregistrée, jamais le texte de la
    formule. `read_only` : un export de 50 000 lignes ne se charge pas en entier."""
    from openpyxl import load_workbook

    refus = _zip_guards(data)
    if refus is not None:
        raise SpreadsheetError(refus.status, f"tableur refusé ({refus.status}) : {refus.detail}")
    try:
        return load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    # noqa: SILENT — re-levée nommée (type d'exception, jamais le contenu du fichier)
    except Exception as e:
        _laisser_passer_la_memoire(e)
        raise SpreadsheetError(
            FAILED, f"tableur illisible ({type(e).__name__}) : fichier corrompu, "
                    f"chiffré ou pas un vrai .xlsx") from None


def _cell_text(v) -> str:
    """Une cellule en texte, comme l'export CSV d'un tableur : dates en ISO 8601
    (la date seule quand l'heure est minuit — c'est ainsi qu'Excel stocke une date),
    booléens TRUE/FALSE, nombre entier sans `.0`."""
    import datetime as _dt

    if v is None:
        return ""
    if isinstance(v, bool):
        return "TRUE" if v else "FALSE"
    if isinstance(v, _dt.datetime):
        if v.time() == _dt.time(0, 0):
            return v.date().isoformat()
        return v.isoformat()
    if isinstance(v, (_dt.date, _dt.time)):
        return v.isoformat()
    if isinstance(v, float):
        if v.is_integer() and abs(v) < 1e15:
            return str(int(v))
        return repr(v)
    return str(v)


def _sheet_rows(ws):
    """Les lignes d'une feuille, cellules en texte, colonnes vides de fin retirées et
    lignes vides de FIN omises (une ligne vide au milieu reste : elle sépare souvent
    deux blocs). `read_only` ne connaît pas la vraie étendue d'une feuille — un format
    posé sur la ligne 1 048 576 suffit à l'étirer —, d'où ce rognage."""
    vides = 0
    for row in ws.iter_rows(values_only=True):
        cells = [_cell_text(v) for v in row]
        while cells and cells[-1] == "":
            cells.pop()
        if not cells:
            vides += 1
            continue
        for _ in range(vides):
            yield []
        vides = 0
        yield cells


def _resolve_sheet(names: list, sheet) -> int:
    """`sheet` = nom exact, ou index (0 = première feuille). Le NOM prime : une feuille
    peut s'appeler « 2024 »."""
    if isinstance(sheet, str) and sheet in names:
        return names.index(sheet)
    idx = None
    if isinstance(sheet, int) and not isinstance(sheet, bool):
        idx = sheet
    elif isinstance(sheet, str) and sheet.strip().isdigit():
        idx = int(sheet.strip())
    if idx is not None and 0 <= idx < len(names):
        return idx
    raise SpreadsheetError(
        SHEET_NOT_FOUND,
        f"feuille « {sheet} » introuvable — feuilles du classeur (index: nom) : "
        + ", ".join(f'{i}: "{n}"' for i, n in enumerate(names[:SHEET_NAMES_MAX]))
        + (f" … {SHEET_NAMES_MAX} nommées sur {len(names)} : demande une autre par son index "
           f"(0 à {len(names) - 1})" if len(names) > SHEET_NAMES_MAX else ""))


def rendre_en_csv(data: bytes, *, sheet, max_rows: int, max_chars: int) -> SpreadsheetRender:
    """Un `.xlsx` en CSV, une section par feuille — le rendu d'un tableur pour l'agent.

    Chaque section commence par une ligne d'en-tête `# sheet=<index> name="…"
    rows_total=… rows_rendered=… truncated=true|false`, suivie des lignes CSV ; les
    sections sont séparées par une ligne vide. `sheet` (nom ou index) restreint à une
    feuille ; sinon toutes sont rendues, dans l'ordre du classeur.

    Deux bornes, toutes deux DITES dans l'en-tête : `max_rows` lignes par feuille, et
    `max_chars` au total, en-têtes compris, coupé à la ligne (jamais une ligne CSV à
    moitié ; seul l'en-tête de la feuille en cours peut déborder). Les feuilles que le
    budget n'atteint plus ne sont pas rendues : une dernière ligne le dit, elles restent
    dans `sheet_names` et l'agent les demande par `sheet`. `rows_total` d'une feuille
    rendue est toujours compté en entier.

    Lève `SpreadsheetError` (statut nommé) sur un fichier trop gros, refusé ou illisible,
    ou une feuille inconnue — jamais un rendu vide."""
    import csv

    wb = _open_workbook(data)
    try:
        worksheets = list(wb.worksheets)
        names = [str(ws.title) for ws in worksheets]
        cibles = range(len(worksheets)) if sheet is None else [_resolve_sheet(names, sheet)]
        budget = max_chars
        sections, rendues = [], []
        omises = 0
        for i in cibles:
            if budget <= 0:
                omises += 1
                continue
            buf = io.StringIO()
            w = csv.writer(buf, lineterminator="\n")
            total = rendu = 0
            for cells in _sheet_rows(worksheets[i]):
                total += 1
                if rendu >= max_rows or budget <= 0:
                    continue
                pos = buf.tell()
                w.writerow(cells)
                taille = buf.tell() - pos
                if taille > budget:
                    buf.seek(pos)
                    buf.truncate()
                    budget = 0
                    continue
                budget -= taille
                rendu += 1
            s = SheetRender(i, names[i], total, rendu, rendu < total)
            rendues.append(s)
            sections.append((s.header() + "\n" + buf.getvalue()).rstrip("\n"))
            budget -= len(s.header()) + 2          # l'en-tête compte aussi
        if omises:
            # Budget épuisé : les feuilles suivantes ne sont PAS rendues, et c'est dit
            # — une ligne, pas un en-tête par feuille (un classeur peut en porter des
            # milliers, la borne ne tiendrait plus).
            sections.append(f"# {omises} more sheet(s) not rendered (size limit) — "
                            f"ask one with sheet=<index or name>, see sheet_names")
    finally:
        wb.close()
    return SpreadsheetRender("\n\n".join(sections), tuple(rendues),
                             tuple(names[:SHEET_NAMES_MAX]), len(names),
                             bool(omises) or any(s.truncated for s in rendues))


def _extract_xlsx(data: bytes) -> Extraction:
    """Le texte d'un tableur pour l'INDEX de recherche : le nom de chaque feuille puis
    une cellule par ligne.

    ⚠️ Pas le CSV rendu à l'agent (`rendre_en_csv`), délibérément : le texte indexé
    alimente la recherche plein texte et ses extraits surlignés, et une cellule par
    ligne est la forme dont le classement a été mesuré. Passer au CSV changerait les
    lexèmes (cellules jointes par des virgules) pour les SEULS fichiers extraits après
    coup — l'index mêlerait deux formes. La lecture, elle, est partagée
    (`_open_workbook`, `_sheet_rows`) : valeurs calculées, dates en ISO."""
    try:
        wb = _open_workbook(data)
    except SpreadsheetError as e:
        return Extraction(e.status, detail=e.detail)
    try:
        def _cellules():
            for ws in wb.worksheets:
                yield str(ws.title)
                for cells in _sheet_rows(ws):
                    yield from cells

        texte, tronque = _join_bounded(_cellules())
    # noqa: SILENT — verdict FAILED + type d'exception rendus à l'appelant
    except Exception as e:
        _laisser_passer_la_memoire(e)
        return Extraction(FAILED, detail=type(e).__name__)
    finally:
        wb.close()
    return Extraction(OK, texte,
                      detail=f"tronqué à {MAX_TEXT_CHARS} caractères" if tronque else "")


#: Extension → lecteur, pour l'opération `texte` du fils.
LECTEURS = {"pdf": _extract_pdf, "docx": _extract_docx, "xlsx": _extract_xlsx}
