"""Unipile — hosted LinkedIn & WhatsApp (search / scrape / messaging).

⚠️ **One module, SEVEN connectors** since the 2026-08-28 split: `unipile` (the
account, which carries the key) and its six channels, of which `linkedin_unipile` is
served here. The other five have their own `tools/<channel>.py`, which calls the
shared messaging factory from here. See `docs/unipile.md` §The split.

The key is resolved per call **under the CHANNEL's connector**
(`unipile_client` → `access.resolve_credential(<channel>)`), not under `unipile`: this
is what makes the ACL and the activation OF THAT CHANNEL bite, since the gate reads the
name it is given. The key itself stays the account's — the delegation
(`Connector.credential_of`) normalizes within the cascade. The dsn (API v2: gateway
`api.unipile.com`) comes from the BYO credential's config; the platform key takes the
oto-core client default (api.unipile.com), which reads no env.

Why alongside the `linkedin` browser connector: the session lives at Unipile
(real Chrome + residential proxy), which sidesteps the TLS fingerprint and the
local browser's session isolation (issue #5) — at the price of a paid SaaS.
"""
from __future__ import annotations

import logging
import re
import threading
import time
import unicodedata
from typing import Literal, Optional
from urllib.parse import unquote, urlsplit

from fastmcp import FastMCP
from ..mcp_errors import ErreurAmont, McpError
from mcp.types import ErrorData, INTERNAL_ERROR, INVALID_PARAMS

from .. import access, db, providers, session_org, status_hints
from ..connectors import flow as connector_flow
from ..connectors import verify as connector_verify
from . import unipile_messagerie, unipile_recruiter
from .lecture import ACTE, LECTURE

logger = logging.getLogger(__name__)

# The feed (LinkedIn home) is served LIVE (oto#156): one Voyager page per call,
# sorted by date in memory, nothing copied into the datastore. The old `linkedin-feed`
# mirror resynced by REPLACING its rows — any annotation placed between two syncs was
# lost without a trace. Decision of 05/10: no more mirror, no more annotations;
# pagination is LinkedIn's (`cursor`).
_FEED_SORT_ORDER = "MEMBER_SETTING"  # honors the sort chosen on the LinkedIn home

# TRIAGE view of the feed — the default of `op="feed"` (signal #384). Measured on 40 real posts:
# the raw post costs ~1,650 characters (66 KB for a page of 40, beyond the cap of an
# MCP result — the harness falls back to a file and the agent has to re-sort with jq before
# starting its work). The text alone weighs 60%, the rest is redundancy
# (`urn` == the tail of `post_url`) and columns that are useless for triage.
# `fields=["*"]` / `text_max_chars=None` return the raw post. What changes is the default
# READING — ADR 0047 §Amendment of 11/08: the lazy path must be the right one.
_FEED_DEFAULT_FIELDS = (
    "urn", "post_url",                              # address the post + cite it
    "author_name", "author_headline",               # who is speaking (the guide sorts on it)
    "posted_at",                                    # freshness
    "text",                                         # what it is about (truncated)
    "content_type", "content_title",                # ...and what the post is MADE of
    "reactions_count", "comments_count",            # traction
    "is_repost", "original_author_name",            # repost ⟹ react on the original
    "original_text", "original_content_type",       # ...and the substance IS in the original
    "feed_reason",                                  # why it is in your feed
)
# Left out of the default: `posted_relative` (derivable from `posted_at`),
# `surfaced_by`/`comment_authors` (empty on 40/40 of the measured posts).
_FEED_ADDRESSING = ("urn",)         # never projected out of the result: without it we can
                                    # no longer open the post nor deduplicate it

# DEFAULT excerpt length for any long text returned in a LIST by this connector —
# feed (#384) as well as a member's posts/comments (#281). A single number for the whole
# `linkedin_*` family: the agent learns it once. A post's header is enough to
# triage it (that is what the #384 agent had kept by hand with jq); the cut is
# MARKED (`text_truncated`) and `text_max_chars=None` returns the full text.
_TEXT_EXCERPT_CHARS = 600
# ALL free-text fields of an item, not just `text`: since oto-core
# v1.80.0 a repost also carries `original_text` (the actual substance, when `text`
# only contains the resharer's remark). Capping only `text` would let the second
# through whole and void the cap on exactly the posts with the most
# to read. Each cut is marked under its own name (`original_text_truncated`).
_TEXTUAL_FIELDS = ("text", "original_text")

# --- Upstream LinkedIn rate-limit discipline (Unipile). EMPIRICAL: Unipile's 429 is a
# LAYERED rate-limit ("We only allow 1 / 10 / 100 requests") whose `Retry in N`
# FOLLOWS THE ACCOUNT'S RECENT CADENCE — it is not a constant. Two measurements, not to be
# confused: 2026-07-21, moderate bursts → 3-38s (455 calls/h of which 187 OK, 429 recovered
# in ~40s); 2026-08-07, AFTER a pilot that chained calls → ~55 min then ~53 min on a single
# isolated call (#361). So no hard cap of 100/12h, but no promised "few seconds" either:
# the delay to announce is THE ONE Unipile returns, never an average. We
# FOLLOW Unipile's signal: on a 429 we arm a cooldown = ITS OWN `retry_after`
# (parsed by oto-core, seconds included), capped, and we refuse the sub's scrapes until then
# — a micro-backoff that self-paces the burst without hammering (hammering degrades into timeouts
# then triggers a checkpoint/disconnects the account). + company-profile cache (most
# constrained route, ~100/window) = 0 upstream calls, 0 quota. PROCESS-LOCAL guards (single loop).
_CHAT_LIST_MAX = 25      # max page of `linkedin_unipile op=list` (#873, LinkedIn)
_ENGAGEMENT_DEFAULT = 100  # people returned by `linkedin_unipile_post op=engagement`
_ENGAGEMENT_MAX = 500      #  ... and its upper bound (oto#177)
_ENGAGEMENT_BUDGET_S = 20  # max duration of the page loop (never a call that freezes)
_RATE_LIMIT_UNTIL: dict[str, float] = {}   # sub -> epoch when the cooldown ends
_COMPANY_CACHE: dict[tuple, tuple] = {}     # (sub, ident_lower) -> (epoch, result)
_COMPANY_TTL = 6 * 3600                      # company profiles ~static → 6h
_COMPANY_CACHE_MAX = 3000                    # memory bound (coarse purge beyond it)
_RL_DEFAULT_SECS = 30    # 429 without a readable delay → short backoff (bursts = a few s)
_MSG_REPRISE_MAX_S = 8   # messaging READS: Unipile delay waited out once, up to this
_RL_MAX_SECS = 3600      # cap: a "Retry in 12 hours" (rare/misleading) does not lock
                         #  the day — at worst we re-probe after 1h (self-correcting)
# Unipile's SHORT per-account throttle ("We only allow 1 requests. Retry in 1 second"):
# a client firing several reads at once on ONE LinkedIn account (parallel tool calls)
# had every one refused. The reads of an account now queue behind each other in the
# process (`_ACCOUNT_GATES`, a thread lock: these tools run in the server's threadpool),
# and a 429 asking for a short wait is waited out ONCE, still holding the account's
# turn. A longer wait, a second 429, or a turn not obtained in time is the
# `unipile_rate_limited` refusal as before. READS only: no send goes through `_scrape`.
_SHORT_RETRY_MAX_S = 3   # a 429 asking for at most this is waited out once
_GATE_WAIT_MAX_S = 5     # longest a read waits for its account's turn: the wait
                         #  holds a thread of the shared pool, so keep it short
_ACCOUNT_GATES: dict[str, threading.Lock] = {}  # gate key -> lock (one per account)
_ACCOUNT_GATES_LOCK = threading.Lock()


def _fmt_wait(secs: float) -> str:
    s = max(1, int(secs) + 1)
    return f"~{s}s" if s < 90 else f"~{s // 60 + 1} min"


def _rate_limited(wait_secs: float, detail: str) -> McpError:
    """The named refusal `unipile_rate_limited`: Unipile has hit the limit of this LinkedIn
    account. `retryable: true` with the delay to wait (the one Unipile asked for,
    `Retry-After` header or body) in `data.retry_after_seconds` (oto#177)."""
    secs = max(1, int(wait_secs) + 1)
    return McpError(ErrorData(code=INVALID_PARAMS, message=(
        f"Refused `unipile_rate_limited`: {detail} Retry in {_fmt_wait(wait_secs)} and "
        "SLOW DOWN the pace of linkedin_* calls rather than chaining them in bursts "
        "(that is what triggers the throttle, then degrades and disconnects the account); if "
        "the wait is long, move on to something else and come back, rather than probing in "
        "a loop."),
        data={"code": "unipile_rate_limited", "retryable": True,
              "retry_after_seconds": secs}))


def _limit_reached(e) -> McpError:
    """The named refusal `linkedin_sending_limit_reached`: the account's OWNER set a
    sending limit (`unipile_limites`) and its window is full — nothing was sent.
    `retryable: true` with the wait until a slot frees up (rolling window)."""
    secs = e.secondes_restantes()
    return McpError(ErrorData(code=INVALID_PARAMS, message=(
        f"Refused `linkedin_sending_limit_reached`: {e.phrase()} Do NOT retry before "
        f"{_fmt_wait(secs)}: move on to other work, or leave the remaining rows for the "
        "next run. The limit is the account owner's setting (`PUT /api/me/unipile/limits`), "
        "never yours to work around with another account."),
        data={"code": "linkedin_sending_limit_reached", "retryable": True,
              "retry_after_seconds": secs, "limit": e.lim, "max": e.maxi,
              "used": e.used}))


def _within_limits(client, action: str, fn):
    """Run `fn` (one LinkedIn action through `client`) under the owner's sending limits:
    the slot is reserved first, released if `fn` fails (`unipile_limites.garde`)."""
    from .. import unipile_limites
    try:
        with unipile_limites.garde(client, action):
            return fn()
    except unipile_limites.LimiteAtteinte as e:
        raise _limit_reached(e)


def _invitation_refused(err) -> Optional[McpError]:
    """LinkedIn's own invitation cap (Unipile 422 `cannot_resend_yet`, raised only at the
    last step) as a named refusal, rather than an opaque 422."""
    if getattr(err, "status_code", None) == 422 and "cannot_resend_yet" in str(err):
        return McpError(ErrorData(code=INVALID_PARAMS, message=(
            "Refused `linkedin_invitation_limit`: LinkedIn refuses more invitations from "
            "this account for now (`cannot_resend_yet`) — its weekly invitation cap is "
            "reached, or this person was invited recently. Stop inviting from this "
            "account for today; its owner lowering its invitations limit "
            "(`PUT /api/me/unipile/limits`) keeps it from happening again."),
            data={"code": "linkedin_invitation_limit", "retryable": True,
                  "retry_after_seconds": 24 * 3600}))
    return None


def _follow_invitation_outcome(resp, company_id: str, provider_id: str) -> dict:
    """What LinkedIn did with ONE invitation to follow a page. The request is a Rest.li
    `batch_create` relayed by Unipile's proxy (`{object, headers, data}`, `data` = LinkedIn's
    body): LinkedIn may answer 200 with the outcome PER ELEMENT — `{"elements": [{"status":
    201, …}]}`, or a failed element `{"status": 4xx, "error": {"message", …}}` (not a
    1st-degree connection, the page's monthly credits spent, not an admin). A failed element
    is the named refusal `linkedin_follow_invitation_refused`; an answer without a readable
    element status is `linkedin_follow_invitation_unconfirmed` — never read as a success."""
    data = resp.get("data") if isinstance(resp, dict) else None
    elements = None
    for holder in (data, data.get("data") if isinstance(data, dict) else None):
        if isinstance(holder, dict) and isinstance(holder.get("elements"), list):
            elements = holder["elements"]
            break
    item = elements[0] if elements and len(elements) == 1 and isinstance(elements[0], dict) else None
    status = item.get("status") if item else None
    if not isinstance(status, int) or isinstance(status, bool):
        raise McpError(ErrorData(code=INTERNAL_ERROR, message=(
            "Refused `linkedin_follow_invitation_unconfirmed`: LinkedIn's answer carries no "
            f"status for the invitation — {str(resp)[:300]}. It may have been sent: do not send "
            "it again; check the page's sent invitations on LinkedIn."),
            data={"code": "linkedin_follow_invitation_unconfirmed", "retryable": False}))
    if 200 <= status < 300:
        out = {"invited": True, "company_id": company_id, "provider_id": provider_id,
               "status": status}
        if item.get("id") is not None:
            out["invitation_id"] = item["id"]
        return out
    error = item.get("error") if isinstance(item.get("error"), dict) else {}
    raise McpError(ErrorData(code=INVALID_PARAMS, message=(
        f"Refused `linkedin_follow_invitation_refused`: LinkedIn did not create the invitation "
        f"(status {status}) — {str(error.get('message') or 'no message')[:300]}. Usual causes: "
        "the member is not a 1st-degree connection of the account, the page's monthly "
        "invitation credits are spent, or the account is not an admin of the page."),
        data={"code": "linkedin_follow_invitation_refused", "retryable": False,
              "status": status, "service_error_code": error.get("serviceErrorCode")}))


def _rate_limit_guard(sub: str) -> None:
    """Refuse a scrape during the ongoing 429 cooldown (without hitting Unipile) — the duration
    is THE ONE Unipile asked for. Avoids hammering during the backoff."""
    until = _RATE_LIMIT_UNTIL.get(sub, 0.0)
    now = time.time()
    if until > now:
        raise _rate_limited(until - now, (
            "Unipile is rate-limiting this LinkedIn account (delay requested by Unipile: from "
            "a few seconds after a light burst to ~1h when the recent cadence was "
            "sustained — the displayed delay is authoritative, not an average)."))


def _note_rate_limited(sub: str, err) -> None:
    """Arm the cooldown = the `retry_after` returned by Unipile — a few seconds after
    a light burst, up to ~1h when the recent cadence was sustained (#361) — capped
    at `_RL_MAX_SECS` (a rare/misleading "12 hours" does not block the day); short default
    if the body has no readable delay."""
    secs = min(getattr(err, "retry_after", None) or _RL_DEFAULT_SECS, _RL_MAX_SECS)
    _RATE_LIMIT_UNTIL[sub] = time.time() + secs


def _actor_key() -> str:
    """ACTOR key for LOCAL accounting — rate-limit cooldown, company cache.
    Never an authorization: what it indexes is a cadence, not a right.

    The `sub` when there is one. On a published project MCP endpoint (ADR 0032) there is
    none, and requiring a `sub` here refused reads that the project does
    allow — that is the heart of #276. The project is the legitimate carrier: it operates
    only one LinkedIn account, hence a single cadence to hold."""
    from .. import subdomain_project
    anon = subdomain_project.current_anon_context()
    if anon is not None:
        return f"project:{anon.project_id}"
    return access.current_user_sub_or_raise()


def _account_gate(sub: str, client) -> threading.Lock:
    """The lock that queues the reads of ONE LinkedIn account: keyed on the Unipile
    account id the client serves (Unipile throttles per account, whoever the caller),
    on the actor when the client names none. Read here rather than through
    `unipile_limites.compte_du_client`: queueing is not the sending limits' concern."""
    acct = getattr(client, "_account_id", None)
    key = f"account:{acct}" if isinstance(acct, str) and acct else f"actor:{sub}"
    with _ACCOUNT_GATES_LOCK:
        gate = _ACCOUNT_GATES.get(key)
        if gate is None:
            gate = _ACCOUNT_GATES[key] = threading.Lock()
        return gate


def _scrape(sub: str, fn, client=None):
    """Scrape LinkedIn under rate-limit discipline: refusal during an ongoing cooldown,
    and on an upstream 429 we arm the cooldown (= Unipile's delay) + an actionable "slow down" error.

    Reads of the same account (`client`) are served one after another, and a 429 whose
    delay is short (≤ `_SHORT_RETRY_MAX_S`) is waited out once before refusing. Only
    READS go through here — a send is never replayed."""
    _rate_limit_guard(sub)
    from oto.tools.unipile.client import UnipileRateLimited
    gate = _account_gate(sub, client)
    if not gate.acquire(timeout=_GATE_WAIT_MAX_S):
        raise _rate_limited(_SHORT_RETRY_MAX_S, (
            "Unipile is rate-limiting this LinkedIn account (other reads of this account "
            "are still queued ahead of this one)."))
    try:
        # A read queued behind one that met a long throttle is refused without calling.
        _rate_limit_guard(sub)
        try:
            return fn()
        except UnipileRateLimited as e:
            wait = getattr(e, "retry_after", None)
            if wait is None or wait > _SHORT_RETRY_MAX_S:
                err = e
            else:
                time.sleep(max(0, wait) + 0.5)
                err = None
        if err is None:
            try:
                return fn()
            except UnipileRateLimited as e:
                err = e
        _note_rate_limited(sub, err)
        raise _rate_limited(_RATE_LIMIT_UNTIL[sub] - time.time(), (
            f"Unipile is rate-limiting this LinkedIn account ({err}). Company profiles already seen "
            "are served from the cache — no need to re-read them."))
    finally:
        gate.release()


# STRUCTURED filters of `linkedin_unipile_search` (≠ keywords): these are the ones
# upstream may fail to apply without saying so (#536).
_FACETTES_RECHERCHE = ("company", "location", "industry", "skills",
                       "network_distance", "advanced_keywords")


