"""Les applications de Custom API d'une org (`api_apps`) — le stockage seul, sans droit.

Une ligne = une application : l'outil qu'une org a configuré une fois (son adresse, son
mode d'authentification, sa définition), servie à toutes les clés qui lui sont LIÉES,
quel que soit leur palier. Qui peut lire ou écrire se juge au-dessus
(`connectors/api_apps.py`, `capabilities/connectors/api_apps.py`) ; ce module ne filtre
rien et ne touche jamais au coffre, sauf pour LISTER, sans déchiffrer, les clés liées
(`cles_liees`).
"""
from __future__ import annotations

import json
from typing import Any, Optional

from ._conn import _connect

CONNECTOR = "api"
#: La clé de `connector_credentials.meta` qui lie une clé à son application : son `id`.
META_KEY = "api_app"

_COLS = ("id, org_id, account, connection, definition, created_by, created_at, "
         "updated_by, updated_at, archived_at")


class NameTaken(ValueError):
    """Une application vivante porte déjà ce nom dans l'org."""


def get(app_id: int) -> Optional[dict[str, Any]]:
    """L'application, archivée comprise (une clé liée doit pouvoir nommer ce qui l'a
    retirée), ou None."""
    with _connect() as conn:
        row = conn.execute(f"SELECT {_COLS} FROM api_apps WHERE id = %s",
                           (int(app_id),)).fetchone()
    return dict(row) if row else None


def vivante(org_id: int, account: str) -> Optional[dict[str, Any]]:
    """L'application VIVANTE de ce nom dans l'org, ou None."""
    with _connect() as conn:
        row = conn.execute(
            f"SELECT {_COLS} FROM api_apps WHERE org_id = %s AND account = %s "
            "AND archived_at IS NULL", (int(org_id), account)).fetchone()
    return dict(row) if row else None


def lister(org_id: int) -> list[dict[str, Any]]:
    """Les applications vivantes de l'org, par nom."""
    with _connect() as conn:
        rows = conn.execute(
            f"SELECT {_COLS} FROM api_apps WHERE org_id = %s AND archived_at IS NULL "
            "ORDER BY account", (int(org_id),)).fetchall()
    return [dict(r) for r in rows]


def creer(org_id: int, account: str, connection: dict, definition: dict,
          by: Optional[str]) -> dict[str, Any]:
    """Crée l'application ; `NameTaken` si une application vivante porte ce nom."""
    from psycopg import errors
    from psycopg.types.json import Jsonb
    try:
        with _connect() as conn:
            row = conn.execute(
                "INSERT INTO api_apps (org_id, account, connection, definition, "
                f"created_by, updated_by) VALUES (%s, %s, %s, %s, %s, %s) RETURNING {_COLS}",
                (int(org_id), account, Jsonb(connection), Jsonb(definition), by, by),
            ).fetchone()
    except errors.UniqueViolation:
        raise NameTaken(account)
    return dict(row)


def modifier(app_id: int, *, connection: Optional[dict] = None,
             definition: Optional[dict] = None, by: Optional[str]) -> Optional[dict]:
    """Change une application vivante : `connection` donnée la REMPLACE entière (elle
    arrive validée et complétée — un champ que le nouveau mode écarte doit partir),
    `definition` pose ses seules CLÉS (les autres restent). None si l'application
    n'existe pas ou est archivée."""
    from psycopg.types.json import Jsonb
    with _connect() as conn:
        row = conn.execute(
            "UPDATE api_apps SET connection = COALESCE(%s::jsonb, connection), "
            "definition = definition || %s::jsonb, updated_by = %s, updated_at = NOW() "
            f"WHERE id = %s AND archived_at IS NULL RETURNING {_COLS}",
            (Jsonb(connection) if connection is not None else None,
             Jsonb(definition or {}), by, int(app_id)),
        ).fetchone()
    return dict(row) if row else None


def archiver(app_id: int, by: Optional[str]) -> bool:
    """Retire l'application (archivée, jamais supprimée). True si elle était vivante."""
    with _connect() as conn:
        return conn.execute(
            "UPDATE api_apps SET archived_at = NOW(), updated_by = %s, updated_at = NOW() "
            "WHERE id = %s AND archived_at IS NULL", (by, int(app_id))).rowcount > 0


