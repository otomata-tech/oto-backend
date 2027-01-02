"""Décision de rendu d'un contenu de fichier pour un agent MCP (texte vs binaire).

Partagé par les tools qui ramènent le contenu d'un fichier (PJ Gmail, fichier
Drive…) : un petit contenu textuel est renvoyé INLINE (l'agent le lit), un binaire
ou un gros fichier passe par une URL signée (`media_store.upload_private`). Le seuil
inline évite d'injecter trop de tokens dans le contexte de l'agent.

Un TABLEUR `.xlsx` est un binaire qu'on sait lire : il est rendu INLINE en CSV par
feuille (`file_extract.render_xlsx_csv`, oto#181), borné au même seuil inline.

Un PDF aussi : son TEXTE est rendu INLINE (`file_extract.extract`), le PDF original
joint en URL signée. Servi seulement en URL, il n'était lisible par aucun agent dont
le bac à sable ne joint pas notre stockage — or c'est le cas par défaut d'un client
qui filtre sa sortie réseau.

Une PIÈCE JOINTE d'e-mail (outlook, gmail) passe par `render_attachment_for_agent` :
une image, ou un PDF scanné dont les pages sont des JPEG, revient en BLOC IMAGE MCP
(lu par le client sans réseau, rien n'est déposé) ; le reste suit `render_for_agent`.
"""
from __future__ import annotations

import functools
from typing import Callable, Optional, Union

from . import file_extract
from .file_extract import (DEFAULT_SHEET_ROWS, NOT_A_SPREADSHEET, SpreadsheetError,
                           is_spreadsheet, render_xlsx_csv)
from .lecture_fichiers import memoire
from .lecture_fichiers.places import LectureOccupee

# Au-delà de cette taille, même un contenu textuel part en URL signée plutôt que
# d'être injecté dans le contexte de l'agent (texte = tokens).
INLINE_TEXT_CAP = 256 * 1024  # 256 Ko

_TEXTUAL_MIME = {
    "application/json", "application/ld+json", "application/xml",
    "application/csv", "application/x-ndjson", "application/markdown",
    "application/x-yaml", "application/yaml",
}


def as_text(data: bytes, mime: str) -> Optional[str]:
    """Renvoie le contenu décodé en UTF-8 si le fichier est textuel, sinon None.

    Un type `text/*` ou JSON/CSV/XML/YAML est traité comme texte ; pour un type
    inconnu, on décode quand même et on accepte si c'est de l'UTF-8 propre sans
    octet NUL (heuristique : un binaire — PDF, image — échoue le decode ou
    contient des NUL → part en URL signée)."""
    m = (mime or "").split(";")[0].strip().lower()
    looks_text = m.startswith("text/") or m in _TEXTUAL_MIME
    try:
        s = data.decode("utf-8")
    except UnicodeDecodeError:
        return None
    if looks_text or "\x00" not in s:
        return s
    return None


# Plafond d'une image servie EN CONTENU (bloc image MCP) : celui de `web_image`. Au-delà,
# le bloc base64 pèse trop dans le contexte du client ; l'image part en URL signée.
INLINE_IMAGE_CAP = 3_000_000
# Pages d'un PDF scanné rendues en image, au plus. Au-delà, le scan part en URL signée.
SCAN_PAGES_CAP = 5


def image_format(octets: bytes) -> Optional[str]:
    """`png` | `jpeg` | `gif` | `webp` read from the MAGIC BYTES, else None.

    The `Content-Type` header is not trusted: a server can label anything
    `image/png`, and an HTML error page served 200 must not reach the model as an
    image. SVG is deliberately absent: it is XML (scripts, external references),
    and the MCP clients render only raster formats."""
    if octets.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if octets.startswith(b"\xff\xd8\xff"):
        return "jpeg"
    if octets[:6] in (b"GIF87a", b"GIF89a"):
        return "gif"
    if octets[:4] == b"RIFF" and octets[8:12] == b"WEBP":
        return "webp"
    return None


#: JPEG start-of-frame markers that carry the size: C0-CF except DHT (C4), JPG (C8), DAC (CC).
_JPEG_SOF = frozenset(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}


