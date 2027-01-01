"""A request whose answer never came: may it have been carried out all the same?

A provider that answers 4xx refused, and a connection never opened carried nothing: the
caller can start over. A timeout, a cut connection or a 5xx says nothing of the kind: the
email may have left, the record may exist, and doing it again would do it twice.

The one rule, read by `email_send` (`email.EnvoiEchoue`), the Microsoft tools
(`tools/_microsoft_graph.run_write`) and the error envelope of every tool that writes
(`error_taxonomy.for_a_write`)."""
from __future__ import annotations

import http.client
import socket
import ssl
from contextlib import contextmanager
from typing import Iterator, Optional


def unknown_status(status: int) -> bool:
    """Whether an HTTP status that is no success leaves the outcome unknown: everything but
    a 4xx, and a 408 among them (the server gave up waiting)."""
    return not 400 <= status < 500 or status == 408


def _requests_never_sent(e: BaseException) -> bool:
    """`requests` wraps urllib3's error, which holds its reason."""
    import requests
    from requests import exceptions as rx
    from urllib3.exceptions import ConnectTimeoutError, NewConnectionError

    if isinstance(e, (requests.ConnectTimeout, rx.InvalidURL, rx.MissingSchema,
                      rx.InvalidSchema, rx.InvalidHeader)):
        return True
    if not isinstance(e, requests.RequestException):
        return False
    inner = e.args[0] if e.args else None
    reasons = (inner, getattr(inner, "reason", None))
    return (any(isinstance(x, (ConnectTimeoutError, NewConnectionError)) for x in reasons)
            or any(isinstance(a, ssl.SSLCertVerificationError)
                   for x in reasons for a in getattr(x, "args", ())))


def never_sent(e: BaseException) -> bool:
    """Whether `e` came before anything was sent: name not resolved, connection refused,
    not opened in time or not secured, request that cannot be written (address, header).
    Any other error leaves the doubt."""
    import httpx

    return (isinstance(e, (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout,
                           httpx.ProxyError, httpx.UnsupportedProtocol,
                           httpx.LocalProtocolError, httpx.InvalidURL, UnicodeError,
                           ConnectionRefusedError, socket.gaierror,
                           ssl.SSLCertVerificationError))
            or _requests_never_sent(e))


def outcome_unknown(e: BaseException) -> Optional[bool]:
    """Of ONE exception: True when the request it interrupted may have been carried out,
    False when it surely was not, None when it says nothing of a request."""
    import httpx
    import requests

    for status in (getattr(e, "status_code", None), getattr(e, "status", None),
                   getattr(getattr(e, "response", None), "status_code", None)):
        if isinstance(status, int) and not isinstance(status, bool):
            return status >= 400 and unknown_status(status)
    if never_sent(e):
        return False
    if isinstance(e, (requests.RequestException, httpx.RequestError, TimeoutError,
                      ConnectionError, http.client.IncompleteRead,
                      http.client.BadStatusLine)):
        return True
    return None


def may_be_done(e: BaseException) -> bool:
    """Whether the write that `e` interrupted may have been carried out. Not when what
    failed is a GET: for a caller that knows it reads only BEFORE writing."""
    method = getattr(e, "method", None)
    if method is None:
        try:
            method = getattr(getattr(e, "request", None), "method", None)
        except RuntimeError:  # httpx: an error raised without its request
            method = None
    return method != "GET" and outcome_unknown(e) is True


@contextmanager
def retry_is_safe() -> Iterator[None]:
    """Around what a tool that writes may do again without harm: a write that leaves the
    same thing when made twice (a value set, a file replaced), a read made before writing.
    Its error keeps "retry later" (`error_taxonomy.for_a_write`). Declared by the tool that
    knows, never guessed."""
    try:
        yield
    except Exception as e:
        e.retry_is_safe = True  # type: ignore[attr-defined]
        raise
