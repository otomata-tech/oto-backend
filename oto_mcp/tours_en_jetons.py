"""Anthropic model calls on a SHARED key, counted IN TOKENS in the common call journal.

A model call of the hosted agents' runner (`capabilities/runner_jobs._regler_un_tour`)
or of the in-app agent (`capabilities/copilot/boucle._un_appel`), paid by a re-billed
key (the platform's, or the primary tenant's — `access/credits.rang_refacture`), is
written down as ONE journal line per turn, whatever the units budget does with it
(`access/credits_tours`, in `enforce`, `report` or `off`): the journal is where model
calls are counted, the budget only charges them. `oto_admin_model_spend` reads them
here (`jetons_du_jour`), and the usage lens serves its model and tokens as fields
(`org.usage.calls`, `usage.BILLABLE_TOUR_ARGS`).

The line (`tool_calls`, `kind='settlement'`, `journal_jour.KIND_RELEVE`, like the
OpenRouter turns of `tours_au_cout`): tool = `anthropic`, `key_mode` = the rung of the
key that paid, `sub` = the account the call ran for, `org_id`, `run_id` when the call
belongs to a run, `call_uid` = the turn's key (`credits_tours.cle_du_tour`,
`copilot/cle.uid_du_tour`), `quantity` NULL (one turn), and in `args` the four token
counts under the provider's own names (`credits_tours.UNITES_DU_MODELE`), the model
(without its snapshot date, `credits_tours.cle_du_modele`) and what identifies the turn
(job, attempt and turn; or the in-app conversation). No price, no money: what a token
costs is the commerce's. For a runner's turn, the model is the JOB's — what it was reserved
and is billed for —, never the one the worker declares (kept aside in `args.servi`; a
different one is signalled, `signaler_modele_divergent`).

**The key of a turn is deterministic** (`call_uid`): `runner:<job>:<attempt>:<turn>`
(`credits_tours.cle_du_tour`) or `copilot:<conversation>:<rank>` (`copilot/cle.uid_du_tour`),
built from what identifies ONE paid call, never from the clock or a random draw. A report
the runner's worker replays (it got no answer) is the same call of the same attempt: same
key, written once (`usage.inserer_tour_en_jetons`, over `fenetre_de_rejeu` days). A new
attempt runs the agent again and pays new calls: they are new turns, under new keys. A
reader that sees the same key twice — a page read twice, a line written twice further
apart than that window — is looking at ONE turn.

**A line that cannot be written never cuts the turn** (`compter_tour`): the call has
happened and been paid. Since this line is the trace of a paid turn, its loss is never
silent, whatever the units budget's mode: an error event to the error tracker, with the
turn (its key, org, job or conversation, model, token counts — never any content), and
a count in the units budget's signals (`limite_refus_top.noter_credits`,
`unjournaled:anthropic`, read by `oto_admin_monitoring op=transport`).

**A turn nobody reports is written too** (`journaliser_non_rapporte`): the call that
cut the loop, a worker that died between the call and its report, a report refused
because the job is no longer its sender's, an in-app call cut before the provider said
its usage. Such a turn was reserved before it was sent (`credits_tours.reserver_tour`),
and its hold keeps what its line needs (`credits_tours.contexte_du_tour`, and the account
in `acting_sub`). When that hold
closes WITHOUT a response — at the end of the attempt or call
(`credits_tours.clore_les_tours`, `from: unreported`) or at its deadline
(`credits.echoir`, `from: hold_expired`) — the line is written under the SAME key, at what
the budget charges for it: the `max_tokens` reserved as output, nothing else known
(`args.unreported: true`). No double count: a hold closes once (`state = 'open'` in the
write itself), and a reported turn closes it with its response, so it is never closed
again as unreported; and if both lines are attempted (a late report racing the deadline),
they carry the same key and only the first is written.

What this does NOT count: a turn on the org's OWN key (the org pays its provider, and
the runner's worker does not report it), nor an unreported turn that was never reserved
(the units budget in `off`: no hold, nothing to close).
"""
from __future__ import annotations

import logging
import math
import time
from datetime import date
from typing import Optional

from . import limite_refus_top
from .access import credits as budget
from .access import credits_tours as tours
from .calllog import truncated_args
from .db import usage
from .db.journal_jour import KIND_RELEVE

logger = logging.getLogger(__name__)

