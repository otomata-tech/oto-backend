"""Extraire le TEXTE d'un fichier déposé — pour qu'on le trouve par ce qu'il contient (#298).

Un fichier déposé dans un projet n'était trouvable que par son nom, son titre ou sa
description. Un PDF de trente pages était donc, du point de vue de la recherche, un
nom de fichier : mal nommé, introuvable — alors que tout le reste du contenu (pages,
tableaux, guides, procédures) est cherchable plein texte. Le fichier était le seul
angle mort, et c'est souvent lui qui porte la matière apportée par le client.

## Ce que ce module fait, et ce qu'il ne fait pas

**Il rend du texte, ou il dit pourquoi il n'en rend pas.** C'est tout. Il ne parle ni
à la base, ni à S3, ni au réseau : on lui donne des octets, il rend un `Extraction`.

**Un document (PDF, Word, Excel) ne se lit jamais dans le serveur** : ce module est la
porte, et la lecture se fait dans un processus séparé et jetable, borné en mémoire et en
durée (`lecture_fichiers/`, `docs/lecture-des-fichiers.md`). L'appel reste BLOQUANT : hors
de la boucle d'événements (le serveur est mono-loop, `docs/event-loop-perf.md`).

**Il n'y a PAS d'OCR.** Lire une image est un autre métier et un autre coût ; un fichier
image ressort `unsupported`, ce qui est une réponse honnête. Le jour où l'OCR se
décide, il s'ajoute ici sans rien changer au reste.

## Les statuts sont TERMINAUX, et c'est le point de conception

Un fichier chiffré n'est pas un échec transitoire : le retenter à chaque passage du
worker coûte pour toujours et ne réussira jamais. Chaque cas se nomme donc
(`unsupported`, `encrypted`, `empty`, `unreadable`, `failed`), et seuls `failed` —
l'imprévu — et `busy` — pas de place, rien n'a été lu — laissent la porte ouverte à une
reprise. Un statut nommé est aussi ce qui rend l'interface
honnête : « format non supporté » n'est pas « en cours ».

## Coût mesuré (banc du 13/08, 6 documents réels : decks, plaquette, supports)

**34 pages, 44 050 caractères, 0,78 s** — soit ~130 ms par document. Un document fait
~7 300 caractères, c'est-à-dire **quelques pages rédigées, pas cent** : le pronostic
« deux ordres de grandeur au-dessus d'une page » était faux d'un facteur dix. Indexer
ce volume coûte 3 ms par fichier déposé et 0,5 Mo pour 500 fichiers.

⚠️ Cet échantillon penche vers le PEU de texte (des slides portent ~1 200 caractères
par page, un rapport en prose 3 à 5 fois plus) : les chiffres sont un **plancher**. Le
processus séparé ajoute son démarrage à chaque lecture (`docs/lecture-des-fichiers.md`).
"""
from __future__ import annotations

import codecs
import logging
from dataclasses import dataclass
from typing import Optional

from .lecture_fichiers import places, processus

log = logging.getLogger(__name__)

# Bornes du texte retenu. La première protège la base d'un fichier pathologique (un
# export de log de 500 Mo n'a pas à devenir une ligne) ; la seconde évite d'écrire un
# statut « extrait » pour trois caractères de garde d'un PDF scanné, qui est en
# réalité un cas OCR déguisé.
MAX_TEXT_CHARS = 2_000_000
MIN_TEXT_CHARS = 16

# Statuts. `ok` mis à part, tous sont TERMINAUX sauf `failed` et `busy` (cf. `is_retryable`).
OK = "ok"
UNSUPPORTED = "unsupported"      # format qu'on ne sait pas lire (image, archive, binaire)
ENCRYPTED = "encrypted"          # protégé par mot de passe — ne réussira jamais seul
EMPTY = "empty"                  # lu, mais sans texte utile (scan sans OCR, doc vide)
TOO_LARGE = "too_large"          # décompresserait au-delà de la borne — refusé AVANT lecture
REJECTED_DTD = "rejected_dtd"    # XML à déclaration d'entités — refusé AVANT parsing
FAILED = "failed"                # imprévu (fichier tronqué, lib qui lève) — reprenable
UNSTORABLE = "unstorable"        # texte refusé par la base, à l'identique à chaque essai
UNREADABLE = "unreadable"        # sa lecture dépasse une borne : même résultat au prochain essai
BUSY = "busy"                    # pas de place pour le lire : RIEN n'a été lu, à redemander


