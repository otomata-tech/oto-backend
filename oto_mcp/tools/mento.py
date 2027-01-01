"""mento.cc tool — the person's recorded meetings, read-only.

Credential = the PERSON's mento.cc sign-in (OAuth 2.0 authorization code with PKCE),
acquired and renewed by `auth/mento.py`. The REST API is `https://mento.cc/api/v1`.

The five functions are those of the connector's description in the connectors library
(`connectors/mento/connector.yaml`, exposure `per_connector`, tool `mento`): same
names as `op`, same arguments, same texts — the agent reads the same thing on oto 1
and oto 2. The library ships the description, not a client: the calls are written
here (`appeler`), one GET per function. Every function reads, so the connector serves
ONE tool, `mento` (LECTURE), the function in `op` — no `mento_act`
(`tests/test_convention_act.py`).

Every argument is checked against what `op` reads (`_ARGS`): one it does not read is
REFUSED, never silently dropped, and a missing required one is named; the values are
checked against the description's patterns before any call. A 401 drops the cached
access token and retries ONCE with a renewed one; another 4xx becomes the named
refusal of the description's error table, the body fenced; 429 and 5xx stay what they
are, the error taxonomy classifies them as retryable.

The list and the search read one page by default and answer `{items, next_cursor,
pages}`, as the library's engine does; `all_pages` follows `next_cursor` up to
`max_pages` (at most 5). Their DEFAULT view (ADR 0047) keeps of each meeting's
headline its title and summary: its author and date are what `get_meeting` serves, one
meeting at a time. `full=True` returns each meeting as mento.cc sends it.

Every call goes out through oto's egress guard (`egress_transport`), on behalf of the
holder of the person's vault row.
"""
from __future__ import annotations

import re
from typing import Annotated, Any, Literal, Optional

from fastmcp import FastMCP
from mcp.types import ErrorData, INVALID_PARAMS
from pydantic import Field

from .. import access, egress_transport
from ..mcp_errors import McpError
from ..texte_tiers import cloture
from .lecture import LECTURE

_NAME = "mento"

API = "https://mento.cc/api/v1"
_TIMEOUT = 30

#: The pages a list or a search reads at most with `all_pages` (`pagination.max_pages`).
MAX_PAGES = 5

_CONTENUS = ("transcript", "minutes", "headline", "audio", "share")

_PAGINE = ("all_pages", "max_pages", "full")
#: What the default view keeps of a meeting's headline (`full=True`: all of it).
_TETE_GARDEE = ("title", "summary")
_FILTRES = ("from", "to", "participant", "team")

#: op → the arguments it reads (the description's input), REQUIRED first.
_ARGS: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = {
    "get_me": ((), ()),
    "list_meetings": ((), (*_FILTRES, "has", "lacks", "tag", "cursor", *_PAGINE)),
    "search_meetings": (("q",), (*_FILTRES, "cursor", *_PAGINE)),
    "get_meeting": (("id",), ()),
    "get_transcript": (("id",), ("from", "to")),
}
_OPS = tuple(_ARGS)

#: The description's patterns, matched WHOLE (`fullmatch`): a trailing newline fails.
_JOUR = re.compile(r"\d{4}-(?:0[1-9]|1[0-2])-(?:0[1-9]|[12]\d|3[01])")
_POSITION = re.compile(r"(?:(?:\d+:)?\d{1,2}:)?\d+(?:\.\d+)?")
_UUID = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-"
                   r"[0-9a-fA-F]{12}")
_EQUIPE = re.compile(r"personal|[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-"
                     r"[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")
_LONGUEURS = {"q": 200, "participant": 100, "tag": 50}

#: The description's error table, by status (`connector.errors`); a 401 is renewed and
#: replayed once, then refused in its own words (`register._lire`).
_MESSAGES = {
    "conditions": ("The person has not accepted the current terms of use of mento.cc: "
                   "they accept them on me.mento.cc, then the call works."),
    403: ("mento.cc refused: the person's account is not active yet (access request "
          "awaiting approval), or the sign-in was not granted read:recordings."),
    404: ("Meeting unknown, or not visible to the signed-in person (same answer), or no "
          "transcript yet: check the meeting id."),
    422: ("mento.cc rejected an argument: a day is YYYY-MM-DD, a position in the "
          "transcript is seconds, mm:ss or hh:mm:ss."),
}


