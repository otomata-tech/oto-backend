"""The org's Slack setting, "mention only", and what the instance sets around it.

**Mention only** (`oto_org_settings domain=slack`, `slack_events.py`): outside a DM, the
app answers only a message that tags it (`@<app>`). Off: a reply in the thread of an
agent's message restarts that agent, and the same person's reply in a thread of the
in-app agent's carries on their conversation, without a mention.

**What applies to an org** (`mention_seule`), the first that says something:

1. the org's choice, `orgs.slack_mention_only_choice` — NULL until an admin sets it;
2. a FALSE in `orgs.slack_mention_only`, the column of before: applied as it always was;
3. the instance's default, `OTO_SLACK_MENTION_ONLY` — not set: mention only.

⚠️ A TRUE in `orgs.slack_mention_only` does not say whether an admin chose it or the
revision `20261119_1200_slack_mention_dflt` put it there: it is read as "no choice", so
it follows the instance's default. An admin who wants to stay in mention only whatever
the instance does sets it again: the choice is then written.

Setting the choice writes BOTH columns: the code of before reads only the old one, and a
return to it keeps what the org chose.

**Without a mention, per day** (`plafond_sans_mention`,
`OTO_SLACK_UNTAGGED_REPLIES_PER_DAY`): how many replies that do not tag the app may
restart ONE agent in 24 rolling hours.

Read by the event route BEFORE any credential (`slack_events.traiter`): the org is
known from the thread itself — the agent's noted message, or the in-app agent's
conversation —, never from the workspace's install.

Both columns are born in `CREATE TABLE orgs` (`db/schema/orgs.py`); an existing base gets
them from the revisions `20261109_2100_slack_mention_only` (its own frozen DDL, default
FALSE, then TRUE by `20261119_1200_slack_mention_dflt`) and
`20270101_2200_slack_mention_org`, or from the boot, in either order.

Not flattened into `db.*` — callers write `db.slack_reglage.<fn>`.

⚠️ Synchronous (psycopg): an async caller goes through `run_in_threadpool`.
"""
from __future__ import annotations

import os
from typing import Optional

from ._conn import _connect

COLONNE = "slack_mention_only"
DDL_COLONNE = (f"ALTER TABLE orgs ADD COLUMN IF NOT EXISTS {COLONNE} "
               "BOOLEAN NOT NULL DEFAULT FALSE")
#: The org's choice, or nothing (NULL).
COLONNE_CHOIX = "slack_mention_only_choice"
DDL_COLONNE_CHOIX = f"ALTER TABLE orgs ADD COLUMN IF NOT EXISTS {COLONNE_CHOIX} BOOLEAN"

ENV_MENTION_SEULE = "OTO_SLACK_MENTION_ONLY"
ENV_SANS_MENTION_PAR_JOUR = "OTO_SLACK_UNTAGGED_REPLIES_PER_DAY"
SANS_MENTION_PAR_JOUR_DEFAUT = 20

_OUI, _NON = frozenset({"1", "true", "yes", "on"}), frozenset({"0", "false", "no", "off"})


class ReglageInvalide(RuntimeError):
    """A Slack setting of the instance is unreadable: raised at boot, never guessed."""


def mention_seule_par_defaut() -> bool:
    """The instance's default for an org that chose nothing. Not set, or empty: True."""
    brut = (os.environ.get(ENV_MENTION_SEULE) or "").strip().lower()
    if not brut or brut in _OUI:
        return True
    if brut in _NON:
        return False
    raise ReglageInvalide(f"{ENV_MENTION_SEULE}={brut!r} unreadable: true or false.")


def plafond_sans_mention() -> int:
    """How many replies without a mention may restart one agent in 24 hours. 0: none."""
    brut = (os.environ.get(ENV_SANS_MENTION_PAR_JOUR) or "").strip()
    if not brut:
        return SANS_MENTION_PAR_JOUR_DEFAUT
    if not (brut.isascii() and brut.isdigit()):
        raise ReglageInvalide(
            f"{ENV_SANS_MENTION_PAR_JOUR}={brut!r} unreadable: an integer, at least 0.")
    return int(brut)


def verifier_configuration() -> None:
    """At boot (`server.main`): an unreadable setting refuses to start HERE."""
    mention_seule_par_defaut()
    plafond_sans_mention()


def mention_seule(org_id: int) -> Optional[bool]:
    """Does the org's Slack app answer, outside a DM, only a message that tags it? None
    when the org no longer exists — a message noted by an agent outlives its org until
    the purge (`slack_agent_posts`, no foreign key): nobody is left to answer."""
    with _connect() as conn:
        row = conn.execute(
            f"SELECT {COLONNE_CHOIX} AS choix, {COLONNE} AS avant FROM orgs WHERE id = %s",
            (int(org_id),)).fetchone()
    if row is None:
        return None
    if row["choix"] is not None:
        return bool(row["choix"])
    return bool(row["avant"]) and mention_seule_par_defaut()


def poser_mention_seule(org_id: int, valeur: bool) -> bool:
    """Writes the org's choice, in both columns. False if the org does not exist."""
    with _connect() as conn:
        row = conn.execute(
            f"UPDATE orgs SET {COLONNE_CHOIX} = %s, {COLONNE} = %s WHERE id = %s "
            "RETURNING id", (bool(valeur), bool(valeur), int(org_id))).fetchone()
    return row is not None
