"""Stockage d'images publiques (avatars user, logos d'org, images de tête d'email)
sur Scaleway Object Storage (S3-compatible).

Couche backend-core (ADR 0004) : possède le client S3, la validation et la
construction d'URL publique. N'importe jamais l'adaptateur REST. Les URLs
produites sont **publiques** (pas des secrets) → seule l'URL est persistée en
DB (colonnes `users.avatar_url` / `orgs.logo_url`), jamais dans le coffre chiffré.

Config 100% par env de process :
- `OTO_MCP_S3_ENDPOINT`         ex. https://s3.fr-par.scw.cloud
- `OTO_MCP_S3_REGION`           défaut "fr-par"
- `OTO_MCP_S3_BUCKET`           ex. <seau>
- `OTO_MCP_S3_ACCESS_KEY` / `OTO_MCP_S3_SECRET_KEY`  clé API Scaleway (Object Storage)
- `OTO_MCP_S3_PUBLIC_BASE_URL`  (optionnel) base publique/CDN ; sinon dérivée virtual-hosted
- `OTO_MCP_S3_MAX_IMAGE_BYTES`  (optionnel) défaut 2 Mo
- `OTO_MCP_FILES_BASE_URL`      (optionnel) les liens SIGNÉS servis sous le domaine de
                                l'instance au lieu de l'hôte du stockage (`liens_fichiers`)

Import paresseux de boto3 + client mis en cache au 1er usage : le module se
charge proprement même si le stockage n'est pas configuré (l'erreur ne tombe
qu'à l'upload, jamais au boot ni sur `/api/me`).
"""
from __future__ import annotations

import hashlib
import logging
import os
import re
import secrets
import time
from dataclasses import dataclass
from typing import Callable
from urllib.parse import quote, unquote, urlsplit

from . import retrait_seau

# Type sniffé → extension stockée. On ne fait JAMAIS confiance au Content-Type
# déclaré par le client : l'extension dérive des magic bytes.
_ALLOWED = {"image/png": "png", "image/jpeg": "jpg", "image/gif": "gif",
            "image/webp": "webp"}
_DEFAULT_MAX_BYTES = 2 * 1024 * 1024  # 2 Mo

# La règle d'écriture de chaque préfixe, source UNIQUE : l'écriture native la pose
# (`upload_image`, `upload_object`), l'import d'un périmètre la repose sur chaque objet
# versé (`entetes_d_objet`). Un préfixe absent de ces deux ensembles n'a pas de règle.
# `app-images` : la copie d'une image CONNUE d'une app (`images_connues.py`), sous
# l'empreinte de son adresse (`upload_image_connue`).
PREFIXES_PUBLICS = frozenset({"avatars", "org-logos", "images", "app-images"})
# `copilot-attachments` : les fichiers joints aux messages de l'agent intégré
# (`capabilities/copilot/pieces.py`), purgés avec ses conversations ; `app-files` : les
# fichiers déposés dans une app ou rendus par ses agents.
PREFIXES_DURABLES = frozenset({"project-files", "transcription-jobs", "copilot-attachments",
                               "app-files"})
# Les préfixes de TRANSIT (`upload_transit`) : la liste FERMÉE de ce qu'une référence de
# transit peut ouvrir (`oto_mcp/transit.py`), sous `tmp/` comme `upload_private`.
PREFIXES_TRANSIT = frozenset({"threecx-recordings", "aircall-recordings",
                              "allo-recordings", "copilot-dictation"})
_ENTETES_PUBLICS = {"ACL": "public-read",
                    "CacheControl": "public, max-age=31536000, immutable"}

_client = None  # singleton boto3, gardé comme db._pool


class MediaError(Exception):
    """Échec de validation/upload, traduit en réponse HTTP par l'adaptateur REST."""

    def __init__(self, status: int, code: str, message: str = ""):
        super().__init__(message or code)
        self.status = status
        self.code = code


class RefermetureRefusee(MediaError):
    """Un objet n'a pas pu être remis en privé. `encore_public` : une version se lit encore
    sans connexion (True), ou le stockage ne laisse pas le vérifier (None)."""

    def __init__(self, motif: str, encore_public: bool | None):
        super().__init__(500, "acl_failed", motif)
        self.encore_public = encore_public


def max_image_bytes() -> int:
    raw = os.environ.get("OTO_MCP_S3_MAX_IMAGE_BYTES")
    return int(raw) if raw else _DEFAULT_MAX_BYTES


def _get_client():
    global _client
    if _client is None:
        try:
            import boto3  # import paresseux : pas de dép dure au boot
        except ImportError as e:  # pragma: no cover
            raise MediaError(500, "storage_unavailable", f"boto3 manquant: {e}")
        from .config import require_env
        _client = boto3.client(
            "s3",
            endpoint_url=require_env("OTO_MCP_S3_ENDPOINT"),
            region_name=os.environ.get("OTO_MCP_S3_REGION", "fr-par"),
            aws_access_key_id=require_env("OTO_MCP_S3_ACCESS_KEY"),
            aws_secret_access_key=require_env("OTO_MCP_S3_SECRET_KEY"),
        )
    return _client


def _bucket() -> str:
    from .config import require_env
    return require_env("OTO_MCP_S3_BUCKET")


def _sniff_content_type(data: bytes) -> str | None:
    """Détecte le type réel par magic bytes (PNG / JPEG / GIF / WEBP). None sinon."""
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


# --- Le type SERVI d'un blob durable (oto-backend#562) -------------------------
# Un fichier de projet arrive avec un type DÉCLARÉ (par le client, le jeton d'upload
# ou une fonction) : rien ne l'obligeait à dire vrai, et il repartait tel quel dans
# le `ContentType` de l'objet — donc dans ce que sert son URL présignée, puis son URL
# publique une fois le fichier partagé. Un HTML déclaré `text/plain` ou `image/png`,
# ou un `text/html` avoué, devenait une page active servie depuis notre stockage.
#
# Le type servi se décide sur le CONTENU, jamais sur la déclaration seule, et rien
# n'est refusé : ce qu'on ne reconnaît pas, ou ce qui est actif, est écrit en
# `application/octet-stream` avec `Content-Disposition: attachment` — le navigateur
# le télécharge, il ne l'interprète jamais.

_NEUTRE = "application/octet-stream"

# Conteneurs dont la signature ne dit pas le format précis : le type déclaré est
# retenu s'il appartient à la famille reconnue, sinon le type générique du conteneur.
_FAMILLE_ZIP = frozenset({
    "application/zip",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    "application/vnd.oasis.opendocument.text",
    "application/vnd.oasis.opendocument.spreadsheet",
    "application/vnd.oasis.opendocument.presentation",
    "application/epub+zip",
})
_FAMILLE_OLE = frozenset({"application/msword", "application/vnd.ms-excel",
                          "application/vnd.ms-powerpoint", "application/vnd.ms-outlook"})
_FAMILLE_ISO = frozenset({"audio/mp4", "audio/x-m4a", "audio/m4a", "video/mp4",
                          "video/quicktime", "image/heic", "image/avif"})

# Texte PASSIF : un navigateur l'affiche, il ne l'exécute pas. Retenu seulement si le
# contenu est bien du texte UTF-8 et ne ressemble pas à du balisage actif.
_TEXTE_PASSIF = frozenset({"text/plain", "text/csv", "text/markdown", "text/x-markdown",
                           "text/tab-separated-values", "application/json",
                           "application/x-ndjson"})

# Débuts de balisage qu'un navigateur interprète (HTML, SVG, XML/XSLT) : un texte qui
# en porte dans son premier kilo-octet est servi comme actif, quel que soit son type
# déclaré.
_BALISES_ACTIVES = (b"<html", b"<!doctype", b"<script", b"<svg", b"<?xml", b"<iframe",
                    b"<body", b"<head", b"<object", b"<embed", b"<xsl")


@dataclass(frozen=True)
class TypeServi:
    """Ce que le stockage SERVIRA pour un blob : `content_type`, et `attachment` =
    télécharger plutôt qu'afficher (vrai exactement quand le type est neutralisé)."""
    content_type: str
    attachment: bool


def _signature(data: bytes, declare: str) -> str | None:
    """Le type que les OCTETS attestent (signatures de format). None sinon."""
    image = _sniff_content_type(data)
    if image:
        return image
    if data[:5] == b"%PDF-":
        return "application/pdf"
    if data[:4] == b"PK\x03\x04":
        return declare if declare in _FAMILLE_ZIP else "application/zip"
    if data[:8] == b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1":
        return declare if declare in _FAMILLE_OLE else None
    if len(data) >= 12 and data[4:8] == b"ftyp":
        return declare if declare in _FAMILLE_ISO else "video/mp4"
    if data[:4] == b"\x1a\x45\xdf\xa3":
        return "audio/webm" if declare == "audio/webm" else "video/webm"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WAVE":
        return "audio/wav"
    if data[:3] == b"ID3" or (len(data) >= 2 and data[0] == 0xFF and data[1] & 0xE0 == 0xE0):
        return "audio/mpeg"
    if data[:4] == b"OggS":
        return "audio/ogg"
    if data[:4] == b"fLaC":
        return "audio/flac"
    if data[:2] == b"\x1f\x8b":
        return "application/gzip"
    return None


