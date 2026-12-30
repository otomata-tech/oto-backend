"""File d'envoi d'email différé (scheduled_emails).

Extrait de l'ex-monolithe `db.py` (barreau final). Fonctions de domaine — la
plomberie est dans `_conn`. Ré-exporté par `db/__init__`.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import secrets
from datetime import date, datetime, timezone
from typing import Any, Iterator, Optional

import psycopg

logger = logging.getLogger(__name__)

from . import conservation_emails
from ._conn import _connect


_SCHED_MAX_ATTEMPTS = 3


def enqueue_scheduled_email(*, org_id: Optional[int], created_by: Optional[str],
                            to_email: str, subject: str, body_html: str,
                            from_email: Optional[str], from_name: Optional[str],
                            reply_to: Optional[str], transport: str,
                            scheduled_at: datetime,
                            cc: Optional[list[str]] = None) -> int:
    """Met un email en file pour envoi différé (HTML déjà rendu, autz déjà vérifiée).
    `scheduled_at` doit être un datetime aware (UTC). Retourne l'id."""
    with _connect() as conn:
        row = conn.execute(
            """INSERT INTO scheduled_emails
                 (org_id, created_by, to_email, subject, body_html, from_email,
                  from_name, reply_to, transport, scheduled_at, cc)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
               RETURNING id""",
            (org_id, created_by, to_email, subject, body_html, from_email,
             from_name, reply_to, transport, scheduled_at, cc or None),
        ).fetchone()
        return int(row["id"])


def claim_due_scheduled_emails(limit: int = 50) -> list[dict]:
    """Réclame atomiquement les emails dus (pending & scheduled_at <= now), en
    incrémentant `attempts` (claim). `FOR UPDATE SKIP LOCKED` = sûr même si deux
    boucles tournaient. Retourne les lignes à envoyer."""
    with _connect() as conn:
        rows = conn.execute(
            """UPDATE scheduled_emails SET attempts = attempts + 1
               WHERE id IN (
                   SELECT id FROM scheduled_emails
                   WHERE status = 'pending' AND scheduled_at <= NOW()
                   ORDER BY scheduled_at ASC
                   FOR UPDATE SKIP LOCKED
                   LIMIT %s)
               RETURNING id, org_id, to_email, subject, body_html, from_email,
                         from_name, reply_to, transport, attempts, cc""",
            (max(1, int(limit)),),
        ).fetchall()
        return [dict(r) for r in rows]


def mark_scheduled_sent(email_id: int) -> None:
    with _connect() as conn:
        conn.execute(
            "UPDATE scheduled_emails SET status = 'sent', sent_at = NOW(), "
            f"error = {conservation_emails.erreur_de_fin('NULL')} WHERE id = %s", (email_id,),
        )


def mark_scheduled_failed(email_id: int, error: str) -> None:
    """Échec d'une tentative : repasse en `pending` pour réessayer au prochain tick
    tant que `attempts < _SCHED_MAX_ATTEMPTS` ; sinon fige en `failed`."""
    with _connect() as conn:
        conn.execute(
            f"""UPDATE scheduled_emails
               SET status = CASE WHEN attempts >= %(max)s THEN 'failed' ELSE 'pending' END,
                   error = CASE WHEN attempts >= %(max)s
                                THEN {conservation_emails.erreur_de_fin('%(error)s::text')}
                                ELSE %(error)s::text END
               WHERE id = %(id)s""",
            {"max": _SCHED_MAX_ATTEMPTS, "error": error[:500], "id": email_id},
        )


def list_scheduled_emails(org_id: int, status: str = "pending", limit: int = 100) -> list[dict]:
    """Emails programmés d'une org (par statut ; 'all' = tous). Sans le HTML. Passé sa durée
    de conservation, un email fini n'a plus ni destinataire ni objet (`conservation_emails`)."""
    where = "org_id = %s"
    params: list = [org_id]
    if status and status != "all":
        where += " AND status = %s"
        params.append(status)
    params.append(max(1, int(limit)))
    with _connect() as conn:
        rows = conn.execute(
            f"""SELECT id, to_email, cc, subject, from_email, from_name, transport, status,
                       scheduled_at, attempts, sent_at,
                       {conservation_emails.ERREUR_SERVIE} AS error, created_at, created_by
                FROM scheduled_emails WHERE {where}
                ORDER BY scheduled_at ASC LIMIT %s""",
            tuple(params),
        ).fetchall()
        return [dict(r) for r in rows]


def cancel_scheduled_email(org_id: int, email_id: int) -> bool:
    """Annule un email encore `pending` de l'org. False si introuvable / déjà parti."""
    with _connect() as conn:
        cur = conn.execute(
            "UPDATE scheduled_emails SET status = 'cancelled', "
            f"error = {conservation_emails.erreur_de_fin('error')} "
            "WHERE id = %s AND org_id = %s AND status = 'pending'",
            (email_id, org_id),
        )
        return (cur.rowcount or 0) > 0


def destinataires_communs_du_jour(*, org_id: Optional[int], sub: str) -> int:
    """Destinataires (`to` + `cc`) envoyés ou programmés AUJOURD'HUI (UTC) sur le
    transport commun, sous l'org de l'appel — ou, hors org, par la personne.

    Lu dans le journal des appels : chaque `email_send` passé sur ce transport y pose
    `quantity` = ses destinataires et `key_mode = 'platform'` (`tools/email.py`,
    `_metrer_commun`). Index `idx_tool_calls_org_tool_ok` (révision 0032) ; aucune
    table de compteur à tenir."""
    portee, valeur = (("c.org_id = %s", int(org_id)) if org_id is not None
                      else ("c.org_id IS NULL AND c.sub = %s", sub))
    with _connect() as conn:
        row = conn.execute(
            f"""
            SELECT COALESCE(SUM(COALESCE(c.quantity, 1)), 0) AS n
            FROM tool_calls c
            WHERE {portee}
              AND c.tool = 'email_send' AND c.kind = 'mcp' AND c.ok
              AND c.key_mode = 'platform'
              AND c.created_at >= date_trunc('day', NOW() AT TIME ZONE 'UTC') AT TIME ZONE 'UTC'
            """,
            (valeur,),
        ).fetchone()
        return int(row["n"])
