"""Les travaux différés lancés — table `travaux_lances` (DDL :
`schema/usage.py::TRAVAUX_LANCES`).

Un travail différé (un run, un lot d'enrichissement, un parcours de site) a un identifiant
chez son fournisseur. La table dit quelle org l'a lancé (`oto_mcp/travaux_lances.py` ;
ici, le stockage seul).

NON aplati dans `db.__init__` (`noter` et `lire` y sont trop communs) — on écrit
`db.travaux_lances.<fn>`.

⚠️ Synchrone (psycopg) : un appelant async passe par `run_in_threadpool`.
"""
from __future__ import annotations

from typing import Optional

from ._conn import _connect


def noter(genre: str, travail_id: str, *, org_id: Optional[int],
          sub: Optional[str]) -> None:
    """Le travail a été lancé. Une seconde écriture du même travail garde la première."""
    with _connect() as conn:
        conn.execute(
            "INSERT INTO travaux_lances (genre, travail_id, org_id, sub) "
            "VALUES (%s, %s, %s, %s) ON CONFLICT (genre, travail_id) DO NOTHING",
            (genre, travail_id, org_id, sub))


def lire(genre: str, travail_id: str) -> Optional[dict]:
    """Qui a lancé ce travail (`org_id`, `sub`), ou None s'il n'est pas noté."""
    with _connect() as conn:
        row = conn.execute(
            "SELECT org_id, sub FROM travaux_lances WHERE genre = %s AND travail_id = %s",
            (genre, travail_id)).fetchone()
    return dict(row) if row else None
