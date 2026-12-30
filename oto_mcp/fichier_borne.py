"""Lire un fichier chez un fournisseur sous une limite de taille.

Les clients de la bibliothèque prennent `max_bytes=` : la taille annoncée est jugée d'abord,
et la lecture s'arrête à la limite quand elle ne l'est pas (`FileTooLarge`). `sous_plafond`
est le seul endroit qui traduit cette erreur pour l'agent : la taille, la limite, et quoi
faire à la place. `juger` rend le même refus pour un contenu déjà reçu.

Les limites des outils sont ici, une par usage. Une `source` (`file_source.py`) suit celle de
l'outil qui la demande ; les autres viennent de la bibliothèque ou du fournisseur nommé
dans leur module (Outlook : `tools/_microsoft_graph.py`).

`FichierTropGros` est une `ValueError`, que chaque appelant rend comme ses autres refus :
`FileSourceError` pour une `source` (`file_source.py`), une erreur d'outil ailleurs."""
from __future__ import annotations

from typing import Callable, Optional, TypeVar

T = TypeVar("T")

_MO = 1024 * 1024

#: Un message Gmail pèse au plus 150 Mo (`maxSize` de `users.messages.insert` et `import`),
#: ses pièces en base64 (4 octets pour 3) : aucune pièce que Gmail sert ainsi n'est refusée.
#: Gmail répond aussi en base64 : la réponse est tenue en même temps que le fichier décodé.
GMAIL_PIECE_MAX = 150 * _MO * 3 // 4
#: Drive garde des fichiers bien plus gros (5 To) : au-delà, le refus donne le lien.
DRIVE_FICHIER_MAX = 100 * _MO
SHAREPOINT_FICHIER_MAX = 50 * _MO
#: Le document converti, dont la source est déjà jugée par `SHAREPOINT_FICHIER_MAX`.
SHAREPOINT_PDF_MAX = 100 * _MO
#: Microsoft limite une image collée à 4 Mo quand elle est envoyée par son API.
TEAMS_IMAGE_MAX = 25 * _MO
#: La limite de la transcription, qui lit ensuite l'enregistrement.
THREECX_ENREGISTREMENT_MAX = 100 * _MO
#: Lu seulement quand Grain n'annonce pas la taille, que l'outil rend sans le fichier.
GRAIN_ENREGISTREMENT_MAX = 256 * _MO
#: Zoho Sign : 40 Mo par enveloppe à l'envoi. Yousign : 50 Mo par document.
ZOHOSIGN_DOCUMENT_MAX = 100 * _MO
YOUSIGN_DOCUMENT_MAX = 100 * _MO
#: PayFit et Silae ne publient pas de limite connue ici.
PAYFIT_DOCUMENT_MAX = 100 * _MO
SILAE_DOCUMENT_MAX = 100 * _MO
#: Les documents réunis dans un ZIP d'Inqom, chacun déjà limité par la bibliothèque.
INQOM_ZIP_MAX = 200 * _MO
#: Du texte, jugé à la lecture, puis une fois en UTF-8, où il peut peser plus.
ZEENDOC_TEXTE_MAX = 10 * _MO
#: L'audio qu'ElevenLabs génère : parole, musique et bruitage ; parole avec minutage ; les
#: aperçus d'une voix, ensemble. `tools/elevenlabs.py` estime la parole avant de l'appeler.
ELEVENLABS_AUDIO_MAX = 128 * _MO
ELEVENLABS_MINUTAGE_MAX = 64 * _MO
ELEVENLABS_APERCUS_MAX = 16 * _MO


class FichierTropGros(ValueError):
    """Un fichier au-delà de la limite de qui le lit. Son message est pour l'agent."""


def sous_plafond(lire: Callable[[], T], *, nom: Optional[str] = None,
                 lien: Optional[str] = None,
                 sinon: str = "Take a smaller file.") -> T:
    """`lire()`, un appel qui passe `max_bytes=` à la bibliothèque. Au-delà, lève
    `FichierTropGros`.

    `nom` et `lien` : ce que l'appelant sait du fichier, sinon ce que l'erreur en porte.
    `sinon` : quoi faire quand aucun lien n'ouvre le fichier."""
    from oto.tools.common.bounded_read import FileTooLarge
    try:
        return lire()
    except FileTooLarge as e:
        raise _refus(nom or e.name, e.size, e.max_bytes, lien or e.link, sinon) from None


def juger(taille: int, limite: int, *, nom: str, sinon: str) -> None:
    """Le refus de `sous_plafond`, pour un contenu déjà reçu."""
    if taille > limite:
        raise _refus(nom, taille, limite, None, sinon)


def _refus(nom: str, taille: Optional[int], limite: int, lien: Optional[str],
           sinon: str) -> FichierTropGros:
    pese = f"weighs {poids(taille)}, over" if taille is not None else "goes beyond"
    suite = f"Open it where it is: {lien}" if lien else sinon
    return FichierTropGros(
        f"« {nom} » {pese} the {poids(limite)} read here: not read. {suite}")


def poids(octets: int) -> str:
    return f"{octets / _MO:.1f} MB ({octets} bytes)"
