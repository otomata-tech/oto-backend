"""The receiver of Pipecorn's company imports and advanced searches — an address oto hosts,
that only acknowledges.

Pipecorn's company search (`POST /accounts/search`) and advanced people search (`POST
/leads/advanced_search`) REQUIRE a `webhook_url` and POST the companies or the leads there.
oto reads the same results itself, by polling `GET /lists/{id}` or `GET /searches/{id}` with
the key that started them (`tools/pipecorn_searches.py`, `tools/pipecorn_account.py`): it
needs nothing from the POST. So the address is GENERATED here, on the instance's own host, never supplied by
the caller — a third party's address would receive the import, and a client that filters
outgoing calls refuses one:

    <OTO_MCP_PUBLIC_URL>/api/receivers/pipecorn/accounts/<token>

The token is random (256 bits), one per import, and stored nowhere: the route checks its
FORM only, acknowledges with `200`, and reads, stores and logs nothing of the body — company
records the key's owner reads through `GET /lists/{id}` anyway. A well-formed token answered
`200` costs us a request; it opens nothing, since nothing is kept. A malformed one is a
`404`, before anything is read.

This module DECIDES (path, token, address); the HTTP route (`api/receveurs.py`) adapts."""
from __future__ import annotations

import re
import secrets

from . import config

#: The path mounted by `api/receveurs.py` — written once, read by both sides.
CHEMIN = "/api/receivers/pipecorn/accounts/{token}"

#: The form of an issued token: `secrets.token_urlsafe(32)`, 43 base64url characters.
_FORME_JETON = re.compile(r"[A-Za-z0-9_-]{43}")


def forme_valide(jeton: str) -> bool:
    """Has the token the form of the ones issued?"""
    return bool(_FORME_JETON.fullmatch(jeton))


def url_de_reception() -> str:
    """A fresh address for ONE import. `public_base_url` raises without `OTO_MCP_PUBLIC_URL`: a guessed
    address would send the import elsewhere."""
    return config.public_base_url() + CHEMIN.format(token=secrets.token_urlsafe(32))
