"""Le refus d'identifiant d'oto-core, tel que la bibliothèque le lève, et des tests sans réseau.

La version épinglée peut ne pas encore définir la classe : le double porte le même nom, le
même module et les mêmes messages.
"""
from __future__ import annotations

import pytest

PathSegmentRefused = type("PathSegmentRefused", (ValueError,),
                          {"__module__": "oto.tools.common.path_segment"})


def refus(argument: str = "object_id") -> Exception:
    return PathSegmentRefused(f"{argument} must not hold a slash.")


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
