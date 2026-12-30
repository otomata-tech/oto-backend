"""File des travaux de transcription (ADR 0074) — voir `db/schema/transcription.py`
pour la forme de la table et pourquoi la ligne naît à la demande.

⚠️ Noms PRÉFIXÉS `transcription_job` (pas `create_job`/`get_job`/`claim_next_job` nus) :
`db/__init__.py` aplatit TOUS les modules dans le même namespace `db.*`, et
`runner_jobs.py` porte déjà `get_job`/`claim_next_job` avec une forme différente
(scopés `org_id`) — un nom nu écraserait silencieusement l'un des deux à l'import
(#674, trouvé par `tests/test_runner_jobs.py` rougissant sur un `TypeError` sans
rapport apparent avec ce fichier).
"""
from __future__ import annotations

import json
from datetime import datetime
from typing import Optional

from ._conn import _connect
from .. import contenus_reduits
from .conservation_transcriptions import CONSERVATION, ENTIERE, resultat_d_un_echec

# Posée par la révision `0026_transcription_tours` et par le démarrage (même DDL).
COLONNE_TRANSCRIPT = "transcript"
DDL_COLONNE_TRANSCRIPT = (f"ALTER TABLE transcription_jobs ADD COLUMN IF NOT EXISTS "
                          f"{COLONNE_TRANSCRIPT} JSONB")
# Le mode de la clé résolue au dépôt (`user|group|org|tenant|platform`, celui de
# `tool_calls.key_mode`) : le worker journalise la durée facturée hors de tout contexte
# d'appel, il ne peut plus le résoudre. NULL sur les travaux d'avant la colonne.
# Posée par la révision `0059_transcription_key_mode` et par le démarrage (même DDL).
COLONNE_KEY_MODE = "key_mode"
DDL_COLONNE_KEY_MODE = (f"ALTER TABLE transcription_jobs ADD COLUMN IF NOT EXISTS "
                        f"{COLONNE_KEY_MODE} TEXT")
# La clé chiffrée ne sert qu'au worker, le temps d'UN appel : un travail fini (`done`,
# `failed`) n'en a plus l'usage, et on ne garde pas la clé d'un client dont on n'a plus
# besoin. Elle est vidée dans la même écriture que le statut final, d'où une colonne
# nullable. Posée par la révision `20261221_2330_transcr_cle_videe` et par le démarrage
# (même DDL).
COLONNE_CLE = "api_key_enc"
DDL_CLE_NULLABLE = f"ALTER TABLE transcription_jobs ALTER COLUMN {COLONNE_CLE} DROP NOT NULL"
#: Les statuts FINIS : aucun tour ne reprend un tel travail (pas de reprise
#: automatique, #674) ; une nouvelle demande crée un nouveau travail, avec sa clé.
STATUTS_FINIS = ("done", "failed")


def create_transcription_job(*, project_id: int, sub: str, audio_key: str,
                             filename: str, mime: Optional[str], language: Optional[str],
                             vocabulary: Optional[str], api_key_enc: str,
                             key_mode: Optional[str]) -> int:
    """Crée le travail `pending` et rend son id. Posée dans le contexte de
    l'appel MCP (seul endroit où le fichier source et le credential résolvent) ;
    le worker n'a plus besoin de ce contexte ensuite."""
    with _connect() as conn:
        row = conn.execute(
            "INSERT INTO transcription_jobs "
            "  (project_id, sub, audio_key, filename, mime, language, vocabulary, api_key_enc, "
            "   key_mode) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id",
            (project_id, sub, audio_key, filename, mime, language, vocabulary, api_key_enc,
             key_mode),
        ).fetchone()
        return int(row["id"])


def get_transcription_job(job_id: int) -> Optional[dict]:
    with _connect() as conn:
        row = conn.execute(
            "SELECT id, project_id, sub, status, filename, page_id, result, transcript, error, "
            "       created_at, updated_at "
            "FROM transcription_jobs WHERE id = %s", (job_id,),
        ).fetchone()
        return dict(row) if row else None


