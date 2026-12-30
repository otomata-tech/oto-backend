"""Le fil d'un run hébergé — append-only, borné, effaçable (chantier runner R1).

Trois règles portées par ce module, parce qu'elles sont plus sûres ici qu'en prose :

1. **`seq` est attribué PAR LA BASE, atomiquement** (MAX+1 dans l'INSERT). Deux
   écrivains concurrents ne produisent jamais deux tours au même rang — le second
   heurte l'UNIQUE et réessaie sur le rang suivant. Le worker n'invente jamais un
   rang, il reçoit celui qu'il a obtenu.
2. **La purge est une fonction de CE module** (`prune_run_messages`), appelée par
   `oto-mcp maintenance retention` (timer quotidien) et non plus au boot — elle avait
   la forme d'un cron et n'avait rien à faire dans la fenêtre du healthcheck (ADR
   0065 lot 0). Le fil est l'état d'exécution, pas la vérité du run : l'effacer
   n'ampute rien (ADR 0064-D3) — c'est le journal qui porte l'audit.
3. **Personne d'autre n'écrit dans cette table.** Le fil ne se corrige pas, ne se
   réordonne pas : append, lecture, purge. Un tour faux se raconte dans le tour
   suivant, comme dans une vraie conversation.
"""
from __future__ import annotations

import json
from typing import Optional

from ._conn import _connect

# Deux écrivains sur le même run est un cas RARE (le worker, plus un « continuer »
# du dashboard) : trois essais absorbent la course sans masquer un vrai problème.
_SEQ_RETRIES = 3


def append_run_message(run_id: str, role: str, content: dict,
                       provider_raw: Optional[dict] = None) -> dict:
    """Appose un tour au fil et rend `{seq, created_at}` — le rang fait foi."""
    payload = json.dumps(content, ensure_ascii=False)
    raw = json.dumps(provider_raw, ensure_ascii=False) if provider_raw is not None else None
    last = None
    for _ in range(_SEQ_RETRIES):
        try:
            with _connect() as conn:
                row = conn.execute(
                    """
                    INSERT INTO run_messages (run_id, seq, role, content, provider_raw)
                    SELECT %s, COALESCE(MAX(seq), 0) + 1, %s, %s::jsonb, %s::jsonb
                    FROM run_messages WHERE run_id = %s
                    RETURNING seq, created_at
                    """,
                    (run_id, role, payload, raw, run_id),
                ).fetchone()
                return {"seq": row["seq"], "created_at": row["created_at"]}
        except Exception as e:  # noqa: BLE001 — unique_violation = course sur seq
            last = e
            if "run_messages_run_id_seq_key" not in str(e):
                raise
    raise RuntimeError(f"append_run_message: rang toujours pris après "
                       f"{_SEQ_RETRIES} essais ({last})")


def get_run_messages(run_id: str, after_seq: int = 0, limit: int = 200,
                     include_raw: bool = False) -> list[dict]:
    """Les tours d'un run, dans l'ordre. `after_seq` pagine (reprise de lecture) ;
    `include_raw` joint le segment provider — réservé par la CAPACITÉ au
    propriétaire du run (le brut porte les blocs de thinking)."""
    cols = "seq, role, content, created_at" + (", provider_raw" if include_raw else "")
    with _connect() as conn:
        rows = conn.execute(
            f"SELECT {cols} FROM run_messages WHERE run_id = %s AND seq > %s "
            f"ORDER BY seq LIMIT %s",
            (run_id, after_seq, max(1, min(int(limit), 500))),
        ).fetchall()
    return [dict(r) for r in rows]


def derniers_bruts(run_id: str, role: str, limit: int = 20) -> list:
    """Les segments provider des `limit` derniers tours `role` d'un run, du plus récent au
    plus ancien — pour retrouver l'appel auquel répond un résultat d'outil."""
    with _connect() as conn:
        rows = conn.execute(
            "SELECT provider_raw FROM run_messages WHERE run_id = %s AND role = %s "
            "AND provider_raw IS NOT NULL ORDER BY seq DESC LIMIT %s",
            (run_id, role, max(1, int(limit))),
        ).fetchall()
    return [r["provider_raw"] for r in rows]


