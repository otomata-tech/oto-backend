"""3CX — phone system: call log, recordings (this module) and configuration
(`threecx_config` reads, `threecx_act` writes).

Credential = the address of the phone system (`base_url`) + ONE access: API client
(`client_id`/`client_secret`) or user account (`username`/`password`),
resolved per call via `access.resolve_credential_fields("threecx")` (ADR 0011).
The token carries the rights of that access: what it cannot see, no tool
can see.

**Surface**:
- `threecx_call` (list/export) — one page of the call log over a period,
  or the whole period as a CSV file (a day's "call traces"),
  optionally reduced to the recorded segments;
- `threecx_recording` — the audio of a recording, put in transit
  (`transit.deposer`): a short `source` `{kind: "transit", ref}` that
  `transcription_create` (any `file_source` consumer) reads server-side;
  a signed URL only on request (`link=true`), to listen to it.

`base_url` is a destination chosen by the user: every client construction goes
through `egress.check_url` (tool AND probe), and the client's token requests and
API calls go out through a session pinned by the same guard at connection time.
"""
from __future__ import annotations

import csv
import io
import re
from contextlib import contextmanager
from typing import Iterator, Literal, Optional

from fastmcp import FastMCP
from mcp.types import ErrorData, INVALID_PARAMS

from .. import access, egress, egress_transport, output_projection, transit
from ..csv_formules import cellule
from ..connectors import verify as connector_verify
from ..fichier_borne import THREECX_ENREGISTREMENT_MAX, sous_plafond
from ..mcp_errors import McpError

_NAME = "threecx"
# The fields of each access mode (`auth_mode`, the card's discriminator).
_ACCES = {"api_client": ("client_id", "client_secret"), "user": ("username", "password")}
# Body columns of a call-log row: rendered as a size in the trimmed view.
_CORPS = ("QualityReport", "Summary", "Transcription")
_ADRESSE = ("CallHistoryId", "StartTime", "SrcRecId", "DstRecId")
# Export: the file's columns, in order. `SegmentId` and `CallId` are not in it:
# upstream numbers them per response, they identify nothing.
_COLONNES = (
    "StartTime", "Direction", "CallType", "Status", "Answered",
    "SourceDn", "SourceCallerId", "SourceDisplayName",
    "DestinationDn", "DestinationCallerId", "DestinationDisplayName",
    "RingingDuration", "TalkingDuration", "CallCost", "Reason",
    "MainCallHistoryId", "CallHistoryId", "CdrId", "SrcRecId", "DstRecId",
)
_DUREES = ("RingingDuration", "TalkingDuration")
_PAGE_EXPORT = 500
_EXPORT_PAGES_MAX = 200  # 100,000 segments ; a day has a few thousand
_DUREE_ISO = re.compile(r"^P(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:([\d.]+)S)?)?$")


def _bad(msg: str) -> McpError:
    return McpError(ErrorData(code=INVALID_PARAMS, message=msg))


def _champs(fields: dict) -> dict:
    """`base_url` + the pair for the chosen mode (`auth_mode`), NON-EMPTY. An empty
    field passed to the client would raise `MissingCredential` there in the lib's
    name: we refuse it here, in the connector's name."""
    mode = (fields.get("auth_mode") or "").strip()
    if mode not in _ACCES:
        raise ValueError(f"3CX credential: auth_mode must be one of "
                         f"{sorted(_ACCES)} — got {mode!r}")
    noms = ("base_url",) + _ACCES[mode]
    vides = [n for n in noms if not (fields.get(n) or "").strip()]
    if vides:
        raise ValueError(f"3CX credential incomplete ({mode}): {', '.join(vides)} empty")
    return {n: fields[n] for n in noms}


def _refuse_ignored(op: str, hint: str, **provided) -> None:
    """An argument provided that THIS op does not use is an error of intent.
    Tested with `is not None`: a provided `0` is an intent too."""
    for name, value in provided.items():
        if value is not None:
            raise _bad(f"op='{op}' does not use {name} — {hint}")


def _secondes(value):
    """An ISO 8601 duration (`PT1M16.4S`) in seconds, rounded to the tenth; an
    unreadable value is returned as is rather than lost."""
    m = _DUREE_ISO.match(value) if isinstance(value, str) else None
    if not m:
        return value
    j, h, mn, s = m.groups()
    return round(int(j or 0) * 86400 + int(h or 0) * 3600 + int(mn or 0) * 60
                 + float(s or 0), 1)