def claim_next_transcription_job() -> Optional[dict]:
    """Réclame ATOMIQUEMENT le plus ancien travail `pending` (`FOR UPDATE SKIP
    LOCKED`, même patron que `runner_jobs`) et le passe `running`. `None` si la
    file est vide — jamais deux tours qui réclament la même ligne."""
    with _connect() as conn:
        row = conn.execute(
            """
            WITH pris AS (
                SELECT id FROM transcription_jobs
                 WHERE status = 'pending'
                 ORDER BY created_at
                   FOR UPDATE SKIP LOCKED
                 LIMIT 1
            )
            UPDATE transcription_jobs j
               SET status = 'running', attempts = attempts + 1, updated_at = NOW()
              FROM pris WHERE j.id = pris.id
            RETURNING j.id, j.project_id, j.sub, j.audio_key, j.filename, j.mime,
                      j.language, j.vocabulary, j.api_key_enc, j.key_mode,
                      (SELECT CASE WHEN p.owner_type = 'org' THEN p.owner_id::bigint END
                         FROM projects p WHERE p.id = j.project_id) AS org_id
            """,
        ).fetchone()
        return dict(row) if row else None


def mark_transcription_job_done(job_id: int, *, page_id: int, result: dict,
                                transcript: list[dict]) -> None:
    """Le travail aboutit : son résultat, sa clé et son vocabulaire vidés dans la même
    écriture (le vocabulaire reste sur un travail qui garde tout, `ENTIERE`). `result` dit où est le texte (`conservation_transcriptions.CONSERVATION`)."""
    if CONSERVATION not in result:
        raise ValueError(f"travail de transcription #{job_id} : `{CONSERVATION}` absent du "
                         "résultat")
    with _connect() as conn:
        conn.execute(
            "UPDATE transcription_jobs SET status = 'done', page_id = %s, "
            "  result = %s::jsonb, transcript = %s::jsonb, api_key_enc = NULL, "
            "  vocabulary = CASE WHEN %s THEN vocabulary END, updated_at = NOW() "
            "WHERE id = %s",
            (page_id, json.dumps(result), json.dumps(transcript),
             result[CONSERVATION] == ENTIERE, job_id),
        )


def mark_transcription_job_failed(job_id: int, *, error: str) -> None:
    """Le travail échoue, définitivement (aucune reprise) : sa clé et son vocabulaire sont
    vidés dans la même écriture que le statut (le vocabulaire, si l'installation réduit les
    contenus gardés)."""
    with _connect() as conn:
        conn.execute(
            "UPDATE transcription_jobs SET status = 'failed', error = %s, "
            "  api_key_enc = NULL, vocabulary = CASE WHEN %s THEN vocabulary END, "
            "  result = %s::jsonb, updated_at = NOW() WHERE id = %s",
            (error, not contenus_reduits.actif(), resultat_d_un_echec(), job_id),
        )


#: Un travail `running` depuis plus longtemps que le délai du client Mistral (300 s)
#: plus la marge de l'écriture de la page n'a plus de tour qui le porte : son
#: processus a été arrêté en cours d'appel (bascule bleu/vert, redémarrage).
RUNNING_ORPHELIN_S = 420


def fail_orphaned_transcription_jobs() -> list[dict]:
    """Clôt `failed` les travaux restés `running` sans tour vivant (processus arrêté
    en plein appel). Sans ça, l'agent qui relit le statut attend un travail que plus
    personne ne porte, sans fin. Pas de reprise automatique — l'appel est payant
    (#674) : le refus dit de redemander. Rend `{id, audio_key}` des travaux clos : leur
    audio n'a plus de tour pour le purger, c'est à l'appelant de le faire."""
    with _connect() as conn:
        rows = conn.execute(
            "UPDATE transcription_jobs SET status = 'failed', api_key_enc = NULL, "
            "  vocabulary = CASE WHEN %s THEN vocabulary END, result = %s::jsonb, "
            "  error = 'Interrompu : le serveur a redémarré pendant l''appel à Mistral. "
            "Rien n''a été écrit — relance transcription_create.', updated_at = NOW() "
            "WHERE status = 'running' "
            "  AND updated_at < NOW() - make_interval(secs => %s) RETURNING id, audio_key",
            (not contenus_reduits.actif(), resultat_d_un_echec(), RUNNING_ORPHELIN_S),
        ).fetchall()
        return [dict(r) for r in rows]


