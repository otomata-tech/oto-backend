"""Les écrivains de service d'un tableau (table `datastore_service_writers`).

Un service machine (`auth/service_identity`) n'a ni compte ni org : il n'écrit un
tableau que si une personne qui le GOUVERNE le lui a ouvert, pour un rôle de service
nommé. Ce module ne juge rien — la garde vit dans la capacité
(`capabilities/datastore/ecrivains_de_service.py`) ; il lit et écrit les lignes.

NON aplati dans `db/__init__` : `poser`/`retirer`/`lister` sont trop communs pour la
surface plate. Les appelants écrivent `db.ecrivains_de_service.<fn>`.
"""
from __future__ import annotations

from typing import Optional

from ._conn import _connect


_VUE = ("w.ns_id, w.role, w.granted_by, w.granted_at, w.expires_at, "
        "(w.expires_at IS NOT NULL AND w.expires_at <= now()) AS expired")


def poser(ns_id: int, org_id: int, role: str, granted_by: str, *,
          ttl_days: Optional[int] = None, clear_expiry: bool = False) -> dict:
    """Ouvre le tableau au rôle, sous l'org qui le possède. Idempotent : une ouverture
    VIVANTE posée par cette org garde sa date et son auteur d'origine, et son échéance sauf
    si `ttl_days` (jours à compter de maintenant) ou `clear_expiry` la change ; une
    ouverture échue, ou laissée par une org précédente, est remplacée entière."""
    with _connect() as conn:
        conn.execute(
            "INSERT INTO datastore_service_writers AS w "
            "(ns_id, org_id, role, granted_by, expires_at) "
            "VALUES (%(ns)s, %(org)s, %(role)s, %(par)s, "
            "        now() + make_interval(days => %(ttl)s::int)) "
            "ON CONFLICT (ns_id, role) DO UPDATE SET "
            "org_id = EXCLUDED.org_id, granted_by = EXCLUDED.granted_by, granted_at = now(), "
            "expires_at = EXCLUDED.expires_at "
            "WHERE w.org_id <> EXCLUDED.org_id OR w.expires_at <= now()",
            (p := {"ns": int(ns_id), "org": int(org_id), "role": role, "par": granted_by,
                   "ttl": ttl_days}))
        if ttl_days is not None or clear_expiry:
            conn.execute(
                "UPDATE datastore_service_writers SET "
                "expires_at = now() + make_interval(days => %(ttl)s::int) "
                "WHERE ns_id = %(ns)s AND role = %(role)s", p)
        return conn.execute(f"SELECT {_VUE} FROM datastore_service_writers w "
                            "WHERE w.ns_id = %(ns)s AND w.role = %(role)s", p).fetchone()


def retirer(ns_id: int, role: str) -> bool:
    """Ferme le tableau au rôle ; False s'il ne lui était pas ouvert."""
    with _connect() as conn:
        cur = conn.execute(
            "DELETE FROM datastore_service_writers WHERE ns_id = %s AND role = %s",
            (int(ns_id), role))
        return cur.rowcount > 0


#: L'ouverture ne vaut que sous l'org qui l'a faite, tant que le tableau est à elle.
_DE_L_ORG = ("FROM datastore_service_writers w JOIN user_datastores d ON d.id = w.ns_id "
            "AND d.owner_type = 'org' AND d.owner_id = w.org_id::text WHERE w.ns_id = %s ")


def lister(ns_id: int) -> list[dict]:
    """Les ouvertures du tableau, du plus ancien au plus récent ; une ouverture échue y
    reste, marquée `expired` : qui relit voit pourquoi le service n'écrit plus."""
    with _connect() as conn:
        return list(conn.execute(
            f"SELECT {_VUE} {_DE_L_ORG}"
            "ORDER BY w.granted_at, w.role", (int(ns_id),)).fetchall())


def ouvert(ns_id: int, org_id: int, role: str) -> bool:
    """Le tableau est-il ouvert à ce rôle PAR cette org, qui le possède toujours, et
    l'ouverture n'est pas échue ? Ce que lit l'écriture du service."""
    with _connect() as conn:
        return conn.execute(
            f"SELECT 1 {_DE_L_ORG}AND w.org_id = %s AND w.role = %s "
            "AND (w.expires_at IS NULL OR w.expires_at > now())",
            (int(ns_id), int(org_id), role)).fetchone() is not None