def _alertes_recherche(items, total, cursor, facettes, page_suivante):
    """What the page does NOT say about itself (#536: three silent amputations on the
    same target, no error, no indicator — an honest agent concludes "empty pool"
    or "population swept")."""
    out = []
    if isinstance(total, int) and len(items) < total:
        if cursor:
            out.append(
                f"PARTIAL page: {len(items)} results served out of {total} — there are "
                "more pages, call again with `cursor` before concluding anything "
                "about the population.")
        else:
            out.append(
                f"⚠️ {total - len(items)} results out of {total} are UNREACHABLE: "
                f"upstream returns only {len(items)} and gives NO cursor "
                "(LinkedIn product cap — measured at 25 out of 86 in "
                "api='sales_navigator'). This is NOT a complete sweep: conclude "
                "nothing about the unseen profiles; narrow the search (finer facet, "
                "split by location/title, other `api=`) to make "
                "the population fit under the cap.")
    if total is None and items and not cursor:
        # The ordinary tier (`classic`) carries NO total (#91, feedback 753):
        # the numeric admission above then cannot fire, and this is
        # precisely the case where the page may be a cap without a cursor. Staying silent
        # here let a single page be read as a swept population.
        out.append(
            f"{len(items)} result(s) and NO total announced by upstream (tier "
            "without a counter, typically api='classic'): the absence of `cursor` does "
            "NOT prove the population is swept — this tier does not paginate. Conclude "
            "nothing about the unseen profiles; narrow the search or go through "
            "a premium product (guide `linkedin-search`).")
    if facettes and not items:
        out.append(
            f"0 results WITH facet(s) {', '.join(facettes)}: a facet may NOT be "
            "applied by upstream, with no error or indicator (measured: same target "
            "and same employer facet → 0 in api='sales_navigator', 10 in "
            "api='classic'). A zero here does not prove an empty pool — cross-check with "
            "another `api=` or with keywords before reporting it.")
    if page_suivante and facettes:
        out.append(
            f"CURSOR-ONLY pagination: the filters passed again with `cursor` "
            f"({', '.join(facettes)}) are NOT re-applied — only the cursor carries the "
            "upstream query, and page 2 sometimes LOSES the employer filter (measured in "
            "api='classic': unrelated profiles). Check the employer of each item "
            "on this page before using it.")
    return out


def _slim_search(res, *, facettes=(), page_suivante=False, with_photo=False):
    """Slim down a search response (feedback #335, token cost ÷~2 in bulk):
    - de-duplicates `data`/`items` and `next_cursor`/`cursor` — oto-core `_norm` returns
      BOTH (same list) for downstream stability; the agent only needs `items`/`cursor`;
    - removes the image URLs from each result (`*picture_url*`: photo + large + background) =
      dead weight in search (the agent does not render images; a specific profile → linkedin_unipile_profile).
      `with_photo=True` (opt-in, 26/11/2026) keeps ONE, under its own key: the small
      photo `profile_picture_url`, or `public_picture_url` when only that one comes
      back — for an app or a CRM row that shows the person's face. `_large` and the
      banner still leave.
    Touches NOTHING else (all business fields stay).

    ...and SAYS what the page amputates (#536): `returned`/`truncated` as soon as
    `items < total_count`, plus plain-language `warnings` when the result does not
    read at face value (cap without cursor, zero on a facet, page
    obtained by cursor, page with neither total nor cursor). The envelope grows ONLY
    if there is something to admit — a complete search stays as light
    as before. ⚠️ `total_count` is PASS-THROUGH only: absent upstream (ordinary
    tier), it is absent here, and `returned`/`truncated` with it (#91)."""
    if not isinstance(res, dict):
        return res
    items = res.get("items")
    if items is None:
        items = res.get("data") or []
    for it in items:
        if isinstance(it, dict):
            # The photo keeps its own key: one from `public_picture_url` is not
            # renamed `profile_picture_url`, which would hide where it came from.
            garde = (next((k for k in ("profile_picture_url", "public_picture_url")
                           if it.get(k)), None) if with_photo else None)
            for k in [k for k in it if "picture_url" in k.lower() and k != garde]:
                it.pop(k, None)
    cursor = res.get("cursor") or res.get("next_cursor")
    total = res.get("total_count")
    out = {"items": items, "cursor": cursor}
    if total is not None:
        out["total_count"] = total
    if isinstance(total, int) and len(items) < total:
        out["returned"] = len(items)
        out["truncated"] = True
    # The client's own warnings first (a Recruiter filter name that matched several: which
    # was kept, the others with their ids), then this page's.
    alertes = [*(w for w in (res.get("warnings") or []) if isinstance(w, str)),
               *_alertes_recherche(items, total, cursor, tuple(facettes), page_suivante)]
    if alertes:
        out["warnings"] = alertes
    return out


def _canonical_li_identifier(identifier: str, genre: str = "in") -> str:
    """Canonicalize a LinkedIn `public_identifier` (vanity slug) to its decoded form.

    A full profile URL (`https://www.linkedin.com/<genre>/<slug>/?…`) gets a
    misleading 403 (#1353): it is brought back to its slug (`genre` = `in` for a
    member, `company` for a company). Any other LinkedIn URL (Sales Navigator, a post,
    the other genre) is refused by name rather than sent. A bare slug is
    percent-decoded too (#1447): `chlo%C3%A9-dupr%C3%A9` → `chloé-dupré`.

    Accents are KEPT: a slug can carry a non-ASCII letter. The accent-free
    form is a fallback of `_read_li_slug`, tried only when the slug as given is
    refused (#180). No-op on an ASCII slug or an opaque provider_id — idempotent."""
    ident = identifier.strip()
    if "linkedin.com" in ident.lower() or ident.lower().startswith(("http:", "https:")):
        parts = urlsplit(ident if "://" in ident else "https://" + ident)
        segments = [unquote(x) for x in parts.path.split("/") if x]
        if (not parts.hostname or not parts.hostname.lower().endswith("linkedin.com")
                or len(segments) < 2 or segments[0].lower() != genre):
            quoi = "a member" if genre == "in" else "a company"
            raise McpError(ErrorData(code=INVALID_PARAMS, message=(
                f"`identifier` is a URL that is not {quoi}'s LinkedIn page "
                f"(`linkedin.com/{genre}/<slug>`): {identifier!r}. Pass the public "
                "slug (the segment after "
                f"`/{genre}/`) or the URN (`ACoAA…`); nothing was sent.")))
        ident = segments[1]
    else:
        # A bare slug copied from an address bar arrives percent-encoded
        # (`chlo%C3%A9-dupr%C3%A9`): decoded like a URL segment (#1447).
        ident = unquote(ident)
    return unicodedata.normalize("NFC", ident)


def _sans_accents(ident: str) -> str:
    """The slug without its diacritics (`chloé-dupré` → `chloe-dupre`)."""
    return "".join(
        c for c in unicodedata.normalize("NFKD", ident)
        if not unicodedata.combining(c)
    )


def _read_li_slug(ident: str, read):
    """Read a member or a company by slug: the slug AS GIVEN first (a slug
    can carry a non-ASCII letter), then, ONLY if upstream refuses a non-ASCII
    slug with a 403/404, ONCE more under its accent-free form (#180 — an agent that
    typed accents on an ASCII slug). The read's own identity guard checks each
    attempt against the slug it sent.

    For a non-ASCII slug the answer says which form matched, under
    `identifier_form` (`as_given` / `without_accents`) — the form, never the slug,
    which an anonymised profile must not get back. An ASCII slug or a provider id
    is read once, its answer untouched."""
    from oto.tools.unipile.client import UnipileError, UnipileRateLimited

    plain = _sans_accents(ident)
    if plain == ident:
        return read(ident)
    try:
        res, form = read(ident), "as_given"
    except UnipileRateLimited:
        raise
    except UnipileError as e:
        if e.status_code not in (403, 404):
            raise
        try:
            res, form = read(plain), "without_accents"
        except UnipileRateLimited:
            raise
        except UnipileError as e2:
            if e2.status_code in (403, 404):
                raise e from e2  # not found either way: the error names what was asked
            raise
    if isinstance(res, dict):
        res = dict(res, identifier_form=form)
        if form == "without_accents":
            res["warnings"] = [*(res.get("warnings") or []), (
                "Not found under the slug as given (with its accents): found under its "
                "accent-free form — use that form for this profile from now on.")]
    return res


def _slim(payload, fields: Optional[list[str]] = None,
          text_max_chars: Optional[int] = None,
          *, keep_always: tuple[str, ...] = ("id", "social_id")):
    """Slim down an Unipile list envelope — field projection + text truncation.

    Why (signal #281): `limit=10` on a member's posts returns 55 to 75 KB — image URLs
    in triplicate, urns, share tokens — for a need that is almost always
    "sweep X's latest posts and see whether one fits". The payload fell back to a
    file on every call, so a second tool (jq) was needed to sort. With a
    projection and a text excerpt, triage fits in ONE light call.

    Touches ONLY the items: the envelope (`cursor`, `total_count`) is preserved, otherwise
    pagination would break. `fields` always keeps enough to ADDRESS the item afterwards
    (`keep_always` — `id`/`social_id` for a raw Unipile item, `urn` for a feed
    post): projecting until the result is unusable would be
    worse than returning everything."""
    if not isinstance(payload, dict) or not isinstance(payload.get("items"), list):
        return payload
    if not fields and not text_max_chars:
        return payload
    keep = set(fields or ()) | set(keep_always) if fields else None

    def _one(it):
        if not isinstance(it, dict):
            return it
        out = {k: v for k, v in it.items() if k in keep} if keep else dict(it)
        for champ in _TEXTUAL_FIELDS:
            v = out.get(champ)
            if text_max_chars and isinstance(v, str) and len(v) > text_max_chars:
                out[champ] = v[:text_max_chars] + "…"
                out[f"{champ}_truncated"] = True
        return out

    payload = dict(payload)
    payload["items"] = [_one(i) for i in payload["items"]]
    if "data" in payload and isinstance(payload.get("data"), list):
        payload["data"] = payload["items"]   # `_norm` aliases both: keep consistent
    return payload


def _page_de_messagerie(page, fields: Optional[list[str]],
                        text_max_chars: Optional[int]):
    """A messaging page (threads or messages) slimmed on request (#1353).

    A daily sweep of replies needs, per thread, its id, name, date, last sender and an
    excerpt: the full `last_message.text` made a page of 20 threads weigh ~100,000
    characters. Opt-in — nothing changes without `fields`/`text_max_chars`:
    - `fields`: kept keys; a dotted one (`last_message.sender_id`) keeps that sub-key
      of the object. `id` always stays (to chain `op="read"`). A key no item carries
      is refused, naming the keys present — never silently dropped;
    - `text_max_chars`: excerpt of `text` and `last_message.text`, the cut marked
      (`text_truncated`).
    The page then comes as ONE list (`items`) and ONE cursor (`cursor`): oto-core serves
    both twice (`data`, `next_cursor`), which doubled the weight."""
    if not fields and text_max_chars is None:
        return page
    if text_max_chars is not None and text_max_chars <= 0:
        raise McpError(ErrorData(code=INVALID_PARAMS, message=(
            "`text_max_chars` must be > 0 (omit it for the full text).")))
    if fields is not None and not fields:
        raise McpError(ErrorData(code=INVALID_PARAMS, message=(
            "`fields` is an empty list: omit it for every field, or name the keys.")))
    if not isinstance(page, dict):
        return page
    items = page.get("items")
    if not isinstance(items, list):
        items = page.get("data") if isinstance(page.get("data"), list) else []
    out = {k: v for k, v in page.items() if k not in ("data", "next_cursor", "items")}
    if "cursor" not in out and "next_cursor" in page:
        out["cursor"] = page["next_cursor"]

    def _tronque(obj: dict) -> dict:
        v = obj.get("text")
        if text_max_chars and isinstance(v, str) and len(v) > text_max_chars:
            obj = {**obj, "text": v[:text_max_chars] + "…", "text_truncated": True}
        return obj

    def _un(it):
        if not isinstance(it, dict):
            return it
        it = _tronque(it)
        if isinstance(it.get("last_message"), dict):
            it = {**it, "last_message": _tronque(it["last_message"])}
        if not fields:
            return it
        garde: dict = {"id": it["id"]} if "id" in it else {}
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

    if fields and items:
        def _porte(it, f):
            tete, _, queue = f.partition(".")
            if not isinstance(it, dict) or tete not in it:
                return False
            return not queue or (isinstance(it[tete], dict) and queue in it[tete])
        inconnues = [f for f in fields if not any(_porte(it, f) for it in items)]
        if inconnues:
            presentes = sorted({k for it in items if isinstance(it, dict) for k in it})
            raise McpError(ErrorData(code=INVALID_PARAMS, message=(
                f"`fields`: key(s) absent from every item of the page: {inconnues}. "
                f"Keys present: {presentes} (a sub-key is named `parent.key`).")))
    out["items"] = [_un(i) for i in items]
    return out


# The v2 relations endpoint nests the person under `user` (`{id, object, created_at,
# user: {id, display_name, public_identifier, first_name, last_name, profile_url,
# description}}`, observed 2026-11-21), while this tool documents a FLAT connection
# with `member_id`, `name` and `headline`. Projecting the nested shape refused every
# documented key ("absent from all connections… Keys present: created_at, id, object,
# user"): an hourly agent failed on each run. The fix is ADDITIVE: `user` stays as
# upstream sends it (an agent reading `items[].user.display_name`, or projecting
# `fields=["user"]`, is unchanged), and the documented keys are added beside it.
_RELATION_ALIASES = {"member_id": "id", "name": "display_name", "headline": "description"}


def _relation_a_plat(it):
    """One connection with the documented flat keys ADDED: the `user` keys lifted to
    the top (never over a key the relation carries: its own `id`/`object` stay), plus
    the v1 names (`member_id` = the person's id, `name`, `headline`). `user` is kept.
    An item without a `user` object (v1, a test double) is returned as is."""
    if not isinstance(it, dict) or not isinstance(it.get("user"), dict):
        return it
    user = it["user"]
    plat = dict(it)
    for k, v in user.items():
        if k not in ("id", "object"):
            plat.setdefault(k, v)
    for v1, v2 in _RELATION_ALIASES.items():
        if v1 not in plat and user.get(v2) is not None:
            plat[v1] = user[v2]
    return plat


def _porte_relation(it, f: str) -> bool:
    tete, _, queue = f.partition(".")
    if not isinstance(it, dict) or tete not in it:
        return False
    return not queue or (isinstance(it[tete], dict) and queue in it[tete])


def _projette_relation(it: dict, fields: list) -> dict:
    """The named keys of one connection; `parent.key` keeps the nesting (as `_slim`
    does), and `member_id` is always kept."""
    garde: dict = {"member_id": it["member_id"]} if "member_id" in it else {}
    for f in fields:
        tete, _, queue = f.partition(".")
        if not _porte_relation(it, f):
            continue
        if not queue:
            garde[tete] = it[tete]
        else:
            sous = garde.get(tete) if isinstance(garde.get(tete), dict) else {}
            garde[tete] = {**sous, queue: it[tete][queue]}
    return garde


def _page_de_relations(page, fields: Optional[list] = None):
    """A page of 1st-degree connections, without the duplicated envelope, projected if requested.

    oto-core `_norm` returns the list TWICE (`data` and `items`, same content) and the
    cursor twice (`next_cursor` and `cursor`). The projection only touched
    `items`: `data` went out INTACT next to a projected `items` — nothing was
    slimmed, and a misnamed key returned an array of empty objects that read
    as data loss (#91, feedback 731). So we serve ONE list (`items`)
    and ONE cursor (`cursor`), projected together.

    `member_id` is always kept: it is the deduplication key that the
    description prescribes, projecting until it is lost would make the export unusable.
    A requested field that NO item on the page carries is refused, naming the
    keys present — never silently dropped. A sub-key is named `parent.key`
    (`user.display_name`) and keeps its nesting."""
    if not isinstance(page, dict):
        return page
    out = {k: v for k, v in page.items() if k not in ("data", "next_cursor")}
    items = page.get("items")
    if not isinstance(items, list):
        items = page.get("data") if isinstance(page.get("data"), list) else []
    if "cursor" not in out and "next_cursor" in page:
        out["cursor"] = page["next_cursor"]
    items = [_relation_a_plat(it) for it in items]
    if fields:
        inconnues = [f for f in fields if not any(_porte_relation(it, f) for it in items)]
        if items and inconnues:
            presentes = {k for it in items if isinstance(it, dict) for k in it}
            raise McpError(ErrorData(
                code=INVALID_PARAMS,
                message=(f"`fields`: key(s) absent from all connections on the "
                         f"page: {inconnues}. Keys present: {sorted(presentes)} "
                         f"(a sub-key is named `parent.key`).")))
        items = [_projette_relation(it, fields) for it in items if isinstance(it, dict)]
    out["items"] = items
    return out


def _shape_feed(payload: dict, fields: Optional[list[str]],
                text_max_chars: Optional[int]) -> dict:
    """Fit the feed page to the size of a tool result (signal #384).

    Three regimes, and the result ALWAYS SAYS which one applies:
    - `fields` omitted → the triage view `_FEED_DEFAULT_FIELDS`;
    - `fields=["*"]` → all the post's fields (path to the raw post);
    - `fields=[…]` → exactly those fields (the `urn` always stays, an unknown field
      is flagged without blocking).

    The `projection` block is set only if something was trimmed: it names what is
    missing and how to get it, so that a default that summarizes never becomes a
    default that hides."""
    items = payload["items"]
    present = {k for it in items if isinstance(it, dict) for k in it}

    if fields is not None and not fields:
        # Neither "everything", nor "nothing", nor the triage view: ambiguous request. We refuse
        # instead of choosing in the caller's place (a swallowed `fields=[]` would return
        # SILENTLY more than the default, the opposite of the intent).
        raise McpError(ErrorData(code=INVALID_PARAMS, message=(
            "`fields` is an empty list: omit it for the triage view, pass the "
            "wanted fields, or `['*']` for all the post's fields.")))
    if text_max_chars is not None and text_max_chars <= 0:
        # Same trap: 0 is falsy in Python, hence "no limit" — the opposite
        # of what whoever writes `text_max_chars=0` is asking for.
        raise McpError(ErrorData(code=INVALID_PARAMS, message=(
            "`text_max_chars` must be > 0 (or `None` for the full text) — "
            "`0` does not mean \"no text\".")))

    if fields is None:
        keep: Optional[list[str]] = list(_FEED_DEFAULT_FIELDS)
    elif "*" in fields:
        keep = None
    else:
        keep = list(fields)

    out = _slim(payload, keep, text_max_chars, keep_always=_FEED_ADDRESSING)

    rendered = {k for it in out["items"] if isinstance(it, dict) for k in it}
    omitted = sorted(present - rendered)
    if omitted or text_max_chars:
        out["projection"] = {
            "omitted_fields": omitted,
            "text_max_chars": text_max_chars,
            "hint": "triage view. All fields: fields=['*'] — full text: "
                    "text_max_chars=None — a whole post: op='get' (post_id=<urn>).",
        }
    if fields and keep is not None:
        unknown = [f for f in fields if f not in present]
        if unknown and items:
            out["warning"] = (
                "`fields` entries unknown in the feed posts: "
                f"{', '.join(unknown)} — check the spelling (absent from the result)")
    return out


