"""The models an org has turned off for its agents — column `orgs.disabled_models`.

**One switch per model** (`oto_org_settings domain=models`, REST `/api/orgs/{id}/models`):
an org admin turns a model of the catalogue (`runner_models.MODELES`) off or back on.
Empty by default: the state of every org before the switch existed, so nothing changes
until an admin turns one off. Off, the model is marked `allowed: false, disabled: true`
in the catalogue (the picker hides it, it is never the default), an agent cannot be set
on it (`_modele.exige_modele_permis` → `model_disabled`), an agent already on it no
longer runs — no fallback to another model: its occurrences are refused and named
(`refused_model_disabled`), a manual run is refused (`model_disabled`), a campaign stops
(`stop_reason = model_disabled`) — and a job already queued on it is stopped at the
claim with the reason written (`runner_jobs._avec_cle`).

The column is born in `CREATE TABLE orgs` (`db/schema/orgs.py`); an existing base gets
it from the revision `20261115_2100_disabled_models` or from the boot, same DDL
(`DDL_COLONNE`), in either order.

**Claude on members' accounts only** — column `orgs.claude_plans_only`, FALSE by default
(22/12/2026). True, every paid Claude model (`runner_models.FAMILLE_CLAUDE_PAYANT`) is off,
those added to the catalogue later included, exactly as if an admin had turned each one
off. `disabled_models` is not touched: setting it back to False gives every switch its
position back. The family is judged at read time, no id is ever stored.

Two readings, never to be mixed up: `eteints` = what an admin turned off one by one (what
the settings show); `est_eteint` / `ids_eteints` = what is off in the end (what every guard
reads).

**Claude Opus 5.6 on the org's OWN Anthropic key** — its provider keeps the exchanges
longer than for the models before it (`AVERTISSEMENT`). Such an org never gets it by
itself: until one of its admins has turned it on (`orgs.chosen_models`), it is off like a
switched-off model, and whatever would have gone to it on its own (the in-app agent's
stronger model, a subscription's fallback) goes to the model before (`sans_choix`). An org
on the platform's key, or on a shared one, is not concerned.

Not flattened into `db.*` — callers write `db.modeles_eteints.<fn>`.
"""
from __future__ import annotations

from typing import Optional

from .. import runner_models
from ._conn import _connect

COLONNE = "disabled_models"
DDL_COLONNE = (f"ALTER TABLE orgs ADD COLUMN IF NOT EXISTS {COLONNE} "
               "TEXT[] NOT NULL DEFAULT '{}'")

# The ids a REVISION turned off by itself (never an admin): what its downgrade may turn
# back on, and nothing else. Any admin toggle of a model takes it out (`poser`): the choice
# is then theirs. Model ids only.
COLONNE_AJOUTS = "disabled_models_added"
DDL_AJOUTS = (f"ALTER TABLE orgs ADD COLUMN IF NOT EXISTS {COLONNE_AJOUTS} "
              "TEXT[] NOT NULL DEFAULT '{}'")

COLONNE_COMPTES_SEULS = "claude_plans_only"
DDL_COMPTES_SEULS = (f"ALTER TABLE orgs ADD COLUMN IF NOT EXISTS {COLONNE_COMPTES_SEULS} "
                     "BOOLEAN NOT NULL DEFAULT FALSE")

# The model an org on its own key only gets by an admin's explicit choice, what takes its
# place until then, and the ordinary model when the former is not served either.
A_CHOISIR = "claude-opus-5-6"
D_AVANT = "claude-opus-5-5"
ORDINAIRE = "claude-sonnet-5-6"
#: Shown to the admin where the choice is made.
AVERTISSEMENT = ("Avec Claude Opus 5.6, Anthropic conserve les échanges 30 jours, sauf "
                 "accord particulier avec lui.")
COLONNE_CHOISIS = "chosen_models"
DDL_CHOISIS = (f"ALTER TABLE orgs ADD COLUMN IF NOT EXISTS {COLONNE_CHOISIS} "
               "TEXT[] NOT NULL DEFAULT '{}'")


def cle_propre(org_id: int) -> bool:
    """Has the org deposited its own Anthropic key — the one its agents run on
    (`runner_jobs._cle_de_modele`)? Presence only, never decrypted."""
    from .. import credentials_store   # it imports `db`, which imports this module
    return credentials_store.has_credential("org", str(int(org_id)), "anthropic",
                                            account="")


def a_choisir(org_id: Optional[int]) -> bool:
    """Is `A_CHOISIR` waiting for an admin's choice in this org?"""
    if not org_id:
        return False
    with _connect() as conn:
        row = conn.execute(f"SELECT {COLONNE_CHOISIS} AS c FROM orgs WHERE id = %s",
                           (int(org_id),)).fetchone()
    return row is not None and A_CHOISIR not in (row["c"] or []) and cle_propre(org_id)


