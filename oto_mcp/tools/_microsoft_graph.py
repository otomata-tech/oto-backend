"""What the Microsoft 365 SERVICE tools share — SharePoint & OneDrive, Outlook, Outlook
Calendar, Teams, OneNote, the directory: the caller's token for ONE service, Graph's 4xx turned
into a named refusal, the argument checks, the markdown body.

A helper, not a connector: no `register()` (`tests/test_capabilities_drift.py`). Each
service module keeps its own `_client() -> <Client>` — the version-skew probe
(`tests/test_tools_client_methods_exist.py`) reads the concrete class there.

The token: `auth/microsoft.access_token_for(sub, service)` resolves the account the call
designates (`_account=`, the project's pin, the only one, the default) and refuses an
account that has not authorized THIS service, naming its card — before any Graph call.
The transport: every client goes out through the guarded session of
`auth/microsoft.graph_session` (`client_for`), the token travelling with each request.

A read under a service's administrator TIER (`auth/microsoft.admin_scopes`: Teams'
channel messages, Outlook's shared or delegated mailboxes) goes through
`read_under_tier`: refused with the approval link when the account does not hold it,
the token renewed at most ONCE to learn an approval given since.
"""
from __future__ import annotations

import re
import unicodedata
from typing import Callable, NoReturn, Optional, TypeVar

from mcp.types import ErrorData, INVALID_PARAMS

from .. import access
from ..lecture_fichiers import memoire
from ..lost_answer import may_be_done, never_sent, retry_is_safe
from ..mcp_errors import McpError

T = TypeVar("T")
C = TypeVar("C")


def bad(msg: str) -> McpError:
    return McpError(ErrorData(code=INVALID_PARAMS, message=msg))


def need(value, name: str, op: str):
    """Required argument for THIS op — an empty value counts as absent (an empty id
    list would pass for a success while nothing was asked)."""
    if value is None or (isinstance(value, (str, list)) and not value) or (
            isinstance(value, str) and not value.strip()):
        raise bad(f"op='{op}' requires `{name}`.")
    return value


def refuse_ignored(op: str, **provided) -> None:
    """An argument provided that THIS op does not use is an intent error."""
    for name, value in provided.items():
        if value is not None:
            raise bad(f"op='{op}' does not use `{name}`.")


def raw(objet: dict) -> dict:
    """`full=True`: the Graph object as upstream delivers it."""
    return objet


def token(service: str, *, renew: bool = False, account: Optional[str] = None) -> str:
    """The caller's access token for `service`, on the account the call designates.
    `renew=True` asks Entra for a new one whatever the cache holds (a permission granted
    since the cached token was issued — `access_token_for`). `account` names the account
    of a FILE SOURCE inside the call (an Outlook attachment dropped elsewhere,
    `file_source`); omitted, it is the call's own (`_account=`, pin, default)."""
    from oto.tools.microsoft import MicrosoftAuthError

    from ..auth import microsoft as ms_auth

    sub = access.current_user_sub_or_raise()
    args = (sub, service) + ((account,) if account else ())
    try:
        if renew:
            return ms_auth.access_token_for(*args, renew=True)
        return ms_auth.access_token_for(*args)
    except (RuntimeError, MicrosoftAuthError) as e:
        raise bad(str(e))


def client_for(cls: Callable[..., T], service: str, *, renew: bool = False,
               account: Optional[str] = None, **kwargs) -> T:
    """`cls(token, session=…, **kwargs)`: the oto-core client of `service` for the
    caller (`token`, same `renew` and `account`), every request through the guarded
    session (`auth/microsoft.graph_session`). The way a Microsoft client is built here."""
    from ..auth import microsoft as ms_auth

    return cls(token(service, renew=renew, account=account),
               session=ms_auth.graph_session(service), **kwargs)


def account_meta(service: str, account: Optional[str] = None) -> dict:
    """The vault `meta` of the account the call designates for `service` (`_account=`,
    pin, default) — or of `account`, a file source's."""
    from ..auth import microsoft as ms_auth

    args = (access.current_user_sub_or_raise(), service) + ((account,) if account else ())
    try:
        return ms_auth.resolve_account(*args)[1]
    except RuntimeError as e:
        raise bad(str(e))


def _tier_refusal(service: str, meta: dict, why: str, without: str) -> McpError:
    """A read under `service`'s administrator tier, the account not holding it: say
    why, and give the link to send to the administrator of the account's directory."""
    from ..auth import microsoft as ms_auth

    geste = ms_auth.admin_tier_gesture(service).capitalize()
    try:
        lien = ms_auth.admin_consent_url(access.current_user_sub_or_raise(), (service,),
                                         meta.get("tenant"), connector=service)
    except (RuntimeError, ValueError) as e:
        return bad(f"{geste} requires your Microsoft admin's approval, and the approval "
                   f"link could not be built: {e}")
    return bad(f"{geste} requires your Microsoft admin's approval: {why} Send this link "
               f"to that administrator (valid seven days): {lien} — once approved, retry: "
               f"nothing to reconnect. {without}")


