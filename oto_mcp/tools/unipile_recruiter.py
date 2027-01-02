"""LinkedIn Recruiter through Unipile: what `linkedin_unipile_recruiter` reads and what
`linkedin_unipile_act` does on a Recruiter seat — hiring projects, their pipeline, the
talent pool, InMail, the seat's job postings and its sessions.

The shapes are Unipile's v2 contract (oto-core `oto/tools/unipile/_api/recruiter*.py`, checked
against the reference by its contract tests): this module routes an `op` to ONE client method
and checks what the op needs, nothing more. Ids are never guessed: a stage is an id read on
the project (`op="project"` → `pipeline.stages[].id`), a talent pool channel is an id read on
the project too (`talent_pool.channels[].id`), an inbox is an id of `linkedin_unipile`
(`op="inboxes"`).

**Every act is previewed first** (`A_CONFIRMER`), `dry_run` true by default: the call is
built by the client itself — every check of oto-core runs — and captured instead of sent,
so the preview is exactly what `dry_run=False` would send.

**All of them only preview for now** (`ENVOI_REEL_FERME`): `dry_run=False` is refused until
they have been tried on a real Recruiter seat.

**Closed by default** (`OPTION`): every Recruiter read and op is refused unless the option is
set on the organization (or the account) with `oto_admin_set_option`.
"""
from __future__ import annotations

import copy
from typing import Any, Callable, Optional

#: The option that opens LinkedIn Recruiter (`access.has_option`), unset by default.
OPTION = "linkedin_recruiter"

REFUS_FERME = ("LinkedIn Recruiter is not open for this organization. Nothing was read or "
               "sent, and retrying will be refused again; a platform administrator opens it. "
               "The other LinkedIn tools work as usual.")

#: The reads of `linkedin_unipile_recruiter`.
LECTURES = ("parameters", "projects", "project", "pipeline", "applicants",
            "apply_starters", "applicant", "cv", "talent_search", "jobs", "job",
            "project_job", "job_budget", "job_slots")

#: The reads that return a page of items (`fields` projects them).
LISTES = ("projects", "pipeline", "applicants", "apply_starters", "talent_search", "jobs")

#: The Recruiter ops of `linkedin_unipile_act`.
ACTES = ("send_inmail", "create_project", "update_project", "create_job", "update_job",
         "publish_job", "disable_job", "request_company_email_check", "set_company_email_code",
         "revoke_recruiter_session", "revoke_other_recruiter_sessions")

#: Counted against the owner's MESSAGE limit, like a classic message: an InMail reaches a
#: member from the account.
SOUS_LIMITE_MESSAGE = frozenset({"send_inmail"})

#: Previewed unless `dry_run=False`: every Recruiter act.
A_CONFIRMER = frozenset(ACTES)

#: Never done for real yet: `dry_run=False` is refused, the preview stays open. No Recruiter
#: seat has run them, and a wrong request spends a credit or money, reaches a member or an
#: applicant, or changes what the seat holds. To open one after a successful trial on a real
#: seat: remove it from this set, nothing else.
ENVOI_REEL_FERME = frozenset({"send_inmail", "create_project", "update_project",
                              "create_job", "update_job", "publish_job", "disable_job",
                              "request_company_email_check", "set_company_email_code",
                              "revoke_recruiter_session", "revoke_other_recruiter_sessions"})

#: The inboxes `linkedin_unipile(op="list")` serves: LinkedIn's classic ones. A thread of the
#: Recruiter inbox is not listed, because `linkedin_unipile_act` (op="send" with `chat_id`,
#: op="react_message") would write in it at once, past `ENVOI_REEL_FERME`.
BOITES_CLASSIQUES = ("CLASSIC_PRIMARY", "CLASSIC_ARCHIVED", "CLASSIC_SPAM", "CLASSIC_JOBS",
                     "CLASSIC_INMAIL", "CLASSIC_STARRED")

#: The reads that call nothing upstream: a rate-limit pause does not concern them.
SANS_APPEL = frozenset({"cv"})


# The Recruiter search fields that SAVE on the account (a saved search, a custom filter): a
# search is a read, so they are refused there (`linkedin_unipile_search`, op="talent_search").
ECRITURES_DE_RECHERCHE = ("save_search", "save_custom_filter")

# What addresses a list item afterwards, kept whatever `fields` names: a search result carries
# its ids at the top; a pipeline item (`{object, profile}`) and an applicant carry them under
# `profile` (v2 reference: `candidate_id`, `id`, `member_id`, `public_identifier`).
IDS = ("id", "candidate_id", "member_id", "public_identifier")


