#!/usr/bin/env python3
"""Fait passer les orgs EXISTANTES à « répondre sans taguer l'app Slack », sauf celles qui
ont choisi le contraire (`orgs.slack_mention_only`, `oto_mcp/db/slack_reglage.py`).

La révision `20261230_1200_slack_mention_off` ne change que le défaut des orgs neuves. Ce
geste-ci est joué À LA MAIN, seulement sur l'installation qui le demande, APRÈS la bascule
à l'écran (un admin doit pouvoir revenir en arrière). **À blanc par défaut**, et des
NOMBRES seulement : aucun nom, aucun id d'org.

    ./.venv/bin/python -m scripts.slack_sans_tag                     # rapport à blanc
    ./.venv/bin/python -m scripts.slack_sans_tag --appliquer --abonnements-verifies

⚠️ `--abonnements-verifies` : l'app Slack publiée est abonnée à `message.channels`,
`message.groups` et `message.mpim`. Sans eux, une org passée ici ne relance plus rien dans
un fil d'agent, réponse TAGUÉE comprise (`slack_events.traiter` attend l'événement
`message`).

**Ce que la base sait d'un choix.** La colonne ne dit pas qui l'a posée : TRUE choisi et
TRUE posé en masse par `20261119_1200_slack_mention_dflt` sont la même valeur. La seule
trace est le journal des appels (`tool_calls`), qui garde les écritures du réglage — MCP
(`oto_org_settings`, l'org dans `args`) et REST (`PUT …/slack-settings`, l'org de
l'en-tête `X-Oto-Org`, sans la valeur) — le temps de sa rétention (30 jours par défaut).
D'où, parmi les orgs à TRUE :

- `orgs_choisies` — une écriture au journal, et TRUE aujourd'hui : c'est un choix. Jamais
  touchées, quelle que soit l'option ;
- `orgs_gardees` — nommées par `--garder` : jamais touchées ;
- `orgs_sans_choix` — nées après le début du journal en ligne, sans écriture : le défaut.
  Ce sont les seules que `--appliquer` change ;
- `orgs_incertaines` — plus vieilles que le journal en ligne : un choix d'avant n'y serait
  plus. LAISSÉES, sauf `--inclure-incertaines`, qui assume d'écraser un tel choix. Avant,
  chercher ces écritures dans les archives du journal et passer leurs orgs à `--garder`.

`ecritures_sans_org` compte les écritures REST sans en-tête d'org : on sait qu'UNE org a
choisi, pas laquelle. Une seule suffit à rendre incertaines toutes les orgs sans trace.
Limites : une ligne que le journal a perdue (il s'écrit au mieux), ou un en-tête qui
nomme une autre org que le chemin, ne se voient pas ici.

Une org à FALSE n'est jamais touchée. Idempotent. Requêtes bornées (`statement_timeout`
15 s, `lock_timeout` 5 s) : une base trop chargée fait échouer le script.
"""
from __future__ import annotations

import argparse
import sys
from typing import Optional

from oto_mcp.db._conn import _connect_autocommit
from oto_mcp.db.slack_reglage import COLONNE

_BORNES = ("SET statement_timeout = '15s'", "SET lock_timeout = '5s'")

OUTIL_MCP = "oto_org_settings"
OUTIL_REST = "PUT /api/orgs/:id/slack-settings"