def read_under_tier(service: str, cls: Callable[..., C], read: Callable[[C], T], *,
                    label: str, why: str, without: str,
                    account: Optional[str] = None) -> T:
    """`read(client)` — a read that needs `service`'s administrator tier
    (`auth/microsoft.admin_scopes`), on a `cls` client (`client_for`).

    Refused with the approval link (`why`: what the tier is and who grants it;
    `without`: what works without it) when the account does not hold it. The vault
    learns an approval at a token renewal only: when it does not know it yet, the token
    is renewed ONCE before refusing; when it does but Graph answers 403 (a token cached
    before the approval, in this process or another one), renewed ONCE before
    retrying. Never more than one renewal per call. `read` lets Graph's errors go up
    (no `run` inside): a 403 must reach this function to be retried; any other error
    becomes its refusal (`raise_refusal`)."""
    from oto.tools.common.errors import UpstreamHTTPError

    from ..auth import microsoft as ms_auth

    palier = ms_auth.admin_scopes(service)
    renouvele = False
    meta = account_meta(service, account)
    if not ms_auth.has_scopes(meta, palier):
        c = client_for(cls, service, renew=True, account=account)
        renouvele = True
        meta = account_meta(service, account)
        if not ms_auth.has_scopes(meta, palier):
            raise _tier_refusal(service, meta, why, without)
    else:
        c = client_for(cls, service, account=account)
    try:
        return read(c)
    except UpstreamHTTPError as e:
        if e.status_code != 403 or renouvele:
            raise_refusal(e, label)
    except ValueError as e:
        raise bad(str(e))
    c = client_for(cls, service, renew=True, account=account)
    return run(lambda: read(c), label)


def read_mailbox(read: Callable[[C], T], mailbox: Optional[str], *,
                 account: Optional[str] = None) -> T:
    """`read(client)` on an Outlook `MailClient`: of the person's own mailbox when
    `mailbox` is None, else of the shared or delegated `mailbox` — under Outlook's
    on-demand tier (`Mail.Read.Shared`, `read_under_tier`). The single path of the
    reads of `outlook` and of the `outlook` file source (`file_source`). A mailbox the
    person cannot open is a refusal that names it (`MailboxAccessError`) — never a
    fallback on her own mailbox."""
    from oto.tools.microsoft import MailClient

    if mailbox is None:
        c = client_for(MailClient, "outlook", account=account)
        return run(lambda: read(c), "Outlook")
    return read_under_tier(
        "outlook", MailClient, read, label="Outlook", account=account,
        why=("Outlook reads the person's own mailbox on her consent alone, but reading "
             "another mailbox she was given access to in Exchange (a shared mailbox, a "
             "colleague's delegated one) needs a Microsoft 365 administrator to approve "
             "oto once for the whole organization (permission Mail.Read.Shared)."),
        without="The person's own mailbox (no `mailbox`) works without it.")


#: The largest attachment Exchange Online carries (150 MB): the bound of a read whose
#: caller has no ceiling of its own (`outlook(op="attachment")`). No attachment Graph
#: can serve is refused by it; it only keeps the read finite.
EXCHANGE_ATTACHMENT_MAX = 150 * 1024 * 1024


def _nom_nfc(nom) -> str:
    return unicodedata.normalize("NFC", str(nom or ""))


def named_attachments(pieces: list, filename: str) -> list:
    """The attachments of `pieces` (Graph's `name`) that `filename` designates.

    Compared in NFC on both sides: the same « é » arrives composed from one side and
    decomposed from the other (an agent's text vs a name kept by a Mac client), and the
    two strings look identical in the refusal that lists them. When no name is equal,
    case and surrounding spaces are ignored — taken only if it designates ONE
    attachment: two names that differ only by their case stay told apart by their exact
    spelling, and are an ambiguity (with the list) when neither is given exactly."""
    voulu = _nom_nfc(filename)
    memes = [a for a in pieces if _nom_nfc(a.get("name")) == voulu]
    if memes:
        return memes
    souple = voulu.strip().casefold()
    return [a for a in pieces if _nom_nfc(a.get("name")).strip().casefold() == souple]


