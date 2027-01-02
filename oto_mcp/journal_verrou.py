"""Le verrou consultatif de l'archivage du journal d'appels, et ce qui doit s'en écarter.

L'archivage (`deploy/archive_tool_calls.py`), l'effacement d'une org et la purge d'un tenant
le tiennent, exclusif, le temps de leur passage. Une réécriture de lignes de `tool_calls` déjà
posées le prend PARTAGÉ : l'archivage prouve ses lignes par leur `id`, donc une ligne réécrite
entre son export et sa suppression partirait au froid avec son ancien contenu.

⚠️ L'écriture ordinaire du journal (`db.usage.insert_tool_call`) ne le prend JAMAIS : elle
n'ajoute que des lignes, que l'archivage laisse en base s'il ne les a pas exportées, et un
appel servi n'attend pas un travail de fond.
"""
from __future__ import annotations

CLE = 0x07C11  # arbitraire, stable : la même pour toute version qui tourne sur la base


class ArchivageEnCours(RuntimeError):
    """Le verrou de l'archivage est tenu : la réécriture n'a rien écrit, la rejouer après."""


def ecarter_l_archivage(conn) -> None:
    """Prend le verrou, partagé, jusqu'à la fin de la TRANSACTION de `conn`, ou lève
    `ArchivageEnCours`. Refuser plutôt qu'attendre : un passage peut durer des heures, et une
    transaction qui l'attendrait garderait ses verrous de ligne."""
    if not conn.execute("SELECT pg_try_advisory_xact_lock_shared(%s) AS ok",
                        (CLE,)).fetchone()["ok"]:
        raise ArchivageEnCours(
            "l'archivage du journal, un effacement d'org ou une purge de tenant tient le "
            "verrou des archives : lignes du journal non réécrites, rejouer une fois fini")