def _balisage_actif(data: bytes) -> bool:
    tete = data[:1024].lstrip(b"\xef\xbb\xbf \t\r\n").lower()
    return any(b in tete for b in _BALISES_ACTIVES)


def _texte_utf8(data: bytes) -> bool:
    if b"\x00" in data:
        return False
    try:
        data.decode("utf-8")
    except UnicodeDecodeError:
        return False
    return True


def type_servi(data: bytes, declare: str | None) -> TypeServi:
    """Le type sous lequel un blob durable sera servi, décidé sur son CONTENU (#562).

    1. une signature de format reconnue fait foi (le déclaré ne départage qu'une
       famille de conteneurs : docx/xlsx dans un zip, m4a/mp4 dans un `ftyp`…) ;
    2. sinon, un texte UTF-8 déclaré dans un type PASSIF garde ce type, s'il ne porte
       pas de balisage actif ;
    3. tout le reste — non reconnu, ou actif (HTML, SVG, XML, JavaScript, quel que
       soit le type déclaré) — est servi NEUTRE et en téléchargement.

    Rien n'est refusé : un fichier légitime qu'on ne sait pas nommer reste déposé,
    il est seulement téléchargé au lieu d'être affiché."""
    base = (declare or "").split(";")[0].strip().lower()
    signe = _signature(data, base)
    if signe:
        return TypeServi(signe, attachment=False)
    if base in _TEXTE_PASSIF and _texte_utf8(data) and not _balisage_actif(data):
        return TypeServi(base, attachment=False)
    return TypeServi(_NEUTRE, attachment=True)


# --- Les fichiers qu'un PROJET accepte (CASA 5.2.1) ------------------------------
# `type_servi` ne refuse rien : il neutralise. Un fichier de projet — déposé depuis le
# tableau de bord (`POST /api/me/projects/{id}/files`), par un lien signé
# (`oto_upload_url` target=project_file, `PUT|POST /api/upload/{token}`) ou importé
# depuis une source (`oto_import` target=project_file) — est jugé sur l'EXTENSION de son
# nom et sur ses OCTETS : l'extension doit figurer dans `PROJECT_FILE_EXTENSIONS`, et
# les octets doivent passer le contrôle que la table lie à cette extension. Sinon 415
# `file_type`, rien n'est écrit. Le type DÉCLARÉ (par le navigateur, le jeton, la
# source) n'entre jamais dans la décision. La table est la seule source de vérité.
#
# Servi : une image, un PDF, un audio ou une vidéo de la table est servi sous son type ;
# tout le reste est servi `application/octet-stream` et en téléchargement, y compris
# les fichiers déjà rangés (`presign_fichier_projet`).

_NEUTRE_EN_TELECHARGEMENT = "application/octet-stream"
_SIGNATURE_OLE = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
# Le nom (UTF-16LE) d'un flux que le répertoire OLE de chaque format porte : sa présence
# confirme le format ; un fichier OLE qui ne le porte pas est refusé.
_OLE_FLUX = {
    "application/msword": ("WordDocument",),
    "application/vnd.ms-excel": ("Workbook", "Book"),
    "application/vnd.ms-powerpoint": ("PowerPoint Document",),
    "application/vnd.ms-outlook": ("__properties_version1.0",),
}
# Une trame MP3 (MPEG-1/2/2.5 couche III) : `FF` puis l'un de ces octets.
_MP3_TRAME = frozenset({0xFB, 0xFA, 0xF3, 0xF2, 0xE3, 0xE2})
# Les marques majeures (`ftyp`) d'une image ISO ; les autres sont de l'audio ou de la vidéo.
_MARQUES_HEIF = frozenset({b"heic", b"heix", b"hevc", b"hevx", b"heim", b"heis",
                           b"mif1", b"msf1"})
_MARQUES_AVIF = frozenset({b"avif", b"avis"})
# Un texte : au moins 95 % de ses caractères sont imprimables ou des blancs.
_TAUX_IMPRIMABLE = 0.95
_TEXTE_ECHANTILLON = 100_000
# Un message RFC 822 : l'en-tête est lu sur 64 Ko au plus.
_ENTETE_LU = 64 * 1024
_CHAMP = re.compile(rb"[!-9;-~]+:")
_CHAMPS_DE_MESSAGE = frozenset({b"from", b"to", b"date", b"subject", b"message-id",
                                b"received", b"mime-version", b"return-path"})


# Contrôles des OCTETS, un par format.

def _pdf(data: bytes) -> bool:
    return data[:5] == b"%PDF-"


def _image(attendu: str) -> Callable[[bytes], bool]:
    return lambda data: _sniff_content_type(data) == attendu


def _iso(data: bytes) -> bytes | None:
    """La marque majeure d'un conteneur ISO (`ftyp`), None sinon."""
    return data[8:12] if len(data) >= 12 and data[4:8] == b"ftyp" else None


def _heif(data: bytes) -> bool:
    return _iso(data) in _MARQUES_HEIF


def _avif(data: bytes) -> bool:
    return _iso(data) in _MARQUES_AVIF


def _iso_media(data: bytes) -> bool:
    marque = _iso(data)
    return marque is not None and marque not in _MARQUES_HEIF | _MARQUES_AVIF


def _mp3(data: bytes) -> bool:
    return data[:3] == b"ID3" or (len(data) >= 2 and data[0] == 0xFF
                                  and data[1] in _MP3_TRAME)


def _aac(data: bytes) -> bool:
    # Flux ADTS : synchronisation `FFF` et couche `00`, qu'aucune trame MP3 ne porte.
    return len(data) >= 7 and data[0] == 0xFF and data[1] & 0xF6 == 0xF0


def _wav(data: bytes) -> bool:
    return len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WAVE"


def _ogg(data: bytes) -> bool:
    return data[:4] == b"OggS"


def _flac(data: bytes) -> bool:
    return data[:4] == b"fLaC"


def _ebml(data: bytes) -> bool:  # WebM
    return data[:4] == b"\x1a\x45\xdf\xa3"


def _zip(data: bytes) -> bool:
    return data[:4] in (b"PK\x03\x04", b"PK\x05\x06")


def _gzip(data: bytes) -> bool:
    return data[:2] == b"\x1f\x8b"


def _dwg(data: bytes) -> bool:
    return data[:4] == b"AC10" and data[4:6].isdigit()


def _ooxml(racine: str) -> Callable[[bytes], bool]:
    def juge(data: bytes) -> bool:
        noms = _noms_du_zip(data)
        return (noms is not None and "[Content_Types].xml" in noms
                and any(n.startswith(racine) for n in noms))
    return juge


def _odf(ctype: str) -> Callable[[bytes], bool]:
    def juge(data: bytes) -> bool:
        import zipfile
        import zlib

        from . import archive_zip
        if not _zip(data):
            return False
        try:
            with archive_zip.ouvrir(data) as z:
                if "mimetype" not in z.namelist():
                    return False
                # Lecture BORNÉE : une entrée `mimetype` gonflée ne se lit jamais en
                # entier.
                with z.open("mimetype") as f:
                    lu = f.read(len(ctype) + 2)
        except (zipfile.BadZipFile, zipfile.LargeZipFile, zlib.error, EOFError, ValueError,
                KeyError, OSError, RuntimeError, NotImplementedError):
            return False
        return lu.strip().decode("ascii", "replace") == ctype
    return juge


def _noms_du_zip(data: bytes) -> list[str] | None:
    import zipfile

    from . import archive_zip
    if not _zip(data):
        return None
    try:
        with archive_zip.ouvrir(data) as z:
            return z.namelist()
    except (zipfile.BadZipFile, zipfile.LargeZipFile, EOFError, ValueError, OSError,
            RuntimeError, NotImplementedError):
        return None


def _ole(ctype: str) -> Callable[[bytes], bool]:
    return lambda data: (data[:8] == _SIGNATURE_OLE and any(
        nom.encode("utf-16-le") in data for nom in _OLE_FLUX[ctype]))