def image_dimensions(octets: bytes) -> Optional[tuple[int, int]]:
    """`(width, height)` read from the HEADER of a png, jpeg or webp, else None.

    No decoding (no Pillow in the backend): the size is a field of the header —
    PNG's IHDR, a JPEG start-of-frame segment, a WebP `VP8 `/`VP8L`/`VP8X` chunk."""
    fmt = image_format(octets)
    if fmt == "png":
        if octets[12:16] != b"IHDR" or len(octets) < 24:
            return None
        return int.from_bytes(octets[16:20], "big"), int.from_bytes(octets[20:24], "big")
    if fmt == "jpeg":
        i = 2
        while i + 9 < len(octets):
            if octets[i] != 0xFF:
                return None
            marker = octets[i + 1]
            if marker == 0xFF:                      # fill byte
                i += 1
                continue
            if marker == 0x01 or 0xD0 <= marker <= 0xD9:   # standalone markers
                i += 2
                continue
            if marker in _JPEG_SOF:
                return (int.from_bytes(octets[i + 7:i + 9], "big"),
                        int.from_bytes(octets[i + 5:i + 7], "big"))
            i += 2 + int.from_bytes(octets[i + 2:i + 4], "big")
        return None
    if fmt == "webp" and len(octets) >= 30:
        chunk = octets[12:16]
        if chunk == b"VP8 " and octets[23:26] == b"\x9d\x01\x2a":
            return (int.from_bytes(octets[26:28], "little") & 0x3FFF,
                    int.from_bytes(octets[28:30], "little") & 0x3FFF)
        if chunk == b"VP8L" and octets[20] == 0x2F:
            bits = int.from_bytes(octets[21:25], "little")
            return (bits & 0x3FFF) + 1, ((bits >> 14) & 0x3FFF) + 1
        if chunk == b"VP8X":
            return (int.from_bytes(octets[24:27], "little") + 1,
                    int.from_bytes(octets[27:30], "little") + 1)
    return None


class MediaUnavailable(RuntimeError):
    """Le fichier ne peut pas être servi MAINTENANT : le stockage temporaire (S3) requis
    pour une URL signée est indisponible, ou il n'y a pas de place pour le lire. Le
    message dit quoi faire — l'appelant traduit en erreur de tool."""


def _exiger_une_lecture(statut: str, detail: str) -> None:
    """Pas de place pour lire (`busy`) n'est pas un verdict sur le fichier : le dire en
    erreur qui se retente, jamais dans un rendu qu'on croirait définitif."""
    if statut == file_extract.BUSY:
        raise MediaUnavailable(f"Fichier non lu : {detail}.")


#: Le poids retenu quand la source n'annonce pas la taille (documents de paie, contrats
#: signés, images d'une conversation) : l'occupation est bornée dans les cas courants.
FICHIER_SANS_TAILLE = 25 * 1024 * 1024


def fichier_tenu(octets: int = 0) -> Callable:
    """Décore une fonction synchrone qui télécharge UN fichier pour la personne connectée et
    le rend : son poids est retenu tout ce temps (`lecture_fichiers/memoire.py`).

    `octets` : le poids à retenir quand la source ne l'annonce pas ; à 0, la fonction
    l'annonce elle-même (`memoire.annoncer`) avant de télécharger. Le rendu le ramène au
    poids réel. Pas de mémoire à temps : erreur MCP qui dit de relancer."""
    def decorer(fonction: Callable) -> Callable:
        @functools.wraps(fonction)
        def tenue(*args, **kwargs):
            from mcp.types import INVALID_PARAMS, ErrorData

            from . import access
            from .mcp_errors import McpError
            try:
                with memoire.fichier(access.current_user_sub_or_raise(), octets):
                    return fonction(*args, **kwargs)
            except LectureOccupee as e:
                raise McpError(ErrorData(code=INVALID_PARAMS,
                                         message=f"Fichier non lu : {e}.")) from None
        return tenue
    return decorer