def _feed(client, limit: Optional[int], cursor: Optional[str],
          fields: Optional[list[str]], text_max_chars: Optional[int]) -> dict:
    """A page of the feed, read LIVE from Unipile (oto#156) — nothing is written.

    One call = one Voyager request, under the same rate-limit discipline as any
    LinkedIn read (`_scrape`). The page is sorted by publication date in
    memory; the next one is requested with the returned `cursor`, never by a page number
    (LinkedIn paginates by token). An unreadable envelope RAISES: returning it as an
    empty page would read as "nothing new" where upstream changed shape."""
    count = 20 if limit is None else limit
    if count < 1:
        raise McpError(ErrorData(code=INVALID_PARAMS, message=(
            f"op='feed': `limit` must be ≥ 1 (got {count}).")))
    page = _scrape(_actor_key(), lambda: client.get_feed(
        count=count, cursor=cursor, sort_order=_FEED_SORT_ORDER), client)
    if "_raw" in page:
        raise McpError(ErrorData(code=INTERNAL_ERROR, message=(
            "The LinkedIn feed returned an unexpected structure (no `elements`): "
            "nothing is readable on this page. Try again later; if it persists, "
            "report it (`feedback`).")))
    items = sorted(page.get("items") or [],
                   key=lambda it: it.get("posted_at") or "", reverse=True)
    return _shape_feed({"items": items, "cursor": page.get("cursor"),
                        "count": len(items)}, fields, text_max_chars)


# Unipile channels: front key → DB provider. Single source of the channel list
# (consumed by status_for; mirrored on the front side in ConnectorHostedWidget).
# X (TWITTER) and Messenger (MESSENGER) removed on 2026-09-15: the Unipile v2 API does not
# serve them (absent from createAuthLink), their connection could not succeed.
UNIPILE_CHANNELS = {
    "linkedin": "LINKEDIN", "whatsapp": "WHATSAPP", "telegram": "TELEGRAM",
    "instagram": "INSTAGRAM",
}


def _channels_from(accts_by_provider: dict, all_by_provider: "dict | None" = None,
                   default_by_provider: "dict | None" = None) -> dict:
    """Build the channels dict from the accounts indexed by DB provider.

    The top-level fields describe ONE account — the one served by default — as they
    always did. `accounts` lists every account of the channel (several accounts per
    channel), the default marked; one entry when there is a single account."""
    all_by_provider = all_by_provider or {}
    default_by_provider = default_by_provider or {}

    def _ch(provider: str) -> dict:
        a = accts_by_provider.get(provider)
        defaut = (default_by_provider[provider] if provider in default_by_provider
                  else (a["account_id"] if a else None))
        tous = all_by_provider.get(provider) or ([a] if a else [])
        return {
            "connected": a is not None,
            "account_id": a["account_id"] if a else None,
            "account_name": a.get("account_name") if a else None,
            "connected_at": str(a["connected_at"]) if a else None,
            "accounts": [{"account_id": x["account_id"],
                          "account_name": x.get("account_name"),
                          "connected_at": str(x["connected_at"]),
                          "is_default": x["account_id"] == defaut} for x in tous],
        }
    return {front: _ch(prov) for front, prov in UNIPILE_CHANNELS.items()}


def status_for(sub: str, *, org=access._UNSET, group=access._UNSET) -> dict:
    """Per-user Unipile state: connected channels + unlocked option + key mode.
    SINGLE SOURCE consumed by `/api/me/unipile` (user-facing). BYO (own
    user/group/org key) ⇒ option open (the user manages their own instance). Otherwise the
    hosted-messaging option must have been granted to the org by an admin (comp).
    Explicit `org`/`group` = a THIRD PARTY's state against their own context, without the
    requester's view-as/session context (anti-leak, see access._UNSET).
    Member scope (ADR 0033 B4): `channels` = the channels linked to THIS org (the binding
    is a per-org act — explicit model, end of the silent fallback #221).
    `elsewhere` = the PROPOSAL: channels not linked here for which the sub has a live
    platform seat in another org (same shared key ⟹ adoptable at connect)."""
    o = access.current_org(sub) if org is access._UNSET else org
    mode = access.credential_mode_for(sub, "unipile", org=org, group=group)
    byo = mode in access.BYO_MODES
    subscribed = access.option_open(sub, "unipile", org=org, group=group)  # single source (byo OR option)
    all_accts = db.list_unipile_accounts(sub)
    ici: dict = {}
    for a in all_accts:
        if a.get("org_id") == o:
            ici.setdefault(a["provider"], []).append(a)
    # The account described per channel = the one served by default (several accounts per
    # channel): the default chosen by the member, when it is one of these accounts, else
    # the main one (`db.default_unipile_account`) — never an added one by office.
    accts = {}
    defauts = {}
    for prov, rows in ici.items():
        d = db.default_unipile_account(rows)
        op = (db.get_operated_account(sub, prov)
              if len(rows) > 1 or d is None else None)
        if op and op.get("owner_sub") == sub:
            d = next((r for r in rows if r["account_id"] == op["account_id"]), d)
        if d is not None:
            accts[prov] = d
            defauts[prov] = d["account_id"]
        else:
            # Accounts, none designated: the channel IS connected — describe the
            # oldest, and mark none as the default.
            accts[prov] = rows[0]
            defauts[prov] = None
    # Adoption possible? (platform mode = same key everywhere; the option gates the connect)
    elsewhere: dict = {}
    if mode == "platform" and subscribed:
        for a in sorted((x for x in all_accts
                         if x.get("platform_seat") and x.get("org_id") != o),
                        key=lambda x: str(x.get("connected_at") or ""), reverse=True):
            if a["provider"] not in accts:
                elsewhere.setdefault(a["provider"], {
                    "account_id": a["account_id"],
                    "account_name": a.get("account_name"),
                    "org_id": a.get("org_id"),
                })
    front_by_provider = {prov: front for front, prov in UNIPILE_CHANNELS.items()}
    return {
        "subscribed": subscribed,   # option unlocked (BYO or admin comp) — gates "connect"
        "mode": mode,  # user|group|org|platform|over_quota|forbidden (origin of the key)
        "byo": byo,
        "channels": _channels_from(accts, ici, defauts),
        # Several accounts per channel can be connected HERE (`add_account`): the
        # database has the slot key (`db.slots_ouverts`) and the option is open. The
        # front shows « Add another account » only on this — a backend without it
        # would REPLACE the connected account instead.
        "multi_account": bool(subscribed) and db.slots_ouverts(),
        # per front channel: the sub's account connected ELSEWHERE, adoptable here in one click
        # (the Connect button adopts on the backend side — the UI can announce it).
        "elsewhere": {front_by_provider[p]: v for p, v in elsewhere.items()
                      if p in front_by_provider},
    }


def account_status(provider: str = "LINKEDIN",
                   account_id_hint: "str | None" = None) -> dict:
    """"Is my {provider} account connected, and is its session alive?"

    Born from signal **#452** (org 2, 14/08/2026). The NAME `linkedin_unipile_account`
    promises the account's state; the tool only served the premium slate (Recruiter /
    Sales Navigator contracts). An agent that came to check "is my LinkedIn
    connected?" invented `op='status'`, got an `invalid_arguments` (call
    248959, args `{op:'status'}`) and concluded "not connected" — while the channel
    was, and a user reported "it doesn't work".

    Two constraints, both drawn from this failure mode:

    - **It ANSWERS, it does not raise.** With no linked account, `unipile_client()` raises
      an McpError: building the status on it would have replaced a false negative with an
      error, i.e. changed nothing. Here, "not connected" is an ANSWER.
    - **It resolves like a real call.** `resolve_operated_account_id` is
      exactly what `unipile_client()` goes through (pin `_account=`, granted account #55,
      the org's own account) — so "status says connected" implies
      "a call will find an account". Any other reading would recreate the card that
      reassures while the calls fail.

    `connected` ≠ `alive`: an account stays LINKED in the database while its session is
    dead (checkpoint, rotated cookie — #236), and that is precisely the state where a green
    card misleads the most. `alive=None` = probe unavailable, not "dead".

    **It LINKS, like `GET /api/me/unipile`.** There is no webhook any more (#581): a
    freshly connected account is only attached by `reconcile_pending`, under the
    sub that requested the link. The REST side does it on every status read; the
    agent side did it NOWHERE — an onboarding started by
    `unipile_connect_start` could therefore only succeed if the person reopened their
    card in a dashboard within the hour (experienced: org 270, 2026-09-03/14). No-op
    without a pending (no network call), never fatal. When nothing was linked, the
    established reason surfaces in `binding` — `no_candidate` used to be silent everywhere.

    `account_id_hint` = the `account_id` that the flow's return page carries in
    its address, relayed by the agent: it is the PROOF that the agent side lacks
    (oto#247). Without it, only a reconnection of the person's own account (a dead row)
    is linked: a NEW account is refused (`proof_required`), since the pending row says who
    asked for the link, not who went through it.
    """
    from .. import unipile_connect
    from ..connectors import identities as connector_identities
    from ..connectors import readiness as connector_readiness

    sub = access.current_user_sub_or_raise()
    org = access.current_org(sub)
    front = {p: f for f, p in UNIPILE_CHANNELS.items()}.get(provider, provider.lower())

    binding = None
    try:
        binding = unipile_connect.reconcile_pending(sub, account_id=account_id_hint)
    except Exception:  # noqa: BLE001 — opportunistic reconciliation, never blocking
        logger.warning("unipile account_status: best-effort reconcile failed",
                       exc_info=True)

    try:
        account_id = connector_identities.resolve_operated_account_id(sub, provider)
        pointer_error = None
    except ValueError as e:
        # Orphaned "operated identity" pointer (revoked grant, account disconnected by
        # its owner): a real call RAISES here. The status REPORTS it instead —
        # it is exactly the kind of state one comes to ask it about.
        account_id, pointer_error = None, str(e)

    label = None
    if account_id:
        label = next((a.get("account_name") for a in db.list_unipile_accounts(sub)
                      if a.get("account_id") == account_id), None)
        if label is None:
            granted = db.granted_accounts_for(sub, provider) or {}
            g = granted.get(account_id)
            label = (g or {}).get("account_name") if isinstance(g, dict) else None

    alive = None
    if account_id:
        try:
            alive = bool(unipile_client(provider).account_alive(account_id))
        except Exception:
            # Probe unavailable ≠ dead session: we return `alive=None` and say so,
            # rather than announcing an outage we did not observe.
            logger.warning("unipile liveness probe unavailable (%s)", provider,
                           exc_info=True)

    out = {"connected": account_id is not None, "account_id": account_id,
           "account_name": label, "channel": provider, "alive": alive}
    # Several accounts on this channel here: all of them, the served one marked — an
    # agent picks another for one call with `_account=<account_id>`.
    mine = connector_identities.comptes_du_canal_ici(sub, provider)
    if len(mine) > 1:
        out["accounts"] = [{"account_id": a["account_id"],
                            "account_name": a.get("account_name"),
                            "is_default": a["account_id"] == account_id} for a in mine]

    if account_id is None and isinstance(binding, dict) and not binding.get("bound"):
        # The reason for THIS channel: a failed WhatsApp request is not reported on the
        # LinkedIn status. Reasons without a channel (key, unreachable provider) apply
        # to all; `no_pending` is not a failure.
        motif = next((m for m in binding.get("pendings") or []
                      if (m.get("provider") or "").upper() == provider), None)
        if motif is None and binding.get("reason") in ("no_credential",
                                                         "provider_unreachable"):
            motif = binding
        if motif is not None:
            out["binding"] = {"reason": motif.get("reason"),
                              "detail": motif.get("detail")}
    if account_id is None:
        # The missing step comes from the SHARED seam (option closed? no key? just
        # a channel to link?) — the same answer as the connector card, not a
        # second version that would diverge.
        # Diagnose the CHANNEL, not the account: since the split, the activation, ACL
        # and selection that can block THIS channel are ITS OWN. The "key"
        # layer, for its part, goes up to the carrier account — `readiness.diagnose` does it
        # itself (`credential_provider`), so the message names the right card.
        canal_con = providers.connector_for_hosted_channel(provider)
        nom = canal_con.name if canal_con else "unipile"
        # #1342: an own account linked in another org is named, with its gesture —
        # never « connect your account » for an account that exists.
        ailleurs = ([] if pointer_error
                    else connector_identities.comptes_dans_une_autre_org(sub, provider))
        if ailleurs:
            out["elsewhere"] = ailleurs[0]
            out["next_step"] = ailleurs[0]["next_step"]
            return out
        diag = connector_readiness.diagnose(
            sub, nom, org=org, group=access.current_group(sub))
        out["next_step"] = pointer_error or (
            diag.next_step if diag is not None
            else connector_readiness.no_identity_step(sub, nom, "account", org=org))
    elif alive is False:
        out["next_step"] = (
            f"The {front} account is linked, but its session is DEAD on the "
            f"provider side (checkpoint, changed password, revoked cookie): every "
            f"call will fail. Reconnect it via `unipile_connect_start`.")
    return out


def _status_pending_action(sub: str, org, group, entry: dict):
    """`status_hints` hook (generic seam, batch 2): the key resolves and the option is
    open, but NO channel is linked → the missing step is "Connect a
    channel". The hosted-account specificity stays HERE, not in the common model."""
    if entry.get("mode") == "forbidden":
        return None   # no key → the "to connect"/"option" verdicts are enough
    st = status_for(sub, org=org, group=group)
    if not st["subscribed"]:
        return None   # option closed → the front already renders "option required"
    if any(ch["connected"] for ch in st["channels"].values()):
        return None
    return "Connect a channel"


status_hints.register("unipile", _status_pending_action)

# The step that VERIFIES an available LinkedIn (oto-backend#1112): the catalogue says
# "an account is linked", never "its session is alive" — it is `op=status` that knows.
# Two agents said "your LinkedIn is not connected" without having called it.
status_hints.register_verify_step(
    "linkedin_unipile",
    "Available, not yet verified alive: `linkedin_unipile_account(op='status')` "
    "returns `connected` and `alive` (session alive at the provider) — to be called "
    "BEFORE saying that LinkedIn is not connected.")


def _channel_pending_action(canal: str, libelle: str):
    """`status_hints` hook for ONE channel card (split of 2026-08-28).

    The account key resolves and the option is open, but THIS channel is not linked →
    the missing step is "connect your X account". Before the split, the hook was
    set on `unipile` and said "Connect a channel" as long as NONE of the six
    was: it went silent as soon as the first was connected, so someone who had
    LinkedIn was never told they still had WhatsApp to plug in. One
    card per channel makes the question askable channel by channel — and the answer useful.

    (Closed over `canal` by a factory rather than by a loop closure: six
    hooks closing over the iteration variable would all say the last one.)"""

    def hook(sub: str, org, group, entry: dict):
        if entry.get("mode") == "forbidden":
            return None   # no key → "to connect"/"option" are already enough
        st = status_for(sub, org=org, group=group)
        if not st["subscribed"]:
            return None   # option closed → the front already renders "option required"
        if st["channels"].get(canal, {}).get("connected"):
            return None
        return f"Connect your {libelle} account"

    return hook


# One hook per channel card. `unipile` has none left: its card sets a KEY, it has
# no button to connect anything — a "Connect a channel" there would be
# an instruction with no action.
for _con in providers.REGISTRY.values():
    if _con.hosted_channel:
        status_hints.register(_con.name,
                              _channel_pending_action(_con.hosted_channel.lower(),
                                                      _con.label))
del _con


def _par_canal(accts) -> dict:
    """Accounts grouped by DB provider, in listing order — the main account first
    (`db.list_unipile_accounts`), so `rows[0]` is the one an admin sheet describes."""
    out: dict = {}
    for a in accts:
        out.setdefault(a["provider"], []).append(a)
    return out


def admin_status_by_org(sub: str, orgs: list) -> list:
    """Messaging state **per org** for the admin sheet (a user can be in N orgs;
    the option is PER ORG). `orgs` = `org_store.list_orgs_for_user(sub)`.
    For each org: option/mode computed AGAINST THAT org + the channels attached to it
    (`unipile_accounts.org_id`). Accounts attached to an org outside their list fall
    into an "(outside their orgs)" block."""
    accts = db.list_unipile_accounts(sub)
    out = []
    for o in orgs:
        oid = o["org_id"]
        mode = access.credential_mode_for(sub, "unipile", org=oid)
        byo = mode in access.BYO_MODES
        tous = _par_canal(a for a in accts if a.get("org_id") == oid)
        by = {p: rows[0] for p, rows in tous.items()}
        out.append({
            "org_id": oid, "org_name": o.get("name"), "is_active": bool(o.get("is_active")),
            "subscribed": access.option_open(sub, "unipile", org=oid),  # single source
            "mode": mode, "byo": byo,
            "channels": _channels_from(by, tous),
            # Through the seam, never through the sources. `org_comp` = the org's declared
            # right (any source). `user_comp` = the person's account mark,
            # shown for the record — it opens nothing. `subscribed` also counts a
            # right row set on the person (`has_option`, ADR 0070 §7).
            "option_source": {
                "user_comp": access.user_has_option(sub, "unipile"),
                "org_comp": access.org_has(oid, "unipile"),
            },
        })
    member = {o["org_id"] for o in orgs}
    tous_orphelins = _par_canal(a for a in accts if a.get("org_id") not in member)
    orphans = {p: rows[0] for p, rows in tous_orphelins.items()}
    if orphans:
        out.append({
            "org_id": None, "org_name": "(outside their orgs)", "is_active": False,
            "subscribed": None, "mode": None, "byo": None,
            "channels": _channels_from(orphans, tous_orphelins), "option_source": None,
        })
    return out