#: Arguments of `linkedin_unipile_act` that only a Recruiter op takes.
ARGUMENTS_DES_ACTES = ("inbox", "recruiter", "fields", "job_id", "publish_mode", "budget",
                       "email", "code", "challenge_id")

#: Arguments of op="update_member" alone, among the other ops.
ARGUMENTS_DE_MEMBRE = ("api", "hiring_project_id", "stage")


def hors_des_actes(op: str, a: dict) -> None:
    """A Recruiter argument on another op is refused, never ignored: `op` defaults to
    "send", so a call meant as an InMail would otherwise send an ordinary message."""
    noms = ARGUMENTS_DES_ACTES
    if op != "update_member":
        noms += ARGUMENTS_DE_MEMBRE
    donnes = [k for k in noms if a.get(k) is not None]
    if donnes:
        raise Refus(f"op='{op}' does not take {', '.join(donnes)}: nothing was sent. A "
                    "Recruiter op must be named in `op` (e.g. op='send_inmail')")


def recherche_recruiter(api: Optional[str], url: Optional[str], *reserves) -> bool:
    """Whether a search is a Recruiter one: its `api`, a Recruiter address, or any argument
    only that search takes (`reserves`)."""
    return (str(api or "").lower() == "recruiter" or "linkedin.com/talent/" in (url or "").lower()
            or any(reserves))


def ecritures_de_recherche(filtres: Optional[dict]) -> list[str]:
    return sorted(k for k in (filtres or {}) if k in ECRITURES_DE_RECHERCHE)


class Refus(ValueError):
    """An op called without what it needs — the caller turns it into its own refusal."""


def _need(a: dict, name: str, op: str):
    if a.get(name) in (None, ""):
        raise Refus(f"op='{op}' requires {name}")
    return a[name]


def _only(a: dict, op: str, allowed: tuple[str, ...]) -> None:
    """Arguments given that this op does not take are refused, never ignored."""
    extra = sorted(k for k, v in a.items() if v is not None and k not in allowed)
    if extra:
        raise Refus(f"op='{op}' does not take {', '.join(extra)}")


def lire(fabrique: Callable[[], Any], op: str, a: dict,
         garde: Optional[Callable[[Any, Callable[[], Any]], Any]] = None) -> Any:
    """One read. `a` = the tool's arguments other than `op` (None = not given); `fabrique`
    builds the client once the op's arguments are checked. `garde(client, fn)` wraps the
    upstream call (the rate-limit pause of the account's reads), never a read of
    `SANS_APPEL`."""
    appel = _lecture(op, a)
    client = fabrique()
    if garde is not None and op not in SANS_APPEL:
        return garde(client, lambda: appel(client))
    return appel(client)


def _lecture(op: str, a: dict) -> Callable[[Any], Any]:
    """The client call of a read, checked, NOT made: `appel(c)` makes it on `c`."""
    page = dict(cursor=a.get("cursor"), limit=a.get("limit"))
    if op == "parameters":
        _only(a, op, ("type", "source", "keywords", "project_id", "stage_id", *page))
        typ, src = _need(a, "type", op), _need(a, "source", op)
        return lambda c: c.recruiter_search_parameters(
            typ, src, keywords=a.get("keywords"), project_id=a.get("project_id"),
            stage_id=a.get("stage_id"), **page)
    if op == "projects":
        _only(a, op, ("status", "sort_by", "keywords", *page))
        return lambda c: c.list_hiring_projects(
            status=a.get("status"), sort_by=a.get("sort_by"), keywords=a.get("keywords"),
            **page)
    if op in ("project", "project_job"):
        _only(a, op, ("project_id",))
        pid = _need(a, "project_id", op)
        if op == "project":
            return lambda c: c.get_hiring_project(pid)
        return lambda c: c.get_project_job_posting(pid)
    if op in ("pipeline", "applicants", "apply_starters"):
        _only(a, op, ("project_id", "filters", *page))
        nom = {"pipeline": "list_pipeline_candidates",
               "applicants": "list_talent_pool_applicants",
               "apply_starters": "list_talent_pool_apply_starters"}[op]
        pid, filtres = _need(a, "project_id", op), dict(a.get("filters") or {})
        return lambda c: getattr(c, nom)(pid, filtres, **page)
    if op in ("applicant", "cv"):
        _only(a, op, ("project_id", "applicant_id"))
        pid, aid = _need(a, "project_id", op), _need(a, "applicant_id", op)
        if op == "applicant":
            return lambda c: c.get_talent_pool_applicant(pid, aid)
        return lambda c: _cv(c.talent_pool_resume_url(pid, aid))
    if op == "talent_search":
        _only(a, op, ("project_id", "filters", *page))
        pid, filtres = _need(a, "project_id", op), dict(_need(a, "filters", op))
        if ecritures_de_recherche(filtres):
            raise Refus(f"filters: {', '.join(ecritures_de_recherche(filtres))} would save on the "
                        "Recruiter account — a search only reads")
        if not filtres.get("channel_id"):
            raise Refus("op='talent_search' requires filters.channel_id — a RECRUITER_SEARCH "
                        "channel id of the project (op='project' → talent_pool.channels[].id)")
        return lambda c: c.search_talent_pool(pid, filtres, **page)
    if op == "jobs":
        quoi = ("state", "sort_by", "location", "job_poster", "contract", "workplace_type")
        _only(a, op, (*quoi, *page))
        return lambda c: c.list_recruiter_job_postings(**{k: a.get(k) for k in quoi}, **page)
    if op == "job":
        _only(a, op, ("job_id",))
        jid = _need(a, "job_id", op)
        return lambda c: c.get_recruiter_job_posting(jid)
    if op == "job_budget":
        _only(a, op, ("project_id", "job_id"))
        pid, jid = _need(a, "project_id", op), _need(a, "job_id", op)
        return lambda c: c.get_recruiter_job_posting_budget(pid, jid)
    if op == "job_slots":
        _only(a, op, ())
        return lambda c: c.recruiter_job_slots_credits()
    raise Refus(f"op must be one of {', '.join(LECTURES)}")


