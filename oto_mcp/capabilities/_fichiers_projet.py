"""Les fichiers d'un projet tels que les deux faces les servent : signés, et par page.

Partagé par `project_files` (MCP, `oto_project_files`) et `media_and_files` (REST,
`/api/me/projects/{project_id}/files`). Ce module ne déclare AUCUNE capacité : l'importer
ne change pas l'ordre du registre.
"""
from __future__ import annotations

from typing import Optional

from .. import db, media_store

LIMITE_DEFAUT = 50
LIMITE_MAX = 200


def fichier_signe(row: dict) -> dict:
    """La ligne servie : `s3_key` retirée, remplacée par une `download_url` signée et
    temporaire (`null` quand le stockage n'a pas pu signer — la ligne reste servie)."""
    key = row.pop("s3_key", None)
    try:
        row["download_url"] = (media_store.presign_fichier_projet(
            key, row.get("mime"), row.get("filename")) if key else None)
    except media_store.MediaError:
        row["download_url"] = None
    return row


def page_signee(project_id: int, *, name_contains: Optional[str], limit: Optional[int],
                offset: int) -> dict:
    """Une page de fichiers, filtrée et coupée EN BASE ; seules ses lignes sont signées.
    `next_offset` = où reprendre, `null` quand la page atteint la fin du jeu filtré."""
    rows, total = db.page_project_files(project_id, name_contains=name_contains or None,
                                        limit=limit, offset=offset)
    fin = offset + len(rows)
    return {"files": [fichier_signe(r) for r in rows], "total": total,
            "next_offset": fin if fin < total else None}