def _message_rfc822(data: bytes) -> bool:
    """Un en-tête de champs `Nom: valeur` (suites indentées admises), clos par une ligne
    vide, qui porte au moins deux champs d'un message."""
    tete = data[:_ENTETE_LU]
    if b"\x00" in tete:
        return False
    lignes = re.split(rb"\r?\n", tete)
    if lignes[0].startswith(b"From "):  # ligne de séparation d'une boîte mbox
        lignes = lignes[1:]
    champs = set()
    for i, ligne in enumerate(lignes):
        if not ligne:
            break
        if ligne[:1] in (b" ", b"\t"):
            if i == 0:
                return False
            continue
        if not _CHAMP.match(ligne):
            return False
        champs.add(ligne.split(b":", 1)[0].lower())
    else:
        # Pas de ligne vide : un en-tête sans corps, entier seulement s'il a été lu entier.
        if len(data) > _ENTETE_LU:
            return False
    return len(champs & _CHAMPS_DE_MESSAGE) >= 2


# Contrôles C0 qu'un texte ne porte pas (hors tabulation, saut de ligne, retour, saut
# de page) : un binaire sans octet nul se lit « en cp1252 », pas en texte propre.
_CONTROLES = re.compile(r"[\x00-\x08\x0b\x0e-\x1f\x7f]")


def _texte_non_utf8(data: bytes) -> str | None:
    """Un texte en UTF-16 (avec BOM) ou cp1252 (l'export Excel sous Windows), décodé —
    les encodages qu'`oto_import` lit déjà (`csv_tolerant.decode`). None si ce n'est
    pas un texte propre."""
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        try:
            texte = data.decode("utf-16")
        except UnicodeDecodeError:
            return None
    else:
        if b"\x00" in data:
            return None
        try:
            texte = data.decode("cp1252")
        except UnicodeDecodeError:
            return None
    return None if _CONTROLES.search(texte.lstrip("\ufeff")) else texte


def _imprimable(texte: str) -> bool:
    echantillon = texte[:_TEXTE_ECHANTILLON]
    if not echantillon:
        return True
    bons = sum(1 for c in echantillon if c.isprintable() or c in "\t\n\r\f")
    return bons / len(echantillon) >= _TAUX_IMPRIMABLE


def _texte(data: bytes) -> bool:
    """Du texte : UTF-8 valide sans octet nul (ou, à défaut, UTF-16 à BOM / cp1252
    propre), assez imprimable, et sans signature d'un format binaire de la table."""
    if any(juge(data) for juge in _SIGNATURES_BINAIRES):
        return False
    if b"\x00" not in data:
        try:
            return _imprimable(data.decode("utf-8"))
        except UnicodeDecodeError:
            pass
    texte = _texte_non_utf8(data)
    return texte is not None and _imprimable(texte)


# Les signatures binaires qu'un texte ne porte pas en tête.
_SIGNATURES_BINAIRES = (_pdf, _image("image/png"), _image("image/jpeg"),
                        _image("image/gif"), _image("image/webp"), _iso, _ebml, _wav,
                        _ogg, _flac, _zip, _gzip, lambda d: d[:8] == _SIGNATURE_OLE)


@dataclass(frozen=True)
class FichierAdmis:
    """Ce qu'une extension admise dit d'un fichier de projet : son type (rangé en base),
    le contrôle que ses octets doivent passer, et s'il est servi sous ce type (`en_ligne`)
    ou `application/octet-stream` en téléchargement."""
    type: str
    octets: Callable[[bytes], bool]
    en_ligne: bool = False


_DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
_XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
_PPTX = "application/vnd.openxmlformats-officedocument.presentationml.presentation"
_ODT = "application/vnd.oasis.opendocument.text"
_ODS = "application/vnd.oasis.opendocument.spreadsheet"
_ODP = "application/vnd.oasis.opendocument.presentation"


def _en_ligne(ctype: str, octets: Callable[[bytes], bool]) -> FichierAdmis:
    return FichierAdmis(ctype, octets, en_ligne=True)


# LA TABLE : extension → type, contrôle des octets, service. Une extension absente est
# refusée 415. Admettre un format de plus, c'est une ligne ici.
PROJECT_FILE_EXTENSIONS: dict[str, FichierAdmis] = {
    # Documents
    ".pdf": _en_ligne("application/pdf", _pdf),
    ".docx": FichierAdmis(_DOCX, _ooxml("word/")),
    ".xlsx": FichierAdmis(_XLSX, _ooxml("xl/")),
    ".pptx": FichierAdmis(_PPTX, _ooxml("ppt/")),
    ".odt": FichierAdmis(_ODT, _odf(_ODT)),
    ".ods": FichierAdmis(_ODS, _odf(_ODS)),
    ".odp": FichierAdmis(_ODP, _odf(_ODP)),
    ".doc": FichierAdmis("application/msword", _ole("application/msword")),
    ".xls": FichierAdmis("application/vnd.ms-excel", _ole("application/vnd.ms-excel")),
    ".ppt": FichierAdmis("application/vnd.ms-powerpoint",
                         _ole("application/vnd.ms-powerpoint")),
    ".dwg": FichierAdmis("image/vnd.dwg", _dwg),
    # Messages
    ".msg": FichierAdmis("application/vnd.ms-outlook", _ole("application/vnd.ms-outlook")),
    ".eml": FichierAdmis("message/rfc822", _message_rfc822),
    # Texte, données et code
    ".txt": FichierAdmis("text/plain", _texte),
    ".text": FichierAdmis("text/plain", _texte),
    ".log": FichierAdmis("text/plain", _texte),
    ".csv": FichierAdmis("text/csv", _texte),
    ".tsv": FichierAdmis("text/tab-separated-values", _texte),
    ".md": FichierAdmis("text/markdown", _texte),
    ".markdown": FichierAdmis("text/markdown", _texte),
    ".json": FichierAdmis("application/json", _texte),
    ".ndjson": FichierAdmis("application/x-ndjson", _texte),
    ".jsonl": FichierAdmis("application/x-ndjson", _texte),
    ".xml": FichierAdmis("application/xml", _texte),
    ".html": FichierAdmis("text/html", _texte),
    ".htm": FichierAdmis("text/html", _texte),
    ".py": FichierAdmis("text/x-python", _texte),
    ".sql": FichierAdmis("application/sql", _texte),
    ".ps1": FichierAdmis("text/x-powershell", _texte),
    ".sh": FichierAdmis("application/x-sh", _texte),
    ".patch": FichierAdmis("text/x-diff", _texte),
    # Archives
    ".zip": FichierAdmis("application/zip", _zip),
    ".gz": FichierAdmis("application/gzip", _gzip),
    ".tgz": FichierAdmis("application/gzip", _gzip),
    # Images
    ".png": _en_ligne("image/png", _image("image/png")),
    ".jpg": _en_ligne("image/jpeg", _image("image/jpeg")),
    ".jpeg": _en_ligne("image/jpeg", _image("image/jpeg")),
    ".gif": _en_ligne("image/gif", _image("image/gif")),
    ".webp": _en_ligne("image/webp", _image("image/webp")),
    ".heic": _en_ligne("image/heic", _heif),
    ".heif": _en_ligne("image/heic", _heif),
    ".avif": _en_ligne("image/avif", _avif),
    # Audio
    ".mp3": _en_ligne("audio/mpeg", _mp3),
    ".aac": _en_ligne("audio/aac", _aac),
    ".wav": _en_ligne("audio/wav", _wav),
    ".ogg": _en_ligne("audio/ogg", _ogg),
    ".oga": _en_ligne("audio/ogg", _ogg),
    ".opus": _en_ligne("audio/ogg", _ogg),
    ".flac": _en_ligne("audio/flac", _flac),
    ".m4a": _en_ligne("audio/mp4", _iso_media),
    ".weba": _en_ligne("audio/webm", _ebml),
    # Vidéo
    ".mp4": _en_ligne("video/mp4", _iso_media),
    ".m4v": _en_ligne("video/mp4", _iso_media),
    ".mov": _en_ligne("video/quicktime", _iso_media),
    ".webm": _en_ligne("video/webm", _ebml),
}
PROJECT_FILE_TYPES = frozenset(f.type for f in PROJECT_FILE_EXTENSIONS.values())
# Les types servis sous leur nom ; tout autre type est servi neutre, en téléchargement.
_TYPES_EN_LIGNE = frozenset(f.type for f in PROJECT_FILE_EXTENSIONS.values() if f.en_ligne)

# Refus de principe, quels que soient les octets : ce qu'un double-clic lance ou monte
# (Windows, macOS, Linux), en binaire comme en texte, et le SVG. Aucune ne peut entrer
# dans la table (garde de test).
EXTENSIONS_REFUSEES = frozenset({
    # Lanceurs binaires
    ".exe", ".msi", ".com", ".scr", ".pif", ".cpl", ".dll", ".jar", ".lnk", ".chm",
    ".msix", ".appx", ".iso", ".img", ".vhd", ".vhdx", ".dmg", ".pkg",
    # Lanceurs en texte
    ".bat", ".cmd", ".hta", ".vbs", ".vbe", ".js", ".jse", ".wsf", ".wsh", ".wsc", ".sct",
    ".scf", ".url", ".inf", ".ins", ".isp", ".reg", ".msc", ".settingcontent-ms",
    ".appref-ms", ".application", ".library-ms", ".search-ms", ".desktop", ".command",
    ".terminal",
    # Image active
    ".svg",
})