def attachment(client, message_id: str, *, attachment_id: Optional[str] = None,
               filename: Optional[str] = None, max_bytes: int,
               label: str = "Outlook", mailbox: Optional[str] = None) -> tuple[dict, bytes]:
    """`({id, name, contentType}, bytes)` of a FILE attachment of `message_id`, designated
    by `attachment_id` OR `filename` — the single reader of `outlook(op="attachment")`
    and of the `outlook` file source (`file_source`), so both refuse alike.

    Read by `MailClient.get_attachment_content` (oto-core v1.255.0): the size Graph
    declares is judged against `max_bytes` BEFORE the content is asked for, then the
    content comes as a stream cut at `max_bytes` — never base64 in a JSON body. A
    designation by `filename` lists the attachments first and matches the name as
    `named_attachments` does (Unicode-normalized), an `attachment_id` does not
    (an unknown one is named, with the list, once Graph says 404).
    Refusals are `McpError`s that name the gesture: ambiguous or unknown name, unknown
    id, an attached email or link (no bytes), a file over the limit.

    `mailbox`: a shared or delegated mailbox, read under `/users/{mailbox}` — passed to
    the lib only when given. Read through `read_mailbox`, which holds its tier: a 403 on
    that mailbox goes up as is, for `read_under_tier` to renew the token once."""
    from oto.tools.common.errors import UpstreamHTTPError
    from oto.tools.microsoft import AttachmentTooLarge, UnsupportedAttachment

    if (attachment_id is None) == (filename is None):
        raise bad("an Outlook attachment is designated by `attachment_id` OR `filename` "
                  "(only one) — both come from outlook(op='get').")
    boite = {} if mailbox is None else {"mailbox": mailbox}

    def _refus(e) -> NoReturn:
        if mailbox is not None and e.status_code == 403:
            raise e
        raise_refusal(e, label)

    def _pieces() -> list:
        try:
            return client.list_attachments(message_id, **boite)
        except UpstreamHTTPError as e:
            _refus(e)

    pieces = None
    aid = attachment_id
    if aid is None:
        pieces = _pieces()
        memes = named_attachments(pieces, filename)
        if len(memes) != 1:
            noms = [(a.get("name"), a.get("id")) for a in pieces]
            raise bad(f"{len(memes)} attachments are named {filename!r} on this "
                      f"message — pass `attachment_id` (name, id): {noms}.")
        aid = memes[0]["id"]
    poids = memes[0].get("size") if attachment_id is None else None
    memoire.annoncer(poids or max_bytes)
    try:
        contenu = client.get_attachment_content(message_id, aid, max_bytes=max_bytes,
                                                **boite)
    except AttachmentTooLarge as e:
        poids = (f"weighs {e.size} bytes, over" if e.size is not None
                 else "goes beyond")
        raise bad(f"« {e.name or filename or aid} » {poids} the {e.max_bytes} bytes "
                  "this gesture carries. Nothing was done.") from None
    except UnsupportedAttachment as e:
        raise bad(f"« {filename or aid} » is not a file attachment ({e.kind}): an "
                  "attached email or a link has no content to read here — open the "
                  "message in Outlook (`webLink` of op='get').") from None
    except UpstreamHTTPError as e:
        if e.status_code == 404 and pieces is None:
            pieces = _pieces()
            if not any(a.get("id") == aid for a in pieces):
                noms = [(a.get("name"), a.get("id")) for a in pieces]
                raise bad(f"no attachment with id {aid!r} on this message — its "
                          f"attachments (name, id): {noms}.") from None
        _refus(e)
    except ValueError as e:
        raise bad(str(e)) from None
    return {"id": aid, "name": contenu.name, "contentType": contenu.content_type}, \
        contenu.content


#: Graph's codes for an account without an Exchange Online mailbox (no licence with
#: mail, or a directory with no Exchange at all). Sorted by code whatever the status:
#: Microsoft answers 401 for some and 404 for others.
_SANS_BOITE = frozenset({"OrganizationFromTenantGuidNotFound",
                         "MailboxNotEnabledForRESTAPI", "MailboxNotSupportedForRESTAPI"})


