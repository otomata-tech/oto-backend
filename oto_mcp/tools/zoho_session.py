"""The access token of a Zoho call (CRM, Analytics, Desk, Sign), renewed on the vault row
that was read, and on it alone.

Zoho does not rotate the refresh token: a renewal writes nothing but the row's health. The
row may have been removed, or connected again, while Zoho was answering: its health is noted
only if it still carries the secret the call was resolved on (`credentials_store.
remplacer_secret`, `connectors.health.mark_rejected_if_unchanged`). Nothing on a Zoho row
names its account: a row replaced meanwhile is refused, by name, never taken up.

The connection tests (`_verify` of each connector) keep their plain client."""
from __future__ import annotations

import time
from typing import Any, Optional

from oto.tools.zoho import ZohoAuthError
from oto.tools.zoho import auth as _lib

from .. import credentials_store
from ..auth import ligne_relue
from ..connectors import health as connector_health


class ZohoReauthRequired(ZohoAuthError):
    """Zoho refused the refresh. The row is already marked here: the error envelope leads to
    the reconnection without marking it again (`credential_rejected`)."""
    credential_rejected = False


class ZohoConnectionChanged(RuntimeError):
    """The connection was removed, or connected again, during the call."""

    def __init__(self) -> None:
        super().__init__(ligne_relue.changee("Zoho"))


def _en_cache(client: Any) -> bool:
    """Does the process already hold a live access token for it? (the library's margin)"""
    garde = _lib._TOKEN_CACHE.get(client._cred_key)
    return bool(garde) and garde[1] > time.time() + 60


def _noter(rc: Any, connecteur: str, refus: Optional[Exception]) -> bool:
    """The outcome of the renewal on the row, if it is still the one that was read. False,
    nothing noted, otherwise."""
    from ..db import _connect

    ligne = (rc.entity_type, rc.entity_id, connecteur, rc.account or "")
    with _connect() as conn:
        if refus is not None:
            return connector_health.mark_rejected_if_unchanged(
                conn, *ligne, str(refus), sent=rc.secret,
                verdict=connector_health.UNAUTHORIZED)
        meme = credentials_store.remplacer_secret(conn, *ligne, attendu=rc.secret,
                                                  nouveau=rc.secret)
        if meme and rc.entity_type in connector_health.FLAGGABLE_SCOPES:
            connector_health.record_health(
                connecteur, (rc.entity_type, rc.entity_id, rc.account or ""), True, None,
                conn=conn)
        return meme


def brancher(client: Any, rc: Any, connecteur: str, *,
             jeton: str = "_get_access_token") -> Any:
    """`client`, whose method `jeton` renews under the rule above. `rc` without an entity (a
    platform grant) has no row: the client stays as it is and nothing is marked."""
    if rc.entity_type is None:
        return client
    obtenir = getattr(client, jeton)

    def renouveler() -> str:
        if _en_cache(client):
            return obtenir()
        refus, rendu = None, ""
        try:
            rendu = obtenir()
        except ZohoAuthError as e:
            refus = e
        # Raised outside the `except`: a changed row is not a refusal of the key.
        if not _noter(rc, connecteur, refus):
            _lib.invalidate(client._cred_key)
            raise ZohoConnectionChanged()
        if refus is not None:
            raise ZohoReauthRequired(str(refus))
        return rendu

    setattr(client, jeton, renouveler)
    return client