def sans_choix(org_id: Optional[int], model: Optional[str]) -> Optional[str]:
    """`model`, unless the org has not chosen it: then the model before it, or the
    ordinary one when that one is no longer served (out of the catalogue, or turned
    off by an admin)."""
    if model != A_CHOISIR or not a_choisir(org_id):
        return model
    if runner_models.famille(D_AVANT) and D_AVANT not in (eteints(int(org_id)) or []):
        return D_AVANT
    return ORDINAIRE


def lire(org_id: int) -> Optional[dict]:
    """Both settings in one read: `disabled` (sorted ids) and `claude_plans_only`. None
    when the org does not exist."""
    with _connect() as conn:
        row = conn.execute(
            f"SELECT {COLONNE} AS v, {COLONNE_COMPTES_SEULS} AS seuls FROM orgs "
            "WHERE id = %s", (int(org_id),)).fetchone()
    return None if row is None else {"disabled": sorted(row["v"] or []),
                                     "claude_plans_only": bool(row["seuls"])}


def eteints(org_id: int) -> Optional[list[str]]:
    """The ids of the models an admin turned off one by one, sorted. None when the org
    does not exist. A guard reads `est_eteint`, never this."""
    reglage = lire(org_id)
    return None if reglage is None else reglage["disabled"]


def ids_eteints(org_id: int) -> set[str]:
    """The ids of every catalogue model that is off in the end: one by one, or because
    Claude runs on members' accounts only. An unknown org: none."""
    reglage = lire(org_id)
    if reglage is None:
        return set()
    return (set(reglage["disabled"])
            | (set(runner_models.claude_payants()) if reglage["claude_plans_only"]
               else set())
            | ({A_CHOISIR} if a_choisir(org_id) else set()))


def est_eteint(org_id: Optional[int], model: Optional[str]) -> bool:
    """Is this model off for the org, whatever the reason? An unknown org or no model:
    False."""
    if not org_id or not model:
        return False
    return model in ids_eteints(int(org_id))


def poser(org_id: int, model: str, allume: bool) -> bool:
    """Turns one model on (removed from the list) or off (added, once). False if the org
    does not exist. Idempotent both ways. The admin's word also leaves `COLONNE_AJOUTS`.

    Turning `A_CHOISIR` on in an org on its own key records the choice (they were shown
    `AVERTISSEMENT`); turning it off takes it back."""
    choix = None
    if model == A_CHOISIR and (not allume or cle_propre(org_id)):
        sans = f"array_remove({COLONNE_CHOISIS}, '{A_CHOISIR}')"
        choix = f"array_append({sans}, '{A_CHOISIR}')" if allume else sans
    a_soi = f"{COLONNE_AJOUTS} = array_remove({COLONNE_AJOUTS}, %s)"
    sql = (f"UPDATE orgs SET {COLONNE} = array_remove({COLONNE}, %s), {a_soi} WHERE id = %s "
           "RETURNING id" if allume else
           f"UPDATE orgs SET {COLONNE} = CASE WHEN %s = ANY({COLONNE}) THEN {COLONNE} "
           f"ELSE array_append({COLONNE}, %s) END, {a_soi} WHERE id = %s RETURNING id")
    params = ((model, model, int(org_id)) if allume
              else (model, model, model, int(org_id)))
    with _connect() as conn:
        row = conn.execute(sql, params).fetchone()
        if row is not None and choix is not None:
            conn.execute(f"UPDATE orgs SET {COLONNE_CHOISIS} = {choix} WHERE id = %s",
                         (int(org_id),))
    return row is not None


def poser_comptes_seuls(org_id: int, actif: bool) -> bool:
    """Runs Claude on members' accounts only, or not. `disabled_models` is left alone.
    False if the org does not exist."""
    with _connect() as conn:
        row = conn.execute(f"UPDATE orgs SET {COLONNE_COMPTES_SEULS} = %s WHERE id = %s "
                           "RETURNING id", (bool(actif), int(org_id))).fetchone()
    return row is not None


def agents_sur(org_id: int, *models: str) -> list[int]:
    """The ids of the org's agents (`runner_triggers`) set on one of these models, paused
    ones included: switched back on, they would hit the same stop. Sorted."""
    with _connect() as conn:
        rows = conn.execute(
            "SELECT id FROM runner_triggers WHERE org_id = %s AND model = ANY(%s) ORDER BY id",
            (int(org_id), list(models))).fetchall()
    return [int(r["id"]) for r in rows]