def _project_operated_account(anon, provider: str) -> str:
    """Account to operate on a PUBLISHED MCP endpoint (ADR 0032) — no `sub`.

    The secret of a published endpoint authenticates the PROJECT, not a person: the
    per-member resolution (`resolve_operated_account_id`) has nothing to hook onto and
    raised "Unauthenticated". As a result, a project shared with a third party lost
    LinkedIn — half the contacts of an enrichment mission — and the only
    alternative was to hand over a NOMINAL `oto_` token, which carries the entire
    organization (356 tools, `email_send`, `data_delete_datastore`): indefensible before the
    compliance of a client under a processing contract.

    The missing information already existed: the project DECLARES its connector identities
    (`project_links.identity_ref`). We use it — that is what makes the project secret a
    truly restricted token: a project's perimeter, under the identities it declares.

    Two guards, both necessary:
    - **membership** — the identity must be a LIVE account of the org that owns the
      project. The shared Unipile key addresses the platform's whole subscription: without this
      cross-check, a project link naming any `acc_…` would make a public endpoint
      act under another tenant's LinkedIn.
    - **channel** — the `provider` filter replaces here the rule "several bindings ⇒
      ambiguous, we give up": a project that declares LinkedIn AND WhatsApp under the same
      `unipile` connector says nothing ambiguous, it declares two channels.

    Never a fallback: neither on another account of the org, nor on the first of the subscription.
    A message sent under the wrong identity is irreversible, and the share's recipient
    has no way to notice."""
    # ⚠️ TWO link names to read since the split of 2026-08-28. A link written
    # BEFORE names the `unipile` connector (there was only one, and the channel
    # filter below was enough to lift the ambiguity); a link written SINCE, from
    # the channel's card, names the channel. Reading only one of the two breaks half
    # the projects — the old or the new ones depending on the name chosen — and breaks it
    # silently, since the absence of a link is rendered as "this project declares no
    # account". The links are deliberately NOT migrated: they carry an
    # identity chosen by a person, and both names remain true.
    canal_con = providers.connector_for_hosted_channel(provider)
    noms_de_lien = ["unipile"] + ([canal_con.name] if canal_con else [])
    declared = [a for nom in noms_de_lien
                for a in access.project_declared_identities(nom, anon.project_id)]
    if not declared:
        raise McpError(ErrorData(
            code=INVALID_PARAMS,
            message=(f"This shared project declares no {provider.title()} account. Its "
                     "owner must link the connector WITH an identity "
                     f"(`oto_project op=link target_type=connecteur "
                     f"target_ref={noms_de_lien[-1]} identity_ref=<account_id>`) so "
                     "that the endpoint can act.")))
    # Deduplicated (stable order): a project that declares the SAME identity under the
    # two link names declares ONE account, not two — without this the
    # "several accounts ⟹ I don't guess" safeguard would fire on a
    # perfectly unambiguous project, simply because it was linked after the split.
    joignables = db.org_unipile_account_ids(anon.org_id, provider)
    usable = list(dict.fromkeys(a for a in declared if a in joignables))
    if not usable:
        raise McpError(ErrorData(
            code=INVALID_PARAMS,
            message=(f"The {provider.title()} account declared by this project is not (or "
                     "no longer) a connected account of the owning organization — "
                     "disconnected, or linked to another organization. No fallback to "
                     "another account: the owner must restore the link.")))
    if len(usable) > 1:
        raise McpError(ErrorData(
            code=INVALID_PARAMS,
            message=(f"This project declares {len(usable)} {provider.title()} accounts "
                     f"({', '.join(sorted(usable))}). A published endpoint has no one to "
                     "ask which one: the owner must keep only one for "
                     "this channel.")))
    # `_account=` stays readable on this surface (the axis does not ask for a `sub`). We do NOT
    # silently ignore it — swallowing a context token makes the call act under a different
    # identity than the one requested, the failure mode that the `_` prefix fixed
    # (#250): we accept it if it restates the project's identity, we refuse otherwise. The
    # recipient of a share does not choose under which account they operate.
    pin = session_org.current_call_account()
    if pin and pin != usable[0]:
        raise McpError(ErrorData(
            code=INVALID_PARAMS,
            message=("`_account=` is not admissible on a published project endpoint: "
                     "the identity comes from the project, not from the caller. Remove the token.")))
    return usable[0]


def _refus_identite(e: ValueError):
    """The protocol error of an identity that cannot be operated. A loan held back by
    its lender's pause (#898) carries its code there (`lender_suspended`), so that an
    agent can tell it from a revocation without reading the sentence."""
    code = getattr(e, "code", None)
    return ErrorData(code=INVALID_PARAMS, message=str(e),
                     **({"data": {"code": code, "retryable": False}} if code else {}))


def unipile_client(provider: str = "LINKEDIN"):
    """The user's Unipile client for a channel (LINKEDIN, WHATSAPP, …).

    Shared key (org) + per-user account_id PER CHANNEL: each acts as
    THEMSELVES under the common Unipile subscription. NO fallback: without a connected
    account_id for this channel, the oto-core client would fall back to the subscription's
    1st account → **cross-user impersonation** (security audit 2026-06-18). We require the
    per-user credential, otherwise an actionable McpError. Reused by tools/whatsapp.py.

    ONLY exception (#55): an account GRANTED by its owner
    (`connector_account_grants`, revalidated on EVERY call — immediate revocation),
    resolved by `connector_identities.resolve_operated_account_id`. Limitation: if
    the owner is on a DIFFERENT Unipile key than the grantee (personal BYO ≠ shared
    key), the Unipile API will answer 404 on the account_id — error surfaced as
    is (the resolved key is independent of the account).
    """
    from oto.tools.unipile import make_unipile_client
    from .. import subdomain_project
    from ..connectors import identities as connector_identities
    # Resolution under the CHANNEL's connector (split of 2026-08-28), not under
    # `unipile`: this is what routes the call through THAT CHANNEL's gates (the
    # gates apply to the name the resolution receives). The KEY stays the account's: the delegation
    # (`Connector.credential_of`) brings it back to `unipile` in the cascade.
    # Channel outside the registry ⟹ we fall back to the carrier (previous behavior).
    canal_con = providers.connector_for_hosted_channel(provider)
    rc = access.resolve_credential(canal_con.name if canal_con else "unipile",
                                   want="auto")
    anon = subdomain_project.current_anon_context()
    if anon is not None:
        return make_unipile_client(
            api_key=rc.key, dsn=(None if rc.is_platform else rc.config.get("dsn")),
            account_id=_project_operated_account(anon, provider), provider=provider)
    sub = access.current_user_sub_or_raise()
    sans_defaut = None
    try:
        account_id = connector_identities.resolve_operated_account_id(sub, provider)
    except connector_identities.SansCompteParDefaut as e:
        # Own accounts here, none by default: a project that pins one of them
        # designates it (below) — the refusal only stands when nothing does.
        account_id, sans_defaut = None, e
    except ValueError as e:  # operated pointer revoked/disconnected → explicit error
        raise McpError(_refus_identite(e))
    # Project pin (#57): if the active project pins an unipile account, it takes precedence over the
    # per-channel default — BUT only if it belongs to THIS user IN THIS org
    # (anti-impersonation + member scope ADR 0033) OR is granted to them by its owner
    # (#55, live grant re-checked at this call), AND to the requested channel. Otherwise default (fail-soft).
    org = access.current_org(sub)
    # Same name duality as on the anonymous path (see `_project_operated_account`):
    # the channel first — a link set from ITS card is the most specific —, the
    # account then for the links from before the split.
    canal_con = providers.connector_for_hosted_channel(provider)
    pinned = ((access.project_pinned_identity(canal_con.name) if canal_con else None)
              or access.project_pinned_identity("unipile"))
    if pinned and (
        any(a.get("account_id") == pinned and a.get("provider") == provider
            and a.get("org_id") == org
            for a in db.list_unipile_accounts(sub))
        or pinned in db.granted_accounts_for(sub, provider)
    ):
        account_id = pinned
    elif pinned:
        # The project pins an account LENT by a paused account (#898): neither the
        # fallback to the default (we would act under a different identity than the one the
        # project declares), nor a mute refusal — the named refusal.
        try:
            connector_identities.refuser_si_preteur_en_pause(sub, provider, pinned)
        except ValueError as e:
            raise McpError(_refus_identite(e))
    if not account_id and sans_defaut is not None:
        raise McpError(_refus_identite(sans_defaut))
    if not account_id:
        # #1342 (option C of 27/10/2026): the caller's OWN account of this channel is
        # linked in another of their orgs and adoptable here → say so, with the gesture.
        # « Connect your account » sent people to a new pairing (a second session at the
        # provider) for an account that already exists.
        ailleurs = connector_identities.comptes_dans_une_autre_org(sub, provider)
        if ailleurs:
            raise McpError(ErrorData(
                code=INVALID_PARAMS, message=ailleurs[0]["next_step"],
                data={"code": connector_identities.CODE_AUTRE_ORG, "retryable": False}))
        # The page comes from the account's PRODUCT: a client of a third-party tenant sent
        # to us creates a second account there, and nothing links any more (see
        # `unipile_connect.connections_page`). Without a declared page, no address —
        # the agent step, for its part, exists everywhere.
        from .. import unipile_connect
        page = unipile_connect.connections_page(sub, org)
        raise McpError(ErrorData(
            code=INVALID_PARAMS,
            message=f"Connect your {provider.title()} account"
                    + (f" at {page}" if page else "")
                    + " (or via `unipile_connect_start`) before using these tools."))
    # DSN taken from the resolved credential's config (default api.unipile.com on the
    # oto-core side). Platform key → client default (it reads no env).
    dsn = None if rc.is_platform else rc.config.get("dsn")
    # `provider` = the CHANNEL of the operated account. It is not only documentation: Unipile v2
    # messaging has two endpoint shapes (per inbox for LinkedIn, flat
    # for the other five channels) and upstream answers 501 to the wrong one. Without it,
    # oto-core assumes LinkedIn and pays a 501 round trip before recovering.
    return make_unipile_client(api_key=rc.key, account_id=account_id, dsn=dsn,
                               provider=provider)


def _verify(fields: dict, config: dict | None = None) -> None:
    """Unipile connection probe (#133): `list_accounts()` on the resolved key.

    Tests the auth AND the content in one go — an account-agnostic endpoint so no
    need for an account_id. We distinguish three cases:
    - key absent → actionable message (should not happen: `_fields_for`
      resolves the credential upstream, but we keep the safeguard);
    - dead / refused key → `UnipileError` (401/4xx) left to bubble up as is
      (its message = the probe's error feedback);
    - valid key but NO connected account → distinct from a broken listing, we raise
      a message that points to the dashboard's hosted-auth."""
    from oto.tools.unipile import make_unipile_client

    # ⚠️ The field derived from `secret_kind="api_key"` is named `key` (see
    # providers.secret_fields) — reading `api_key` here made the probe BLIND
    # (systemic "key absent" whatever the vault, experienced 2026-07-08:
    # wrongly diagnosed as a missing platform key).
    api_key = fields.get("key")
    if not api_key:
        raise ValueError("Unipile API key missing.")
    cfg = config or {}
    # dsn paired with the key (default api.unipile.com on the oto-core side).
    client = make_unipile_client(api_key=api_key, dsn=cfg.get("dsn"))
    accounts = client.list_accounts()
    if not accounts:
        raise ValueError(
            "valid Unipile key but no connected account — connect an account "
            "via the dashboard's hosted-auth (unipile_connect_start).")


# --- a connector's TWO tools: `<ns>` reads, `<ns>_act` acts (17/10/2026, 21/10/2026) ----
# An MCP client (claude.ai, ChatGPT) authorizes TOOLS, never operations: "always allow"
# on a tool that reads must never allow a message to a third party. So every messaging
# connector serves a PAIR (`tools/lecture.py`, Gmail's shape): `<ns>` reads (`LECTURE`),
# `<ns>_act` acts — sends, reacts, changes a thread (`ACTE`, the tool the client asks to
# confirm). The old names (`whatsapp_chat`, `whatsapp_send`, `linkedin_unipile_chat`,
# `linkedin_unipile_send`…) refuse, naming the call to make
# (`outils_retires.RENOMMAGES`).
#
# LinkedIn has ONE acting tool, `linkedin_unipile_act` (21/10/2026): messages, posts,
# invitations and the acts on a member all live there, each under its own named op
# (`react_message` is not `react_post`). The readers — `linkedin_unipile` (messaging),
# `_post`, `_network`, `_profile`, `_search`… — only read; an old acting op called on
# them is refused, naming its new call (`outils_retires.OPS_DEPLACEES`).


def register_messaging_tools(mcp: FastMCP, channel: str) -> None:
    """Register the Unipile messaging PAIR of a channel, resolved on the user's
    <channel> account (no-fallback): `{c}(op=list|read)` READS, `{c}_act(op=send)` SENDS
    — two tools, because a client authorizes a tool, not an op (`tools/lecture.py`).
    Unipile messaging (`/chats`) is channel-agnostic → a single code for all channels.
    Called by tools/{whatsapp,telegram,instagram}.py.

    The channel IS the name (that is what makes it findable by the agent); the verbs
    are `op` — same shape as `linkedin_unipile` / `linkedin_unipile_act`, the same
    capability on the same connector (ADR 0047 §Amendment)."""
    cl = channel.lower()
    prov = channel.upper()
    acteur = f"{cl}_act"

    def _bad(msg: str) -> McpError:
        return McpError(ErrorData(code=INVALID_PARAMS, message=msg))

    def _lecture_reprise(fn):
        """A READ refused by Unipile's API-wide burst limit ("We only allow 10
        requests. Retry in 3 seconds") is waited out ONCE, when Unipile's own delay
        is short. Measured 21 Nov 2026: 40 % of one account's WhatsApp reads failed
        that way, all with 3-17 s delays; the agent read each refusal as a failure.
        A longer delay, or a second refusal, goes back to the caller as is. Never on
        a send: `_agir` is not wrapped."""
        from oto.tools.unipile.client import UnipileRateLimited

        try:
            return fn()
        except UnipileRateLimited as e:
            attente = getattr(e, "retry_after", None)
            if attente is None or attente > _MSG_REPRISE_MAX_S:
                raise
            time.sleep(attente + 0.5)
            return fn()

    @mcp.tool(name=cl, annotations=LECTURE, description=(
        f"Reads {channel} messaging via Unipile: 1-to-1 AND group conversations. "
        f"Sending is `{acteur}`.\n\n"
        "`op`:\n"
        "- **\"list\"** (default): the conversations, newest first, in `items` "
        f"(`limit` 1-{unipile_messagerie.LISTE_MAX}). A `cursor` is returned only when "
        "Unipile paginates the channel (WhatsApp does not: a full page carries "
        "`truncated`). Group threads are listed alongside the 1-to-1 ones (`is_group`, "
        "named by the group's `name`) and read the same way. Each 1-to-1 thread is "
        "enriched with the counterpart's name (`attendee_name`); `with_names=False` "
        "turns this enrichment off (one API call fewer).\n"
        "- **\"read\"**: the messages of a thread, 1-to-1 or group (`chat_id` from "
        "op=\"list\"). A message Unipile passed on without text nor attachment carries "
        "`content_unavailable`. Each attachment carries a `source`: pass it to "
        "`oto_import` (target=\"project_file\") to file it, or to any tool taking a "
        "`source` — the server fetches the file, never through the conversation."))
    def _lire(op: Literal["list", "read"] = "list",
              chat_id: Optional[str] = None,
              limit: Optional[int] = None,
              cursor: Optional[str] = None,
              with_names: bool = True) -> dict:
        if op == "list":
            refus = unipile_messagerie.borne_de_liste(limit)
            if refus:
                raise _bad(refus)
            page = limit if limit is not None else 20
            return unipile_messagerie.page_de_fils(_lecture_reprise(
                lambda: unipile_client(prov).list_chats(
                    limit=page, cursor=cursor, with_attendee_names=with_names)), page)
        if op == "read":
            if chat_id is None:
                raise _bad("op='read' requires chat_id")
            return unipile_messagerie.references_des_pieces(
                unipile_messagerie.page_de_messages(_lecture_reprise(
                    lambda: unipile_client(prov).list_messages(
                        chat_id, limit=limit if limit is not None else 30))), cl)
        raise _bad(f"op must be 'list' or 'read' — sending is `{acteur}`.")

    @mcp.tool(name=acteur, annotations=ACTE, description=(
        f"⚠️ SENDS a {channel} message via Unipile, from the person's own account — it "
        f"leaves at once, there is no draft. Reading is `{cl}`.\n\n"
        "`op`:\n"
        "- **\"send\"** (default): sends `text`. `chat_id` → replies in an existing "
        f"thread, 1-to-1 or group (from `{cl}(op=\"list\")`); otherwise `recipient_id` → "
        "opens a new thread with that contact."))
    def _agir(text: str,
              op: Literal["send"] = "send",
              chat_id: Optional[str] = None,
              recipient_id: Optional[str] = None) -> dict:
        # Refused BEFORE any credential resolution: a send without a text or a
        # destination never reaches the client.
        if not text:
            raise _bad(f"{acteur} op='send' requires text")
        if chat_id is None and recipient_id is None:
            raise _bad(f"{acteur} op='send' requires chat_id (reply) or recipient_id "
                       "(new thread)")
        return unipile_client(prov).send_message(text, chat_id=chat_id,
                                                 attendee_id=recipient_id)


