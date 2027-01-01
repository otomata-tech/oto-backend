"""`interrupted_write.read` : ce qu'un reçu dit de l'erreur qui l'a coupé."""
from __future__ import annotations

import logging

import pytest
import requests
from oto.tools.common.errors import UpstreamHTTPError

from oto_mcp import interrupted_write, session_org
from _refus_de_segment import refus, sans_reseau  # noqa: F401

pytestmark = pytest.mark.usefixtures("sans_reseau")


def _http(statut):
    return UpstreamHTTPError(statut, {"message": "non"}, service="x")


def _http_requests(statut):
    r = requests.Response()
    r.status_code = statut
    return requests.HTTPError("non", response=r)


@pytest.mark.parametrize("e,code,non_confirme", [
    (requests.ReadTimeout("t"), "upstream_timeout", True),
    (requests.ConnectionError("c"), "upstream_unreachable", True),
    (_http_requests(422), "upstream_4xx", False),
    (_http(422), "upstream_4xx", False),
    (_http(504), "upstream_timeout", True),
    (_http(503), "upstream_5xx", True),
    (_http_requests(500), "upstream_5xx", True),
    (_http_requests(408), "upstream_timeout", True),
    (requests.ConnectTimeout("jamais ouverte"), "upstream_timeout", False),
    (refus(), "invalid_input", False),
    (KeyError("k"), "internal", True),
])
def test_le_code_et_l_ecriture_non_confirmee(e, code, non_confirme):
    lu = interrupted_write.read(e)
    assert (lu.code, lu.unconfirmed) == (code, non_confirme)
    assert lu.receipt() == {"stopped": code, "stopped_because": lu.message}
    assert lu.failure(index=1) == {"index": 1, "error": lu.message,
                                   **({"unconfirmed": True} if non_confirme else {})}


def test_une_panne_garde_sa_trace_un_refus_attendu_non(caplog):
    with caplog.at_level(logging.ERROR, logger="oto_mcp.interrupted_write"):
        interrupted_write.read(refus())
        interrupted_write.read(requests.ConnectionError("c"))
        assert not caplog.records
        interrupted_write.read(KeyError("k"))
    assert [r.exc_info[0] for r in caplog.records] == [KeyError]


@pytest.mark.parametrize("statut,marque", [(401, "rejet"), (402, "quota"), (422, None)])
def test_une_cle_refusee_est_marquee_et_quitte_le_releve(monkeypatch, statut, marque):
    marques = []
    monkeypatch.setattr(interrupted_write.connector_health, "marquer_rejet_a_l_appel",
                        lambda ligne, m: marques.append(("rejet", ligne)))
    monkeypatch.setattr(interrupted_write.connector_health, "marquer_quota_epuise",
                        lambda ligne, m: marques.append(("quota", ligne)))
    releve = {"credential_row": ("org", "1", "x", None)}
    monkeypatch.setattr(session_org, "current_call_trace", lambda: releve)
    interrupted_write.read(_http(statut))
    assert marques == ([(marque, ("org", "1", "x", None))] if marque else [])
    assert ("credential_row" in releve) is (marque is None)
