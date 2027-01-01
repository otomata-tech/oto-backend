"""The access token of a Salesforce call: renewed under its vault row's lock, and applied
only to the row that was read.

Salesforce rotates the refresh token at each renewal and revokes the connection when a spent
one comes back: a renewal re-reads the row under the lock, takes the token another call just
stored, and stores its own only if the row still carries the one it sent
(`credentials_store.remplacer_secret`). A row removed, or connected to another account
(`meta.identity_url`), during the call: the call is refused. The account is the one read
when the `Session` is built, and every later read of the row is compared to it.

The connection test (`tools/salesforce._verify`) keeps its plain client."""
from __future__ import annotations

import time
from contextlib import contextmanager
from typing import Any, Iterator, Optional

from oto.tools.salesforce import SalesforceAuthError
from oto.tools.salesforce import client as _lib

from .. import credentials_store
from ..auth import ligne_relue
from ..connectors import health as connector_health

CONNECTOR = "salesforce"
_APPLICATION = ("client_id", "client_secret", "login_url")


class SalesforceConnectionChanged(RuntimeError):
    """The connection was removed, or replaced by another account, during the call."""

    def __init__(self) -> None:
        super().__init__(ligne_relue.changee("Salesforce"))


def _cle(client: Any) -> str:
    return _lib._cred_key(client.login_url, client.client_id, client.refresh_token)


def _en_cache(client: Any) -> bool:
    """Does the client, or the process, already hold a live access token for it?"""
    if client._access_token and client._token_expires_at > time.time():
        return True
    garde = _lib._TOKEN_CACHE.get(_cle(client))
    return bool(garde) and garde[2] > time.time() + 60


class Session:
    """One call's client, bound to the row `rc` designates. `rc` without an entity (a
    platform grant) has no row: the client stays as it is and nothing is marked."""

    def __init__(self, rc: Any):
        self.ligne = ((rc.entity_type, rc.entity_id, CONNECTOR, rc.account or "")
                      if rc.entity_type is not None else None)
        self.champs = dict(rc.fields)
        self._reponse: Optional[dict] = None
        self.depart = self._ligne_de_depart() if self.ligne is not None else {}

    def _ligne_de_depart(self) -> dict:
        """The row the call was resolved on. Already another one: no account to compare
        a later read with, so a renewal refuses it."""
        row = credentials_store.get_credential_with_meta(*self.ligne)
        if row and credentials_store.unpack_secret(CONNECTOR, row["secret"]) == self.champs:
            return {"secret": row["secret"], "meta": row["meta"]}
        return {"secret": None, "meta": None}

    def recu(self, token_data: dict) -> None:
        """The client's `on_refresh`: kept, for the row to be written by the renewal."""
        self._reponse = token_data

    def brancher(self, client: Any) -> Any:
        if self.ligne is not None:
            obtenir = client._get_access_token
            client._get_access_token = lambda: (
                obtenir() if _en_cache(client) else self._renouveler(client, obtenir))
        return client

    @contextmanager
    def _verrou(self) -> Iterator[Any]:
        from ..db import _connect

        entity_type, entity_id, _, account = self.ligne
        with ligne_relue.un_a_la_fois("Salesforce", self.ligne), _connect() as conn:
            conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))",
                         (f"salesforce-refresh|{entity_type}|{entity_id}|{account}",))
            yield conn

    def _adopter(self, client: Any) -> dict:
        """The row as it is NOW, its refresh token given to `client`. Refused: a row that is
        gone, of another application, or of another account than the call's."""
        row = credentials_store.get_credential_with_meta(*self.ligne)
        champs = credentials_store.unpack_secret(CONNECTOR, row["secret"]) if row else {}
        if (not champs.get("refresh_token")
                or any((champs.get(c) or "") != (self.champs.get(c) or "")
                       for c in _APPLICATION)
                or (row["secret"] != self.depart["secret"]
                    and not ligne_relue.meme_compte(self.depart["meta"], row["meta"],
                                                    "identity_url", inconnu=False))):
            raise SalesforceConnectionChanged()
        self.champs = champs
        client.refresh_token = champs["refresh_token"]
        return row

    def _renouveler(self, client: Any, obtenir: Any, reprise: bool = False) -> tuple:
        refus = None
        with self._verrou() as conn:
            row = self._adopter(client)
            if _en_cache(client):
                return obtenir()          # renewed while we waited for the lock
            self._reponse, envoyee = None, _cle(client)
            try:
                rendu = obtenir()
            except SalesforceAuthError as e:
                refus = e
            else:
                nouveau = (self._reponse or {}).get("refresh_token")
                neufs = {**self.champs, "refresh_token": nouveau or self.champs["refresh_token"]}
                ecrit = (credentials_store.pack_secret(CONNECTOR, neufs)
                         if neufs != self.champs else row["secret"])
                meme = credentials_store.remplacer_secret(
                    conn, *self.ligne, attendu=row["secret"], nouveau=ecrit)
                if meme:
                    # Under the token the row carries now, and before the lock is given back:
                    # a call that waits for it finds this token instead of renewing again.
                    _lib._TOKEN_CACHE[_cle(client)] = (*rendu, client._token_expires_at)
        if refus is not None:
            # The refusal is the row's only if it still carries the token that was refused.
            relue = self._adopter(client)
            if relue["secret"] == row["secret"]:
                raise refus
            if reprise:
                raise SalesforceConnectionChanged() from refus
            return self._renouveler(client, obtenir, reprise=True)
        if meme:
            self.champs = neufs
            self.depart["secret"] = ecrit    # our own write is the call's row
            etype, eid, _, account = self.ligne
            connector_health.record_health(CONNECTOR, (etype, eid, account), True, None)
            return rendu
        # Replaced meanwhile: the token serves this call if the account is the same, and
        # nothing is stored; otherwise it is forgotten.
        _lib._TOKEN_CACHE.pop(envoyee, None)
        self._adopter(client)
        client._access_token, client._instance_url = rendu
        client._token_expires_at = time.time() + 60
        return rendu

    def marquer(self, message: str) -> None:
        """Marks the row rejected if it still carries the refresh token that was refused."""
        if self.ligne is None:
            return
        from ..db import _connect

        etype, eid, _, account = self.ligne
        # The row's own lock is enough, without waiting for a renewal in flight: nothing
        # is sent here, and the token compared is read under it.
        with _connect() as conn:
            row = credentials_store.get_credential_for_update(conn, *self.ligne)
            if row and (credentials_store.unpack_secret(CONNECTOR, row["secret"])
                        .get("refresh_token") == self.champs.get("refresh_token")):
                connector_health.mark_rejected(etype, eid, CONNECTOR, account, message,
                                               conn=conn)