def upstream_message(e, label: str, conflict: Optional[str] = None) -> str:
    """Graph's refusal, said for the agent: what it means, and the gesture."""
    status = e.status_code
    body = e.body if isinstance(e.body, dict) else {}
    erreur = body.get("error") or {}
    code = str(erreur.get("code") or "") if isinstance(erreur, dict) else ""
    detail = str((erreur.get("message") if isinstance(erreur, dict) else None)
                 or e.body or "")[:400]
    if code in _SANS_BOITE:
        return (f"Microsoft Graph: no Exchange Online mailbox was found for this "
                f"Microsoft account (HTTP {status}, {code}). A Microsoft 365 "
                f"administrator of its organization can assign it a licence with "
                f"Exchange; a guest account may instead need to reconnect on its own "
                f"organization's directory. {detail}").strip()
    if status == 401:
        quoi = f" [{code}]" if code else ""
        # Mail and calendar only: SharePoint, Teams or OneNote never need a mailbox.
        # `InvalidAuthenticationToken` is about the token, not the mailbox.
        boite = (" — if it persists after reconnecting, the account may have no "
                 "Exchange Online mailbox"
                 if "Outlook" in label and code != "InvalidAuthenticationToken" else "")
        return (f"Microsoft Graph rejects the token (HTTP 401){quoi}: reconnect from "
                f"your connectors, \"{label}\"{boite}. {detail}").strip()
    if status == 403:
        return (f"Microsoft Graph denies access (HTTP 403): this Microsoft account does "
                f"not have rights on this item, or its organization blocks oto. "
                f"{detail}").strip()
    if status == 404:
        return f"Microsoft Graph: not found (HTTP 404). {detail}".strip()
    if status == 409 and conflict:
        return f"Microsoft Graph: {conflict} (HTTP 409). {detail}".strip()
    return f"Microsoft Graph rejected the request (HTTP {status}): {detail}"


def raise_refusal(e, label: str, conflict: Optional[str] = None) -> NoReturn:
    """Raises what a Graph error becomes for the agent: a 4xx → named refusal; 429 and
    5xx stay what they are — the error taxonomy classifies them as retryable. A refusal
    on a shared or delegated mailbox (`MailboxAccessError`, the only Graph error of the
    lib that carries the `mailbox` it read) keeps the lib's message, which names the
    mailbox and what reading it needs. Recognized by that attribute, not imported: the
    other services' tools refuse through here too, and never load the mail module."""
    if getattr(e, "mailbox", None) is not None:
        raise bad(str(e)) from e
    if 400 <= e.status_code < 500 and e.status_code != 429:
        raise bad(upstream_message(e, label, conflict)) from e
    raise e


def run(fn: Callable[[], T], label: str, conflict: Optional[str] = None) -> T:
    """`fn()`, a Graph error turned into its `refusal`; a `ValueError` of the lib (an
    argument it refuses before any write) → its message."""
    from oto.tools.common.errors import UpstreamHTTPError

    try:
        return fn()
    except UpstreamHTTPError as e:
        raise_refusal(e, label, conflict)
    except ValueError as e:
        raise bad(str(e))


def cause(e: BaseException) -> Optional[str]:
    """What stopped a request to Graph, without the provider's own words (they may name a
    file, a subject or a recipient): its status and error code, or the state of the
    connection. None for an error that is neither."""
    import requests
    from oto.tools.common.errors import UpstreamHTTPError

    if isinstance(e, UpstreamHTTPError):
        error = e.body.get("error") if isinstance(e.body, dict) else None
        code = str(error.get("code") or "") if isinstance(error, dict) else ""
        return f"Microsoft answered HTTP {e.status_code}" + (
            f", {code}" if re.fullmatch(r"[A-Za-z]{1,60}", code) else "")
    if not isinstance(e, requests.RequestException):
        return None
    if never_sent(e):
        return "the connection to Microsoft could not be opened"
    if isinstance(e, requests.Timeout):
        return "the connection to Microsoft timed out before its answer was read"
    return "the connection to Microsoft failed before its answer was read"


def run_replayable(fn: Callable[[], T], label: str, conflict: Optional[str] = None) -> T:
    """`run` for a write that leaves the same thing when made twice: no doubt to raise."""
    with retry_is_safe():
        return run(fn, label, conflict)


def run_write(fn: Callable[[], T], label: str, *, doubt: str, check: str,
              conflict: Optional[str] = None) -> T:
    """`run` for a write that must not be repeated blindly: when it may have been carried
    out (`may_be_done`), the agent reads `doubt` (what may exist now) and `check` (where to
    look before calling again) — never "retry later" nor a bare internal error."""
    def _write() -> T:
        try:
            return fn()
        except Exception as e:  # noqa: BLE001 — re-raised, named when its outcome is unknown
            if not may_be_done(e):
                with retry_is_safe():
                    raise
            raise bad(f"{doubt} ({cause(e)}). Do not call again before checking: "
                      f"{check}") from e

    return run(_write, label, conflict)


def markdown_html(text: str, *, cid: bool = False) -> str:
    """A body written in markdown, as HTML — the very rendering of `gmail` (op=draft)
    and `email_send` (`markdown_assaini.rendu_markdown_assaini`: tables, fenced code,
    lists, `http(s)` images), so that an agent writes the same way everywhere. `cid=True`
    also keeps a `cid:` image — a message's inline attachment (`outlook`)."""
    from ..markdown_assaini import rendu_markdown_assaini

    return rendu_markdown_assaini(text, images=True, cid=cid)
