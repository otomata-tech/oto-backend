"""An identifier an agent passes that goes into the PATH of an upstream call.

One path segment, of a closed form, judged before a key is resolved. The form is a
connector's own when its provider documents one; `OPAQUE` when it documents none.
"""
from __future__ import annotations

import re

from mcp.types import ErrorData, INVALID_PARAMS

from .mcp_errors import McpError

#: An identifier whose format its provider does not state: 16 to 64 letters and digits.
OPAQUE = re.compile(r"[A-Za-z0-9]{16,64}")
#: A whole UUID.
UUID = re.compile(r"[0-9A-Fa-f]{8}(?:-[0-9A-Fa-f]{4}){3}-[0-9A-Fa-f]{12}")
#: Either.
OPAQUE_OR_UUID = re.compile(rf"{OPAQUE.pattern}|{UUID.pattern}")


def segment(name: str, value: str, *, source: str, form: re.Pattern = OPAQUE) -> str:
    """`value` when it is entirely of the `form`, or a refusal naming the argument
    (`name`) and where its value is read (`source`)."""
    if not form.fullmatch(value):
        raise McpError(ErrorData(
            code=INVALID_PARAMS,
            message=f"`{name}`: not an identifier this API gives, not sent. "
                    f"Pass {source}, unchanged."))
    return value