def _csv(rows: list[dict]) -> bytes:
    """The traces file: `;` and UTF-8 BOM, the form a French spreadsheet
    opens without an import wizard; durations in seconds; no text cell
    opens as a formula."""
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=_COLONNES, delimiter=";", extrasaction="ignore",
                       lineterminator="\n")
    w.writeheader()
    for r in rows:
        ligne = {**r, **{d: _secondes(r.get(d)) for d in _DUREES}}
        w.writerow({k: cellule(v) for k, v in ligne.items()})
    return buf.getvalue().encode("utf-8-sig")


def _upstream_message(e) -> str:
    status = e.status_code
    if status in (401, 403):
        return (f"3CX: access denied (HTTP {status}) — invalid credentials, two-factor "
                "authentication enabled, or a permission missing for this account.")
    if status == 404:
        return "3CX: not found (HTTP 404)."
    if status >= 500:
        return f"3CX is temporarily unavailable (HTTP {status}) — retry later."
    return f"3CX rejected the request (HTTP {status}): {str(e.body)[:400]}"


def _session(*, titulaire: tuple):
    """The session the client's token requests AND API calls go out through: pinned by
    the egress guard at connection time (`egress_transport`), under the same policy as
    the early `check_url` on `base_url`, on behalf of the same holder (`titulaire`)."""
    return egress_transport.session(connector="threecx", field="base_url",
                                    titulaire=titulaire)


def _verify(fields: dict, config: dict | None = None,
            instance: tuple | None = None) -> None:  # noqa: ARG001 (config: probe contract)
    """"Test the connection" probe: the first page (one row) of today's call
    log, the smallest authenticated call that exercises the relevant permission.
    An empty page is a possible state, never a refusal."""
    from datetime import date, timedelta

    from oto.tools.common.errors import UpstreamHTTPError
    from oto.tools.threecx import ThreeCXClient

    try:
        champs = _champs(fields)
    except ValueError as e:
        raise connector_verify.NonAutorise(str(e))
    titulaire = egress.titulaire_d_instance(instance)
    egress.check_url(champs["base_url"], connector="threecx", field="base_url",
                     titulaire=titulaire)
    today = date.today()
    try:
        with _session(titulaire=titulaire) as s:
            ThreeCXClient(**champs, session=s).list_calls(
                today.isoformat(), (today + timedelta(days=1)).isoformat(), top=1)
    except UpstreamHTTPError as e:
        if e.status_code in (401, 403):
            raise connector_verify.NonAutorise(f"3CX HTTP {e.status_code}: {e.body}")
        raise RuntimeError(f"3CX HTTP {e.status_code}: {e.body}")


def client():
    """The client of the caller's credential, its `base_url` checked by the egress
    guard — shared by every `threecx*` tool module, used as `with client() as c:`.
    The checks and the construction happen at the call (a refusal raises there); the
    guarded session (`_session`) is ours, not the client's (the library leaves a
    supplied session open): the `with` block closes it."""
    from oto.tools.threecx import ThreeCXClient

    fields = access.resolve_credential_fields(_NAME)
    try:
        champs = _champs(fields)
    except ValueError as e:
        raise _bad(str(e))
    # On behalf of the resolved row's holder (`egress.titulaire_des_champs`).
    titulaire = egress.titulaire_des_champs(fields)
    egress.check_url(champs["base_url"], connector="threecx", field="base_url",
                     titulaire=titulaire)
    s = _session(titulaire=titulaire)
    try:
        c = ThreeCXClient(**champs, session=s)
    except BaseException:
        s.close()
        raise
    return _fermant(c, s)


@contextmanager
def _fermant(c, s) -> Iterator:
    """`c` for the block, its session `s` closed at its end."""
    with s:
        yield c


def run(fn):
    """`fn()`, an upstream refusal or a bad argument turned into a named refusal."""
    from oto.tools.common.errors import UpstreamHTTPError

    try:
        return fn()
    except UpstreamHTTPError as e:
        raise _bad(_upstream_message(e))
    except ValueError as e:
        raise _bad(str(e))


