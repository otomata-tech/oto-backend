"""LinkedIn Ads — the Matched Audiences WRITES, in one tool: `linkedin_ads_act` (18/12/2026).

`tools/linkedin_ads.py` only reads and stays that way (`LECTURE`); the writes live in
their OWN tool because an MCP client authorizes TOOLS, not ops (`ACTE`, convention
`<ns>_act` of 17/10/2026, `tests/test_convention_act.py`). Same credential as the reads —
the person's LinkedIn sign-in — but consented at the `full` access level, which adds
`rw_dmp_segments` (`providers/linkedin_ads.ACCESS_LEVELS`).

Ops (each with `dry_run`: every check runs identically, only the LinkedIn write is
skipped):

- `create_audience`: an empty audience (DMP segment, USER or COMPANY) on an ad account,
  onboarded to LinkedIn. LinkedIn needs ~5 s before it accepts members. Accepted without
  an id, it may exist: refused as `linkedin_ads_creation_unconfirmed` (`_creer`).
- `add_members` / `remove_members`: people (`members`, email hashed SHA-256 BY THE LIB
  before anything leaves — `oto.tools.linkedin_ads.audiences.hash_email`) or companies
  (`companies`), at most `MAX_PER_CALL` per call — ONE LinkedIn request, well inside the
  45 s invoke timeout (`api_routes`) with the lib's 30 s read timeout. A REMOVE must repeat
  the identifiers of the ADD. The answer is a receipt `{total, succeeded, unconfirmed:
  [index], failed: [{index, error}]}`, never a member's value; `unconfirmed` = accepted by
  LinkedIn without a word on the entry, said in `next` (`_recu`).
- `delete_audience`: deletes the audience; its `dry_run` reads it first and shows what
  would go.

⚠️ Gates, in order: the instance switch `LINKEDIN_ADS_AUDIENCES` (off: the `full` level
does not apply anywhere); the org's access level (`read`, the DEFAULT, serves none of
these ops — the call guard refuses, the toolbox hides the tool); the person's grant must
carry `rw_dmp_segments` (`auth.require_audiences`: a sign-in consented at `read` is told
to reconnect); then the MCP client's confirmation (`ACTE`). LinkedIn itself refuses a
VIEWER (403).

Pacing: the same per-person guard as the reads (`linkedin_ads._GARDE`), no retry of a
429 — far below LinkedIn's 600 (users) / 300 (companies) requests per minute per member.

Personal data: `members` and `companies` are ARGUMENTS in clear — masked in the call log
(`journal_secrets`). An error message may quote an entry or LinkedIn's answer: it reaches
the caller, and the call log and Sentry keep its code only (`erreurs_tues`,
`providers/linkedin_ads.py`).

Client calls are written out (`_client().create_segment(…)`) so the version-skew probe
(`test_tools_client_methods_exist`) can check them.
"""
from __future__ import annotations

from typing import TYPE_CHECKING, Any, Literal, Optional

from fastmcp import FastMCP

from .. import access
from .lecture import ACTE
from .linkedin_ads import _COMPTE, AUDIENCE_RULES, _bad, _run

if TYPE_CHECKING:  # the annotation only — the core is imported at call time
    from oto.tools.linkedin_ads import LinkedInAudiencesClient

_NAME = "linkedin_ads_act"
_CONNECTOR = "linkedin_ads"
#: Members (or companies) per call: one LinkedIn BATCH_CREATE (its own cap is 5,000).
MAX_PER_CALL = 5000
#: LinkedIn's `sourcePlatform` for this instance's segments — a platform syncing audiences
#: for many advertisers. It must match the use case declared when LinkedIn grants Matched
#: Audiences to the instance's application.
SOURCE_PLATFORM = "PARTNER_API"
#: Valid elements a dry_run shows (hashed — never an email in clear).
_APERCU = 3

_OPS = ("create_audience", "add_members", "remove_members", "delete_audience")
#: op → the arguments it reads, REQUIRED first (`members` / `companies`: exactly one).
_ARGS: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = {
    "create_audience": (("account_id", "name"), ("audience_type", "description")),
    "add_members": (("segment_id",), ("members", "companies")),
    "remove_members": (("segment_id",), ("members", "companies")),
    "delete_audience": (("segment_id",), ()),
}


def _check(op: str, given: dict) -> None:
    required, optional = _ARGS[op]
    stray = sorted(k for k, v in given.items() if v is not None
                   and k not in required and k not in optional)
    if stray:
        raise _bad(f"op='{op}' does not take {', '.join(f'`{k}`' for k in stray)}. "
                   "Nothing was done.")
    missing = [k for k in required if given.get(k) in (None, "", [])]
    if missing:
        raise _bad(f"op='{op}' requires {', '.join(f'`{k}`' for k in missing)}. "
                   "Nothing was done.")