def get_run_head(run_id: str) -> Optional[dict]:
    """`{sub, org_id, started_at}` du run — la base de l'autz du fil (le fil hérite
    des droits de SON run, aucun modèle de droits nouveau).

    ⚠️ **`started_at` n'a plus de consommateur** depuis le retrait du cran qui posait
    la valeur d'une colonne depuis une source observée (#607, retiré le 07/09/2026) :
    c'était son seul lecteur. La colonne reste sélectionnée — elle ne coûte rien sur
    une ligne qu'on lit déjà, et la rendre ne demande aucune requête de plus — mais
    **rien ne s'appuie dessus aujourd'hui**. Le dire plutôt que de la retirer : un
    champ servi sans lecteur se remarque, un champ retiré se redemande.

    Ajouté ICI plutôt que par une seconde lecture : les deux appelants lisent la même
    ligne immuable, et deux requêtes sur la même clé finissent par diverger sur ce
    qu'elles considèrent comme « le run »."""
    with _connect() as conn:
        row = conn.execute(
            "SELECT sub, org_id, started_at FROM runs WHERE run_id = %s", (run_id,)
        ).fetchone()
    return dict(row) if row else None


#: `est_le_sien` sans organisation à comparer : seul le compte se juge.
TOUTE_ORG = object()


def est_le_sien(head: dict, sub: Optional[str], org_id: object = TOUTE_ORG) -> bool:
    """Le run `head` (`get_run_head`) est-il celui de ce compte et, si elle est donnée,
    de cette organisation ? LA règle de propriété d'un run, celle de `db.finish_run`
    (`IS NOT DISTINCT FROM`) : sans compte (stdio local), les runs sans compte sont les
    siens. Un run absent de l'index n'est tranché que par l'appelant."""
    return head.get("sub") == sub and (org_id is TOUTE_ORG
                                       or head.get("org_id") == org_id)


def run_connu(run_id: str) -> bool:
    """Ce `run_id` désigne-t-il un run ? L'index (`runs`), le FAIT d'ouverture au journal
    (`tool_calls.tool = 'run_start'`), OU une ligne qu'il TIENT (`claimed_run`).

    L'index est posé best-effort par `run_start` MCP (`tools/guide_run._persist_open`) :
    un run ouvert dont l'index a raté reste un run, et c'est le fait qui le dit (« le run
    est ses faits, pas sa ligne d'index »). La face REST pose les deux
    (`capabilities/run_thread._ouvrir`). Le BAIL aussi est un fait : `data_claim_next`
    exige un `_run_id`, pas un run ouvert, et `run_finish` est le chemin de libération
    de ce qu'il tient (#317, #613) — refuser sa clôture laisserait la ligne réservée
    jusqu'à l'échéance. Trois prédicats indexés (clé de `runs`, `idx_tool_calls_run`,
    `idx_datastore_rows_claimed_run`)."""
    with _connect() as conn:
        row = conn.execute(
            "SELECT 1 FROM runs WHERE run_id = %s "
            "UNION ALL "
            "SELECT 1 FROM tool_calls WHERE run_id = %s AND tool = 'run_start' "
            "UNION ALL "
            "SELECT 1 FROM datastore_rows WHERE claimed_run = %s "
            "LIMIT 1",
            (run_id, run_id, run_id),
        ).fetchone()
    return row is not None


def prune_run_messages(keep_days: int = 30) -> int:
    """Purge les tours plus vieux que `keep_days`. Le run et son journal restent
    entiers — un run hébergé dont le fil est purgé se reprend par le journal,
    comme n'importe quel run (ADR 0064-D3).

    Jouée par `oto-mcp maintenance retention` (timer), plus au boot (ADR 0065)."""
    with _connect() as conn:
        cur = conn.execute(
            "DELETE FROM run_messages WHERE created_at < NOW() - make_interval(days => %s)",
            (int(keep_days),),
        )
        return cur.rowcount or 0


def count_prunable_run_messages(keep_days: int = 30) -> int:
    """Ce que `prune_run_messages` effacerait — la moitié « à blanc » de la commande."""
    with _connect() as conn:
        row = conn.execute(
            "SELECT count(*) AS n FROM run_messages "
            "WHERE created_at < NOW() - make_interval(days => %s)",
            (int(keep_days),),
        ).fetchone()
        return int(row["n"]) if row else 0