def _bad(msg: str) -> McpError:
    return McpError(ErrorData(code=INVALID_PARAMS, message=msg))


def appeler(access_token: str, chemin: str, params: Optional[dict] = None, *,
            titulaire: tuple) -> Any:
    """One GET on the API, JSON asked (`Accept: application/json`: the transcript
    route answers plain text otherwise), through the egress guard on behalf of
    `titulaire`. Raises `UpstreamHTTPError` on a status >= 400."""
    from oto.tools.common.errors import UpstreamHTTPError

    with egress_transport.session(connector=_NAME, field="base_url",
                                  titulaire=titulaire) as s:
        r = s.get(API + chemin, timeout=_TIMEOUT,
                  params={k: v for k, v in (params or {}).items() if v is not None},
                  headers={"Authorization": f"Bearer {access_token}",
                           "Accept": "application/json"})
    if r.status_code >= 400:
        raise UpstreamHTTPError.from_response(r, service=_NAME)
    try:
        return r.json()
    except ValueError:
        raise UpstreamHTTPError(r.status_code, "mento.cc answered without JSON.",
                                service=_NAME, method="GET", url=API + chemin) from None


def _check(op: str, given: dict) -> None:
    """No argument is silently dropped: one that `op` does not read is refused, a
    required one that is missing is named, a value is held to the description's
    pattern."""
    required, optional = _ARGS[op]
    stray = sorted(k for k, v in given.items() if v is not None and v is not False
                   and k not in required and k not in optional)
    if stray:
        raise _bad(f"op='{op}' does not take {', '.join(f'`{k}`' for k in stray)}. "
                   "Nothing was done.")
    missing = [k for k in required if given.get(k) in (None, "")]
    if missing:
        raise _bad(f"op='{op}' requires {', '.join(f'`{k}`' for k in missing)}"
                   + (" (from op='list_meetings' or op='search_meetings')"
                      if "id" in missing else "") + ". Nothing was done.")
    fautes = []
    for cle in ("from", "to"):
        v = given.get(cle)
        if v is None:
            continue
        if op == "get_transcript" and not _POSITION.fullmatch(v):
            fautes.append(f"`{cle}` is a position: seconds, mm:ss or hh:mm:ss; got {v!r}")
        elif op != "get_transcript" and not _JOUR.fullmatch(v):
            fautes.append(f"`{cle}` is a day, YYYY-MM-DD; got {v!r}")
    if given.get("id") is not None and not _UUID.fullmatch(given["id"]):
        fautes.append(f"`id` is a meeting id (a UUID); got {given['id']!r}")
    if given.get("team") is not None and not _EQUIPE.fullmatch(given["team"]):
        fautes.append(f"`team` is a team id (a UUID) or `personal`; got {given['team']!r}")
    for cle, maxi in _LONGUEURS.items():
        v = given.get(cle)
        if v is not None and not 1 <= len(v) <= maxi:
            fautes.append(f"`{cle}` holds 1 to {maxi} characters")
    if given.get("cursor") == "":
        fautes.append("`cursor` is the `next_cursor` of the previous page")
    mp = given.get("max_pages")
    if mp is not None and not 1 <= mp <= MAX_PAGES:
        fautes.append(f"`max_pages` is 1 to {MAX_PAGES}")
    if mp is not None and not given.get("all_pages"):
        fautes.append("`max_pages` only counts with `all_pages=true` (one page is read "
                      "otherwise)")
    if fautes:
        raise _bad("; ".join(fautes) + ". Nothing was done.")


def _shape(page: dict, full: bool) -> dict:
    """The default view of a list or a search: each meeting's headline cut to its title
    and summary; the envelope (`next_cursor`, `pages`) intact. `full=True` returns the
    page as mento.cc sends it."""
    if full:
        return page
    return {**page, "items": [
        {**item, "headline": {k: v for k, v in item["headline"].items()
                              if k in _TETE_GARDEE}}
        if isinstance(item, dict) and isinstance(item.get("headline"), dict) else item
        for item in page["items"]]}


def _upstream_message(e) -> str:
    """A mento.cc refusal (4xx but 401 and 429): the description's message for its
    status, the body fenced."""
    status, body = e.status_code, e.body
    if status == 403 and isinstance(body, dict) and body.get("code") == "conditions":
        texte = _MESSAGES["conditions"]
    else:
        texte = _MESSAGES.get(status) or f"mento.cc refused the request (HTTP {status})."
    if body in (None, "", {}):
        return texte
    return texte + cloture("upstream-error-body", str(body),
                           origine="Refusal written by mento.cc",
                           lecture="a diagnostic")