def _lib():
    """`oto.tools.linkedin_ads.audiences`, imported AT CALL TIME: the tool stays mounted
    (and refuses, saying so) while the pinned tag does not ship it."""
    import importlib

    try:
        return importlib.import_module("oto.tools.linkedin_ads.audiences")
    except ImportError as e:
        raise _bad("LinkedIn Matched Audiences is not installed on this instance (the "
                   "pinned connectors library does not ship it yet): tell the operator. "
                   "Nothing was done.") from e


def _gates(sub: str) -> None:
    """The instance switch, then the person's grant — said with their cause even when a
    call reaches the tool without the common guard (stdio)."""
    from ..auth import linkedin_ads as li_auth
    from ..connectors import access_levels

    decl = access_levels.declared(_CONNECTOR)
    gate = decl.gate_of(access_levels.FULL) if decl is not None else None
    if gate is not None:
        raise _bad(f"LinkedIn Matched Audiences is off on this instance (instance setting "
                   f"{gate} is not on): a platform operator turns it on once LinkedIn has "
                   f"granted the product to the instance's application. Nothing was done.",
                   "linkedin_ads_audiences_off")
    try:
        li_auth.require_audiences(sub)
    except RuntimeError as e:
        raise _bad(str(e), "linkedin_ads_not_available") from None


def _client() -> LinkedInAudiencesClient:
    """The Matched Audiences client of THIS caller. The name and the UNQUOTED annotation
    are a contract of the version-skew probe."""
    from ..auth import linkedin_ads as li_auth

    compte = _COMPTE.get()
    jeton = li_auth.jeton_du_compte(access.current_user_sub_or_raise(),
                                    {} if compte is None else compte)
    return li_auth._paquet().LinkedInAudiencesClient(jeton)


def _digits(name: str, value: Any) -> str:
    text = str(value).strip() if value is not None and not isinstance(value, bool) else ""
    if not text.isascii() or not text.isdigit() or len(text) > 20:
        raise _bad(f"`{name}` must be digits; got {value!r}. Nothing was done.")
    return text


def _creer(compte: str, name: str, genre: str, description: Optional[str]) -> dict:
    """One creation. LinkedIn accepting it without an id is NOT a success nor a plain
    failure: the audience may exist, and creating again could make a second one."""
    non_confirmee = _lib().SegmentNotConfirmed
    try:
        return _client().create_segment(
            compte, name, source_platform=SOURCE_PLATFORM, segment_type=genre,
            description=description)
    except non_confirmee:
        raise _bad("LinkedIn accepted the creation but gave no id: the audience may exist. "
                   "Before creating it again, look for its name with `linkedin_ads` "
                   f"op='list_audiences', account_id='{compte}' (every page: follow "
                   "`next_page_token`). Found: use its id. Create again only if it is not "
                   "there.", "linkedin_ads_creation_unconfirmed") from None


def _recu(recu: dict, sid: str, action: str, op: str) -> dict:
    """The library's receipt, plus what to do with the entries LinkedIn said nothing of."""
    out = {**recu, "segment_id": sid, "action": action}
    if recu["unconfirmed"]:
        out["next"] = (
            "`unconfirmed`: LinkedIn took the call without saying whether these entries "
            "(positions in your list) went through. Do not count them as done: send those "
            f"entries again with op='{op}'; repeating an entry is harmless.")
    return out


def _batch(op: str, members: Optional[list], companies: Optional[list]):
    if (members is None) == (companies is None):
        raise _bad(f"op='{op}' takes exactly one of `members` (people, for a USER "
                   "audience) or `companies` (for a COMPANY audience). Nothing was done.")
    items = members if members is not None else companies
    if not isinstance(items, list) or not items:
        raise _bad(f"op='{op}': the list is empty. Nothing was done.")
    if len(items) > MAX_PER_CALL:
        raise _bad(f"op='{op}' takes at most {MAX_PER_CALL} entries per call (one LinkedIn "
                   f"batch); got {len(items)}. Split the list. Nothing was done.")
    return items, members is not None


def _preview_members(op: str, segment_id: str, items: list, people: bool) -> dict:
    """What a dry_run of add/remove shows: counts, the refused entries by index, and a
    few valid elements as LinkedIn would receive them (emails already hashed)."""
    lib = _lib()
    build = lib.user_element if people else lib.company_element
    action = "ADD" if op == "add_members" else "REMOVE"
    valides, refus = [], []
    for index, item in enumerate(items):
        try:
            valides.append(build(item, action))
        except ValueError as e:
            refus.append({"index": index, "error": str(e)})
    return {"dry_run": True, "op": op, "segment_id": segment_id,
            "kind": "users" if people else "companies", "action": action,
            "total": len(items), "would_send": len(valides), "failed": refus,
            "sample": valides[:_APERCU]}


