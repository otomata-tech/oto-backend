"""Le refus d'identifiant d'oto-core, levé par la bibliothèque, et des tests sans réseau."""
from __future__ import annotations

import pytest

from oto.tools.common.path_segment import PathSegmentRefused, path_segment


def refus(argument: str = "object_id") -> Exception:
    try:
        path_segment("a/b", argument)
    except PathSegmentRefused as e:
        return e
    raise AssertionError("la bibliothèque a accepté l'identifiant")


@pytest.fixture
def sans_reseau(monkeypatch):
    """Ni résolution de nom, ni requête, même vers une adresse fictive."""
    import socket

    import requests

    def interdit(*a, **k):
        raise AssertionError("ce test n'ouvre aucune connexion")
    monkeypatch.setattr(socket, "getaddrinfo", interdit)
    monkeypatch.setattr(requests.Session, "request", interdit)
    monkeypatch.setattr(requests.Session, "send", interdit)