def extension_finale(filename: str | None) -> str:
    """L'extension du nom tel qu'il est RANGÉ (`nom_sur` : points et espaces de fin
    retirés, caractères sûrs seuls), en minuscules — la dernière seule compte :
    `rapport.pdf.js` est un `.js`, `x.js.` aussi."""
    return os.path.splitext(nom_sur(filename))[1].lower()


def type_de_fichier_projet(data: bytes, declare: str | None,
                           filename: str | None = None) -> str:
    """Le type sous lequel un fichier de projet est rangé : celui que la table lie à
    l'extension du nom RANGÉ (`extension_finale`), si ses octets passent le contrôle de
    cette extension ; sinon
    `MediaError(415, "file_type")`, avant toute écriture. `declare` (le type annoncé)
    n'entre pas dans la décision."""
    del declare  # jamais une preuve : seuls l'extension et les octets décident
    ext = extension_finale(filename)
    admis = None if ext in EXTENSIONS_REFUSEES else PROJECT_FILE_EXTENSIONS.get(ext)
    if admis is None:
        raise MediaError(415, "file_type", (
            f"A project doesn't accept this file name's extension ({ext or 'none'}). "
            f"Accepted: {' '.join(sorted(PROJECT_FILE_EXTENSIONS))}. Nothing was written."))
    if not admis.octets(data):
        from . import archive_zip
        if archive_zip.sommaire_trop_long(data):
            raise MediaError(415, "file_type", (
                f"This {ext} file holds too many parts to be checked here: split it, or "
                "save it again from its application. Nothing was written."))
        raise MediaError(415, "file_type", (
            f"The content of this file isn't a {ext} file (judged on its bytes): name it "
            "after what it is. Nothing was written."))
    return admis.type


def servi_en_ligne(ctype: str | None) -> bool:
    """Un fichier de projet de ce type est-il servi sous son type (image, PDF, audio,
    vidéo de la table) ? Sinon : `application/octet-stream`, en téléchargement."""
    return (ctype or "").split(";")[0].strip().lower() in _TYPES_EN_LIGNE


def upload_fichier_projet(project_id: int | str, data: bytes, ctype: str,
                          filename: str, *, max_bytes: int) -> str:
    """Range un fichier de projet déjà jugé (`type_de_fichier_projet`) et rend sa clé :
    écrit sous son type s'il est servi en ligne, sinon neutre et en téléchargement. Une clé
    par dépôt : deux fichiers au même contenu ne partagent pas d'objet, donc ni leur accès
    public, ni leur suppression."""
    return upload_object("project-files", str(project_id), data, ctype, filename,
                         max_bytes=max_bytes, servi=servi_fichier_projet(ctype),
                         propre_au_depot=True)


def servi_fichier_projet(ctype: str) -> TypeServi:
    """Les en-têtes qu'un objet de fichier de projet reçoit à son écriture : son type
    s'il est servi en ligne, sinon neutre et en téléchargement — la même règle que
    `presign_fichier_projet`, pour l'objet lui-même (un fichier rendu public est servi
    sur ses propres en-têtes)."""
    if servi_en_ligne(ctype):
        return TypeServi(ctype, attachment=False)
    return TypeServi(_NEUTRE_EN_TELECHARGEMENT, attachment=True)


def presign_fichier_projet(key: str, ctype: str | None, filename: str | None, *,
                           expiry: int | None = None) -> str:
    """L'URL signée d'un fichier de projet, NEUF OU DÉJÀ RANGÉ : la signature porte le
    type servi (`ResponseContentType`) — son type s'il est servi en ligne, sinon
    `application/octet-stream` en téléchargement (`ResponseContentDisposition`) —, quels
    que soient les en-têtes que l'objet a reçus à son écriture."""
    if servi_en_ligne(ctype):
        return presign_get(key, expiry=expiry, content_type=ctype)
    return presign_get(key, expiry=expiry, content_type=_NEUTRE_EN_TELECHARGEMENT,
                       download_as=filename or "file")


def public_base() -> str:
    """La base publique de CETTE instance, sans `/` final : celle sous laquelle
    `public_url` sert chaque clé. L'export par périmètre la relit pour réécrire, à
    l'import, les URL d'une instance vers celles d'une autre (#1088)."""
    base = os.environ.get("OTO_MCP_S3_PUBLIC_BASE_URL")
    if base:
        return base.rstrip("/")
    # Style virtual-hosted Scaleway : https://<bucket>.s3.fr-par.scw.cloud/<key>
    from .config import require_env
    parts = urlsplit(require_env("OTO_MCP_S3_ENDPOINT"))
    return f"{parts.scheme}://{_bucket()}.{parts.netloc}"


def public_url(key: str) -> str:
    return f"{public_base()}/{key}"


# NB : les logos de connecteurs ne transitent plus par S3 — ils sont servis par
# le CDN logo.dev (cf. `providers.Connector.logo_url_for`). Plus de seed ni d'assets.


def _entetes_publics(data: bytes) -> dict:
    """Les en-têtes d'une image publique : son type lu sur ses octets (jamais le
    déclaré), lisible de tous, en cache immuable — sa clé change avec son contenu."""
    sniffed = _sniff_content_type(data)
    if sniffed is None or sniffed not in _ALLOWED:
        raise MediaError(400, "unsupported_type", "Formats acceptés : png, jpeg, gif, webp.")
    return {"ContentType": sniffed, **_ENTETES_PUBLICS}


def _entetes_durables(data: bytes, declare: str, name: str,
                      servi: TypeServi | None = None) -> dict:
    """Les en-têtes d'un blob durable : le type SERVI (`type_servi`, #562, ou celui que
    l'appelant a déjà jugé), et le téléchargement forcé quand il est neutralisé. Privé :
    aucune ACL."""
    servi = servi or type_servi(data, declare)
    entetes = {"ContentType": servi.content_type}
    if servi.attachment:
        entetes["ContentDisposition"] = f"attachment; filename*=UTF-8''{name}"
    return entetes


def entetes_d_objet(key: str, data: bytes, declare: str | None, public: bool) -> dict:
    """Les en-têtes qu'écrit l'écriture native pour l'objet `key`, d'après son préfixe :
    ce que l'import d'un périmètre repose sur chaque objet versé (#1088).

    - préfixe public (`upload_image`) : type lu sur les octets, `public-read`, cache
      immuable — quel que soit l'état de l'objet à la source ;
    - préfixe durable (`upload_object`) : type servi d'après `declare` (le type de
      l'objet source, que `type_servi` redécide sur le contenu), privé, sauf un document
      partagé (`make_public`), dont `public` dit qu'il l'était à la source.

    Un autre préfixe n'a pas de règle : `MediaError`, jamais une ACL devinée."""
    prefix = key.split("/", 1)[0]
    if prefix in PREFIXES_PUBLICS:
        return _entetes_publics(data)
    if prefix in PREFIXES_DURABLES:
        entetes = _entetes_durables(data, declare or "", key.rsplit("/", 1)[1])
        if public:
            entetes["ACL"] = "public-read"
        return entetes
    raise MediaError(500, "unknown_prefix", f"Aucune règle d'écriture pour le préfixe "
                                            f"{prefix!r} (objet {key!r}).")


def upload_image(prefix: str, owner_id: str, data: bytes, content_type: str) -> str:
    """Valide une image et l'uploade en public-read. Retourne son URL publique.

    `prefix` = "avatars" | "org-logos" | "images" (image publique déposée par un agent,
    ex. la tête d'un `email_send`) ; `owner_id` = sub | org_id (str).
    Clé par hash de contenu → ré-upload identique idempotent + cache-busting
    naturel (un nouveau contenu = une nouvelle URL) — et **non devinable** : 128 bits
    de SHA-256, qu'on ne retrouve qu'en possédant l'image.
    """
    if prefix not in PREFIXES_PUBLICS:
        raise MediaError(500, "unknown_prefix", f"Préfixe d'image publique inconnu : {prefix!r}.")
    if not data:
        raise MediaError(400, "missing_file", "Fichier vide.")
    if len(data) > max_image_bytes():
        raise MediaError(413, "image_too_large", f"Image > {max_image_bytes()} octets.")
    entetes = _entetes_publics(data)
    digest = hashlib.sha256(data).hexdigest()[:32]
    if prefix != "images":
        # Une image de profil est RETIRÉE quand on la remplace : une clé par dépôt, pour que
        # le retrait de l'ancienne n'emporte pas la même image redéposée.
        digest = f"{digest}-{secrets.token_hex(8)}"
    key = f"{prefix}/{quote(owner_id, safe='')}/{digest}.{_ALLOWED[entetes['ContentType']]}"
    try:
        _get_client().put_object(Bucket=_bucket(), Key=key, Body=data, **entetes)
    except MediaError:
        raise
    except Exception as e:  # boto / réseau
        raise MediaError(500, "upload_failed", str(e))
    return public_url(key)