def register(mcp: FastMCP) -> None:
    # NO import from the core here: the tool stays mounted (and refuses, saying so)
    # while the pinned connectors tag does not ship `audiences`.

    @mcp.tool(name=_NAME, annotations=ACTE)
    def linkedin_ads_act(
        op: Literal[_OPS],
        account_id: Optional[str] = None,
        name: Optional[str] = None,
        audience_type: Optional[Literal["USER", "COMPANY"]] = None,
        description: Optional[str] = None,
        segment_id: Optional[str] = None,
        members: Optional[list[dict]] = None,
        companies: Optional[list[dict]] = None,
        dry_run: bool = False,
    ) -> Any:
        """⚠️ WRITES LinkedIn Matched Audiences (DMP segments) on an ad account, with the person's own LinkedIn sign-in: creates an audience, sends LinkedIn contacts or companies to match, removes them, deletes an audience. Reading audiences is `linkedin_ads` (op='list_audiences', 'audience_status').

        Never touches a campaign, a budget or a bid; an audience costs nothing until a
        campaign targets it. Needs the org's `full` access level for LinkedIn Ads (an
        org admin sets it; off unless the instance opens Matched Audiences), a sign-in
        consented at that level (otherwise the refusal says to reconnect), and a
        Campaign Manager role OTHER than VIEWER on the account. Prepare with
        dry_run=true and show the preview first.

        `op`:
        - `create_audience`: `account_id`, `name`, `audience_type` USER (people,
          default) or COMPANY, optional `description` → `{id, account, name, type}`.
          Wait ~5 s before adding members. If LinkedIn gives no id, the refusal says
          so: look for the name with op='list_audiences' before creating again.
        - `add_members` / `remove_members`: `segment_id` and EXACTLY ONE of
          `members` (people) or `companies`, at most 5,000 per call (split longer
          lists). A person: `{email, firstName, lastName, title, company, country}` —
          an `email` (sent SHA-256 hashed, never in clear; an already hashed SHA-256
          hex is accepted) or both names. ONLY the email is hashed: names, title,
          company and country reach LinkedIn in clear, leave them out if the email is
          enough; `country` ISO-2 (FR); texts beyond
          LinkedIn's limits are cut (names 35, title 100, company 50). A company: at
          least one of `companyName`, `organizationUrn` (urn:li:organization:<id>),
          `companyWebsiteDomain`, `companyEmailDomain`, `companyPageUrl`. A removal
          must repeat the identifiers of the addition. Sending the same entry twice
          is harmless. → `{total, succeeded, unconfirmed: [index], failed: [{index,
          error}]}`, `index` being the position in your list. `unconfirmed`: LinkedIn
          did not say whether the entry went through; send those entries again.
        - `delete_audience`: `segment_id` — deletes the audience and its ad segment
          (LinkedIn refuses while an active campaign uses it).

        LinkedIn matches within ~48 h (follow it with `linkedin_ads`
        op='audience_status'); campaigns need ≥ 300 matched members; an audience
        unused for 30 days is archived. Calls are paced per person; a 429 is not
        retried.

        Args:
            op: create_audience | add_members | remove_members | delete_audience.
            account_id: create_audience — the ad account (digits), from
                `linkedin_ads` op='account_roles'.
            name: create_audience — the audience's name.
            audience_type: create_audience — USER (default) or COMPANY.
            description: create_audience — optional.
            segment_id: add_members / remove_members / delete_audience — the audience
                id (digits), from create_audience or op='list_audiences'.
            members: add_members / remove_members — people, see above.
            companies: add_members / remove_members — companies, see above.
            dry_run: run every check and return a preview, write nothing.
        """
        sub = access.current_user_sub_or_raise()
        _check(op, {"account_id": account_id, "name": name,
                    "audience_type": audience_type, "description": description,
                    "segment_id": segment_id, "members": members,
                    "companies": companies})
        _gates(sub)

        if op == "create_audience":
            compte = _digits("account_id", account_id)
            if not isinstance(name, str) or not name.strip():
                raise _bad("`name` is required. Nothing was done.")
            genre = audience_type or "USER"
            if dry_run:
                return {"dry_run": True, "op": op, "would_create": {
                    "account": f"urn:li:sponsoredAccount:{compte}", "name": name.strip(),
                    "type": genre, "sourcePlatform": SOURCE_PLATFORM,
                    "description": description}}
            res = _run(lambda: _creer(compte, name, genre, description), audiences=True)
            return {**res, "next": "Wait ~5 s, then op='add_members' with this id.",
                    "hint": AUDIENCE_RULES}

        sid = _digits("segment_id", segment_id)
        if op == "delete_audience":
            if dry_run:
                courant = _run(lambda: _client().get_segment(sid), audiences=True)
                return {"dry_run": True, "op": op, "would_delete": courant}
            return _run(lambda: _client().delete_segment(sid), audiences=True)

        items, people = _batch(op, members, companies)
        if dry_run:
            return _preview_members(op, sid, items, people)
        action = "ADD" if op == "add_members" else "REMOVE"
        if people:
            recu = _run(lambda: _client().stream_users(sid, action, items),
                        audiences=True)
        else:
            recu = _run(lambda: _client().stream_companies(sid, action, items),
                        audiences=True)
        return _recu(recu, sid, action, op)