@dataclass(frozen=True)
class Extraction:
    """Le résultat, qu'il ait abouti ou non.

    `status` vaut toujours quelque chose ; `text` n'est rempli que sur `ok`. `detail`
    porte de quoi comprendre sans rouvrir le fichier (le type d'erreur, jamais son
    contenu — un message de lib peut recracher des octets du document). Sur `ok`, un
    `detail` dit que le texte est TRONQUÉ (`tronque`)."""
    status: str
    text: str = ""
    pages: Optional[int] = None
    detail: str = ""

    @property
    def ok(self) -> bool:
        return self.status == OK

    @property
    def tronque(self) -> bool:
        return self.ok and bool(self.detail)


def is_retryable(status: str) -> bool:
    """Seuls l'imprévu et le manque de place se retentent. Un format non supporté ou un
    fichier chiffré ne changera pas d'avis au prochain passage du worker — les retenter,
    c'est payer une file qui ne se vide jamais."""
    return status in (FAILED, BUSY)


# On route sur l'EXTENSION et non sur le mime déclaré : le mime d'un upload vient du
# client, qui se trompe couramment (`application/octet-stream` sur un PDF parfaitement
# valide). Le mime sert de repli quand l'extension manque.
#
# Un texte brut se décode sur place, et seulement son début utile (`_TEXTE_LU`) : aucun
# format à interpréter, mais il s'étend en mémoire au décodage. Un DOCUMENT se lit dans
# le processus jetable (`lecture_fichiers`).
_TEXTES = frozenset({"txt", "md", "markdown", "csv", "json", "log", "rst"})
_DOCUMENTS = frozenset({"pdf", "docx", "xlsx"})
#: Les octets décodés d'un texte brut : un caractère UTF-8 en prend quatre au plus.
_TEXTE_LU = 4 * MAX_TEXT_CHARS
_TRONQUE = f"tronqué à {MAX_TEXT_CHARS} caractères"


def _texte_brut(data: bytes) -> Extraction:
    """`errors='replace'` plutôt que de lever : un octet douteux au milieu d'un fichier de
    10 000 lignes ne doit pas rendre les 9 999 autres introuvables. Un caractère que la
    coupe partage est laissé de côté."""
    coupe = len(data) > _TEXTE_LU
    lecteur = codecs.getincrementaldecoder("utf-8")("replace")
    texte = lecteur.decode(data[:_TEXTE_LU], final=not coupe)
    return Extraction(OK, texte, detail=_TRONQUE if coupe else "")


def _document(data: bytes, ext: str, compte: str) -> Extraction:
    """Le texte d'un document, lu par le processus jetable : une borne dépassée est un
    verdict DÉFINITIF (`unreadable`), pas de place à temps ne l'est pas (`busy`)."""
    try:
        return Extraction(**processus.lire("texte", data, compte=compte, extension=ext))
    except processus.LectureIllisible as e:
        return Extraction(UNREADABLE, detail=str(e))
    except places.LectureOccupee as e:
        return Extraction(BUSY, detail=str(e))
    except processus.LecteurEnEchec as e:
        return Extraction(FAILED, detail=str(e))


# ── Tableurs : UNE lecture, deux formes (oto#181) ─────────────────────────────
#
# Un `.xlsx` sert deux lecteurs : l'AGENT, qui le reçoit par Drive, par mail ou par
# Slack (`file_content.render_for_agent`), et l'INDEX de recherche des fichiers de
# projet (`extract`, appelé par le worker). Ils partagent tout ce qui LIT — gardes
# zip, ouverture en valeurs calculées, formatage d'une cellule, lignes vides de fin —
# et ne diffèrent que par la forme rendue : du CSV par feuille pour l'agent, une
# cellule par ligne pour l'index.

# Borne de lignes PAR FEUILLE rendue à l'agent : le défaut, puis le plafond de ce
# qu'il peut demander. Le défaut vise un aperçu lisible (quelques dizaines de milliers
# de caractères pour un export ordinaire) ; le plafond reste sous la borne de
# caractères de l'appelant, qui coupe de toute façon à la ligne.
DEFAULT_SHEET_ROWS = 200
MAX_SHEET_ROWS = 5_000
# Les noms de feuilles donnés au plus : au-delà, une feuille se demande par son index.
SHEET_NAMES_MAX = 200

