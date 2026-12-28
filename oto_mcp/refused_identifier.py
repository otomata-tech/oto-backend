"""The words of an identifier the library refused, in the names of the tool that was called.

oto-core names the argument of ITS function (`parent_id`, `identifier`), which the tool may
call otherwise: an agent told "parent_id must not be empty" cannot tell which of its
arguments to fix. The arguments of the call are kept for its duration (`note`), and the
refusal is said on the one whose value the library refuses the same way. A name the call
does not carry is never served: without a match, the sentence names no argument.
"""
from __future__ import annotations

import re
from contextvars import ContextVar, Token
from typing import Any, Iterator, Optional

from oto.tools.common.path_segment import PathSegmentRefused, path_segment

_ARGUMENTS: ContextVar[Optional[dict]] = ContextVar("refused_identifier_arguments",
                                                   default=None)

#: `<name> must …`, `<name> does not …`: how the library writes a refusal. What is wrong
#: comes first, what to give instead after a colon.
_SENTENCE = re.compile(r"(?P<name>.+?) (?P<what>(?:must|does not|is|holds) .+)", re.DOTALL)
_EMPTY = "must not be empty"


def note(arguments: Optional[dict]) -> Token:
    """Keeps the arguments of the call that starts. Undone by `forget`."""
    return _ARGUMENTS.set(arguments or {})


def forget(token: Token) -> None:
    _ARGUMENTS.reset(token)


def _values(name: str, value: Any) -> Iterator[tuple[str, Any]]:
    """The values an argument holds, each under a name an agent can find: the argument, or
    its item when it is a list (`record_ids[2]`). A key inside an object is not repeated:
    it may be data."""
    if isinstance(value, list):
        for i, item in enumerate(value):
            for _, held in _values(name, item):
                yield f"{name}[{i}]", held
    elif isinstance(value, dict):
        for held in value.values():
            for _, one in _values(name, held):
                yield name, one
    elif isinstance(value, (str, int, float)) and not isinstance(value, bool):
        yield name, value


def _wrong(what: str) -> str:
    """What is wrong with the value, without what to give instead."""
    fault = re.split(r"[:,]", what)[0].rstrip(".")
    return fault.replace("holds a", "must not hold a")


def _refused_alike(value: Any, what: str) -> bool:
    """Whether the library refuses `value` for the same reason. What each argument admits
    is not known here: a value is tried as an identifier, as a path and as a free text."""
    for slashes in (None, "kept", "encoded"):
        try:
            path_segment(value, "x", slashes=slashes)
        except PathSegmentRefused as e:
            if _wrong(str(e)) == f"x {_wrong(what)}":
                return True
    return False


def sentence(refused: PathSegmentRefused) -> str:
    """The refusal, on the argument of the call it is about. Outside a call, as the library
    wrote it."""
    arguments = _ARGUMENTS.get()
    if arguments is None:
        return str(refused)
    said = _SENTENCE.fullmatch(str(refused))
    if said is None:
        return "An identifier of this call was refused."
    name, what = said["name"].strip("`"), said["what"]
    if _wrong(what) == _EMPTY:
        what = f"{what} Leave the argument out only for what the tool does without one."
    found = [place for argument, value in arguments.items()
             for place, held in _values(argument, value) if _refused_alike(held, what)]
    found = list(dict.fromkeys(found))
    if name in found or (not found and name in arguments):
        return f"{said['name']} {what}"
    if not found:
        return f"An identifier of this call {what}"
    return f"{' or '.join(f'`{place}`' for place in found)} {what}"


def said(error: Exception) -> str:
    """What the entry of a receipt says of `error`: its own words, or this refusal's."""
    return sentence(error) if isinstance(error, PathSegmentRefused) else str(error)