_EMPREINTE = re.compile(r"[0-9a-f]{64}")


def upload_image_connue(empreinte: str, data: bytes, *, max_bytes: int) -> tuple[str, str]:
    """Dépose la copie d'une image CONNUE d'une app (`images_connues.py`) sous
    `app-images/<empreinte>`, publique, et rend `(url, type)`.

    La clé est l'empreinte de l'ADRESSE d'origine, pas du contenu : c'est ce que le
    front calcule sans rien demander (`app-images/<sha256(url)>`). Pas d'extension : le
    type est porté par l'objet, lu sur ses octets (png, jpeg, gif, webp — jamais SVG).
    ⚠️ Les en-têtes viennent de `_entetes_publics`, dont la docstring dit « sa clé change
    avec son contenu » : faux ICI, la clé suit l'adresse. Le cache immuable tient quand
    même, parce qu'une adresse copiée ne se recopie jamais ; une copie retirée (adresse
    sans org, `db/images_connues.balayer`) n'est remplacée sous la même clé que si
    l'adresse est réapprise."""
    if not _EMPREINTE.fullmatch(empreinte or ""):
        raise MediaError(500, "bad_key", f"Empreinte invalide : {empreinte!r}.")
    if not data:
        raise MediaError(400, "missing_file", "Image vide.")
    if len(data) > max_bytes:
        raise MediaError(413, "image_too_large", f"Image > {max_bytes} octets.")
    entetes = _entetes_publics(data)
    key = f"app-images/{empreinte}"
    try:
        _get_client().put_object(Bucket=_bucket(), Key=key, Body=data, **entetes)
    except MediaError:
        raise
    except Exception as e:  # boto / réseau
        raise MediaError(500, "upload_failed", str(e))
    return public_url(key), entetes["ContentType"]


_DEFAULT_PRESIGN_EXPIRY = 3600  # 1 h


def presign_expiry() -> int:
    raw = os.environ.get("OTO_MCP_S3_PRESIGN_EXPIRY")
    return int(raw) if raw else _DEFAULT_PRESIGN_EXPIRY


_CARACTERE_NON_SUR = re.compile(r"[^A-Za-z0-9._-]+")
_NOM_MAX = 120


def nom_sur(filename: str | None) -> str:
    """Le dernier segment d'une CLÉ tiré d'un nom de fichier : sans points ni espaces de
    fin (comme Windows enregistre le fichier), caractères sûrs seuls (`A-Z a-z 0-9 . _ -`,
    le reste devient `_`), sans `/` ni point de tête (ni `..`), borné à `_NOM_MAX` en
    gardant l'extension. Jamais `quote` : un `%` littéral dans la clé, boto le ré-encode
    (`%5B` → `%255B`) dans l'URL qu'il signe."""
    nom = _CARACTERE_NON_SUR.sub("_", (filename or "").rstrip(". ")).lstrip("._")
    if len(nom) > _NOM_MAX:
        racine, ext = os.path.splitext(nom)
        ext = ext[:16]
        nom = racine[:_NOM_MAX - len(ext)] + ext
    return nom or "file"


def cle_transit(prefix: str, owner_id: str, digest: str) -> str:
    """`tmp/<prefix>/<owner>/<digest>` : la racine d'un dépôt sous `tmp/`. Le seul
    endroit qui l'écrit, pour le dépôt (`upload_private`, `upload_transit`) comme pour
    la relecture d'une référence de transit."""
    return f"tmp/{prefix}/{quote(owner_id, safe='')}/{digest}"


def upload_private(prefix: str, owner_id: str, data: bytes, content_type: str,
                   filename: str | None = None, *, expiry: int | None = None) -> str:
    """Uploade des octets en PRIVÉ (pas d'ACL public) et renvoie une URL GET
    **signée et expirante**. Pour les contenus retournés par un connecteur que
    l'agent doit récupérer hors-bande (binaires/gros fichiers) — PJ Gmail
    aujourd'hui, et besoin transverse Drive/Pennylane à venir (signal #64).

    Clé sous `tmp/<prefix>/<owner>/<hash>/<filename>` : déduplication par contenu
    + objet jetable. **Le bucket a une règle de lifecycle `expire-tmp-1d`** (préfixe
    `tmp/`, expiration 1 jour) qui purge ces objets — l'URL signée n'expire qu'à
    `presign_expiry()` (déf. 1 h), bien avant. Pas de fallback : stockage non
    configuré ⟹ `MediaError`.

    Le `ContentType` posé est le type SERVI (`type_servi`), jamais le déclaré seul :
    un contenu actif ou non reconnu part en `application/octet-stream` avec
    `Content-Disposition: attachment`.
    """
    if not data:
        raise MediaError(400, "missing_file", "Contenu vide.")
    digest = hashlib.sha256(data).hexdigest()[:32]
    key = f"{cle_transit(prefix, owner_id, digest)}/{nom_sur(filename)}"
    # Le type SERVI, comme pour un blob durable (`type_servi`, #562) : le type que le
    # connecteur DÉCLARE est celui d'un tiers (expéditeur d'un e-mail, auteur d'un
    # fichier partagé). Repris tel quel, un `text/html` ou un `image/svg+xml` s'affichait
    # dans le navigateur qui ouvre l'URL signée. Neutralisé, il se télécharge.
    entetes = _entetes_durables(data, content_type, quote(filename or "file", safe=""))
    try:
        client = _get_client()
        client.put_object(Bucket=_bucket(), Key=key, Body=data, **entetes)
        return _lien_de_lecture({"Bucket": _bucket(), "Key": key},
                                expiry or presign_expiry(), client)
    except MediaError:
        raise
    except Exception as e:  # boto / réseau
        raise MediaError(500, "upload_failed", str(e))


def upload_transit(prefix: str, owner_id: str, data: bytes, content_type: str,
                   filename: str | None = None) -> str:
    """Dépose des octets EN TRANSIT et rend leur empreinte (`digest`), pas une URL :
    l'objet se désigne ensuite par une référence courte, relue côté serveur
    (`oto_mcp/transit.py`), qu'un agent recopie sans l'altérer.

    Clé `cle_transit(prefix, owner_id, digest)` (sous `tmp/`, purgée en 1 jour comme
    `upload_private`), le nom d'origine en métadonnée (`filename`, encodé) et en
    téléchargement forcé si l'objet est un jour signé. `prefix` ∈ `PREFIXES_TRANSIT`."""
    if prefix not in PREFIXES_TRANSIT:
        raise MediaError(500, "unknown_prefix", f"Préfixe de transit inconnu : {prefix!r}.")
    if not data:
        raise MediaError(400, "missing_file", "Contenu vide.")
    digest = hashlib.sha256(data).hexdigest()[:32]
    nom = quote(os.path.basename(filename or "") or "file", safe="")[:400]
    try:
        _get_client().put_object(
            Bucket=_bucket(), Key=cle_transit(prefix, owner_id, digest), Body=data,
            ContentType=content_type or "application/octet-stream",
            ContentDisposition=f"attachment; filename*=UTF-8''{nom}",
            Metadata={"filename": nom})
    except MediaError:
        raise
    except Exception as e:  # boto / réseau
        raise MediaError(500, "upload_failed", str(e))
    return digest


def delete_transit(prefix: str, owner_id: str, digest: str) -> None:
    """Supprime un dépôt de transit (`upload_transit`) dès qu'il a servi, sans attendre
    la purge de `tmp/`. Un échec LÈVE (`MediaError`) : l'appelant le journalise.
    `prefix` ∈ `PREFIXES_TRANSIT`."""
    if prefix not in PREFIXES_TRANSIT:
        raise MediaError(500, "unknown_prefix", f"Préfixe de transit inconnu : {prefix!r}.")
    delete_by_key(cle_transit(prefix, owner_id, digest))