SHEET_NOT_FOUND = "sheet_not_found"
INVALID_ARGUMENT = "invalid_argument"
NOT_A_SPREADSHEET = "not_a_spreadsheet"


class SpreadsheetError(ValueError):
    """Un tableur qu'on ne rend PAS, avec sa raison nommée — jamais un rendu vide.

    `status` reprend les statuts du module (`too_large`, `rejected_dtd`, `unreadable`,
    `busy`, `failed`) ou nomme un refus d'argument (`sheet_not_found`, `invalid_argument`,
    `not_a_spreadsheet`). Le message est destiné à l'agent : il dit quoi faire."""

    def __init__(self, status: str, detail: str):
        super().__init__(detail)
        self.status = status
        self.detail = detail


@dataclass(frozen=True)
class SheetRender:
    """L'en-tête d'une feuille rendue : ce que l'agent doit savoir pour juger s'il a
    TOUT vu (`truncated`) et comment demander la suite."""
    index: int
    name: str
    rows_total: int
    rows_rendered: int
    truncated: bool

    def header(self) -> str:
        import json
        return (f"# sheet={self.index} name={json.dumps(self.name, ensure_ascii=False)} "
                f"rows_total={self.rows_total} rows_rendered={self.rows_rendered} "
                f"truncated={str(self.truncated).lower()}")


@dataclass(frozen=True)
class SpreadsheetRender:
    text: str
    sheets: tuple            # les feuilles RENDUES (SheetRender)
    sheet_names: tuple       # les feuilles du classeur, par index (SHEET_NAMES_MAX au plus)
    sheet_count: int         # combien le classeur en a
    truncated: bool          # une feuille rendue incomplète, ou des feuilles omises


def render_xlsx_csv(data: bytes, *, compte: str, sheet=None, max_rows: int = DEFAULT_SHEET_ROWS,
                    max_chars: int = MAX_TEXT_CHARS) -> SpreadsheetRender:
    """Un `.xlsx` en CSV, une section par feuille — le rendu d'un tableur pour l'agent
    `compte` (sa forme et ses bornes : `lecture_fichiers.lecteurs.rendre_en_csv`).

    Lève `SpreadsheetError` (statut nommé) sur un fichier trop gros, refusé ou illisible,
    une feuille inconnue, une borne hors plage ou faute de place pour le lire — jamais
    un rendu vide."""
    if isinstance(max_rows, bool) or not isinstance(max_rows, int) \
            or not 1 <= max_rows <= MAX_SHEET_ROWS:
        raise SpreadsheetError(
            INVALID_ARGUMENT, f"max_rows doit être un entier entre 1 et {MAX_SHEET_ROWS} "
                              f"(reçu : {max_rows!r}).")
    try:
        lu = processus.lire("tableur", data, compte=compte, sheet=sheet, max_rows=max_rows,
                            max_chars=max_chars)
    except processus.LectureIllisible as e:
        raise SpreadsheetError(UNREADABLE, str(e)) from None
    except places.LectureOccupee as e:
        raise SpreadsheetError(BUSY, str(e)) from None
    except processus.LecteurEnEchec as e:
        raise SpreadsheetError(
            FAILED, f"tableur illisible ({e}) : relance une fois, puis ouvre le fichier "
                    "d'origine") from None
    if "refus" in lu:
        raise SpreadsheetError(*lu["refus"])
    r = lu["rendu"]
    return SpreadsheetRender(r["text"], tuple(SheetRender(**f) for f in r["sheets"]),
                             tuple(r["sheet_names"]), r["sheet_count"], r["truncated"])


def page_images(data: bytes, *, compte: str, max_pages: int,
                max_bytes: int) -> tuple[Optional[list], Optional[str]]:
    """Les images JPEG des pages d'un PDF scanné : `(octets, None)`, ou `(None, raison)`
    (`lecture_fichiers.images_de_page`). Lève `places.LectureOccupee` faute de place."""
    from base64 import b64decode
    try:
        lu = processus.lire("images", data, compte=compte, max_pages=max_pages,
                            max_octets=max_bytes)
    except (processus.LectureIllisible, processus.LecteurEnEchec) as e:
        return None, f"page images unreadable ({e})"
    if lu["images"] is None:
        return None, lu["raison"]
    return [b64decode(i) for i in lu["images"]], None


