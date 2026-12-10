"""GitHub binary writes — what `github_files op='write'` adds to `source_url`.

`source_url` (any binary file, fetched by the server: `github._fetch_source_url`) is
the way to name a file by URL. This module covers the rest of a binary write:

- `content_base64`: the bytes of a file the caller already holds;
- `max_bytes`: a lower size cap than the write's ceiling;
- `require_square`: the bytes must be a png, jpeg or webp image (read from its magic
  bytes, never its name or `Content-Type`; svg, gif and html are refused), its
  extension must match, and its width must equal its height — a logo. Without
  `require_square`, the bytes are committed unchanged, whatever they are.
"""
from __future__ import annotations

import base64
import binascii
import os
from typing import Optional

from .. import file_content

#: The formats `require_square` accepts.
FORMATS = ("png", "jpeg", "webp")
_EXTENSIONS = {".png": "png", ".jpg": "jpeg", ".jpeg": "jpeg", ".webp": "webp"}


class BinaryRefused(ValueError):
    """A binary write refused before any commit: the message names what to fix."""


def cap(max_bytes: Optional[int], ceiling: int) -> int:
    """The size cap of one binary write: `max_bytes` when lower than `ceiling`."""
    if max_bytes is None:
        return ceiling
    if isinstance(max_bytes, bool) or not isinstance(max_bytes, int) or max_bytes <= 0:
        raise BinaryRefused("`max_bytes` must be a positive integer.")
    return min(max_bytes, ceiling)


def decode(texte: str, limit: int) -> bytes:
    """The bytes of `content_base64`, at most `limit` of them."""
    if not isinstance(texte, str) or len(texte) > (limit * 4) // 3 + 8:
        raise BinaryRefused(f"`content_base64` decodes to more than {limit} bytes.")
    try:
        return base64.b64decode(texte, validate=True)
    except (binascii.Error, ValueError):
        raise BinaryRefused("`content_base64` is not valid base64.") from None


def square_image(path: str, data: bytes) -> dict:
    """`require_square`: the bytes are a square png, jpeg or webp whose extension
    matches `path`. Returns `type`, `width`, `height`; raises `BinaryRefused`."""
    fmt = file_content.image_format(data)
    if fmt not in FORMATS:
        raise BinaryRefused(
            "`require_square`: not a png, jpeg or webp image (read from the file's "
            "first bytes, not its name or Content-Type; svg, gif and html are "
            "refused) — check the source serves the image itself.")
    attendu = _EXTENSIONS.get(os.path.splitext(path or "")[1].lower())
    if attendu and attendu != fmt:
        raise BinaryRefused(
            f"the image is a {fmt}, but `path` ends in {os.path.splitext(path)[1]}: "
            f"write it under the matching extension.")
    dims = file_content.image_dimensions(data)
    if dims is None:
        raise BinaryRefused("`require_square`: the image's size could not be read.")
    if dims[0] != dims[1]:
        raise BinaryRefused(f"`require_square`: the image is {dims[0]}x{dims[1]}.")
    return {"type": fmt, "width": dims[0], "height": dims[1]}