def cles_de_l_url(url: str | None) -> list[str]:
    """Les clés que peut désigner l'URL d'un avatar ou d'un logo : son chemin tel quel
    (`public_url`) et, s'il est encodé, décodé d'un niveau. Vide hors de ces deux dossiers
    (une photo servie ailleurs) : il n'y a rien à retirer."""
    if not url:
        return []
    base = (os.environ.get("OTO_MCP_S3_PUBLIC_BASE_URL") or "").rstrip("/")
    chemin = (url[len(base) + 1:] if base and url.startswith(base + "/")
              else urlsplit(url).path.lstrip("/"))
    if chemin.split("/", 1)[0] not in ("avatars", "org-logos"):
        return []
    return list(dict.fromkeys((chemin, unquote(chemin))))


# --- Blobs applicatifs DURABLES (documents de projet, ADR 0032 §3) -----------
# Ni `upload_image` (ACL public) ni `upload_private` (préfixe `tmp/` purgé en 1 j)
# ne conviennent à un document de projet : on veut du **durable + privé**. On
# persiste la CLÉ (pas une URL signée qui expire) et on signe à la demande.

def upload_object(prefix: str, owner_id: str, data: bytes, content_type: str,
                  filename: str | None = None, *, max_bytes: int | None = None,
                  propre_au_depot: bool = False, servi: TypeServi | None = None,
                  avant: Callable[[str], None] | None = None) -> str:
    """Stocke un blob DURABLE (hors `tmp/`, pas d'ACL public) et renvoie sa **clé**
    S3 (à persister). L'URL d'accès se génère à la lecture via `presign_get`. Clé
    par hash de contenu → ré-upload identique idempotent. `max_bytes` (optionnel)
    surcharge le plafond image par défaut (2 Mo) — un document brut peut être plus
    gros (upload out-of-bande d'un agent, issue #105).

    `propre_au_depot=True` : la clé porte en plus un aléa, deux dépôts du même contenu
    ne partagent pas l'objet. Pour un objet que son dépôt PURGE à sa fin (l'audio d'un
    travail de transcription) : avec la clé par contenu, la purge d'un travail
    supprimait l'audio d'un autre travail sur le même fichier (oto-backend#1301).

    ⚠️ `content_type` est un type DÉCLARÉ : l'objet est écrit sous `type_servi`
    (#562), décidé sur le contenu — neutre et en téléchargement s'il est actif ou
    non reconnu. C'est ce que serviront son URL présignée et son URL publique.
    `servi` : le type servi déjà jugé par l'appelant (un fichier de projet,
    `upload_fichier_projet`), écrit tel quel.
    `avant(clé)` : appelé juste avant l'écriture, pour qui note la clé d'abord (un dépôt
    coupé ne laisse alors aucun objet que rien ne désigne) ; s'il lève, rien n'est écrit."""
    if prefix not in PREFIXES_DURABLES:
        raise MediaError(500, "unknown_prefix", f"Préfixe de blob durable inconnu : {prefix!r}.")
    if not data:
        raise MediaError(400, "missing_file", "Contenu vide.")
    limit = max_bytes if max_bytes is not None else max_image_bytes()
    if len(data) > limit:
        raise MediaError(413, "file_too_large", f"Fichier > {limit} octets.")
    digest = hashlib.sha256(data).hexdigest()[:32]
    if propre_au_depot:
        digest = f"{digest}-{secrets.token_hex(8)}"
    key = f"{prefix}/{quote(owner_id, safe='')}/{digest}/{nom_sur(filename)}"
    # Le nom ENCODÉ va dans l'en-tête (RFC 5987, c'est sa place), jamais dans la clé.
    entetes = _entetes_durables(data, content_type, quote(filename or "file", safe=""),
                                servi)
    if avant is not None:
        avant(key)
    try:
        _get_client().put_object(Bucket=_bucket(), Key=key, Body=data, **entetes)
        return key
    except MediaError:
        raise
    except Exception as e:  # boto / réseau
        raise MediaError(500, "upload_failed", str(e))


def copy_object(src_key: str, prefix: str, owner_id: str) -> str:
    """Copie un blob DURABLE privé vers le namespace `(prefix, owner_id)` et renvoie
    la clé neuve (copie server-side, sans télécharger ni ré-uploader). Le contenu
    étant identique, on réutilise le `digest`/`filename` portés par la clé source
    (`{prefix}/{owner}/{digest}/{name}`) → copie idempotente. Pas d'ACL public (la
    copie repart privée, même si l'original était partagé)."""
    parts = src_key.split("/")
    if len(parts) < 2:
        raise MediaError(400, "bad_src_key", f"Clé source invalide : {src_key!r}.")
    digest, name = parts[-2], parts[-1]
    dest_key = f"{prefix}/{quote(owner_id, safe='')}/{digest}/{name}"
    if dest_key == src_key:
        return src_key
    try:
        _get_client().copy_object(
            Bucket=_bucket(),
            CopySource={"Bucket": _bucket(), "Key": src_key},
            Key=dest_key,
        )
        return dest_key
    except MediaError:
        raise
    except Exception as e:  # boto / réseau
        raise MediaError(500, "copy_failed", str(e))


def fetch_object(key: str, *, max_bytes: int | None = None) -> bytes:
    """Les OCTETS d'un objet privé — lecture serveur, pour l'extraction de texte (#298).

    ⚠️ **La taille est vérifiée AVANT de matérialiser**, par un `head_object` qui ne
    transfère rien. Lire puis mesurer serait un contrôle victime de ce qu'il contrôle :
    un objet de 200 Mo serait déjà en mémoire au moment d'être refusé, sur un serveur
    mono-loop où un dépassement tue le process entier.

    L'upload borne déjà ce qui entre — mais un objet écrit par un autre chemin, ou une
    borne abaissée après coup, ne doivent pas pouvoir contourner celle-ci. Un contrôle
    à l'entrée ne dispense pas d'un contrôle à la lecture : ils ne protègent pas des
    mêmes erreurs.

    ≠ `presign_get`, qui rend une URL pour que le CLIENT lise. Ici c'est le serveur qui
    lit, et repasser par une URL signée serait un aller-retour HTTP vers notre propre
    stockage.
    """
    return lire_objet(key, max_bytes=max_bytes).data


@dataclass(frozen=True)
class ObjetLu:
    data: bytes
    content_type: str
    filename: str | None  # le nom posé en métadonnée (`upload_transit`), décodé


def _absent(e: Exception) -> bool:
    """L'objet n'existe pas (jamais posé, ou purgé) : le code d'erreur S3 de boto."""
    return retrait_seau.introuvable(e)


def lire_objet(key: str, *, max_bytes: int | None = None) -> ObjetLu:
    """`fetch_object`, avec le type et le nom posés au dépôt. Un objet ABSENT lève
    `MediaError(404, "not_found")`, distinct d'un stockage injoignable (`fetch_failed`)."""
    limite = max_bytes or max_image_bytes()
    try:
        client = _get_client()
        meta = client.head_object(Bucket=_bucket(), Key=key)
        taille = int(meta.get("ContentLength") or 0)
        if taille > limite:
            raise MediaError(413, "object_too_large",
                             f"{taille} octets (borne {limite})")
        body = client.get_object(Bucket=_bucket(), Key=key)["Body"]
        # `amt` borné même après le head : la taille annoncée pourrait mentir, et on
        # lit un octet de plus pour distinguer « pile la borne » de « tronqué ».
        data = body.read(limite + 1)
    except MediaError:
        raise
    except Exception as e:  # boto / réseau / clé absente
        if _absent(e):
            raise MediaError(404, "not_found", "objet absent") from None
        raise MediaError(500, "fetch_failed", str(e))
    if len(data) > limite:
        raise MediaError(413, "object_too_large", f"dépasse {limite} octets à la lecture")
    nom = (meta.get("Metadata") or {}).get("filename")
    return ObjetLu(data, meta.get("ContentType") or "application/octet-stream",
                   unquote(nom) if nom else None)


def presign_get(key: str, *, expiry: int | None = None,
                download_as: str | None = None, content_type: str | None = None) -> str:
    """URL GET signée et expirante pour une clé privée (lecture à la demande).
    `download_as` : le navigateur TÉLÉCHARGE sous ce nom au lieu d'afficher
    (`Content-Disposition: attachment`, porté par la signature). `content_type` : le
    type servi (`Content-Type`, porté par la signature), quel que soit celui de l'objet."""
    params = {"Bucket": _bucket(), "Key": key}
    if content_type:
        params["ResponseContentType"] = content_type
    if download_as:
        params["ResponseContentDisposition"] = (
            f"attachment; filename*=UTF-8''{quote(download_as, safe='')}")
    try:
        return _lien_de_lecture(params, expiry or presign_expiry())
    except MediaError:
        raise
    except Exception as e:
        raise MediaError(500, "presign_failed", str(e))


#: La durée maximale d'un lien signé pour un jeton qui ne fait que lire une org.
LIEN_LECTURE_D_ORG_MAX_S = 3600