def supported_extensions() -> set:
    """Ce qu'on sait lire — dérivé du routage, jamais recopié : une liste en double
    finit par mentir (celle de la doc, celle du code, et la vraie)."""
    return set(_TEXTES | _DOCUMENTS)


_MIME_EXT = {"application/pdf": "pdf", "text/plain": "txt", "text/markdown": "md",
             "text/csv": "csv", "application/json": "json",
             "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": "xlsx"}


def _extension_of(filename: str, mime: str = "") -> str:
    """L'extension qui décide du lecteur — le mime n'est qu'un REPLI, et seulement
    quand l'extension MANQUE.

    ⚠️ La nuance a été trouvée en écrivant les tests du worker, et elle compte : le
    repli ne doit pas s'appliquer à une extension présente mais non supportée. Sinon
    un fichier nommé `.png`, déclaré `application/pdf` par un client qui se trompe (ou
    qui ment), part chez le lecteur PDF — alors que le principe posé est que
    l'extension fait autorité. Le mime vient du client ; il ne peut pas servir à
    contredire ce que le fichier dit de lui-même, seulement à combler un silence.
    """
    nom = filename or ""
    ext = nom.rsplit(".", 1)[-1].lower() if "." in nom else ""
    if ext:
        return ext                      # présente : elle décide, supportée ou non
    # Sans extension (un upload d'API, un `blob`), le mime est tout ce qu'on a.
    return _MIME_EXT.get((mime or "").split(";")[0].strip().lower(), "")


def is_spreadsheet(filename: str, mime: str = "") -> bool:
    """Ce fichier se rend-il comme un tableur (`render_xlsx_csv`) ? Même routage que
    l'extraction : l'extension fait autorité, le mime comble son absence."""
    return _extension_of(filename, mime) == "xlsx"


def is_pdf(filename: str, mime: str = "") -> bool:
    """Ce fichier se lit-il comme un PDF ? Même routage : l'extension fait autorité."""
    return _extension_of(filename, mime) == "pdf"


def extract(data: bytes, filename: str, mime: str = "", *, compte: str) -> Extraction:
    """Le texte d'un fichier, ou la raison nommée de son absence.

    `compte` : la personne pour qui on lit (son `sub`). Un document prend SA place
    (`lecture_fichiers/places.py`) ; un texte brut n'en prend pas.

    Ne lève JAMAIS : ce module est appelé par un worker de fond qui traite une file.
    Une exception qui remonte, c'est un fichier qui bloque la file ou un worker qui
    meurt — alors qu'un `failed` nommé laisse la file avancer et le cas visible.
    """
    if not data:
        return Extraction(EMPTY, detail="fichier vide")
    ext = _extension_of(filename, mime)
    if ext not in supported_extensions():
        return Extraction(UNSUPPORTED, detail=f"format « {ext or 'inconnu'} » non supporté")
    try:
        out = _document(data, ext, compte) if ext in _DOCUMENTS else _texte_brut(data)
    except Exception as e:                    # ceinture : un extracteur ne doit pas tuer la file
        log.warning("extraction %s a levé : %s", ext, type(e).__name__)
        return Extraction(FAILED, detail=type(e).__name__)
    if not out.ok:
        return out

    # Le caractère NUL est un ARTEFACT d'extraction (un PDF dont la police code un
    # glyphe à 0, un texte UTF-16 lu en UTF-8), jamais une donnée — et PostgreSQL le
    # refuse dans un `text` : sans cette purge, l'écriture levait à chaque tour du
    # worker et le fichier revenait en tête de file pour toujours (gels du 30/09/2026).
    text = out.text.replace("\x00", "").strip()
    if len(text) < MIN_TEXT_CHARS:
        # Le cas le plus courant ici est le PDF SCANNÉ : la lecture réussit et ne rend
        # rien, parce que le texte est une image. Le nommer `empty` (et non `ok` avec
        # un texte vide) est ce qui permet à l'interface de le dire, et à un futur
        # lot d'OCR de retrouver exactement la population concernée.
        return Extraction(EMPTY, pages=out.pages,
                          detail="aucun texte extractible (document scanné ?)")
    if len(text) > MAX_TEXT_CHARS:
        text = text[:MAX_TEXT_CHARS]
        return Extraction(OK, text, pages=out.pages,
                          detail=_TRONQUE)
    return Extraction(OK, text, pages=out.pages, detail=out.detail)