def _cv(url: str) -> dict:
    return {"source": {"kind": "unipile", "channel": "linkedin", "url": url},
            "note": "the resume is a file behind the account's key: pass `source` as is to "
                    "a tool that takes a file reference; nothing was downloaded"}


def _appel(op: str, a: dict) -> Callable[[Any], Any]:
    """The client call of a Recruiter act, checked, NOT made: `appel(c)` makes it on `c`."""
    if op == "send_inmail":
        _only(a, op, ("recipient_id", "text", "inbox", "recruiter"))
        rid, txt = _need(a, "recipient_id", op), _need(a, "text", op)
        inbox, opts = _need(a, "inbox", op), dict(_need(a, "recruiter", op))
        return lambda c: c.send_recruiter_inmail(rid, txt, inbox, opts)
    if op == "create_project":
        _only(a, op, ("fields",))
        champs = dict(_need(a, "fields", op))
        return lambda c: c.create_hiring_project(champs)
    if op == "update_project":
        _only(a, op, ("hiring_project_id", "fields"))
        pid, champs = _need(a, "hiring_project_id", op), dict(_need(a, "fields", op))
        return lambda c: c.edit_hiring_project(pid, champs)
    if op == "create_job":
        _only(a, op, ("hiring_project_id", "fields"))
        champs, pid = dict(_need(a, "fields", op)), a.get("hiring_project_id")
        if pid:
            return lambda c: c.create_recruiter_job_posting(pid, champs)
        return lambda c: c.create_recruiter_job_posting_in_new_project(champs)
    if op == "update_job":
        _only(a, op, ("hiring_project_id", "job_id", "fields"))
        pid, jid = _need(a, "hiring_project_id", op), _need(a, "job_id", op)
        champs = dict(_need(a, "fields", op))
        return lambda c: c.edit_recruiter_job_posting(pid, jid, champs)
    if op == "publish_job":
        _only(a, op, ("hiring_project_id", "job_id", "publish_mode", "budget"))
        pid, jid = _need(a, "hiring_project_id", op), _need(a, "job_id", op)
        mode, budget = _need(a, "publish_mode", op), a.get("budget")
        return lambda c: c.publish_recruiter_job_posting(pid, jid, mode, budget=budget)
    if op == "disable_job":
        _only(a, op, ("hiring_project_id", "job_id"))
        pid, jid = _need(a, "hiring_project_id", op), _need(a, "job_id", op)
        return lambda c: c.close_recruiter_job_posting(pid, jid)
    if op == "request_company_email_check":
        _only(a, op, ("company_id", "email"))
        cid, mail = _need(a, "company_id", op), _need(a, "email", op)
        return lambda c: c.verify_recruiter_company_email(cid, mail)
    if op == "set_company_email_code":
        _only(a, op, ("company_id", "email", "code", "challenge_id"))
        cid, mail = _need(a, "company_id", op), _need(a, "email", op)
        code, chal = _need(a, "code", op), _need(a, "challenge_id", op)
        return lambda c: c.submit_recruiter_company_otp(cid, mail, code, chal)
    if op == "revoke_recruiter_session":
        _only(a, op, ())
        return lambda c: c.sign_out_recruiter_session()
    if op == "revoke_other_recruiter_sessions":
        _only(a, op, ())
        return lambda c: c.sign_out_other_recruiter_sessions()
    raise Refus(f"op must be one of {', '.join(ACTES)}")