def render_for_agent(data: bytes, filename: str, mime: str, *, sub: str, prefix: str,
                     sheet: Optional[Union[int, str]] = None,
                     max_rows: Optional[int] = None,
                     deja_lu: Optional[file_extract.Extraction] = None) -> dict:
    """Rendu d'un contenu de fichier pour un agent MCP — **home unique** de la
    règle inline-vs-URL (ex-duplication gmail/drive/slack).

    - petit contenu textuel (≤ `INLINE_TEXT_CAP`) → INLINE
      `{encoding: "text", content}` (l'agent le lit) ;
    - binaire ou volumineux → dépôt privé S3 + **URL signée temporaire**
      `{encoding: "url", url, expires_in}` (`media_store.upload_private`) ;
    - tableur `.xlsx` → INLINE en CSV par feuille : `{encoding: "text",
      format: "csv", content, sheets, sheet_names, sheet_count, truncated}`
      (`sheet_names` : 200 au plus, `sheet_count` : toutes), restreint à la
      feuille `sheet` (nom ou index) et borné à `max_rows` lignes par feuille et à
      `INLINE_TEXT_CAP` caractères. `sheet`/`max_rows` sur un autre format lèvent
      `SpreadsheetError` (`not_a_spreadsheet`) : jamais ignorés en silence.
      TOUJOURS, comme pour un PDF, le fichier BRUT est AUSSI déposé en privé :
      `raw_url` + `raw_expires_in` (signal #1152 : un tableur tronqué n'avait aucun
      chemin vers ses données ; #1347 : même entier, le CSV perd formats, largeurs et
      types d'un classeur à modifier). Le CSV inline reste : c'est lui que
      l'agent lit. Stockage indisponible → `raw_unavailable` le DIT, le rendu inline
      n'échoue pas pour autant ;
    - PDF → INLINE son texte extrait : `{encoding: "text", format: "pdf-text",
      content, pages, truncated}` + TOUJOURS `raw_url` vers l'original (la mise en
      page et les images ne passent pas dans le texte). Sans texte extractible
      (scanné, protégé, illisible) → URL signée comme un binaire, et
      `text_unavailable` dit pourquoi ;
    - document dont la lecture dépasse une borne (`unreadable`), tableur compris → URL
      signée vers l'original, et `text_unavailable` dit laquelle.

    `deja_lu` : l'extraction d'un PDF que l'appelant vient de faire — il n'est pas relu.
    `prefix` = préfixe de clé S3 (`gmail-attachments`, `drive-files`,
    `slack-files`…) ; `sub` = propriétaire du dépôt, et compte pour qui le document
    se lit (`lecture_fichiers/places.py`). **Appel BLOQUANT** (I/O S3) :
    depuis un handler sync (threadpool), ou par `lecture_fichiers.pool.dans_un_fil`.
    Lève `MediaUnavailable` si le stockage est absent (S3 non configuré) ou s'il n'y a
    pas de place pour lire le document (message : relancer), et
    `SpreadsheetError` (statut nommé) sur un tableur trop gros, forgé ou illisible.
    """
    memoire.ajuster(len(data))
    out = {"filename": filename, "mimeType": mime, "size": len(data)}
    if is_spreadsheet(filename, mime):
        try:
            r = render_xlsx_csv(data, compte=sub, sheet=sheet,
                                max_rows=DEFAULT_SHEET_ROWS if max_rows is None else max_rows,
                                max_chars=INLINE_TEXT_CAP)
        except SpreadsheetError as e:
            _exiger_une_lecture(e.status, e.detail)
            if e.status != file_extract.UNREADABLE:
                raise
            out["text_unavailable"] = f"{e.status} : {e.detail}"
            return _en_url(out, data, filename, mime, sub=sub, prefix=prefix)
        out.update(encoding="text", format="csv", content=r.text,
                   sheets=[{"index": s.index, "name": s.name, "rows_total": s.rows_total,
                            "rows_rendered": s.rows_rendered, "truncated": s.truncated}
                           for s in r.sheets],
                   sheet_names=list(r.sheet_names), sheet_count=r.sheet_count,
                   truncated=r.truncated)
        # ALWAYS the original, truncated or not (#1347): the CSV loses formats,
        # widths and types — a workbook to edit and send back needs its bytes.
        _joindre_le_brut(out, data, filename, mime, sub=sub, prefix=prefix)
        return out
    if sheet is not None or max_rows is not None:
        raise SpreadsheetError(
            NOT_A_SPREADSHEET,
            f"`sheet`/`max_rows` ne valent que pour un tableur .xlsx — « {filename} » "
            f"({mime or 'type inconnu'}) n'en est pas un : relance sans ces paramètres.")
    pdf = file_extract.is_pdf(filename, mime)
    if pdf:
        ex = deja_lu or file_extract.extract(data, filename, mime, compte=sub)
        _exiger_une_lecture(ex.status, ex.detail)
        if ex.ok:
            out.update(encoding="text", format="pdf-text",
                       content=ex.text[:INLINE_TEXT_CAP], pages=ex.pages,
                       truncated=ex.tronque or len(ex.text) > INLINE_TEXT_CAP)
            _joindre_le_brut(out, data, filename, mime, sub=sub, prefix=prefix)
            return out
        out["text_unavailable"] = f"{ex.status} : {ex.detail}"
    # Un PDF sans texte extractible part en URL : ses octets, même décodables, ne
    # sont pas un texte à lire. La taille se juge AVANT de décoder : un gros fichier n'est
    # pas rendu en ligne, quel que soit son contenu.
    text = None if pdf or len(data) > INLINE_TEXT_CAP else as_text(data, mime)
    if text is not None:
        out.update(encoding="text", content=text)
        return out
    return _en_url(out, data, filename, mime, sub=sub, prefix=prefix)