def register(mcp: FastMCP) -> None:
    from .. import file_content

    connector_verify.register(_NAME, _verify)
    _client, _run = client, run

    def _periode_entiere(date_from: str, date_to: str, recorded_only: bool) -> list[dict]:
        """The whole log of the period, page after page, up to the incomplete
        page; bounded in advance so an export never runs endlessly."""
        rows: list[dict] = []
        skip = 0
        with _client() as client:
            for _ in range(_EXPORT_PAGES_MAX):
                page = _run(lambda: client.list_calls(
                    date_from, date_to, top=_PAGE_EXPORT, skip=skip,
                    recorded_only=recorded_only))
                rows.extend(page["calls"])
                if page["next_skip"] is None:
                    return rows
                skip = page["next_skip"]
        raise _bad(f"op='export': more than {_EXPORT_PAGES_MAX * _PAGE_EXPORT} segments "
                   "in the period — narrow date_from / date_to (a day, a week)")

    @mcp.tool()
    def threecx_call(
        date_from: str,
        date_to: str,
        op: Literal["list", "export"] = "list",
        recorded_only: bool = False,
        top: Optional[int] = None,
        skip: Optional[int] = None,
        fields: Optional[list] = None,
    ) -> dict:
        """The phone system's call log over a period, every extension and
        direction: one row per call segment (caller, callee, start time, ringing
        and talking durations, status, reason). A recorded segment carries
        `SrcRecId`/`DstRecId`, the id to pass to `threecx_recording`.

        `op="list"` returns one page. Paging counts call-log rows BEFORE
        `recorded_only` filters them: a page may hold fewer rows than `top` and
        still not be the last. Continue with `skip=next_skip` until `next_skip`
        is null. The quality report, summary and transcription of each row are
        DROPPED by default (`<name>_length` says their size); `fields=["*"]`
        returns the raw rows.

        `op="export"` reads the WHOLE period and returns it as one CSV file (`;`
        separated, UTF-8, durations in seconds) — the call records of a day or a
        week, inline when small, otherwise as a short-lived signed URL. Bounded
        to 100,000 segments.

        Args:
            date_from: start, yyyy-MM-dd (midnight UTC) or an ISO 8601 instant
                with its offset, e.g. 2026-09-30T00:00:00+02:00.
            date_to: end, same format.
            op: list (default) | export.
            recorded_only: keep only the segments that have a recording.
            top: op="list" only — call-log rows per page, 1 to 500 (default 100).
            skip: op="list" only — the `next_skip` of the previous page.
            fields: op="list" only — omit for the trimmed view; `["*"]` for raw
                rows; a list of names for exactly those.
        """
        if op == "export":
            _refuse_ignored(op, "the export reads the whole period and returns a file",
                            top=top, skip=skip, fields=fields)
            rows = _periode_entiere(date_from, date_to, recorded_only)
            nom = f"appels-3cx-{date_from[:10]}-{date_to[:10]}.csv"
            sub = access.current_user_sub_or_raise()
            try:
                out = file_content.render_for_agent(
                    _csv(rows), nom, "text/csv", sub=sub, prefix="threecx-files")
            except file_content.MediaUnavailable as e:
                raise _bad(str(e)) from None
            return {**out, "rows": len(rows)}
        with _run(_client) as c:
            page = _run(lambda: c.list_calls(
                date_from, date_to, top=100 if top is None else top,
                skip=0 if skip is None else skip, recorded_only=recorded_only))
        rows, notice = output_projection.summarize(
            page["calls"], body_fields=_CORPS, fields=fields, always=_ADRESSE)
        return {"calls": rows, "next_skip": page["next_skip"],
                **({"projection": notice} if notice else {})}

    @mcp.tool()
    def threecx_recording(rec_id: int, link: bool = False) -> dict:
        """The audio of a call recording (WAV), kept one day for you. To transcribe
        it, pass the returned `source` as is:
        `transcription_create(source={"kind":"transit","ref":…})` — never a URL.

        Args:
            rec_id: the `SrcRecId` or `DstRecId` of a `threecx_call` row.
            link: also return a short-lived signed URL, to listen to it.
        """
        with _run(_client) as c:
            audio = _run(lambda: sous_plafond(
                lambda: c.download_recording(rec_id, max_bytes=THREECX_ENREGISTREMENT_MAX),
                sinon="Download it in the 3CX console."))
        try:
            return transit.deposer("threecx-recordings", audio["content"],
                                   audio["content_type"], audio["filename"], lien=link)
        except transit.TransitError as e:
            raise _bad(str(e)) from None