def _duree_admise(expiry: int) -> int:
    """La durée d'un lien signé sous la requête en cours. Pour un jeton qui ne fait que
    lire une org : une heure au plus, et jamais au-delà de l'échéance du jeton — le lien se
    suffit à lui-même, il lui survivrait. Inchangée pour tout autre porteur."""
    from . import verrou_org
    lecture = verrou_org.lecture_de_la_requete()
    if lecture is None:
        return expiry
    reste = int((lecture.expire_le or 0) - time.time())
    if reste <= 0:
        raise MediaError(403, "token_expired", "Le jeton qui demande ce lien est échu.")
    return min(expiry, LIEN_LECTURE_D_ORG_MAX_S, reste)


def _lien_de_lecture(params: dict, expiry: int, client=None) -> str:
    """Le lien de LECTURE qu'on rend, la seule bifurcation de tous ceux qu'oto donne
    (`presign_get`, `upload_private`) : l'URL présignée du stockage, ou — quand
    l'instance sert ses liens elle-même (`OTO_MCP_FILES_BASE_URL`) — le lien de
    l'instance qui scelle ces mêmes paramètres pour la même durée (`liens_fichiers`)."""
    from . import liens_fichiers
    expiry = _duree_admise(expiry)
    if liens_fichiers.actif():
        return liens_fichiers.lien(liens_fichiers.LECTURE, params, expiry=expiry)
    return (client or _get_client()).generate_presigned_url(
        "get_object", Params=params, ExpiresIn=expiry,
    )


def url_presignee_du_stockage(operation: str, cible: dict, expiry: int) -> str:
    """L'URL présignée DU STOCKAGE, toujours — jamais un lien de l'instance : ce que la
    route des liens de l'instance (`api/fichiers.py`) rejoue, sur les paramètres scellés
    dans le jeton (`cible`, sans le seau) et pour quelques secondes."""
    try:
        return _get_client().generate_presigned_url(
            operation, Params={"Bucket": _bucket(), **cible}, ExpiresIn=expiry)
    except MediaError:
        raise
    except Exception as e:
        raise MediaError(500, "presign_failed", str(e))


def delete_by_key(key: str) -> None:
    """Efface un objet par sa clé. Un objet déjà absent compte comme effacé ; tout autre
    échec LÈVE `MediaError` (`delete_failed`) : l'appelant garde la clé (`objets_a_retirer`).
    Dans un seau versionné, ne pose qu'un marqueur : l'objet ne se sert plus, son contenu suit
    la durée de vie des anciennes versions. Définitif : `supprimer_toutes_versions`."""
    if not key:
        return
    try:
        _get_client().delete_object(Bucket=_bucket(), Key=key)
    except MediaError:
        raise
    except Exception as e:  # boto / réseau
        if not retrait_seau.introuvable(e):
            raise MediaError(500, "delete_failed", _motif(e)) from None


def _motif(e: Exception) -> str:
    """Ce qu'on dit d'un refus : le code du stockage, ou le type de la panne — jamais son
    texte, qui peut porter la clé."""
    return retrait_seau.code_d_erreur(e) or type(e).__name__


def _fermer_la_courante(key: str) -> None:
    """Au mieux, quand `refermer` ne peut pas vérifier les versions : son refus est levé."""
    try:
        _get_client().put_object_acl(Bucket=_bucket(), Key=key, ACL="private")
    # noqa: SILENT — l'appelant lève déjà son refus, quoi qu'il arrive ici
    except Exception:
        pass


def cles_sous(prefix: str) -> list[str]:
    """Les clés des objets COURANTS d'une famille durable (`PREFIXES_DURABLES`). Lève
    `MediaError` si le stockage refuse : une liste tronquée se lirait comme complète."""
    if prefix not in PREFIXES_DURABLES:
        raise MediaError(500, "unknown_prefix", f"Préfixe de blob durable inconnu : {prefix!r}.")
    try:
        pages = _get_client().get_paginator("list_objects_v2").paginate(
            Bucket=_bucket(), Prefix=f"{prefix}/")
        return [o["Key"] for page in pages for o in page.get("Contents", ())]
    except Exception as e:  # boto / réseau
        raise MediaError(500, "list_failed", str(e)) from None


def supprimer_toutes_versions(key: str) -> int:
    """Supprime DÉFINITIVEMENT `key` : chacune de ses versions et chacun de ses marqueurs
    de suppression (`retrait_seau`). Un `delete_object` sans version ne fait que poser un
    marqueur dans un seau versionné : le contenu y resterait. Rend le nombre de versions
    retirées ; lève `MediaError` si le stockage refuse (l'appelant retente, rien n'est
    perdu de vue)."""
    if not key:
        return 0
    try:
        return retrait_seau.supprimer_toutes_versions(_get_client(), _bucket(), key)
    except MediaError:
        raise
    except Exception as e:  # boto / réseau
        raise MediaError(500, "delete_failed", _motif(e)) from None


def refermer(key: str) -> int:
    """Remet en privé TOUTES les versions d'un objet et relit leur accès
    (`retrait_seau.refermer`). **Lève** `RefermetureRefusee` si l'une reste publique, ou si le
    stockage ne laisse ni les lister ni lire leur accès : « privé » ne se dit que vérifié. La
    version courante est refermée même quand on ne peut pas vérifier les autres."""
    try:
        return retrait_seau.refermer(_get_client(), _bucket(), key)
    except retrait_seau.ResteePublique as e:
        raise RefermetureRefusee(str(e), True) from None
    except Exception as e:  # boto / réseau
        _fermer_la_courante(key)
        raise RefermetureRefusee(_motif(e), None) from None


def client_et_seau():
    """(client S3, seau) de l'instance — pour un travail de fond qui lit, réécrit et
    retire des objets privés hors des gestes ci-dessus (l'effacement d'une org : ses
    objets, les archives du journal, la sonde de ses droits)."""
    return _get_client(), _bucket()


def make_public(key: str) -> str:
    """Bascule un objet DURABLE existant en `public-read` et renvoie son URL
    publique permanente (ADR 0032 §3 — un « Autre document » partagé publiquement)."""
    try:
        _get_client().put_object_acl(Bucket=_bucket(), Key=key, ACL="public-read")
    except Exception as e:
        raise MediaError(500, "acl_failed", str(e))
    return public_url(key)


def make_private(key: str) -> None:
    """Repasse un objet en `private`, TOUTES versions (`refermer`). **Lève**
    `MediaError` si une version ne s'est pas refermée ou ne se vérifie pas.

    Symétrique de `make_public` — et ce n'est pas cosmétique. Tant que cette bascule
    était best-effort, une ACL refusée laissait l'objet `public-read` avec son URL
    permanente pendant que l'appelant persistait « privé » et rendait `{"ok": true}` :
    l'écran disait privé, le fichier ne l'était pas (inventaire des silences du
    2026-08-27, site B1). L'asymétrie ÉTAIT le bug ; la symétrie est la correction.
    """
    if key:
        refermer(key)


# --- Gros fichiers : dépôt multipart DIRECT vers le stockage -------------------------
# Un fichier de projet de plusieurs Go (une vidéo) ne passe jamais par le backend : le
# client envoie chaque partie au stockage sur une URL présignée (`presign_partie`), le
# backend ne fait qu'ouvrir, lister et clore (`large_uploads.py`). Limites Scaleway :
# 1 000 parties, 5 Mo à 5 Go chacune (la dernière exceptée), 5 To par objet.

def ouvrir_multipart(key: str, servi: TypeServi, filename: str) -> str:
    """Ouvre un dépôt multipart sur `key` (privé, durable) → son `UploadId`. Le type
    servi et le téléchargement forcé sont posés ICI : un objet multipart les reçoit à
    l'ouverture (`servi_fichier_projet`)."""
    if key.split("/", 1)[0] not in PREFIXES_DURABLES:
        raise MediaError(500, "unknown_prefix", f"Préfixe durable inconnu : {key!r}.")
    entetes = {"ContentType": servi.content_type}
    if servi.attachment:
        entetes["ContentDisposition"] = (
            f"attachment; filename*=UTF-8''{quote(filename or 'file', safe='')}")
    try:
        out = _get_client().create_multipart_upload(Bucket=_bucket(), Key=key, **entetes)
        return out["UploadId"]
    except Exception as e:  # boto / réseau
        raise MediaError(500, "upload_failed", str(e))