#: Lignes vidées par écriture de la purge du stock : des transactions courtes, qui ne
#: tiennent pas la table pendant qu'un tour du worker y écrit.
LOT_PURGE_CLES = 500


def compter_cles_des_travaux_finis() -> dict[str, int]:
    """Par statut fini, le nombre de travaux qui portent encore une clé (les travaux finis
    avant que la fin ne la vide). Des comptes, jamais une valeur."""
    with _connect() as conn:
        rows = conn.execute(
            "SELECT status, count(*) AS n FROM transcription_jobs "
            " WHERE status = ANY(%s) AND api_key_enc IS NOT NULL GROUP BY status",
            (list(STATUTS_FINIS),),
        ).fetchall()
    compte = {s: 0 for s in STATUTS_FINIS}
    compte.update({r["status"]: int(r["n"]) for r in rows})
    return compte


def vider_cles_des_travaux_finis(lot: Optional[int] = None) -> dict[str, int]:
    """Vide la clé d'AU PLUS `lot` (défaut `LOT_PURGE_CLES`) travaux finis qui la portent
    encore, en une écriture ; rend le nombre vidé par statut (zéro partout : il n'y a
    plus rien à vider).

    Ne touche jamais un travail `pending` ou `running` : le statut est relu sous le
    verrou de la ligne (`FOR UPDATE`), et une ligne qu'une autre écriture tient est
    laissée de côté (`SKIP LOCKED`, comptée dans `reste`). `updated_at` ne bouge pas :
    il date la fin du travail, que la file lit pour mesurer son débit."""
    with _connect() as conn:
        rows = conn.execute(
            """
            WITH lot AS (
                SELECT id FROM transcription_jobs
                 WHERE status = ANY(%s) AND api_key_enc IS NOT NULL
                 ORDER BY id
                 LIMIT %s
                   FOR UPDATE SKIP LOCKED
            )
            UPDATE transcription_jobs j SET api_key_enc = NULL
              FROM lot WHERE j.id = lot.id
            RETURNING j.status
            """,
            (list(STATUTS_FINIS), int(lot or LOT_PURGE_CLES)),
        ).fetchall()
    vide = {s: 0 for s in STATUTS_FINIS}
    for r in rows:
        vide[r["status"]] += 1
    return vide


#: Combien de fins récentes servent à mesurer le débit de la file.
_FINS_MESUREES = 20


def transcription_queue(job_id: int) -> dict:
    """Où en est un travail `pending` dans la file : `ahead` = travaux `pending` plus
    anciens (la file est servie dans l'ordre de dépôt, toutes orgs confondues), et
    `finishes` = les dernières fins (`done`/`failed`) de la dernière heure, en secondes
    Unix, plus récente d'abord — le débit RÉEL de la file, concurrence du worker comprise.
    Des nombres, pas des dates : la fabrique de lignes (`_str_dict_row`) rend toute date
    en texte, et une soustraction de deux textes a cassé `transcription_status` en prod.

    `ahead` lit l'index partiel des `pending` ; les fins se lisent à rebours de la
    clé primaire (borné, jamais un parcours de la table)."""
    with _connect() as conn:
        ahead = conn.execute(
            "SELECT count(*) AS n FROM transcription_jobs t "
            " WHERE t.status = 'pending' "
            "   AND t.created_at < (SELECT created_at FROM transcription_jobs WHERE id = %s)",
            (job_id,),
        ).fetchone()["n"]
        fins = conn.execute(
            "SELECT EXTRACT(EPOCH FROM r.updated_at)::float8 AS fin FROM ("
            "  SELECT status, updated_at FROM transcription_jobs ORDER BY id DESC LIMIT 200"
            ") r WHERE r.status IN ('done', 'failed') "
            "   AND r.updated_at > NOW() - interval '1 hour' "
            " ORDER BY r.updated_at DESC LIMIT %s",
            (_FINS_MESUREES,),
        ).fetchall()
    return {"ahead": int(ahead), "finishes": [r["fin"] for r in fins]}