# Une issue inconnue (coupée en vol, délai, 5xx) a pu écrire : elle compte comme un choix.
# Un refus (4xx, erreur de l'outil) n'a rien écrit.
# Les ouvertures et clôtures de runs survivent à la rétention : elles ne disent pas
# jusqu'où remonte le journal.
_CLASSEMENT = f"""
WITH ecritures AS (
    SELECT args->>'org_id' AS org FROM tool_calls
     WHERE tool = %(mcp)s AND kind = 'mcp'
       AND args->>'domain' = 'slack' AND args->>'op' = 'set'
       AND (ok OR error_kind IN ('cancelled', 'tool_timeout'))
    UNION ALL
    SELECT NULLIF(org_id, 0)::text FROM tool_calls
     WHERE tool = %(rest)s AND kind = 'rest'
       AND (ok OR error IS NULL OR error NOT LIKE 'HTTP 4%%')
), journal AS (
    SELECT (SELECT created_at FROM tool_calls WHERE tool NOT IN ('run_start', 'run_finish')
             ORDER BY created_at LIMIT 1) AS debut,
           (SELECT count(*) FROM ecritures WHERE org IS NULL) AS sans_org
)
SELECT o.id,
       CASE WHEN o.id::text IN (SELECT org FROM ecritures WHERE org IS NOT NULL)
                 THEN 'orgs_choisies'
            WHEN o.id = ANY(%(garder)s::bigint[]) THEN 'orgs_gardees'
            WHEN j.debut IS NOT NULL AND o.created_at > j.debut AND j.sans_org = 0
                 THEN 'orgs_sans_choix'
            ELSE 'orgs_incertaines' END AS classe,
       j.debut, j.sans_org
  FROM journal j LEFT JOIN orgs o ON o.{COLONNE}
"""

CLASSES = ("orgs_choisies", "orgs_gardees", "orgs_sans_choix", "orgs_incertaines")


def _borner(conn) -> None:
    for s in _BORNES:
        conn.execute(s)


def classer(conn, garder: list[int]) -> tuple[dict[str, list[int]], Optional[object], int]:
    """Les orgs à TRUE par classe, le début du journal en ligne, les écritures sans org."""
    lignes = conn.execute(_CLASSEMENT, {"mcp": OUTIL_MCP, "rest": OUTIL_REST,
                                        "garder": garder}).fetchall()
    classes: dict[str, list[int]] = {c: [] for c in CLASSES}
    for r in lignes:
        if r["id"] is not None:
            classes[r["classe"]].append(int(r["id"]))
    return classes, lignes[0]["debut"], int(lignes[0]["sans_org"])


def _ids(v: str) -> list[int]:
    return [int(x) for x in v.split(",") if x.strip()]


def main(argv: Optional[list[str]] = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--appliquer", action="store_true", help="écrire (sinon : à blanc)")
    p.add_argument("--abonnements-verifies", action="store_true",
                   help="l'app Slack publiée est abonnée à message.channels, message.groups "
                        "et message.mpim ; exigé par --appliquer")
    p.add_argument("--inclure-incertaines", action="store_true",
                   help="changer aussi les orgs plus vieilles que le journal en ligne")
    p.add_argument("--garder", type=_ids, default=[], metavar="ID,ID",
                   help="orgs à ne jamais changer (un choix connu par ailleurs)")
    a = p.parse_args(argv)
    if a.appliquer and not a.abonnements_verifies:
        p.error("--appliquer exige --abonnements-verifies (message.channels, "
                "message.groups, message.mpim sur l'app Slack publiée)")

    with _connect_autocommit() as conn:
        _borner(conn)
        if not a.appliquer:
            conn.execute("SET default_transaction_read_only = on")
        classes, debut, sans_org = classer(conn, a.garder)
        print(f"journal_en_ligne_depuis: {debut or 'vide'}")
        print(f"ecritures_sans_org: {sans_org}")
        for c in CLASSES:
            print(f"{c}: {len(classes[c])}")
        a_changer = classes["orgs_sans_choix"] + (
            classes["orgs_incertaines"] if a.inclure_incertaines else [])
        if not a.appliquer:
            print(f"orgs_a_changer: {len(a_changer)}\n\nÀ blanc : rien écrit.")
            return 0
        n = conn.execute(f"UPDATE orgs SET {COLONNE} = FALSE "
                         f"WHERE id = ANY(%s::bigint[]) AND {COLONNE}", (a_changer,)).rowcount
    print(f"orgs_changees: {n}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