#: The tool of a model turn's journal line: the provider (`credits_tours.MODELE_CONNECTOR`),
#: declared where the usage lens reads it (`usage.OUTILS_DES_TOURS`).
OUTIL = usage.OUTIL_TOURS_EN_JETONS
#: The signal counted when a turn's line could not be written.
SIGNAL_PERTE = f"unjournaled:{OUTIL}"
#: The signal counted when the model a runner's worker declares is not its job's.
SIGNAL_MODELE_DIVERGENT = f"model_mismatch:{OUTIL}"
#: Where the line of a turn nobody reported comes from (`args.from`): the end of its
#: attempt or call (`credits_tours.clore_les_tours`), its hold's deadline
#: (`credits.echoir`).
ORIGINES_NON_RAPPORTEES = ("unreported", "hold_expired")


def fenetre_de_rejeu() -> int:
    """How many days back a turn's key is looked up before its line is written: at least
    `usage.FENETRE_DE_REJEU_JOURS`, and longer than a hold may stay open
    (`credits.hold_max_s`) — the line of a reported turn whose settlement failed must
    still be found when its hold reaches its deadline and is closed as unreported."""
    return max(usage.FENETRE_DE_REJEU_JOURS, math.ceil(budget.hold_max_s() / 86400) + 1)


def journaliser_tour(uid: str, *, model: Optional[str], sub: str, org: int,
                     run_id: Optional[str], tokens: dict, key_mode: str,
                     meta: dict) -> bool:
    """Writes the journal line of one Anthropic call. `tokens` maps the four units to
    their counts (a missing one reads 0). Returns False when that turn is already
    written. Raises when the journal cannot be written."""
    jetons = {u: int(tokens.get(u) or 0) for u in tours.UNITES_DU_MODELE}
    ligne = {
        "kind": KIND_RELEVE, "tool": OUTIL, "sub": sub, "org_id": int(org),
        "run_id": run_id, "ok": True, "duration_ms": 0, "call_uid": uid,
        "key_mode": key_mode,
        # À plat : `truncated_args` rend un objet imbriqué en texte.
        "args": truncated_args({**meta, **jetons,
                                "model": tours.cle_du_modele(model) if model else None}),
    }
    return usage.inserer_tour_en_jetons(ligne, fenetre_de_rejeu())


def jetons_du_jour(key_mode: str, jour: date) -> dict[Optional[str], dict[str, int]]:
    """Per model, the tokens the journal counted for one UTC day under a key rung."""
    return usage.jetons_des_tours_du_jour(OUTIL, key_mode, jour, tours.UNITES_DU_MODELE)


def compter_tour(uid: str, *, model: Optional[str], sub: str, org: int,
                 run_id: Optional[str], tokens: dict, key_mode: str,
                 meta: dict) -> Optional[bool]:
    """`journaliser_tour`, for a call that HAS happened: never raises. Returns what it
    returns, or None when the line could not be written — then the loss is reported
    (`signaler_perte`) and the turn goes on."""
    try:
        return journaliser_tour(uid, model=model, sub=sub, org=org, run_id=run_id,
                                tokens=tokens, key_mode=key_mode, meta=meta)
    except Exception:  # noqa: SILENT — signaler_perte journalise, signale et compte la perte
        signaler_perte(uid, model=model, org=org, tokens=tokens, key_mode=key_mode,
                       meta=meta)
        return None


def journaliser_non_rapporte(uid: str, hold: dict, origine: str) -> Optional[bool]:
    """The journal line of a model turn whose hold closed WITHOUT a response (`hold` as
    `db.credits.regler` returns it; `origine` in `ORIGINES_NON_RAPPORTEES`): same key as
    the report would have had, the `max_tokens` reserved as output tokens, the other
    units 0, `args.unreported: true`. A tool's hold is not a turn: None. A turn hold
    without its context (`credits_tours.contexte_du_tour`) cannot be written: its loss
    is reported (`signaler_perte`). Never raises."""
    if hold.get("connector") != tours.MODELE_CONNECTOR:
        return None
    if origine not in ORIGINES_NON_RAPPORTEES:
        raise ValueError(f"unreported turn {uid}: unknown origin {origine!r}")
    fonction = hold.get("function") or ""
    model = (fonction[len(tours.PREFIXE_DES_MODELES):]
             if fonction.startswith(tours.PREFIXE_DES_MODELES) else None)
    jetons = {u: 0 for u in tours.UNITES_DU_MODELE}
    jetons[tours._UNITE_RESERVEE] = int(hold.get("quantity") or 0)
    meta = {"from": origine, "unreported": True}
    contexte = (hold.get("job") or {}).get("tour")
    if not isinstance(contexte, dict) or contexte.get("org_id") is None:
        signaler_perte(uid, model=model, org=None, tokens=jetons, key_mode=None,
                       meta={**meta, "no_context": True})
        return None
    return compter_tour(uid, model=model, sub=hold.get("acting_sub"),
                        org=contexte["org_id"], run_id=contexte.get("run_id"),
                        tokens=jetons, key_mode=contexte.get("key_mode"),
                        meta={**(contexte.get("meta") or {}), **meta})