def cles_liees(app_id: int) -> list[dict[str, Any]]:
    """Les clés du coffre liées à cette application — propriétaire, compte, pose —,
    SANS déchiffrer. Une ligne par clé ; l'ordre : org, équipes, membres.
    ⚠️ Filtre sur `meta`, que rien n'indexe : un balayage des lignes `api` du coffre.
    Réservé aux gestes d'admin (la page d'une application, son retrait, un changement
    d'adresse) — jamais au chemin d'un appel ni d'une liste de membre (`cles_de`)."""
    with _connect() as conn:
        rows = conn.execute(
            "SELECT entity_type, entity_id, account, set_at, set_by "
            "FROM connector_credentials WHERE connector = %s "
            "AND meta ->> %s = %s ORDER BY "
            "CASE entity_type WHEN 'org' THEN 0 WHEN 'group' THEN 1 ELSE 2 END, entity_id",
            (CONNECTOR, META_KEY, str(int(app_id)))).fetchall()
    return [dict(r) for r in rows]


def marquer_cles_liees(app_id: int, raison: str) -> int:
    """Marque REFUSÉE (`meta.health_ko`, même forme que `connectors/health.record_health`)
    chaque clé liée à cette application, en une écriture ; rend leur nombre. Pour un
    changement de destination de l'application : ses clés ne partent plus
    (`api_app_key_stale`), et leurs titulaires doivent le voir. Une repose de la clé
    réécrit `meta`, donc lève la marque. Même balayage de `meta` que `cles_liees` :
    réservé aux gestes d'admin."""
    marque = {"health_ko": True, "health_reason": raison, "health_verdict": None,
              "health_source": None}
    with _connect() as conn:
        return conn.execute(
            "UPDATE connector_credentials SET meta = meta || %s::jsonb "
            "WHERE connector = %s AND meta ->> %s = %s",
            (json.dumps(marque), CONNECTOR, META_KEY, str(int(app_id)))).rowcount or 0


def ligne(entity_type: str, entity_id: str, account: str) -> Optional[dict[str, Any]]:
    """La clé `api` de ce compte chez ce propriétaire, sans déchiffrer : `{"app_id": id
    de l'application à laquelle elle est liée, ou None}` — ou None si la ligne n'existe
    pas. Ce qui distingue une pose NEUVE (aucune ligne) de la repose d'une carte non
    liée (ligne sans `meta.api_app`)."""
    with _connect() as conn:
        row = conn.execute(
            "SELECT meta ->> %s AS app FROM connector_credentials WHERE entity_type = %s "
            "AND entity_id = %s AND connector = %s AND account = %s",
            (META_KEY, entity_type, str(entity_id), CONNECTOR, account)).fetchone()
    if row is None:
        return None
    try:
        return {"app_id": int(row["app"]) if row["app"] is not None else None}
    except (TypeError, ValueError):
        return {"app_id": None}


def lien(entity_type: str, entity_id: str, account: str) -> Optional[int]:
    """L'`id` de l'application à laquelle cette clé du coffre est liée, ou None — lu
    dans `meta`, sans déchiffrer."""
    return (ligne(entity_type, entity_id, account) or {}).get("app_id")


def cles_de(lignes: list[tuple[str, str]]) -> list[dict[str, Any]]:
    """Pour ces propriétaires du coffre (`(entity_type, entity_id)`), TOUTES leurs clés
    `api`, liées ou non : `{entity_type, entity_id, account, app_id, health_ko,
    health_reason, health_verdict}` (`app_id` None = une carte non liée — elle sert à la
    place d'une application du même nom, et la liste doit le dire ; `health_*` = sa
    marque de santé, en texte, sans déchiffrer). Une requête, par le préfixe de la clé
    primaire du coffre (`entity_type, entity_id, connector`), jamais par un balayage de
    `meta`."""
    if not lignes:
        return []
    with _connect() as conn:
        rows = conn.execute(
            "SELECT entity_type, entity_id, account, (meta ->> %s)::bigint AS app_id, "
            "meta ->> 'health_ko' AS health_ko, meta ->> 'health_reason' AS health_reason, "
            "meta ->> 'health_verdict' AS health_verdict "
            "FROM connector_credentials c "
            "JOIN unnest(%s::text[], %s::text[]) AS p(et, eid) "
            "  ON c.entity_type = p.et AND c.entity_id = p.eid "
            "WHERE c.connector = %s",
            (META_KEY, [t for t, _ in lignes], [str(i) for _, i in lignes],
             CONNECTOR)).fetchall()
    return [dict(r) for r in rows]