def _sans_compte(path: str, client) -> str:
    """The path without its `/{account_id}` head: the preview says WHAT, not whose."""
    from urllib.parse import quote
    # The client just built `path` with this same id: it resolves.
    tete = f"/{quote(client.account_id(), safe='')}"
    return path[len(tete):] if path.startswith(tete) else path


def apercu(client, appel: Callable[[Any], Any], op: str) -> dict:
    """What `appel` WOULD send: the client builds it (all its checks run) on a copy whose
    transport records instead of sending."""
    vu: list[dict] = []
    double = copy.copy(client)

    def _enregistre(method: str, path: str, params: Optional[dict] = None,
                    json: Optional[dict] = None, **_kw):
        vu.append({"method": method, "path": _sans_compte(path, client),
                   **({"query": params} if params else {}),
                   **({"body": json} if json is not None else {})})
        return {}

    double._request = _enregistre
    appel(double)
    suite = (f"the real call of op='{op}' is not open yet, only this preview is"
             if op in ENVOI_REEL_FERME else "call again with dry_run=False to do it")
    return {"dry_run": True, "op": op, "would_send": vu,
            "next_step": f"nothing was sent: {suite}"}


def agir(fabrique: Callable[[], Any], op: str, a: dict, dry_run: Optional[bool],
         garde: Optional[Callable[[Any, Callable[[], Any]], Any]] = None) -> Any:
    """One Recruiter act. Its arguments are checked BEFORE `fabrique` builds the client.

    `dry_run`: None = preview for the ops of `A_CONFIRMER`, act for the others; True =
    preview (only those ops have one: refused elsewhere); False = act, refused for the ops
    of `ENVOI_REEL_FERME` whatever their arguments. `garde(client, fn)`
    wraps the REAL call (the owner's sending limits on an InMail), never the preview."""
    if dry_run is not None and op not in A_CONFIRMER:
        raise Refus(f"`dry_run` applies to {', '.join(sorted(A_CONFIRMER))} — op='{op}' "
                    "has no preview")
    if dry_run is False and op in ENVOI_REEL_FERME:
        raise Refus(f"op='{op}' is not open for real yet: it has never been tried on a real "
                    "Recruiter seat. Nothing was sent, and retrying with dry_run=False will "
                    "be refused again. Its preview works: call it without `dry_run` to get "
                    "the exact request it would send")
    appel = _appel(op, a)
    client = fabrique()
    if dry_run is not False and op in A_CONFIRMER:
        return apercu(client, appel, op)
    if garde is not None:
        return garde(client, lambda: appel(client))
    return appel(client)


def projeter(page: Any, fields: Optional[list[str]]) -> Any:
    """A list page with each item cut to `fields` (`parent.key` names a sub-key). The ids that
    address the item stay whatever is named — at the top (`IDS`) and under `profile` — so
    `fields` never costs the `candidate_id` the pipeline or an InMail needs. A name no item
    of the page carries is refused, naming the keys present. The envelope (cursor, counts)
    is untouched."""
    if not fields or not isinstance(page, dict):
        return page
    cle = "items" if isinstance(page.get("items"), list) else "data"
    items = page.get(cle)
    if not isinstance(items, list):
        return page

    def porte(it, f):
        tete, _, queue = f.partition(".")
        return isinstance(it, dict) and tete in it and (
            not queue or (isinstance(it[tete], dict) and queue in it[tete]))
    if items:
        absentes = [f for f in fields if not any(porte(it, f) for it in items)]
        if absentes:
            presentes = sorted({k for it in items if isinstance(it, dict) for k in it})
            raise Refus(f"fields: key(s) absent from every item of the page: {absentes}. Keys "
                        f"present: {presentes} (a sub-key is named `parent.key`)")

    def un(it):
        if not isinstance(it, dict):
            return it
        garde = {k: it[k] for k in IDS if k in it}
        if isinstance(it.get("profile"), dict):
            garde["profile"] = {k: it["profile"][k] for k in IDS if k in it["profile"]}
        for f in fields:
            tete, _, queue = f.partition(".")
            if tete not in it:
                continue
            if not queue:
                garde[tete] = it[tete]
            elif isinstance(it[tete], dict) and queue in it[tete]:
                sous = garde.get(tete) if isinstance(garde.get(tete), dict) else {}
                garde[tete] = {**sous, queue: it[tete][queue]}
        return garde

    out = dict(page)
    out[cle] = [un(i) for i in items]
    if cle == "items" and isinstance(page.get("data"), list):
        out["data"] = out["items"]
    return out