def presign_partie(key: str, upload_id: str, numero: int, taille: int, *,
                   expiry: int) -> str:
    """URL PUT présignée d'UNE partie (1-based), bornée en durée (`expiry`) et en TAILLE :
    `Content-Length` est dans la signature (`X-Amz-SignedHeaders=content-length;host`),
    le stockage refuse tout corps d'une autre longueur. Le corps y va brut.

    Quand l'instance sert ses liens elle-même (`OTO_MCP_FILES_BASE_URL`), c'est le lien
    de l'instance qui scelle ces mêmes paramètres (`liens_fichiers.PARTIE`) : la route le
    relaie au stockage, à la même longueur exacte."""
    from . import liens_fichiers
    try:
        params = {"Bucket": _bucket(), "Key": key, "UploadId": upload_id,
                  "PartNumber": int(numero), "ContentLength": int(taille)}
        if liens_fichiers.actif():
            return liens_fichiers.lien(liens_fichiers.PARTIE, params, expiry=expiry)
        return _get_client().generate_presigned_url(
            "upload_part", Params=params, ExpiresIn=expiry)
    except Exception as e:
        raise MediaError(500, "presign_failed", str(e))


def parties_recues(key: str, upload_id: str) -> list[dict]:
    """Les parties que le stockage a reçues, toutes pages lues : `[{n, etag, size}]`,
    par numéro croissant. Le client n'a donc jamais à renvoyer les ETag."""
    client, parties, marqueur = _get_client(), [], 0
    try:
        while True:
            page = client.list_parts(Bucket=_bucket(), Key=key, UploadId=upload_id,
                                     PartNumberMarker=marqueur, MaxParts=1000)
            parties += [{"n": int(p["PartNumber"]), "etag": p["ETag"],
                         "size": int(p["Size"])} for p in page.get("Parts") or []]
            if not page.get("IsTruncated"):
                break
            marqueur = int(page.get("NextPartNumberMarker") or 0)
    except Exception as e:  # boto / réseau / upload inconnu
        code = (getattr(e, "response", None) or {}).get("Error", {}).get("Code")
        if code == "NoSuchUpload":
            raise MediaError(404, "upload_not_found", "dépôt inconnu ou déjà clos") from None
        raise MediaError(500, "list_failed", str(e))
    return sorted(parties, key=lambda p: p["n"])


def clore_multipart(key: str, upload_id: str, parties: list[dict]) -> None:
    try:
        _get_client().complete_multipart_upload(
            Bucket=_bucket(), Key=key, UploadId=upload_id,
            MultipartUpload={"Parts": [{"PartNumber": p["n"], "ETag": p["etag"]}
                                       for p in parties]})
    except Exception as e:  # boto / réseau
        raise MediaError(500, "complete_failed", str(e))


def abandonner_multipart(key: str, upload_id: str) -> bool:
    """Abandonne un dépôt multipart ; False si le stockage a refusé (un dépôt déjà clos ou
    purgé n'est pas un refus). Ce qui échoue ici est repris par la boucle `fichiers_echus`
    (`abandonner_depots_anciens`) ; la règle de cycle de vie du seau (7 jours) reste un
    dernier filet."""
    try:
        _get_client().abort_multipart_upload(Bucket=_bucket(), Key=key, UploadId=upload_id)
    except Exception as e:  # noqa: BLE001, SILENT — rendu à l'appelant ; la boucle réessaie
        return retrait_seau.code_d_erreur(e) == "NoSuchUpload"
    return True


def depots_multipart(prefix: str) -> list[dict]:
    """Les dépôts multipart ouverts sous `prefix`, toutes pages lues :
    `[{"key", "upload_id", "initiated"}]`."""
    client, depots = _get_client(), []
    params = {"Bucket": _bucket(), "Prefix": prefix}
    try:
        while True:
            page = client.list_multipart_uploads(**params)
            depots += [{"key": d["Key"], "upload_id": d["UploadId"],
                        "initiated": d["Initiated"]} for d in page.get("Uploads") or []]
            if not page.get("IsTruncated"):
                return depots
            params["KeyMarker"] = page.get("NextKeyMarker") or ""
            params["UploadIdMarker"] = page.get("NextUploadIdMarker") or ""
    except Exception as e:  # boto / réseau
        raise MediaError(500, "list_failed", str(e)) from None


def abandonner_depots_anciens(prefix: str, age_s: int, pas_avant) -> int:
    """Abandonne les dépôts multipart ouverts sous `prefix` depuis plus de `age_s`
    secondes, échus après `pas_avant` (leurs parties sont libérées) ; rend combien l'ont
    été, et journalise les refus. Le nettoyage ne dépend pas
    d'une règle de cycle de vie posée à la main sur le seau."""
    from datetime import datetime, timedelta, timezone
    age, maintenant = timedelta(seconds=age_s), datetime.now(timezone.utc)
    echus = [d for d in depots_multipart(prefix) if d["initiated"] + age < maintenant]
    vieux = [d for d in echus if d["initiated"] + age >= pas_avant]
    faits = sum(abandonner_multipart(d["key"], d["upload_id"]) for d in vieux)
    if faits < len(echus):
        logging.getLogger(__name__).warning(
            "stockage : %d dépôt(s) par parties non abandonné(s) (refus), %d ancien(s) non "
            "traité(s)", len(vieux) - faits, len(echus) - len(vieux))
    return faits


def lire_debut(key: str, n: int = 65536) -> bytes:
    """Les `n` premiers octets d'un objet (lecture par plage) : de quoi juger le type
    d'un fichier qu'on ne charge jamais en entier."""
    try:
        body = _get_client().get_object(Bucket=_bucket(), Key=key,
                                        Range=f"bytes=0-{n - 1}")["Body"]
        return body.read(n)
    except Exception as e:  # boto / réseau / clé absente
        if _absent(e):
            raise MediaError(404, "not_found", "objet absent") from None
        raise MediaError(500, "fetch_failed", str(e))


def taille_objet(key: str) -> int:
    try:
        return int(_get_client().head_object(Bucket=_bucket(), Key=key)
                   .get("ContentLength") or 0)
    except Exception as e:  # boto / réseau / clé absente
        if _absent(e):
            raise MediaError(404, "not_found", "objet absent") from None
        raise MediaError(500, "fetch_failed", str(e))


# Un GROS fichier de projet (dépôt par parties, `large_uploads`) n'est jamais relu en
# entier : n'y entrent que les MÉDIAS de `PROJECT_FILE_EXTENSIONS` — image, audio, vidéo,
# PDF —, dont le contrôle d'octets est une signature de format en tête du fichier. Le
# reste (texte, conteneurs, messages, archives, code) passe par le dépôt ordinaire, qui
# lit tout. Même table, même contrôle, même service : seule la liste des extensions est
# plus courte (garde de test : chacune est dans la table, servie en ligne, et aucune
# n'est refusée).
GROS_FICHIER_EXTENSIONS = frozenset({
    ".pdf",
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".heic", ".heif", ".avif",
    ".mp3", ".aac", ".wav", ".ogg", ".oga", ".opus", ".flac", ".m4a", ".weba",
    ".mp4", ".m4v", ".mov", ".webm",
})


def extension_de_gros_fichier(filename: str | None) -> str:
    """L'extension du nom RANGÉ (`extension_finale`) d'un gros fichier de projet, jugée
    à l'OUVERTURE du dépôt, avant le moindre octet : hors de `GROS_FICHIER_EXTENSIONS`
    (ou refusée par principe), `MediaError(415, "file_type")`. Le type déclaré n'entre
    pas dans la décision ; les octets la confirment à la clôture (`debut_atteste`)."""
    ext = extension_finale(filename)
    if ext in EXTENSIONS_REFUSEES or ext not in GROS_FICHIER_EXTENSIONS:
        raise MediaError(415, "file_type", (
            f"A large upload doesn't accept this file name's extension ({ext or 'none'}). "
            f"Accepted: {' '.join(sorted(GROS_FICHIER_EXTENSIONS))} (video, audio, images, "
            "PDF). Any other file goes through the regular upload. Nothing was opened."))
    return ext


def debut_atteste(ext: str, data: bytes) -> bool:
    """Le DÉBUT d'un gros fichier (`lire_debut`) passe-t-il le contrôle d'octets que la
    table lie à son extension ? (Une signature de format, lue en tête.)"""
    if ext not in GROS_FICHIER_EXTENSIONS:
        return False
    return PROJECT_FILE_EXTENSIONS[ext].octets(data)


def origines_de_depot() -> list[str]:
    """Les origines où un navigateur PUT les parties d'un gros fichier : celle du
    point d'accès S3 (adresse par chemin) et celle du seau (adresse par hôte virtuel) —
    ou, quand l'instance sert ses liens elle-même, la seule origine de ces liens."""
    from . import liens_fichiers
    if liens_fichiers.actif():
        return [liens_fichiers.origine()]
    from .config import require_env
    point = urlsplit(require_env("OTO_MCP_S3_ENDPOINT"))
    seau = urlsplit(public_base())
    return sorted({f"{point.scheme}://{point.netloc}", f"{seau.scheme}://{seau.netloc}"})