def register(mcp: FastMCP) -> None:
    from oto.tools.common.errors import UpstreamHTTPError

    from ..auth import mento as mento_auth

    def _lire(chemin: str, params: Optional[dict] = None,
              depart: Optional[dict] = None) -> Any:
        """`depart`: the account of the tool call, shared by its pages."""
        depart = {} if depart is None else depart
        sub = access.current_user_sub_or_raise()
        for tentative in (1, 2):
            try:
                if not depart:
                    depart.update(mento_auth.compte(sub))
                jeton, titulaire = mento_auth.access_for(sub)
                mento_auth.exiger_le_compte(sub, depart)
                return appeler(jeton, chemin, params, titulaire=titulaire)
            except UpstreamHTTPError as e:
                if e.status_code == 401:
                    mento_auth.oublier_jeton(sub)
                    if tentative == 1:
                        continue
                    # NOT marked `credential_rejected`: the token refused here was
                    # issued a moment ago from the stored refresh token, so the
                    # person's grant is alive at the provider. What the API refuses is
                    # the token itself (its audience, the application's set-up): a
                    # reconnection would mint the same kind of token, and a mark would
                    # send the person into that loop while hiding an instance fault.
                    raise _bad("mento.cc refuses even a freshly renewed token (HTTP "
                               "401), though the sign-in is still accepted by its "
                               "provider: the token's audience or the application's "
                               "set-up is at fault, not the person's account. Tell the "
                               "instance operator; nothing was marked.")
                if 400 <= e.status_code < 500 and e.status_code != 429:
                    raise _bad(_upstream_message(e))
                raise
            except RuntimeError as e:
                # Dead grant, application refused or not configured.
                raise _bad(str(e))

    def _pages(params: dict, all_pages: bool, max_pages: Optional[int]) -> dict:
        """`{items, next_cursor, pages}`: one page, or with `all_pages` the following
        ones up to `max_pages`, by `next_cursor`."""
        limite = (MAX_PAGES if max_pages is None else max_pages) if all_pages else 1
        items: list = []
        suivant, lues = params.get("cursor"), 0
        depart: dict = {}
        while True:
            page = _lire("/recordings", {**params, "cursor": suivant}, depart)
            if not isinstance(page, dict) or not isinstance(page.get("items"), list):
                raise UpstreamHTTPError(502, "mento.cc answered a page without `items`.",
                                        service=_NAME, method="GET",
                                        url=API + "/recordings")
            lues += 1
            items += page["items"]
            suivant = page.get("next_cursor")
            if not suivant or lues >= limite:
                return {"items": items, "next_cursor": suivant or None, "pages": lues}

    @mcp.tool(name=_NAME, annotations=LECTURE)
    def mento(
        op: Annotated[Literal[_OPS], Field(
            description="The function: get_me, list_meetings, search_meetings, "
                        "get_meeting or get_transcript.")] = "list_meetings",
        q: Annotated[Optional[str], Field(
            description="search_meetings — Words to look for, web search syntax.")] = None,
        id: Annotated[Optional[str], Field(
            description="get_meeting / get_transcript — The meeting id, from "
                        "list_meetings or search_meetings.")] = None,
        from_: Annotated[Optional[str], Field(
            alias="from",
            description="list_meetings / search_meetings — Meetings started on or after "
                        "this day, YYYY-MM-DD. get_transcript — First position: seconds, "
                        "mm:ss or hh:mm:ss.")] = None,
        to: Annotated[Optional[str], Field(
            description="list_meetings / search_meetings — Meetings started before this "
                        "day (excluded), YYYY-MM-DD. get_transcript — Position where the "
                        "slice stops (excluded): seconds, mm:ss or hh:mm:ss.")] = None,
        participant: Annotated[Optional[str], Field(
            description="list_meetings / search_meetings — Only meetings with a "
                        "participant whose name contains this text, case ignored.")] = None,
        team: Annotated[Optional[str], Field(
            description="list_meetings / search_meetings — Only the meetings of this team "
                        "(its id, from team.id), or personal for the person's "
                        "own.")] = None,
        has: Annotated[Optional[Literal[_CONTENUS]], Field(
            description="list_meetings — Only meetings that have this content.")] = None,
        lacks: Annotated[Optional[Literal[_CONTENUS]], Field(
            description="list_meetings — Only meetings that lack this content.")] = None,
        tag: Annotated[Optional[str], Field(
            description="list_meetings — Only meetings with this tag.")] = None,
        cursor: Annotated[Optional[str], Field(
            description="list_meetings / search_meetings — next_cursor of the previous "
                        "page.")] = None,
        all_pages: Annotated[bool, Field(
            description="list_meetings / search_meetings — Read the following pages too, "
                        "up to max_pages (at most 5).")] = False,
        max_pages: Annotated[Optional[int], Field(
            description="list_meetings / search_meetings — Pages read when all_pages is "
                        "true.")] = None,
        full: Annotated[bool, Field(
            description="list_meetings / search_meetings — True returns each meeting as "
                        "mento.cc sends it. The default keeps of its headline the title "
                        "and summary (author and date: op='get_meeting').")] = False,
    ) -> Any:
        """mento.cc keeps the meeting recordings of the signed-in person: metadata,
        participants, transcript, minutes written by an agent, and a headline (title and
        summary) once the meeting is finalised. Read only. The person sees their personal
        meetings and those of the teams they belong to.

        `op`:
        - `get_me` — Get the mento.cc account the sign-in acts as: {owner_id, via,
          can_write, email (null when not recorded), default_team_id, transcribe_with}.
          Nothing of the meetings is read. In French: mon compte mento, compte mento
          connecté.
        - `list_meetings` — List the meetings visible to the person, latest first:
          {items, next_cursor}. Each item: id, title (from the recorder), headline (null,
          or {title, summary, author, updated_at} once finalised; show it instead of the
          title), started_at, duration_s, participants (names), tags, team (null:
          personal, or {id, name}), contents (which of transcript, minutes, headline,
          audio, share it has), excerpt (first line of its latest minutes, or null).
          Meetings to finalise: has=transcript and lacks=headline. To find a subject,
          use search_meetings. In French: lister les réunions, mes réunions
          enregistrées, réunions de la semaine.
        - `search_meetings` — Search the meetings visible to the person: q is looked up
          in the transcripts, in French with stemming and web search syntax (words,
          "exact phrase", or, -excluded); the titles and headlines only match q as a
          plain substring, case ignored, without that syntax. Answer {items,
          next_cursor} with the fields of list_meetings, plus snippet: the passages of
          the transcript that match. Read the whole passage with get_transcript. In
          French: chercher dans les réunions, retrouver une réunion, ce qui a été dit
          en réunion.
        - `get_meeting` — Get one meeting: the fields of list_meetings, plus
          has_transcript, transcription (how it was transcribed: engine, language,
          participants declared by the recorder...), audio (null, or {status,
          size_bytes, sha256}; never the file) and minutes ([{name, author,
          updated_at}]). Read its transcript with get_transcript. In French: détail
          d'une réunion, fiche d'une réunion.
        - `get_transcript` — Get the transcript of a meeting, whole or between two
          positions: {recording_id, from, to, text}. text holds lines "[mm:ss] SPEAKER:
          text" ([h:mm:ss] past one hour). from is included, to excluded. A long meeting
          reads better in slices; a 404 also means no transcript yet. In French:
          transcript d'une réunion, transcription d'une réunion, ce qui s'est dit.

        list_meetings and search_meetings answer {items, next_cursor, pages}, 50 items a
        page; by default each headline keeps its title and summary (see `full`). An
        argument the op does not read is refused.
        """
        _check(op, {"q": q, "id": id, "from": from_, "to": to,
                    "participant": participant, "team": team, "has": has,
                    "lacks": lacks, "tag": tag, "cursor": cursor,
                    "all_pages": all_pages, "max_pages": max_pages, "full": full})
        if op == "get_me":
            return _lire("/me")
        if op == "get_meeting":
            return _lire(f"/recordings/{id}")
        if op == "get_transcript":
            return _lire(f"/recordings/{id}/transcript", {"from": from_, "to": to})
        filtres = {"from": from_, "to": to, "participant": participant, "team": team,
                   "cursor": cursor}
        if op == "search_meetings":
            return _shape(_pages({"q": q, **filtres}, all_pages, max_pages), full)
        return _shape(_pages({**filtres, "has": has, "lacks": lacks, "tag": tag},
                             all_pages, max_pages), full)