def _en_url(out: dict, data: bytes, filename: str, mime: str, *, sub: str,
            prefix: str) -> dict:
    """Le fichier déposé en privé, servi par URL signée (`MediaUnavailable` sans
    stockage)."""
    from . import media_store
    try:
        url = media_store.upload_private(prefix, sub, data, mime, filename)
    except media_store.MediaError as e:
        raise MediaUnavailable(
            f"Fichier binaire/volumineux ({len(data)} octets) : stockage temporaire "
            f"indisponible pour produire une URL ({e}). Configurer OTO_MCP_S3_*."
        )
    out.update(encoding="url", url=url, expires_in=media_store.presign_expiry())
    return out


def _joindre_le_brut(out: dict, data: bytes, filename: str, mime: str, *, sub: str,
                     prefix: str) -> None:
    """Dépose le fichier ORIGINAL (tableur rendu en CSV, PDF rendu en texte) et en rend
    l'URL signée.

    Un stockage absent ne fait pas échouer le rendu : le texte inline est juste et
    utile. Mais l'absence se DIT (`raw_unavailable`) — jamais un `raw_url` manquant
    en silence, qu'un agent lirait « pas de fichier complet »."""
    from . import media_store
    try:
        out["raw_url"] = media_store.upload_private(prefix, sub, data, mime, filename)
    except media_store.MediaError as e:
        suite = ("relance avec `sheet` et un `max_rows` plus haut pour lire plus de "
                 "lignes." if out.get("format") == "csv" else
                 "le texte ci-dessus est celui du document.")
        out["raw_unavailable"] = (
            f"fichier brut non déposé : stockage temporaire indisponible ({e}) ; {suite}")
        return
    out["raw_expires_in"] = media_store.presign_expiry()