def signaler_modele_divergent(uid: str, *, servi: Optional[str], attendu: Optional[str],
                              org: int, key_mode: Optional[str], meta: dict) -> bool:
    """The model a runner's worker DECLARES for a turn (`servi`) is only kept aside: the
    line carries the job's model (`attendu`), which is what the job was reserved and is
    billed for. When both are named and differ (snapshot date aside, `cle_du_modele`),
    it is a warning to the error tracker, with the turn (identifiers and the two model
    names, never content), and a count in the units budget's signals
    (`model_mismatch:anthropic`). Returns whether they differ. Never raises."""
    if not servi or not attendu or tours.cle_du_modele(servi) == tours.cle_du_modele(attendu):
        return False
    tour = {"call_uid": uid, "org_id": org, "key_mode": key_mode, "model": attendu,
            "servi": servi,
            **{k: v for k, v in meta.items() if isinstance(v, (int, str, bool))}}
    logger.warning("tour de modèle %s : le worker déclare %s, le travail est sur %s — "
                   "journalisé sous celui du travail", uid, servi, attendu)
    try:
        import sentry_sdk
        with sentry_sdk.new_scope() as scope:
            scope.set_tag("oto.journal", "modele_divergent")
            scope.set_context("tour", tour)
            sentry_sdk.capture_message(f"model turn declared another model: {uid}",
                                       level="warning")
    # noqa: SILENT — le suivi d'erreurs indisponible ne coupe pas le tour
    except Exception:
        pass
    try:
        mode = tours.mode_du_modele(attendu, tours.surface_du_tour(uid))
        limite_refus_top.noter_credits(SIGNAL_MODELE_DIVERGENT, f"org:{int(org)}", mode,
                                       time.time())
    # noqa: SILENT — le compteur indisponible ne coupe pas le tour (le log l'a dit)
    except Exception:
        logger.warning("tour %s : signal de modèle divergent non compté", uid,
                       exc_info=True)
    return True


def signaler_perte(uid: str, *, model: Optional[str], org: Optional[int], tokens: dict,
                   key_mode: str, meta: dict) -> None:
    """A paid turn whose line is lost: logged, sent to the error tracker with the turn,
    and counted as a signal. Only identifiers and counts — `meta` carries the job,
    attempt and turn or the conversation, never any content. Never raises."""
    jetons = {u: tokens.get(u) for u in tours.UNITES_DU_MODELE}
    tour = {"call_uid": uid, "org_id": org, "model": model, "key_mode": key_mode,
            **{k: v for k, v in meta.items() if isinstance(v, (int, str, bool))},
            **jetons}
    logger.warning("tour de modèle %s NON journalisé — %s", uid, tour, exc_info=True)
    try:
        import sentry_sdk
        with sentry_sdk.new_scope() as scope:
            scope.set_tag("oto.journal", "tour_non_journalise")
            scope.set_context("tour", tour)
            sentry_sdk.capture_message(f"model turn not journaled: {uid}", level="error")
    # noqa: SILENT — le suivi d'erreurs indisponible ne coupe pas le tour
    except Exception:
        pass
    try:
        mode = tours.mode_du_modele(model, tours.surface_du_tour(uid))
        limite_refus_top.noter_credits(
            SIGNAL_PERTE, f"org:{int(org)}" if org is not None else "org:unknown", mode,
            time.time())
    # noqa: SILENT — le compteur indisponible ne coupe pas le tour (le journal l'a dit)
    except Exception:
        logger.warning("tour %s : signal de perte non compté", uid, exc_info=True)
