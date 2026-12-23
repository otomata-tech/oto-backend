"""An identifier an agent passes that goes into the PATH of an upstream call.

One path segment, of a closed form, judged before a key is resolved. The form is a
connector's own when its provider documents one; `OPAQUE` when it documents none, or
`AS_GIVEN` for the id of a paid result.
`written_in` reads one in the address of its page, which people paste as readily: what it
reads is judged by `segment` like any other value.
"""
from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Optional
from urllib.parse import urlsplit

import requests
from mcp.types import ErrorData, INVALID_PARAMS

from .mcp_errors import McpError

#: The id of a paid result, in no stated format: refusing the right one would lose what was
#: paid. Letters and digits of any script and ASCII signs, but what would leave its path
#: segment, only dots, and the four letters that show nothing (the Hangul fillers).
#: For a read only: never the form of an id in a call that deletes or changes something.
AS_GIVEN = re.compile(
    r"(?!\.+(?:;|\Z))(?:(?![/\\%?#\u115f\u1160\u3164\uffa0])[\w!-~]){1,512}")
#: An identifier whose format its provider does not state: 16 to 64 letters and digits.
OPAQUE = re.compile(r"[A-Za-z0-9]{16,64}")
#: A whole UUID.
UUID = re.compile(r"[0-9A-Fa-f]{8}(?:-[0-9A-Fa-f]{4}){3}-[0-9A-Fa-f]{12}")
#: Either.
OPAQUE_OR_UUID = re.compile(rf"{OPAQUE.pattern}|{UUID.pattern}")

#: One word: letters, digits, `_` and `-` (a CRM's record ids and object type names).
WORD = re.compile(r"[A-Za-z0-9_-]{1,128}")


def absent_if_blank(value: Optional[str]) -> Optional[str]:
    """An optional identifier an agent fills with `""` or spaces instead of leaving it
    out: absent. The library refuses it. Only where the tool documents what an absent
    one does, and that reaches nothing wider than what the caller named; elsewhere the
    refusal stays."""
    return value if value and value.strip() else None


def refuse_blank(name: str, value: Optional[str], *, given: str, left_out: str) -> None:
    """Refuses `""` or spaces for an optional identifier whose absence reaches WIDER than
    a value would: nothing says which the caller meant. `given` is what to pass,
    `left_out` what the call does without the argument."""
    if value is not None and not value.strip():
        raise McpError(ErrorData(
            code=INVALID_PARAMS,
            message=f"`{name}` is empty. Pass {given}, or leave `{name}` out to "
                    f"{left_out}. Nothing was done."))


def written_in(value: str, places: Mapping[str, re.Pattern]) -> str:
    """The identifier written in `value` when it is an address of one of `places`, else
    `value`; the spaces around it dropped. Nothing is requested.

    `places`: an EXACT host → where its addresses write the identifier, group 1 of a
    pattern matched from the start of `<path>#<route>` (the route: the fragment, without
    its own query). The address is judged as `requests` would send it, http or https,
    without user name, port or backslash; the scheme may be missing. Any other address is
    returned as it came, for `segment` to refuse."""
    value = value.strip()
    if re.search(r"[\s\\]", value):
        return value
    nu = re.split(r"[/?#]", value, maxsplit=1)[0].lower() in places
    try:
        sent = urlsplit(requests.Request("GET", f"https://{value}" if nu else value).prepare().url)
    except (requests.RequestException, ValueError):
        return value
    if sent.scheme not in ("http", "https") or sent.netloc not in places:
        return value
    found = places[sent.netloc].match(f"{sent.path}#{sent.fragment.partition('?')[0]}")
    return found[1] if found else value


def segment(name: str, value: str, *, source: str, form: re.Pattern = OPAQUE,
            hint: str = "") -> str:
    """`value` when it is entirely of the `form`, or a refusal naming the argument
    (`name`), where its value is read (`source`) and, if any, a `hint` of its own."""
    if not form.fullmatch(value):
        raise McpError(ErrorData(
            code=INVALID_PARAMS,
            message=f"`{name}`: not an identifier this API gives, not sent. "
                    f"Pass {source}, unchanged." + (f" {hint}" if hint else "")))
    return value