def register(mcp: FastMCP) -> None:

    connector_verify.register("unipile", _verify)

    @mcp.tool()
    async def unipile_connect_start(channel: str = "linkedin",
                                    force: bool = False,
                                    premium: Optional[str] = None,
                                    add_account: bool = False) -> dict:
        """Start the connection of a hosted messaging account (LinkedIn by
        default) and return an Unipile auth **`url`** to pass on to the user.

        The user opens the URL, logs in to their account (login/2FA/captcha —
        everything happens in this hosted page), then returns to the connections
        page of THEIR product. ⚠️ There is NO webhook (#581): the account is
        LINKED by reconciliation, under your identity, within the hour following this link,
        and only on PROOF: that return page links it by itself when the person is signed
        in there. Otherwise, ask the person for the `account_id=…` that the return page's
        address carries and pass it to `linkedin_unipile_account(op="status",
        account_id=…)` — without it a new account is refused (`proof_required`;
        `binding` says why nothing was linked). This is THE messaging onboarding entry point
        from the agent (feedback #131).

        A messaging account is PER-PERSON: if it is already connected in
        another of your orgs, it follows you here (no need to reconnect) and this call
        refuses by default to avoid a duplicate. Pass `force=True` only to
        connect a REALLY different account.

        ⚠️ **LinkedIn premium**: by default only the `classic` product is connected.
        If the person has a **Recruiter** or **Sales Navigator** seat and wants to use it
        (`linkedin_unipile_search(api="recruiter"/"sales_navigator")`,
        `linkedin_unipile_account(op="contracts")`…),
        you MUST request it HERE via `premium` — otherwise these APIs answer 403 "out of
        your scope". The two are **exclusive**. To ADD a product to an ALREADY
        connected account (classic only today), rerun with `premium=` — and
        `force=True` if the anti-duplicate guard blocks: the existing seat is
        **reconnected** (product attached, NO duplicate). If Recruiter still answers
        403 after that, it is on the platform Unipile subscription side (Recruiter API to
        activate), not the connection.

        Args:
            channel: channel to connect — linkedin (default), whatsapp, telegram,
                instagram.
            force: connect despite an account already linked to this channel elsewhere (#172).
            premium: LinkedIn premium product to activate — "recruiter" or
                "sales_navigator" (exclusive, only one per account). Only request it
                if the person really has the matching LinkedIn seat. Also adds
                the cookie connection to the wizard (recommended for these products).
            add_account: ADD another account on this channel (a second LinkedIn, a
                second WhatsApp number…) instead of replacing the connected one. Each
                added account is one more seat: under the platform subscription the org
                must have its own seat cap set, otherwise the call is refused
                (`unipile_seat_cap_required`) — do not retry, tell the person a platform
                administrator has to set the org's cap first. The person must log in
                with the OTHER account in the wizard. An added account is NEVER used by
                default, even when it is the only one left: calls pick it with
                `_account=<account_id>` (list them: `oto_identity(op='list')`), or it
                becomes the default via `oto_identity(op='set')`.
        """
        from .. import unipile_connect

        sub = access.current_user_sub_or_raise()
        try:
            out = await unipile_connect.hosted_auth_url(sub, channel, force=force,
                                                        premium=premium,
                                                        add_account=bool(add_account))
        except unipile_connect.ConnectRefused as e:
            raise McpError(ErrorData(code=INVALID_PARAMS, message=e.message))
        if out.get("adopted"):
            # Per-org binding: the account already connected elsewhere (same shared key)
            # has just been linked to the current org — no link to open.
            out["instructions"] = (
                f"{out.get('channel', channel)} account already connected elsewhere: it has just "
                "been activated for this org — nothing else to do, the tools are "
                "usable immediately.")
            return out
        ch = out.get("channel", channel)
        out["instructions"] = (
            f"Pass `url` to the user: they open the link (valid for 1 h) and connect "
            f"their {ch} account all the way through. No webhook links the account: "
            + ("when they are done, call linkedin_unipile_account(op='status') — "
               "that is what LINKS it; `binding` says why if nothing was. "
               "Ask them for the address of the page they landed on: if it carries "
               "`account_id=…`, pass it (`account_id=`) — without this proof, the "
               "linking is refused when several connections happened at the same "
               "time on the shared key."
               if str(ch).lower() == "linkedin" else
               "the linking happens when they reopen their connections page, within the hour."))
        return out

    # ---- dispatch helpers (`op=` pattern, ADR 0047) ----------------------

    def _bad(msg: str) -> McpError:
        return McpError(ErrorData(code=INVALID_PARAMS, message=msg))

    # One image per comment, at most 5 MB (oto-core judges it again on the bytes).
    _COMMENT_IMAGE_MAX_BYTES = 5 * 1024 * 1024

    def _need(value, name: str, op: str):
        """Mandatory argument for THIS op — actionable error, never a fallback."""
        if value is None:
            raise _bad(f"op='{op}' requires {name}")
        return value

    def _exiger_recruiter() -> None:
        """Recruiter is closed until opened (`unipile_recruiter.OPTION`), checked before
        any client is built."""
        if not access.has_option(_actor_key(), unipile_recruiter.OPTION):
            raise _bad(unipile_recruiter.REFUS_FERME)

    # ---- search ----------------------------------------------------------

    @mcp.tool()
    def linkedin_unipile_search(
        keywords: Optional[str] = None,
        category: str = "people",
        company: Optional[list[str]] = None,
        location: Optional[list[str]] = None,
        industry: Optional[dict] = None,
        network_distance: Optional[list[int]] = None,
        advanced_keywords: Optional[dict] = None,
        skills: Optional[list] = None,
        url: Optional[str] = None,
        api: str = "classic",
        cursor: Optional[str] = None,
        with_photo: bool = False,
        spotlights: Optional[list[str]] = None,
        recruiter_filters: Optional[dict] = None,
        recruiter_lookup: Literal["classic", "recruiter"] = "classic",
    ) -> dict:
        """LinkedIn search via Unipile.

        ⚠️ LinkedIn Recruiter is closed unless opened for the organization.

        **Open to Work candidates** (LinkedIn Recruiter seat): `api="recruiter"` +
        `spotlights=["OPEN_TO_WORK"]` keeps only the members who said they are looking.
        Several Recruiter contracts on the account → `linkedin_unipile_account(
        op="contracts")` then `op="select"` first.
        Each Recruiter item says it itself: `is_open_to_work`,
        `is_recently_open_to_work`, `can_send_inmail`, and `candidate_id` (what a
        pipeline save takes). The classic tier has no such filter.

        ⚠️ **Recruiter / Sales Navigator faceted search** (skills,
        industry, location, employer): first read the guide
        `oto_guide(op=read, slug="linkedin-search")`. Four traps that SKEW results
        silently: (1) a facet requires a **resolved ID** — pass the term through
        `linkedin_unipile_facets` and give the chosen `id`; a raw term does NOT filter;
        (2) the `url=` mode is **capped at 25 without pagination** — prefer the structured one
        to control the filters, not for volume: it is the PRODUCT (`api=`) that
        decides on pagination (`classic` does not paginate, whatever the mode);
        (3) a facet may be **NOT applied** by the chosen product, without an error
        (measured: same employer → 0 in `sales_navigator`, 10 in `classic`) — a **0 on a
        faceted search does not prove an empty pool**, cross-check;
        (4) pagination is **CURSOR-ONLY**: the filters passed alongside the `cursor`
        are not re-applied, and page 2 **sometimes loses the employer filter** —
        check the employer of the items of a paginated page.

        **The return**: always `items` + `cursor`. `total_count` **only when
        upstream announces one** — the ordinary tier (`api="classic"`) carries
        none: no population count by this route. When it is there,
        `returned` + `truncated: true` say that the page returns less; `truncated`
        **without** `cursor` = the rest is UNREACHABLE (product cap, e.g. 25 out of 86).
        Without a total, neither `returned` nor `truncated`: the absence of `cursor` then does
        NOT prove a complete sweep, and a `warnings` says so. Read `warnings` before
        reporting "empty pool" or "population swept".

        ⚠️ **Cadence**: LinkedIn rate-limits per account. Chaining dozens
        of calls in a burst triggers a `429`, then DEGRADES and ends up DISCONNECTING
        the account. The requested backoff FOLLOWS your recent cadence: a few seconds
        after a light burst, up to ~1h after a sustained chain — read
        the returned delay, do not assume it is short. Space out your calls; on a
        `429`, respect THAT delay and SLOW DOWN — do not insist.
        For volume, delegate the pagination to a sub-agent (guide `bulk-load`).

        `company`/`location`/`industry` accept NAMES (automatically resolved
        into LinkedIn facets) or numeric facet ids. ⚠️ The LinkedIn company
        page is NOT a valid employer facet id for people search —
        pass the name and let the client resolve.

        ⚠️ **COMPANY fields missing from the result** (size, description, industry):
        enrich them per DISTINCT company, never per profile. Deduplicate the
        employers of your results (far fewer than the people), then
        `linkedin_unipile_profile(op="company", identifier=<name or slug>)` for each —
        the profile is CACHED 6h, a re-looked-up company does not consume quota again. For
        French companies, `fr_search` gives the headcount (= the size) FOR FREE,
        with no LinkedIn quota. Do NOT query each person one by one for these company
        fields (that is the "844 calls" trap: counting per profile what is
        done per employer).

        Args:
            keywords: Keywords (name, job title…).
            category: "people" or "companies".
            company: Employer(s) — names or facet ids.
            location: Location(s) — names or facet ids.
            industry: industry filter — dict `{include?: [...], exclude?: [...]}` (names or ids).
                ⚠️ `exclude` is NOT supported by `api="classic"` (raises an error):
                LinkedIn classic only accepts a list of industries to INCLUDE. To
                exclude an industry, use `api="sales_navigator"` or `"recruiter"`.
            network_distance: degree of connection — `[1]`=1st degree (your 1st-degree connections),
                `[2]`=2nd, `[3]`=3rd+. Combinable (`[1, 2]`) → targets "my 1st-degree in [city]".
            advanced_keywords: people targeting — dict `{first_name?, last_name?, title?,
                company?, school?}`. Not with `api="recruiter"` (no such field there:
                `recruiter_filters` takes `first_name`, `last_name`, `job_title`…).
            skills: skills filter (Recruiter / Sales Nav) — list of names OR
                facet ids (resolve first via `linkedin_unipile_facets(
                facet_type="SKILL", …)` and pass the chosen `id`). Also accepts a dict
                `{include?, exclude?}` (exclusion = `priority DOESNT_HAVE`).
            recruiter_lookup: `api="recruiter"` — where `company`/`location`/
                `industry`/`skills` take their ids, and their shape:
                **"classic"** (default, A — proven on a real Recruiter seat): ids of
                `linkedin_unipile_facets` (names resolved the same way), a skill sent as
                `{name: <id>}`; **"recruiter"** (B — the v2 reference's shape, never run on
                a real seat): ids of `linkedin_unipile_recruiter(op="parameters",
                source="SEARCH")`, a skill sent as `{name: label, id}` and therefore
                given by NAME (a bare skill id is refused: put `[{name, id}]` in
                `recruiter_filters.skills`); a name matching several parameters keeps the
                one whose label IS the name, else the first, and `warnings` names it and
                the others with their ids — to choose, pass that `id` for
                `company`/`location`/`industry`, or `{name, id}` in
                `recruiter_filters.skills` for a skill.
            url: LinkedIn search URL pasted from the browser (classic / Sales
                Navigator). If provided, the other structured filters are ignored;
                pass the URL product's `api=`. ⚠️ **Recruiter-from-URL is
                currently unreliable on the Unipile side** (the endpoint hangs → timeout,
                even with a fresh searchContextId): for Recruiter, prefer the
                STRUCTURED search below (`api="recruiter"` + keywords/facets),
                not the URL.
            api: "classic" | "sales_navigator" | "recruiter" (advanced filters depending on
                the connected account's LinkedIn subscription). Recruiter/Sales Nav require
                the premium seat activated at connect (otherwise 403 "out of scope").
            cursor: Pagination cursor returned by a previous call.
            with_photo: True = each item keeps the person's small photo (a temporary
                LinkedIn CDN URL) under its own key: `profile_picture_url`, or
                `public_picture_url` when only that one comes back — to show faces in
                an app or store them on a row. Default False: image URLs are dropped
                (token cost).
            spotlights: `api="recruiter"` only — Recruiter spotlights: OPEN_TO_WORK,
                ACTIVE_TALENT, REDISCOVERED_CANDIDATES, INTERNAL_CANDIDATES,
                INTERESTED_IN_YOUR_COMPANY, HAVE_COMPANY_CONNECTIONS.
            recruiter_filters: `api="recruiter"`, category "people", no `url` — the
                other Recruiter search fields, named as Unipile names them and sent
                as is: `job_title` / `occupation` (`[{name, id?, priority?,
                preferences?}]` — `name` required: the title; `id` optional;
                preferences OPEN_TO_WORK = the titles the member is looking for),
                `first_name`, `last_name`, `seniority`, `years_of_experience {min, max}`,
                `workplace_type`, `employment_type`, `past_company`, `school`,
                `spoken_language`, `postal_code` + `postal_code_radius`,
                `hide_previously_viewed`, `project`, `load_saved_search`… Ids and labels
                come from `linkedin_unipile_recruiter(op="parameters", source="SEARCH",
                type=…)` (job titles; for the filters above, see `recruiter_lookup`). An unknown key, a key also given by its own argument above, or
                `save_search` / `save_custom_filter` (they would save on the account: a
                search only reads) is refused before any call.
        """
        if unipile_recruiter.recherche_recruiter(
                api, url, spotlights, recruiter_filters, recruiter_lookup != "classic"):
            _exiger_recruiter()
        sub = _actor_key()
        poses = dict(company=company, location=location, industry=industry,
                     skills=skills, network_distance=network_distance,
                     advanced_keywords=advanced_keywords)
        filtres = dict(recruiter_filters or {})
        if unipile_recruiter.ecritures_de_recherche(filtres):
            raise _bad(f"`recruiter_filters`: "
                       f"{', '.join(unipile_recruiter.ecritures_de_recherche(filtres))} would "
                       "save on the Recruiter account — a search only reads")
        if advanced_keywords and str(api or "").lower() == "recruiter" and not url:
            raise _bad("`advanced_keywords` is not a field of the Recruiter search: pass "
                       "`first_name`, `last_name`, `job_title`, `company` or `school` in "
                       "`recruiter_filters`")
        if spotlights:
            if "spotlights" in filtres:
                raise _bad("`spotlights` is given twice: as its own argument and in "
                           "`recruiter_filters` — keep one")
            filtres["spotlights"] = list(spotlights)
        facettes = tuple(n for n in _FACETTES_RECHERCHE if poses.get(n)) + tuple(
            sorted(filtres))
        # Only when given: compatible with an oto-core whose `search` predates it.
        extra = {"recruiter_filters": filtres} if filtres else {}
        if recruiter_lookup != "classic":
            if str(api or "").lower() != "recruiter":
                raise _bad("`recruiter_lookup` applies to api='recruiter' only")
            # Only when not the default: compatible with an oto-core that predates it.
            extra["recruiter_lookup"] = recruiter_lookup
        client = unipile_client()
        return _slim_search(_scrape(sub, lambda: client.search(
            keywords=keywords, category=category, company=company, location=location,
            industry=industry, network_distance=network_distance,
            advanced_keywords=advanced_keywords, skills=skills, url=url, api=api,
            cursor=cursor, **extra,
        ), client), facettes=facettes, page_suivante=bool(cursor), with_photo=with_photo)

    @mcp.tool()
    def linkedin_unipile_facets(facet_type: str, keywords: str, limit: int = 25) -> dict:
        """Resolve a LinkedIn filter NAME into `{id, name}` candidates to pass to
        `linkedin_unipile_search`. To be used BEFORE a structured search as soon as a
        criterion is not a simple keyword (skill, industry, location,
        employer…). Also the ids of a Recruiter search by default
        (`recruiter_lookup="classic"`, proven on a real seat); with
        `recruiter_lookup="recruiter"` they come from
        `linkedin_unipile_recruiter(op="parameters", source="SEARCH")`.

        Choosing the right candidate is YOUR job: a single input often returns
        several facets ("Microsoft Excel" → Excel, Microsoft Office, …) —
        read the `name`s and keep the relevant `id`. Then pass it to
        `linkedin_unipile_search` (`location`/`company`/`industry` already accept
        ids; the other facets are coming — see guide `linkedin-search`).

        Returns `{facet_type, candidates: [{id, name}]}`. Resolution INDEPENDENT of the
        product/contract (works even outside Recruiter/Sales Nav).

        Args:
            facet_type: facet type, UPPERCASE. Confirmed: `SKILL`, `LOCATION`,
                `INDUSTRY`, `COMPANY`. Others exist (try `TITLE`, `SCHOOL`,
                `FUNCTION`, `SENIORITY`, `LANGUAGE`…) — an invalid type raises
                an `Expected kind 'StringEnum'` error.
            keywords: the label to resolve (e.g. "Microsoft Excel", "Paris").
            limit: max number of candidates (default 25).
        """
        cands = unipile_client().resolve_facet(str(facet_type).upper(), keywords, limit=limit)
        return {"facet_type": str(facet_type).upper(), "candidates": cands}

    # ---- members & companies: read a profile, their activity, act on it ---

    @mcp.tool(annotations=LECTURE)
    def linkedin_unipile_profile(
        op: Literal["person", "company", "me", "posts", "comments", "reactions",
                    "followers", "following"] = "person",
        identifier: Optional[str] = None,
        sections: str = "*",
        cursor: Optional[str] = None,
        limit: Optional[int] = None,
        fields: Optional[list[str]] = None,
        text_max_chars: Optional[int] = _TEXT_EXCERPT_CHARS,
        variant: Optional[Literal["linkedin_classic", "linkedin_recruiter",
                                  "linkedin_sales_navigator"]] = None,
    ) -> dict:
        """A LinkedIn member or company: read their profile and their activity. Acting
        on a member (endorsing a skill, a Sales Navigator / Recruiter action) is
        `linkedin_unipile_act` (op="endorse" / "update_member").

        `identifier` = **public slug** (`marie-dupont`; a full `linkedin.com/in/…` or
        `/company/…` URL is brought back to it) or **URN** (`ACoAA…`). NOT the
        numeric `member_id` from `linkedin_unipile_search`: the v2 API rejects it
        (`400 Invalid User ID`) — go through the slug, which these ops resolve for you.

        `op`:
        - **"person"** (default): full profile (dated career, schools, network).
          ⚠️ LinkedIn may throttle a section (often `experience`): the response
          then carries `throttled_sections=[…]` with the section empty despite a
          `*_total_count` > 0. This is an UPSTREAM rate-limit, not an absence of data:
          retry later (minutes), reduce concurrency (≤8 in parallel), and
          in a batch handle these targets in a deferred catch-up pass.
          Also CHECK that the returned `public_identifier`/id == the requested one before
          writing (reject + retry otherwise).
        - **"company"**: company profile. Cached 6h per account (~static
          profiles) — the same company looked up again does not consume the upstream quota
          (~100 profiles/12h per account).
        - **"me"**: profile of the connected account itself (the "me" under which the
          other ops act). No `identifier`.
        - **"posts"** / **"comments"**: what a member publishes / comments — to
          spot a post to comment on/like, or what a prospect engages with.
          Each item's text is served as an EXCERPT (600 characters, cut marked
          `text_truncated: true`): the raw is 55-75 KB for 10 posts, and triage is done on
          the header. `text_max_chars=None` returns the full text, `op="get"` of
          `linkedin_unipile_post` a specific post. To slim further, `fields`
          (e.g. `["text","posted_at","social_id"]`) keeps only those fields — `id`/
          `social_id` are always kept so you can chain.
        - **"reactions"**: posts a member has liked.
        - **"followers"** / **"following"**: followers of the connected account, or of a
          member via `identifier`. Paginated.

        Args:
            op: person (default) | company | me | posts | comments | reactions |
                followers | following.
            identifier: public slug or URN of the member / company; op="posts"
                also takes a company page's numeric id. Required except op="me";
                optional for followers/following (default = you).
            sections: op="person" — sections to include ("*" = all), comma
                separated: experience, education, languages, skills,
                certifications, volunteer_experience, projects, recommendations,
                interests, recruiting_activity (Recruiter only). `<name>_preview`
                = its first entries only (lighter, less throttling), `*_preview`
                = every section that way. Any other name is refused, naming
                these. The About text is NOT a section: it always comes back,
                as `bio`.
            cursor: pagination (posts, comments, reactions, followers, following).
            limit: page size.
            fields: op="posts"/"comments" — field projection (slims heavily).
            text_max_chars: op="posts"/"comments" — text length of each item
                (default 600; `None` = full text).
            variant: op="person" — which product's view of the profile:
                `linkedin_recruiter` (a Recruiter seat: the recruiter's view,
                with `recruiting_activity`), `linkedin_sales_navigator`, or
                `linkedin_classic`. Default: upstream's. An answer with
                `identity_verified: false` proves by no id that it is the member
                asked for: check the name with the user, and never message that
                member on its word alone.
        """
        sub = _actor_key()
        if variant is not None and op != "person":
            raise _bad("`variant` only applies to op='person'")
        if variant == "linkedin_recruiter":
            _exiger_recruiter()

        if op == "me":
            return unipile_client().get_own_profile()

        if op == "person":
            ident = _canonical_li_identifier(_need(identifier, "identifier", op))
            from .. import unipile_limites
            client = unipile_client()
            vue = {"variant": variant} if variant else {}
            # ONE visit, even when the slug is read twice (accent fallback).
            return _scrape(sub, lambda: _within_limits(
                client, unipile_limites.VISITE, lambda: _read_li_slug(
                    ident, lambda i: client.get_profile(i, sections=sections, **vue))),
                client)

        if op == "company":
            ident = _canonical_li_identifier(_need(identifier, "identifier", op),
                                             "company")
            key = (sub, ident.lower())
            hit = _COMPANY_CACHE.get(key)
            if hit and time.time() - hit[0] < _COMPANY_TTL:
                return hit[1]
            client = unipile_client()
            res = _scrape(sub, lambda: _read_li_slug(
                ident, lambda i: client.get_company(i)), client)
            if len(_COMPANY_CACHE) >= _COMPANY_CACHE_MAX:
                _COMPANY_CACHE.clear()
            _COMPANY_CACHE[key] = (time.time(), res)
            return res

        if op == "posts":
            return _slim(unipile_client().list_member_posts(
                _need(identifier, "identifier", op), cursor=cursor, limit=limit),
                fields, text_max_chars)

        if op == "comments":
            return _slim(unipile_client().list_member_comments(
                _need(identifier, "identifier", op), cursor=cursor, limit=limit),
                fields, text_max_chars)

        if op == "reactions":
            return unipile_client().list_member_reactions(
                _need(identifier, "identifier", op), cursor=cursor, limit=limit)

        if op == "followers":
            return unipile_client().list_followers(user_id=identifier, cursor=cursor,
                                                   limit=limit)

        if op == "following":
            return unipile_client().list_following(user_id=identifier, cursor=cursor,
                                                    limit=limit)

        raise _bad("op must be 'person', 'company', 'me', 'posts', 'comments', "
                   "'reactions', 'followers' or 'following' — acting on a member is "
                   "`linkedin_unipile_act`.")

    # ---- messaging -------------------------------------------------------

    @mcp.tool(name="linkedin_unipile", annotations=LECTURE)
    def linkedin_unipile(
        op: Literal["list", "read", "attendees", "inboxes"] = "list",
        chat_id: Optional[str] = None,
        limit: Optional[int] = None,
        cursor: Optional[str] = None,
        with_names: bool = True,
        fields: Optional[list[str]] = None,
        text_max_chars: Optional[int] = None,
        inbox: Optional[str] = None,
    ) -> dict:
        """Reads LinkedIn messaging (DM) via Unipile. Sending, reacting and changing a
        thread — like every act on LinkedIn — is `linkedin_unipile_act`.

        `op`:
        - **"list"** (default): the conversations, paginated (`limit` + `cursor`) —
          25 at most per page (LinkedIn's limit): beyond that, paginate by `cursor`.
          Each 1-to-1 thread is enriched with `attendee_name`/`attendee_headline`/
          `attendee_profile_url` (resolved in batch — the raw `name` of 1-to-1 threads
          is null and `attendee_provider_id` is opaque). `with_names=False` turns off
          this enrichment (raw payload, one API call fewer).
          ⚠️ **The enrichment may not happen, and the response SAYS so**: an
          `attendee_names` field then appears, with its `status` and its reason. An
          absent `attendee_name` on a thread therefore does NOT mean "no
          counterpart" — read `attendee_names` before concluding, and fall back
          on `name` or `last_message.sender`.
          ⚠️ **Do NOT use `last_message.is_sender` to know whether YOU wrote
          last.** Observed as `false` on all of an account's threads on
          03/09/2026 — including the 22 whose last message came from the account
          itself, exactly like the threads where the counterpart had replied. The
          field distinguishes nothing: relying on it leads to concluding a reply on every
          thread, or the opposite. Compare `last_message.sender_id` (or
          `last_message.sender.display_name`) with the account's identity.
        - **"read"**: the messages of a thread (`chat_id`). Each attachment carries a
          `source`: pass it to `oto_import` (target="project_file") to file it, or to
          any tool taking a `source` — the server fetches the file.
        - **"attendees"**: participants of a thread (`chat_id`).
        - **"inboxes"**: the account's inboxes (main, archived, InMail… and, on a
          Recruiter seat, the Recruiter one) — their `id`s, for `inbox`.

        LinkedIn has no contact book to read: your connections are
        `linkedin_unipile_network(op="relations")`.

        A page of threads with their full last message is heavy (~100,000 characters
        for 20): for a sweep, slim it with `fields` (e.g. `["id", "name",
        "timestamp", "last_message.sender_id", "last_message.text"]`) and
        `text_max_chars` (e.g. 200) — op="list" and op="read".

        Args:
            op: list (default) | read | attendees.
            chat_id: thread id (read, attendees).
            limit: page size (list, read).
            cursor: pagination (list).
            with_names: op="list" — enrichment of counterpart names.
            fields: op="list"/"read" — keys kept per item (`parent.key` for a sub-key;
                `id` always kept); a key absent from the whole page is refused.
                Omitted = every field.
            text_max_chars: op="list"/"read" — excerpt length of `text` and
                `last_message.text`, the cut marked `text_truncated`. Omitted = full.
            inbox: op="list" — the inbox to list: CLASSIC_PRIMARY (default, the main
                one), CLASSIC_ARCHIVED, CLASSIC_SPAM, CLASSIC_JOBS, CLASSIC_INMAIL or
                CLASSIC_STARRED. A LinkedIn Recruiter seat has its own inbox: its threads
                are not listed for now; its id (op="inboxes") is what
                `linkedin_unipile_act(op="send_inmail")` takes.
        """
        if inbox is not None and op != "list":
            raise _bad("`inbox` only applies to op='list'")
        if inbox is not None and inbox not in unipile_recruiter.BOITES_CLASSIQUES:
            raise _bad(f"op='list': `inbox` must be one of "
                       f"{', '.join(unipile_recruiter.BOITES_CLASSIQUES)} — the threads of "
                       "another inbox (LinkedIn Recruiter) are not served yet. Retrying with "
                       "that inbox will be refused again")
        if (fields is not None or text_max_chars is not None) and op not in ("list", "read"):
            raise _bad(f"`fields`/`text_max_chars` apply to op='list'/'read', not op='{op}'.")
        client = unipile_client()

        if op == "list":
            # #873 — beyond 25, LinkedIn makes Unipile answer "400 Invalid
            # querystring", without naming the limit (measured on 11/09/2026: 25 passes,
            # 26 is refused). Refused here by naming it, before any call.
            if limit is not None and not 1 <= limit <= _CHAT_LIST_MAX:
                raise _bad(f"op='list': `limit` ranges from 1 to {_CHAT_LIST_MAX} "
                           "(LinkedIn's limit) — paginate with `cursor`.")
            boite = {"inbox": inbox} if inbox else {}
            return _page_de_messagerie(
                client.list_chats(limit=limit if limit is not None else 20,
                                  cursor=cursor, with_attendee_names=with_names, **boite),
                fields, text_max_chars)

        if op == "read":
            return _page_de_messagerie(unipile_messagerie.references_des_pieces(
                client.list_messages(_need(chat_id, "chat_id", op),
                                     limit=limit if limit is not None else 30),
                "linkedin"), fields, text_max_chars)

        if op == "attendees":
            return client.list_chat_attendees(_need(chat_id, "chat_id", op))

        if op == "inboxes":
            return client.list_inboxes()

        raise _bad("op must be 'list', 'read', 'attendees' or 'inboxes' — sending, "
                   "reacting and changing a thread is `linkedin_unipile_act`.")

    def _comment_image_bytes(image) -> bytes:
        """The bytes of the image of a comment: an https URL or a file reference,
        fetched through `file_source` (public hosts only, no redirect, size bounded
        while reading). Type and size are judged again by oto-core on the bytes."""
        from .. import file_source
        source = {"kind": "url", "url": image} if isinstance(image, str) else image
        try:
            return file_source.resolve(source, max_bytes=_COMMENT_IMAGE_MAX_BYTES).data
        except file_source.FileSourceError as e:
            raise _bad(f"op='comment_post': `image` unreadable — {e}") from None

    @mcp.tool(name="linkedin_unipile_act", annotations=ACTE)
    def linkedin_unipile_act(
        op: Literal["send", "update", "react_message", "publish_post", "comment_post",
                    "react_post", "repost_post", "invite", "accept_invitation", "decline_invitation",
                    "cancel_invitation", "invite_to_follow_page", "endorse",
                    "update_member", "send_inmail", "create_project", "update_project",
                    "create_job", "update_job", "publish_job", "disable_job",
                    "request_company_email_check", "set_company_email_code", "revoke_recruiter_session",
                    "revoke_other_recruiter_sessions"] = "send",
        text: Optional[str] = None,
        chat_id: Optional[str] = None,
        recipient_id: Optional[str] = None,
        message_id: Optional[str] = None,
        reaction: Optional[str] = None,
        action: Optional[str] = None,
        value: Optional[bool | str] = None,
        post_id: Optional[str] = None,
        provider_id: Optional[str] = None,
        message: Optional[str] = None,
        invitation_id: Optional[str] = None,
        shared_secret: Optional[str] = None,
        identifier: Optional[str] = None,
        skill_endorsement_id: Optional[int] = None,
        api: Optional[str] = None,
        hiring_project_id: Optional[str] = None,
        stage: Optional[str] = None,
        list_id: Optional[str] = None,
        company_id: Optional[str] = None,
        mentions: Optional[list[str]] = None,
        comment_id: Optional[str] = None,
        image: Optional[str | dict] = None,
        inbox: Optional[str] = None,
        recruiter: Optional[dict] = None,
        fields: Optional[dict] = None,
        job_id: Optional[str] = None,
        publish_mode: Optional[Literal["FREE", "PROMOTED"]] = None,
        budget: Optional[dict] = None,
        email: Optional[str] = None,
        code: Optional[str] = None,
        challenge_id: Optional[str] = None,
        dry_run: Optional[bool] = None,
    ) -> dict:
        """⚠️ ACTS on LinkedIn from the person's own account — the other members see it,
        at once, with no draft: a message, a post, a comment, a reaction, an invitation,
        an endorsement. Reading is `linkedin_unipile` (messaging), `linkedin_unipile_post`,
        `linkedin_unipile_network`, `linkedin_unipile_profile`.

        `op` — messaging (DM):
        - **"send"** (default): sends `text`. `chat_id` → replies in an existing thread;
          otherwise `recipient_id` (the recipient's provider id) → opens a new thread.
        - **"react_message"**: reacts to a MESSAGE with a native emoji (`reaction`, e.g.
          '👍') — the counterpart sees it. `message_id` = id of a message from
          `linkedin_unipile(op="read")`; `chat_id` is **required on the v2 API**,
          ignored in v1.
        - **"update"**: changes a thread's state — `action` ∈ setReadStatus |
          setMuteStatus | setArchiveStatus | setPinnedStatus | setLabel | getInviteLink;
          `value` = boolean for the statuses, string for setLabel, omitted for
          getInviteLink. ⚠️ setReadStatus can show the counterpart that you read them.

        `op` — posts, published publicly in the person's name:
        - **"publish_post"**: publishes a post (`text`).
        - **"repost_post"**: reshares a post (`post_id`) — `text` empty or omitted = a
          plain repost; with `text`, a repost with your comment above it.
        - **"comment_post"**: comments on a post (`post_id`, `text`); with `comment_id`
          (a comment's `id` from `linkedin_unipile_post(op="engagement")`), replies to
          that comment. `image` = ONE image shown in the comment: an https URL (or a
          file reference `{kind, …}` as other tools take), JPEG, PNG or GIF, ≤5 MB.
          There is no link-preview field: a URL written in `text` is left to LinkedIn.
        - **Tagging people or company pages** (publish_post / repost_post / comment_post): list them
          in `mentions` and put `{{0}}`, `{{1}}`… in `text` where each one goes; each
          is sent as a LinkedIn mention (a link to the person or page, which LinkedIn
          notifies). A member = profile address `https://www.linkedin.com/in/…`,
          public identifier or provider id (`ACoA…`); a company page = its
          `https://www.linkedin.com/company/…` address or numeric id. Example:
          `text="Merci {{0}} et l'équipe {{1}} !"`, `mentions=["https://www.linkedin.com/in/jdupont/",
          "https://www.linkedin.com/company/example/"]`. Writing "@Jean Dupont" in the
          text tags no one: it stays plain text. A mention that cannot be resolved,
          or a `{{i}}` without its entry, is refused and nothing is published.
        - **"react_post"**: reacts to a POST (`post_id`) — `value`: linkedin_like
          (default) | linkedin_celebrate | linkedin_support | linkedin_love |
          linkedin_insightful | linkedin_funny (LinkedIn's names LIKE, PRAISE,
          APPRECIATION, EMPATHY, INTEREST, ENTERTAINMENT are accepted too).
        - `post_id` (comment_post / react_post / repost_post): the post's `id` as
          `linkedin_unipile_post(op="get")` or `linkedin_unipile_profile(op="posts")`
          return it, or its URN (`urn:li:activity:…`), or its address
          (`https://www.linkedin.com/feed/update/urn:li:activity:…/`,
          `…/posts/…-activity-…`): a URN or an address is read once to get the id.

        `op` — invitations:
        - **"invite"**: sends a connection request. `provider_id` = the `provider_id` of
          a `linkedin_unipile_search` / `linkedin_unipile_profile` result; `message` =
          note ≤300 characters.
        - **"accept_invitation"** / **"decline_invitation"**: answers a RECEIVED
          invitation — `invitation_id` = the item's `id`, exactly as
          `linkedin_unipile_network(op="invitations", direction="received")` serves
          it (the whole `RECEIVED_…` string, never cut). Nothing else is needed: the
          listing's items carry no `shared_secret`, and LinkedIn no longer asks for one.
        - **"cancel_invitation"**: withdraws a SENT invitation (`invitation_id` of a
          `direction="sent"` item).
        - **"invite_to_follow_page"**: invites ONE member to follow a LinkedIn company
          page. `company_id` = the page's numeric `id` (from
          `linkedin_unipile_profile(op="company")`); `provider_id` = the member's
          provider id (`ACoA…`), not a slug. The connected account must be an admin
          of the page and the member one of its 1st-degree connections; LinkedIn
          caps these with the page's monthly invitation credits. Counted against
          the account's invitation limits, like `invite` (the same daily count as
          connection requests). Answers `invited: true`; an invitation LinkedIn did
          not create is the refusal `linkedin_follow_invitation_refused`.

        `op` — a member (`identifier` = public slug or URN):
        - **"endorse"**: endorses a skill (`skill_endorsement_id` = `endorsement_id` of
          a skill from `linkedin_unipile_profile(op="person")`).
        - **"update_member"**: premium action — `api` = 'sales_navigator' (`action`
          'saveLead', `list_id` required) or 'recruiter' (`action`
          'addCandidateToPipeline' | 'addApplicantToPipeline': saves the member in a
          project's pipeline; `identifier` = the `candidate_id` of a Recruiter search
          item (or the member's profile id), `hiring_project_id`, and `stage` = a
          stage ID read in `linkedin_unipile_recruiter(op="project")`
          `pipeline.stages[].id` — not a stage name). Any other combination is
          refused.

        `op` — LinkedIn Recruiter seat, closed unless opened for the organization (so is
        op="update_member" with api="recruiter") (`unipile_connect_start(premium="recruiter")`;
        reads are `linkedin_unipile_recruiter`). ⚠️ ALL of them are PREVIEW ONLY for now:
        they return the exact request without sending it, and `dry_run=False` is refused
        (never tried on a real seat).
        - **"send_inmail"**: will spend an InMail credit and reach the member:
          `recipient_id` (the `id` of a Recruiter search result, passed unchanged —
          the reference calls it "the ID of the user" and documents no format),
          `text`, `inbox` (the Recruiter inbox id, `linkedin_unipile(op="inboxes")`),
          `recruiter` = `{subject, signature}` required, plus optional `visibility`
          PUBLIC|PRIVATE|PROJECT, `intent` HIRE_FOR_CLIENT|HIRE_FOR_OWN_COMPANY,
          `send_as` INMAIL|EMAIL (+ `email`), `channel_type`, `follow_up {subject, text,
          scheduled_for}`. There is no project field: the thread is not tied to a
          project. Counted in the owner's daily message limit (op="limits" of
          `linkedin_unipile_account`), like a message, once open.
        - **"create_project"** (`fields`: `name`, `visibility` required) /
          **"update_project"** (`hiring_project_id`, `fields`).
        - Saving a member in a project's pipeline = op="update_member" (above).
        - **"create_job"**: `fields` of the posting; with `hiring_project_id` in that
          project, without it in a NEW project (`fields.project_name` required).
          **"update_job"**: `hiring_project_id`, `job_id`, `fields`. Its
          `rejection_settings` can archive applicants and send them a rejection.
        - **"publish_job"** (will be able to spend money): `hiring_project_id`, `job_id`,
          `publish_mode` FREE | PROMOTED (+ `budget`). **"disable_job"**: closes the
          posting (`hiring_project_id`, `job_id`), which stops taking applications.
        - **"request_company_email_check"** (`company_id`, `email`): the company email
          check LinkedIn may ask before publishing; it will e-mail a code to that
          address. **"set_company_email_code"** (+ `code`, `challenge_id` from the first
          answer) answers it: it certifies to LinkedIn that the member belongs to the
          company.
        - **"revoke_recruiter_session"** / **"revoke_other_recruiter_sessions"**: end the
          seat's current session / every other one (the cure for a session conflict).

        Args:
            op: see above (default "send").
            text: send / publish_post / repost_post / comment_post — the content;
                `{{i}}` marks where `mentions[i]` goes.
            chat_id: thread id (send-in-a-thread, update, react_message v2).
            recipient_id: op="send" — recipient's provider id (new thread);
                op="send_inmail" — the `id` of a Recruiter search result, unchanged.
            message_id: op="react_message" — id of the targeted message.
            reaction: op="react_message" — the emoji.
            action: op="update" — the thread action; op="update_member" — the premium
                action.
            value: op="update" — value of the thread action; op="react_post" — the
                reaction type (default LIKE, i.e. linkedin_like).
            post_id: comment_post / react_post / repost_post — the post (id, URN or
                address).
            message: op="invite" — accompanying note (≤300 characters).
            provider_id: op="invite" / "invite_to_follow_page" — the member's
                LinkedIn provider id.
            invitation_id: accept_invitation / decline_invitation / cancel_invitation.
            shared_secret: accept_invitation / decline_invitation — no longer used
                (the invitation's `id` is enough); accepted and ignored so older
                callers keep working.
            identifier: endorse / update_member — the member.
            skill_endorsement_id: op="endorse" — id of the skill to endorse.
            api: op="update_member" — 'sales_navigator' or 'recruiter'.
            hiring_project_id: op="update_member" — recruiter pipeline actions.
            stage: op="update_member" — the pipeline stage ID (from the project).
            list_id: op="update_member" — target Sales Navigator list (saveLead).
            company_id: op="invite_to_follow_page" — the page's numeric id.
            mentions: publish_post / repost_post / comment_post — members or company
                pages to tag, placed by `{{i}}` in `text` (see above).
            comment_id: op="comment_post" — reply to this comment instead of
                commenting the post.
            image: op="comment_post" — one image (https URL or file reference).
            inbox: op="send_inmail" — the Recruiter inbox id.
            recruiter: op="send_inmail" — the InMail options (see above).
            fields: create_project / update_project / create_job / update_job — the
                fields, as Unipile names them.
            job_id: update_job / publish_job / disable_job — the posting.
            publish_mode: op="publish_job" — FREE or PROMOTED.
            budget: op="publish_job" — PROMOTED only: `{currency, amount, scope
                DAILY|TOTAL}`.
            email / code / challenge_id: request_company_email_check / set_company_email_code.
            dry_run: the Recruiter ops of this tool only — omitted or True returns the exact
                request without sending it; False is refused for now. Refused on any
                other op (no preview).
        """
        # Every refusal below comes BEFORE the client is built: an incomplete act never
        # reaches LinkedIn.
        if op in unipile_recruiter.ACTES:
            _exiger_recruiter()
            a = dict(recipient_id=recipient_id, text=text, inbox=inbox, recruiter=recruiter,
                     fields=fields, hiring_project_id=hiring_project_id, job_id=job_id,
                     publish_mode=publish_mode, budget=budget,
                     company_id=company_id, email=email, code=code,
                     challenge_id=challenge_id)
            from .. import unipile_limites
            garde = ((lambda c, fn: _within_limits(c, unipile_limites.MESSAGE, fn))
                     if op in unipile_recruiter.SOUS_LIMITE_MESSAGE else None)
            try:
                return unipile_recruiter.agir(unipile_client, op, a, dry_run, garde=garde)
            except unipile_recruiter.Refus as e:
                raise _bad(str(e)) from None
        if dry_run is not None:
            raise _bad("`dry_run` applies to the Recruiter ops "
                       f"({', '.join(sorted(unipile_recruiter.A_CONFIRMER))}); op='{op}' "
                       "acts at once")
        try:
            unipile_recruiter.hors_des_actes(op, dict(
                inbox=inbox, recruiter=recruiter, fields=fields, job_id=job_id,
                publish_mode=publish_mode, budget=budget, email=email, code=code,
                challenge_id=challenge_id, api=api, hiring_project_id=hiring_project_id,
                stage=stage))
        except unipile_recruiter.Refus as e:
            raise _bad(str(e)) from None
        if op == "update_member" and str(api or "").lower() == "recruiter":
            _exiger_recruiter()

        if op == "send":
            if chat_id is None and recipient_id is None:
                raise _bad("op='send' requires chat_id (reply) or recipient_id "
                           "(new thread)")
            txt = _need(text, "text", op)
            from .. import unipile_limites
            client = unipile_client()
            return _within_limits(client, unipile_limites.MESSAGE, lambda: client.send_message(
                txt, chat_id=chat_id, attendee_id=recipient_id))

        if op == "update":
            cid, act = _need(chat_id, "chat_id", op), _need(action, "action", op)
            return unipile_client().patch_chat(cid, act, value=value)

        if op == "react_message":
            mid = _need(message_id, "message_id", op)
            rea = _need(reaction, "reaction", op)
            client = unipile_client()
            # Pass `chat_id` only if provided: keeps compat if oto-core is
            # still at a version whose `react_message` lacks this kwarg (v2-only).
            if chat_id is not None:
                return client.react_message(mid, rea, chat_id=chat_id)
            return client.react_message(mid, rea)

        if op in ("publish_post", "comment_post", "repost_post") and not mentions and text \
                and re.search(r"\{\{\s*\d+\s*\}\}", text):
            # A `{{i}}` with no `mentions` would publish as is, braces included.
            raise _bad(f"op='{op}': `text` has a {{{{i}}}} placeholder but no "
                       "`mentions` — list who each one tags, or remove it")

        if op == "publish_post":
            txt = _need(text, "text", op)
            # Extra kwargs only when given: compatible with an oto-core whose
            # `create_post` / `comment_post` predate mentions and replies.
            extra = {"mentions": mentions} if mentions else {}
            return unipile_client().create_post(txt, **extra)

        if op == "repost_post":
            pid = _need(post_id, "post_id", op)
            extra = {"mentions": mentions} if mentions else {}
            return unipile_client().create_post(text or "", quoted_post_id=pid, **extra)

        if op == "comment_post":
            pid, txt = _need(post_id, "post_id", op), _need(text, "text", op)
            extra = {"mentions": mentions} if mentions else {}
            if comment_id:
                extra["comment_id"] = comment_id
            if image is not None:
                extra["image"] = _comment_image_bytes(image)
            return unipile_client().comment_post(pid, txt, **extra)

        if op == "react_post":
            pid = _need(post_id, "post_id", op)
            if value is not None and not isinstance(value, str):
                raise _bad("op='react_post': `value` is a reaction type (LIKE, PRAISE…)")
            return unipile_client().react_post(pid, value=value or "LIKE")

        if op == "invite":
            pid = _need(provider_id, "provider_id", op)
            from oto.tools.unipile.client import UnipileError
            from .. import unipile_limites
            client = unipile_client()
            try:
                return _within_limits(client, unipile_limites.INVITATION,
                                      lambda: client.send_invitation(pid, message=message))
            except UnipileError as e:
                refus = _invitation_refused(e)
                if refus is not None:
                    raise refus from e
                raise

        if op in ("accept_invitation", "decline_invitation"):
            iid = _need(invitation_id, "invitation_id", op)
            # Unipile v2 answers a received invitation by its id alone; the
            # client keeps `shared_secret` in its signature for compatibility only.
            return unipile_client().handle_invitation(
                iid, shared_secret or "",
                "accept" if op == "accept_invitation" else "decline")

        if op == "cancel_invitation":
            iid = _need(invitation_id, "invitation_id", op)
            return unipile_client().cancel_invitation(iid)

        if op == "invite_to_follow_page":
            cid = str(_need(company_id, "company_id", op)).strip()
            pid = str(_need(provider_id, "provider_id", op)).strip()
            if not cid.isdigit():
                raise _bad("op='invite_to_follow_page': `company_id` is the page's "
                           "numeric id — the `id` of linkedin_unipile_profile("
                           "op=\"company\"), not its slug or address")
            if not re.fullmatch(r"ACo[A-Za-z0-9_-]+", pid):
                raise _bad("op='invite_to_follow_page': `provider_id` is the "
                           "member's provider id (ACoA…), not a slug")
            from .. import unipile_limites
            client = unipile_client()
            # The slot stays counted whatever LinkedIn answers: the request went out.
            resp = _within_limits(client, unipile_limites.INVITATION,
                                  lambda: client.invite_to_follow_company(cid, pid))
            return _follow_invitation_outcome(resp, cid, pid)

        if op == "endorse":
            ident = _need(identifier, "identifier", op)
            skill = _need(skill_endorsement_id, "skill_endorsement_id", op)
            return unipile_client().endorse_profile(ident, skill)

        if op == "update_member":
            ident, quel = _need(identifier, "identifier", op), _need(api, "api", op)
            geste = _need(action, "action", op)
            return unipile_client().member_action(
                ident, quel, geste,
                hiring_project_id=hiring_project_id, stage=stage, list_id=list_id)

        raise _bad("op must be 'send', 'update', 'react_message', 'publish_post', "
                   "'comment_post', 'react_post', 'repost_post', 'invite', 'accept_invitation', "
                   "'decline_invitation', 'cancel_invitation', "
                   "'invite_to_follow_page', 'endorse' or 'update_member'")

    # ---- posts -----------------------------------------------------------

    def _engagement(client, kind: str, post_id: str, comment_id: Optional[str],
                    offset: int, want: int) -> dict:
        """Follow the engagement pages (by `offset`, Unipile's only pagination here)
        up to `want` people, an empty page, or the time budget (oto#177). Each
        page goes through `_scrape`: a 429 arms the cooldown. On a 429 AFTER the first
        page, we return what has already been read rather than lose it, saying where to resume."""
        fetch = client.list_reactions if kind == "reactions" else client.list_comments
        sub = _actor_key()
        items: list = []
        seen: set = set()
        off = max(0, offset)
        next_offset: Optional[int] = None
        stopped = "end"
        retry_after = None
        deadline = time.monotonic() + _ENGAGEMENT_BUDGET_S
        while True:
            if time.monotonic() > deadline:
                stopped, next_offset = "time_budget", off
                break
            try:
                page = _scrape(sub, lambda o=off: fetch(post_id, offset=o or None,
                                                        comment_id=comment_id), client)
            except ErreurAmont as e:
                data = getattr(getattr(e, "error", None), "data", None) or {}
                if items and data.get("code") == "unipile_rate_limited":
                    stopped, next_offset = "rate_limited", off
                    retry_after = data.get("retry_after_seconds")
                    break
                raise
            data = page.get("items") if isinstance(page, dict) else None
            if not isinstance(data, list) or not data:
                break  # empty page: end of list (Unipile contract)
            added = 0
            for i, it in enumerate(data):
                key = (it.get("id") or it.get("author_id") or repr(it)) \
                    if isinstance(it, dict) else repr(it)
                if key in seen:
                    continue
                seen.add(key)
                items.append(it)
                added += 1
                if len(items) >= want:
                    next_offset = off + i + 1
                    break
            if len(items) >= want:
                stopped = "limit"
                break
            if not added:
                stopped = "upstream_repeats"  # upstream was re-serving an already-read page
                break
            off += len(data)
        out = {"kind": kind, "post_id": post_id, "comment_id": comment_id,
               "items": items, "count": len(items), "offset": max(0, offset),
               "truncated": stopped in ("limit", "time_budget", "rate_limited"),
               "next_offset": next_offset if stopped != "end" else None,
               "stopped": stopped}
        if stopped == "limit":
            out["note"] = (f"Stopped at `limit`={want}: there may be more — "
                           f"call again with `offset`={next_offset} for the rest.")
        elif stopped == "time_budget":
            out["note"] = (f"Stopped at the time budget ({_ENGAGEMENT_BUDGET_S}s): PARTIAL "
                           f"list — call again with `offset`={next_offset}.")
        elif stopped == "rate_limited":
            out["retry_after_seconds"] = retry_after
            out["note"] = ("Stopped on the Unipile limit (`unipile_rate_limited`): PARTIAL "
                           f"list — wait ~{retry_after}s then call again with "
                           f"`offset`={next_offset}.")
        elif stopped == "upstream_repeats":
            out["note"] = ("Pagination stopped: upstream re-served people already "
                           "read, it no longer advances. Nothing else to ask for.")
        return out

    @mcp.tool(annotations=LECTURE)
    def linkedin_unipile_post(
        op: Literal["feed", "get", "engagement"] = "feed",
        post_id: Optional[str] = None,
        kind: Literal["comments", "reactions"] = "comments",
        limit: Optional[int] = None,
        cursor: Optional[str] = None,
        offset: int = 0,
        comment_id: Optional[str] = None,
        fields: Optional[list[str]] = None,
        text_max_chars: Optional[int] = _TEXT_EXCERPT_CHARS,
    ) -> dict:
        """LinkedIn posts: your home feed, a post, its engagement. Publishing, commenting
        and reacting is `linkedin_unipile_act` (op="publish_post" / "comment_post" /
        "react_post").

        `op`:
        - **"feed"** (default): your LinkedIn home, read LIVE — one page per call,
          sorted by publication date (most recent first), nothing stored.
          Sponsored/promo inserts are excluded. The choice of posts follows your
          LinkedIn home setting. Next page: pass the returned `cursor` again
          (`None` = end of the stream). Returns `{items, cursor, count}`.
          **Served as a TRIAGE VIEW**: each post returns enough to rank it (author +
          headline, date, traction, link, `urn`) and its text cut at 600 characters
          (`text_truncated: true` marks the cut) — a page of 40 raw posts exceeds
          the size of a tool result, and sorting a feed is done on the header.
          Nothing is lost: `fields=["*"]` returns all the post's fields,
          `text_max_chars=None` the full text, and a whole post is read with
          `op="get"` (`post_id=<urn>`).
        - **"get"**: a post — `post_id` = social_id (`urn:li:…`) from a
          `linkedin_unipile_profile(op="posts")` result.
        - **"engagement"**: who reacted/commented — `kind`='comments' or 'reactions'.
          Follows the pages up to `limit` people (default 100, max 500); returns
          `{items, count, truncated, next_offset, stopped}` — `truncated: true` says that
          the list is PARTIAL, resume with `offset=next_offset`. `comment_id` targets
          a comment's replies (comments) or reactions (reactions). An Unipile
          429 is the `unipile_rate_limited` refusal (delay in
          `retry_after_seconds`); after a first page, it returns the partial result.

        Args:
            op: feed (default) | get | engagement.
            post_id: post's social_id (get, engagement).
            kind: op="engagement" — 'comments' (default) or 'reactions'.
            limit: op="feed" — posts requested for this page (default 20);
                op="engagement" — people to return at most (default 100, max 500).
            cursor: op="feed" — the next page: the `cursor` from a previous call
                (omitted = the first page).
            offset: op="engagement" — where to resume (the `next_offset` of a previous
                call; 0 = start).
            comment_id: op="engagement" — a comment of the post: its replies
                (kind='comments') or its reactions (kind='reactions').
            fields: op="feed" — projection: the requested fields, plus the `urn`
                always kept to address the post. Omitted = the triage view;
                `["*"]` = all the post's fields.
            text_max_chars: op="feed" — text length of each post (default 600;
                `None` = full text).
        """
        if op == "feed":
            return _feed(unipile_client(), limit, cursor, fields, text_max_chars)

        client = unipile_client()

        if op == "get":
            pid = _need(post_id, "post_id", op)
            return _scrape(_actor_key(), lambda: client.get_post(pid), client)

        if op == "engagement":
            want = _ENGAGEMENT_DEFAULT if limit is None else limit
            if not 1 <= want <= _ENGAGEMENT_MAX:
                raise _bad(f"op='engagement': limit between 1 and {_ENGAGEMENT_MAX} "
                           f"(got {want}).")
            return _engagement(client, kind, _need(post_id, "post_id", op),
                               comment_id, offset, want)

        raise _bad("op must be 'feed', 'get' or 'engagement' — publishing is "
                   "`linkedin_unipile_act`.")

    # ---- network: connections & invitations -------------------------------

    @mcp.tool(annotations=LECTURE)
    def linkedin_unipile_network(
        op: Literal["relations", "invitations"] = "relations",
        direction: Literal["received", "sent"] = "received",
        cursor: Optional[str] = None,
        limit: Optional[int] = None,
        fields: Optional[list] = None,
    ) -> dict:
        """Your LinkedIn network: 1st-degree connections and invitations. Inviting,
        answering or withdrawing an invitation is `linkedin_unipile_act`.

        `op`:
        - **"relations"** (default): your 1st-degree connections — to target/export your
          direct network. Paginated (`cursor`). Returns `{items, cursor, …}` — a single
          list. `fields` = PROJECTION: keeps only those fields on each item
          (e.g. `["name","headline","public_identifier","created_at"]`), plus
          `member_id` always kept — reduces an export's payload. A key
          that no connection on the page carries is REFUSED, with the keys
          present.
          ⚠️ Pagination is NOT reliable for an EXHAUSTIVE export: the `cursor` encodes a
          volatile offset (duplicates in the offset space, overestimated total) and a
          `limit=100` page returns 90-100 items, not 100. To load a whole network:
          deduplicate by `member_id` (NEVER the offset), keep ≤6 pages in parallel,
          ~20 s between two salvos (measured: 8 in parallel → `429 "We only allow
          10 requests"` on 3 of them; beyond that, cascading 502s), prove
          exhaustion with 2 staggered passes.
          ⚠️ These six precautions are ALL there is to know: they live here,
          there is no page to go read. The `bulk-load` guide deals with something else
          — delegating a big load to a sub-agent — and says nothing about the
          pagination traps above. ⚠️ An incomplete load does NOT RAISE,
          it returns fewer people: a process that reads the absence as "not a
          connection" will then act on a wrong answer.
        - **"invitations"**: the connection invitations. `direction`='received'
          (received, to accept) or 'sent' (sent, pending). Paginated — `limit`
          (default 50, MAX 100: beyond that upstream returns "Invalid querystring";
          and with no limit the whole backlog exceeds the token limit).
          For the next page, pass the `cursor` RETURNED by the previous call
          — and only that: a hand-made cursor is refused. No more returned `cursor`
          = end of the backlog (a SHORT page is not the end), unless
          `pagination_note` is present: it then says why pagination
          stopped there, and there is nothing more to ask for. `direction` is
          repeated on each page, it cannot be deduced from the cursor.

        Args:
            op: relations (default) | invitations.
            direction: op="invitations" — 'received' (default) or 'sent'.
            cursor: pagination (relations, invitations) — always the one
                returned by the previous call, never built by hand.
            limit: page size.
            fields: op="relations" — field projection (`member_id` always
                kept; key absent from the whole page = refusal).
        """
        client = unipile_client()

        if op == "relations":
            return _page_de_relations(
                client.list_relations(cursor=cursor, limit=limit), fields)

        if op == "invitations":
            return client.list_invitations(direction,
                                           limit=limit if limit is not None else 50,
                                           cursor=cursor)

        raise _bad("op must be 'relations' or 'invitations' — acting on an invitation "
                   "is `linkedin_unipile_act`.")

    # ---- account: premium slate (Recruiter / Sales Navigator) -------------

    @mcp.tool()
    def linkedin_unipile_account(
        op: Literal["status", "contracts", "select", "inmail_balance",
                    "limits"] = "contracts",
        contract_id: Optional[str] = None,
        account_id: Optional[str] = None,
        service: Optional[Literal["classic", "recruiter", "sales_navigator"]] = None,
    ) -> dict:
        """The connected LinkedIn account: its STATE (op="status"), and its premium
        Recruiter / Sales Navigator slate (the three other ops).

        - **"status"** — "is my LinkedIn connected?": `connected`,
          `account_id`, `account_name`, and `alive` (the session may be DEAD while
          the account stays linked — checkpoint, rotated cookie). Always answers;
          `connected:false` carries `next_step`, the missing step. **This is the op to
          use to verify a messaging onboarding** (#452: an agent had invented
          it, got an `invalid_arguments` and wrongly concluded
          that the channel was not connected). Right after a connection flow,
          pass `account_id` = the `account_id=…` value from the return page's
          address: this is what proves WHICH account to link; without it, the linking is
          refused (`binding.reason = "ambiguous_candidates"`) if several
          connections happened at the same time on the shared key.
        - **"contracts"** (default): the available premium contracts — the `id` to
          pass to op="select".
        - **"select"**: activates a contract for the premium calls that follow.
        - **"inmail_balance"**: InMail credit balance (premium messages); `service`
          narrows it to one product (`recruiter` for the Recruiter seat's credits).
        - **"limits"**: the sending limits the account's OWNER set (invitations per
          day and per week, messages per day, profile visits per day): for each, `max`
          (null = none), `used` on its rolling window and `resets_at`. Read it before a
          batch of invitations or messages and pace the batch under it: past a limit
          every action is refused (`linkedin_sending_limit_reached`), nothing is sent.

        The three premium ops require the matching subscription ON the connected
        account and the premium seat activated at connect
        (`unipile_connect_start(premium=…)`) — otherwise the premium APIs answer
        403 "out of your scope". `op="status"`, for its part, requires nothing.

        Args:
            op: status | contracts (default) | select | inmail_balance | limits.
            contract_id: op="select" — id returned by op="contracts".
            account_id: op="status" — the `account_id` read from the address of the
                connection flow's return page (proof of the account to link).
            service: op="inmail_balance" — classic | recruiter | sales_navigator.
        """
        # BEFORE `unipile_client()`: it RAISES when no account is linked, which
        # is exactly the state that `status` must be able to report (#452).
        if op == "status":
            return account_status("LINKEDIN",
                                  account_id_hint=(account_id or "").strip() or None)
        if account_id is not None:
            raise _bad("`account_id` only applies to op='status' (the proof of the account "
                       "to link on return from a connection flow)")
        if service is not None and op != "inmail_balance":
            raise _bad("`service` only applies to op='inmail_balance'")
        if str(service or "").lower() == "recruiter":
            _exiger_recruiter()

        client = unipile_client()

        if op == "contracts":
            return client.list_contracts()
        if op == "select":
            return client.select_contract(_need(contract_id, "contract_id", op))
        if op == "inmail_balance":
            return client.inmail_balance(service=service) if service else client.inmail_balance()
        if op == "limits":
            from .. import unipile_limites
            acct = unipile_limites.compte_du_client(client)
            if acct is None:
                raise _bad("no LinkedIn account resolved for this call")
            return {"account_id": acct, "limits": unipile_limites.vue(acct)}

        raise _bad("op must be 'status', 'contracts', 'select', 'inmail_balance' or 'limits'")

    # ---- Recruiter: job postings & candidates (reads) ---------------------

    @mcp.tool()
    def linkedin_unipile_job(
        op: Literal["postings", "posting", "applicants", "applicant",
                    "projects"] = "postings",
        job_id: Optional[str] = None,
        applicant_id: Optional[str] = None,
        cursor: Optional[str] = None,
        limit: Optional[int] = None,
    ) -> dict:
        """Job postings the connected account published on LinkedIn (the CLASSIC job
        posting product, `/linkedin/jobs`) and their applicants (reads). A
        LinkedIn Recruiter seat's postings, projects, pipeline and talent pool are
        `linkedin_unipile_recruiter`.

        `op`:
        - **"postings"** (default): the account's job postings. Paginated.
        - **"posting"**: detail of a posting (`job_id` from op="postings").
        - **"applicants"**: candidates of a posting. Paginated.
        - **"applicant"**: detail of a candidate (`applicant_id` from op="applicants").
        - **"projects"**: Recruiter hiring projects (also
          `linkedin_unipile_recruiter(op="projects")`, with filters). Paginated.

        Args:
            op: postings (default) | posting | applicants | applicant | projects.
            job_id: posting id (posting, applicants, applicant).
            applicant_id: op="applicant" — candidate id.
            cursor: pagination.
            limit: page size.
        """
        if op == "projects":
            _exiger_recruiter()
        client = unipile_client()

        if op == "postings":
            return client.list_job_postings(cursor=cursor, limit=limit)
        if op == "posting":
            return client.get_job_posting(_need(job_id, "job_id", op))
        if op == "applicants":
            return client.list_job_applicants(_need(job_id, "job_id", op),
                                              cursor=cursor, limit=limit)
        if op == "applicant":
            return client.get_job_applicant(_need(job_id, "job_id", op),
                                            _need(applicant_id, "applicant_id", op))
        if op == "projects":
            return client.list_hiring_projects(cursor=cursor, limit=limit)

        raise _bad("op must be 'postings', 'posting', 'applicants', 'applicant' "
                   "or 'projects'")

    # ---- LinkedIn Recruiter seat (reads) -----------------------------------

    @mcp.tool(annotations=LECTURE)
    def linkedin_unipile_recruiter(
        op: Literal["parameters", "projects", "project", "pipeline", "applicants",
                    "apply_starters", "applicant", "cv", "talent_search", "jobs",
                    "job", "project_job", "job_budget", "job_slots"] = "projects",
        project_id: Optional[str] = None,
        applicant_id: Optional[str] = None,
        job_id: Optional[str] = None,
        filters: Optional[dict] = None,
        type: Optional[str] = None,
        source: Optional[Literal["SEARCH", "JOB_POSTING", "APPLICANTS", "PIPELINE",
                                 "JOBS"]] = None,
        keywords: Optional[str] = None,
        stage_id: Optional[str] = None,
        status: Optional[list[Literal["ACTIVE", "CLOSED"]]] = None,
        sort_by: Optional[str] = None,
        state: Optional[list[Literal["DRAFT", "OPEN", "CLOSED", "REVIEW",
                                     "SUSPENDED"]]] = None,
        location: Optional[list[str]] = None,
        job_poster: Optional[list[str]] = None,
        contract: Optional[list[str]] = None,
        workplace_type: Optional[list[Literal["ON_SITE", "REMOTE", "HYBRID"]]] = None,
        cursor: Optional[str] = None,
        limit: Optional[int] = None,
        fields: Optional[list[str]] = None,
    ) -> dict:
        """Closed unless LinkedIn Recruiter is opened for the organization.

        Reads a LinkedIn Recruiter seat: hiring projects, their pipeline, the talent
        pool (applicants), the seat's job postings. Needs the seat on the connected account
        and the premium access at connect (`unipile_connect_start(premium="recruiter")`),
        otherwise upstream answers 403. Several Recruiter contracts on the account →
        `linkedin_unipile_account(op="contracts")` then `op="select"` first. Searching
        people (Open to Work…) is
        `linkedin_unipile_search(api="recruiter", spotlights=["OPEN_TO_WORK"])`; acting
        (InMail, pipeline, projects, postings) is `linkedin_unipile_act`.

        `op`:
        - **"parameters"**: ids of a Recruiter filter — `type` (e.g. JOB_TITLE, SKILL,
          LOCATION, COMPANY…) and `source` SEARCH | JOB_POSTING (the search filters),
          APPLICANTS / PIPELINE (with `project_id`; PIPELINE also `stage_id`) or JOBS;
          `keywords` narrows. Each `source` takes its own `type`s; a wrong pair is refused.
        - **"projects"** (default): hiring projects — `status` [ACTIVE, CLOSED],
          `sort_by`, `keywords`. Paginated.
        - **"project"**: one project (`project_id`): its pipeline STAGES
          (`pipeline.stages[].id` = the `stage` of `linkedin_unipile_act(op="update_member")`)
          and its talent pool CHANNELS (`talent_pool.channels[].id`).
        - **"pipeline"**: the project's pipeline candidates; `filters` = Unipile's pipeline
          filters (`stage_id`, `spotlights` [OPEN_TO_WORK, ACTIVE_TALENT,
          MISSED_CANDIDATES], …). Each item is `{object, profile}`: the ids are under
          `profile`. Paginated.
        - **"applicants"** / **"apply_starters"**: the talent pool's applicants / those
          who started applying; `filters` as Unipile names them (`spotlights` ACTIVE_TALENT,
          OPEN_TO_WORK, VERIFIED_APPLICANTS, HIGHLIGHTED_FOR_REVIEW). An applicant's
          ids are under `profile`. Paginated.
        - **"applicant"**: one applicant (`project_id`, `applicant_id` = the applicant's
          Profile ID, `profile.id` of an op="applicants" item — the reference's words).
        - **"cv"**: an applicant's resume (`applicant_id` = the applicant PROFILE id,
          `AEM…`): returns a file `source`, nothing downloaded — pass it as is to a tool
          that takes a file reference.
        - **"talent_search"**: searches the project's talent pool — `filters.channel_id`
          (a RECRUITER_SEARCH channel of op="project") required, plus Unipile's fields
          (`spotlights` OPEN_TO_WORK, ACTIVE_TALENT, REDISCOVERED_CANDIDATES,
          INTERNAL_CANDIDATES, INTERESTED_IN_YOUR_COMPANY, HAVE_COMPANY_CONNECTIONS; never
          `save_search`/`save_custom_filter`, refused). Paginated.
        - **"jobs"**: the seat's job postings — `state` (list of DRAFT, OPEN, CLOSED,
          REVIEW, SUSPENDED), `sort_by` (LAST_ACCESS_TIME, CHRONOLOGICAL,
          REVERSE_CHRONOLOGICAL), `location` / `job_poster` / `contract` (lists of ids:
          op="parameters" source JOBS, types LOCATION, SEAT, CONTRACT), `workplace_type`
          (list of ON_SITE, REMOTE, HYBRID). Paginated. **"job"** one posting
          (`job_id`); **"project_job"** the posting of a project; **"job_budget"** a
          posting's budget (`project_id`, `job_id`); **"job_slots"** the seat's job slot
          credits.

        Arguments an op does not take are refused, never ignored. Profile photos are
        dropped from the answers.

        Args:
            op: see above (default "projects").
            project_id: the hiring project (op="projects" gives them).
            applicant_id: applicant / cv.
            job_id: job / job_budget.
            filters: pipeline / applicants / apply_starters / talent_search — the body
                Unipile takes, its names.
            type: op="parameters" — the filter type.
            source: op="parameters" — where the filter is used.
            keywords: parameters / projects.
            stage_id: op="parameters" with source PIPELINE.
            status: op="projects".
            sort_by: projects / jobs.
            state / location / job_poster / contract / workplace_type: op="jobs".
            cursor: pagination.
            limit: page size.
            fields: a list op — the keys kept per item, `parent.key` for a sub-key
                (e.g. `["profile.first_name", "profile.headline"]` on the pipeline). The
                ids that address an item stay whatever is named — `id`, `candidate_id`,
                `member_id`, `public_identifier`, at the top and under `profile` (where
                pipeline items and applicants carry them). A key no item carries is
                refused. Omitted = every field.
        """
        _exiger_recruiter()
        if fields is not None and op not in unipile_recruiter.LISTES:
            raise _bad(f"`fields` applies to the list ops "
                       f"({', '.join(unipile_recruiter.LISTES)}), not op='{op}'")
        a = dict(project_id=project_id, applicant_id=applicant_id, job_id=job_id,
                 filters=filters, type=type, source=source, keywords=keywords,
                 stage_id=stage_id, status=status, sort_by=sort_by, state=state,
                 location=location, job_poster=job_poster, contract=contract,
                 workplace_type=workplace_type, cursor=cursor, limit=limit)
        try:
            res = unipile_recruiter.lire(
                unipile_client, op, a, garde=lambda c, fn: _scrape(_actor_key(), fn, c))
        except unipile_recruiter.Refus as e:
            raise _bad(str(e)) from None
        try:
            return unipile_recruiter.projeter(res, fields)
        except unipile_recruiter.Refus as e:
            raise _bad(str(e)) from None


