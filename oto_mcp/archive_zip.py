"""Ouvrir une archive ZIP reçue pour en lire les NOMS, avec un sommaire borné.

`zipfile` lit et garde tout le sommaire d'une archive dès son ouverture. La taille en est
annoncée à la fin du fichier : au-delà de `SOMMAIRE_MAX`, l'archive n'est pas ouverte. Un
document bureautique ordinaire annonce quelques Ko."""
from __future__ import annotations

import io
import zipfile

SOMMAIRE_MAX = 2 * 1024 * 1024


class SommaireTropLong(ValueError):
    """Le sommaire annoncé dépasse la borne : l'archive n'a pas été ouverte."""


class _Source(io.BytesIO):
    """Les octets de l'archive, qui refusent une lecture d'un seul tenant au-delà de la
    borne : `zipfile` demande le sommaire ainsi, à la taille annoncée. La borne suit donc
    ce qu'il a compris du fichier, sans relire sa structure ici."""

    def __init__(self, data: bytes) -> None:
        super().__init__(data)
        self._fin = len(data)

    def read(self, taille: int | None = -1, /) -> bytes:
        if taille is None or taille < 0:
            taille = max(self._fin - self.tell(), 0)
        if taille > SOMMAIRE_MAX:
            raise SommaireTropLong(f"sommaire de {taille} octets (borne {SOMMAIRE_MAX})")
        return super().read(taille)


def ouvrir(data: bytes) -> zipfile.ZipFile:
    """L'archive ouverte. Lève `SommaireTropLong` (un `ValueError`), ou ce que lève
    `zipfile` sur un fichier qui n'en est pas une."""
    return zipfile.ZipFile(_Source(data))


def sommaire_trop_long(data: bytes) -> bool:
    try:
        ouvrir(data).close()
    except SommaireTropLong:
        return True
    # noqa: SILENT — une autre erreur d'ouverture n'est pas la question posée ici
    except Exception:  # noqa: BLE001
        return False
    return False