def render_attachment_for_agent(data: bytes, filename: str, mime: str, *, sub: str,
                                prefix: str, sheet: Optional[Union[int, str]] = None,
                                max_rows: Optional[int] = None, lien: bool = False):
    """Rendu d'une PIÈCE JOINTE d'e-mail (outlook, gmail) : `render_for_agent`, sauf
    pour ce qu'un modèle lit en image.

    Une URL signée sur notre stockage est injoignable d'un bac à sable qui filtre sa
    sortie réseau (le cas par défaut d'un client) : une image, ou un scan sans texte,
    servie ainsi n'était lisible par personne. D'où, SANS dépôt (rien n'est conservé) :

    - une image png/jpeg/gif/webp (format lu dans les OCTETS) ≤ `INLINE_IMAGE_CAP` →
      `ToolResult` : une ligne de texte (nom, type, taille) + le bloc image ;
    - un PDF sans texte extractible (scan) dont chaque image de page est un JPEG
      (`/DCTDecode` : le flux brut EST le fichier JPEG, aucun décodage), au plus
      `SCAN_PAGES_CAP` pages et `INLINE_IMAGE_CAP` octets d'images → `ToolResult` :
      une ligne + un bloc image par image de page.

    Le reste suit `render_for_agent` (dict). Une image ou un scan qui n'a pas pu être
    rendu en image le DIT (`image_unavailable` : trop gros, trop de pages, encodage
    non convertible sans moteur de rendu) — jamais une URL seule sans raison.

    La ligne de texte est du texte libre, pas du JSON : comme `web_image`, aucun
    middleware ne réémet alors la réponse depuis un JSON qui perdrait le bloc image.

    `lien=True` (outlook) : TOUJOURS un lien vers le fichier ORIGINAL, par le dépôt
    privé de `render_for_agent` (`_joindre_le_brut`, sous `tmp/`, purgé en un jour) —
    dans la ligne de texte d'une réponse en images, en `raw_url` d'un texte rendu en
    ligne. Un stockage absent le DIT (`raw_unavailable`), le rendu n'échoue pas."""
    memoire.ajuster(len(data))
    raison = ex = None
    if sheet is None and max_rows is None and not is_spreadsheet(filename, mime):
        fmt = image_format(data)
        if fmt is not None:
            if len(data) <= INLINE_IMAGE_CAP:
                return _en_images(filename, mime, len(data), f"{fmt} image",
                                  [(fmt, data)], _brut_en_texte(
                                      lien, data, filename, mime, sub=sub, prefix=prefix))
            raison = (f"image of {len(data)} bytes, over the "
                      f"{INLINE_IMAGE_CAP // 1_000_000} MB served as image content")
        elif file_extract.is_pdf(filename, mime):
            ex = file_extract.extract(data, filename, mime, compte=sub)
            if ex.status == file_extract.EMPTY:
                images, raison = _images_des_pages(data, sub)
                if images is not None:
                    return _en_images(
                        filename, mime, len(data),
                        f"scanned PDF without text, {ex.pages} page(s), "
                        f"{len(images)} page image(s) in JPEG",
                        [("jpeg", i) for i in images], _brut_en_texte(
                            lien, data, filename, mime, sub=sub, prefix=prefix))
    out = render_for_agent(data, filename, mime, sub=sub, prefix=prefix, sheet=sheet,
                           max_rows=max_rows, deja_lu=ex)
    if lien and not ({"url", "raw_url", "raw_unavailable"} & out.keys()):
        _joindre_le_brut(out, data, filename, mime, sub=sub, prefix=prefix)
    if raison is not None:
        out["image_unavailable"] = f"{raison} — served as a signed URL instead."
    return out


def _images_des_pages(data: bytes, sub: str) -> tuple[Optional[list], Optional[str]]:
    try:
        return file_extract.page_images(data, compte=sub, max_pages=SCAN_PAGES_CAP,
                                        max_bytes=INLINE_IMAGE_CAP)
    except LectureOccupee as e:
        raise MediaUnavailable(f"Fichier non lu : {e}.") from None


def _brut_en_texte(lien: bool, data: bytes, filename: str, mime: str, *, sub: str,
                   prefix: str) -> Optional[str]:
    """`lien=True` : le fichier original déposé (`_joindre_le_brut`) et dit en une phrase
    pour la ligne de texte d'une réponse en images ; sinon None (rien n'est déposé)."""
    if not lien:
        return None
    out: dict = {}
    _joindre_le_brut(out, data, filename, mime, sub=sub, prefix=prefix)
    if "raw_url" in out:
        return (f"Original file: {out['raw_url']} (signed link, expires in "
                f"{out['raw_expires_in']} s).")
    return "Original file not stored: temporary storage unavailable, no link."


def _en_images(filename: str, mime: str, size: int, quoi: str, images: list,
               brut: Optional[str] = None):
    from fastmcp.tools import ToolResult
    from fastmcp.utilities.types import Image
    from mcp.types import TextContent
    ligne = (f"Attachment « {filename} » ({mime or 'unknown type'}, {size} bytes): "
             f"{quoi}, below as image content. {brut or 'Nothing was stored.'}")
    return ToolResult(content=[TextContent(type="text", text=ligne),
                               *(Image(data=octets, format=fmt).to_image_content()
                                 for fmt, octets in images)])