# --- The "connect" step, declared HERE and not in the auth module -------------
#
# ⚠️ A flow is declared at IMPORT of its module. `unipile_connect` is imported
# only INSIDE the handlers (lazy import): declaring it there amounted to never
# declaring it at boot — the production catalogue did not see it, while the
# tests did because their fixture imported the convenience module.
# Third time this week that a test bench diverges from the real setup; the
# rule that comes out of it is simple: **a declaration lives in a module that boot
# loads**, and `tools/unipile.py` is one (the connector is in the registry).
connector_flow.declare(
    "unipile",
    start=lambda ctx, values: _start_hosted_flow(ctx, values),
    label="Connect a messaging account",
    params=(connector_flow.FlowParam(
        name="channel", label="Channel to connect", default="linkedin",
        options=(("linkedin", "LinkedIn"), ("whatsapp", "WhatsApp"),
                 ("telegram", "Telegram"), ("instagram", "Instagram"))),),
)

# ⚠️ **One flow per CHANNEL, without a channel parameter** (split of 2026-08-28). Before, a
# single `unipile` flow carried a `channel` to pick from a list: the card
# asked "which one?" because it represented all six. Now each channel
# has its card, hence its flow, and the channel is DERIVED from the connector
# (`Connector.hosted_channel`) instead of being typed in. The step loses nothing and gains
# a guard: you can no longer start a WhatsApp connection from the
# Telegram card. The front has nothing to change — it renders `connect.params`, which is
# simply empty here.
#
# `unipile` itself has NO flow any more: it is the provider account, its card sets
# a key. The `unipile_connect_start(channel=…)` tool stays multi-channel (it
# belongs to no capability — see the `unipile` namespace).
#
# ⚠️ This sentence is FALSE with respect to the declaration above, and staying that way is deliberate
# (2026-08-29). The multi-channel flow of `unipile` is PRODUCTION code that the
# split was supposed to leave intact — `test_le_compte_garde_son_code_de_production` holds
# it. What was supposed to change was on the SCREEN side: the front rendered this list of
# six on all SEVEN cards, so the WhatsApp card offered to connect LinkedIn.
# Fixed there (third-party front v1.17.0, `hostedChannelOf`), by reading
# `auth.hosted_channel` — the account's card keeps its six, each channel card
# has only its own.
for _con in providers.REGISTRY.values():
    if not _con.hosted_channel:
        continue
    connector_flow.declare(
        _con.name,
        # `_ch` captured by value (argument default): a closure over `_con`
        # would make the six flows identical, all on the last channel of the loop.
        start=(lambda ctx, values, _ch=_con.hosted_channel.lower():
               _start_hosted_flow(ctx, {**values, "channel": _ch})),
        label=f"Connect my {_con.label} account",
    )
del _con


async def _start_hosted_flow(ctx, values: dict):
    """Delegates to the shared REST+MCP body, lazily imported (it pulls the provider's
    client). The two outcomes of the flow — link to open, or account adopted — are
    handled there: adoption becomes a typed refusal, not a mangled contract."""
    from .. import unipile_connect
    return await unipile_connect._start_flow(ctx, values)
