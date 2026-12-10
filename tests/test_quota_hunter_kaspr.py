"""Ce que disent un quota Hunter épuisé et un débit Kaspr dépassé (oto-core 1.256.0).

- Hunter 429 : oto-core lève `HunterQuotaExhausted`, au message neutre (il ignore à qui
  est la clé). Ici on le sait : sur la clé de l'appelant, de son équipe ou de son org, le
  message dit au titulaire de recharger ou de monter d'offre ; sur la clé commune de
  l'instance, de connecter la sienne. La taxonomie garde `quota_exhausted`, non rejouable.
- Kaspr 429 : `KasprRateLimited` porte l'attente que Kaspr demande ; elle est rendue
  telle quelle, et la taxonomie garde `rate_limited`, rejouable.
"""
from __future__ import annotations

from unittest.mock import patch

import pytest
from fastmcp import FastMCP

from oto_mcp import error_taxonomy


def _outil(module, nom):
    m = FastMCP("t")
    module.register(m)
    import asyncio

    async def go():
        return await m.get_tool(nom)
    return asyncio.run(go()).fn


@pytest.mark.parametrize("retry_after", [None, 3600.0])
def test_un_quota_hunter_epuise_dit_au_titulaire_de_recharger(retry_after):
    from oto.tools.hunter.client import HunterQuotaExhausted

    from oto_mcp.tools import hunter

    class _Stub:
        def __init__(self, *a, **k):
            pass

        def email_verifier(self, **k):
            raise HunterQuotaExhausted("Upgrade your plan if necessary.", retry_after)

    with patch("oto.tools.hunter.client.HunterClient", _Stub), \
            patch("oto_mcp.access.resolve_api_key", return_value=("k", False)):
        fn = _outil(hunter, "hunter_email_verify")
        with pytest.raises(Exception) as e:
            fn(email="a@example.com")
    texte = str(e.value)
    assert "Top up the account or upgrade its plan" in texte
    assert "Upgrade your plan if necessary" not in texte
    assert ("3600 s" in texte) is (retry_after is not None)
    info = error_taxonomy.classify(e.value)
    assert info.code == "quota_exhausted" and info.retryable is False


@pytest.mark.parametrize("retry_after", [None, 3600.0])
def test_un_quota_hunter_epuise_sur_la_cle_commune_dit_de_connecter_la_sienne(retry_after):
    from oto.tools.hunter.client import HunterQuotaExhausted

    from oto_mcp.tools import hunter

    class _Stub:
        def __init__(self, *a, **k):
            pass

        def email_verifier(self, **k):
            raise HunterQuotaExhausted("Upgrade your plan if necessary.", retry_after)

    with patch("oto.tools.hunter.client.HunterClient", _Stub), \
            patch("oto_mcp.access.resolve_api_key", return_value=("k", True)):
        fn = _outil(hunter, "hunter_email_verify")
        with pytest.raises(Exception) as e:
            fn(email="a@example.com")
    texte = str(e.value)
    assert "shared key this instance provides" in texte
    assert "Connect your own Hunter key" in texte
    assert "Top up the account" not in texte
    assert ("3600 s" in texte) is (retry_after is not None)
    info = error_taxonomy.classify(e.value)
    assert info.code == "quota_exhausted" and info.retryable is False


def test_un_appel_hunter_sur_la_cle_commune_est_compte():
    from oto_mcp.tools import hunter

    class _Stub:
        def __init__(self, *a, **k):
            pass

        def email_verifier(self, **k):
            return {"data": {"status": "valid"}}

    notes = []
    with patch("oto.tools.hunter.client.HunterClient", _Stub), \
            patch("oto_mcp.access.resolve_api_key", return_value=("k", True)), \
            patch("oto_mcp.session_org.note_call_trace", lambda **k: notes.append(k)):
        fn = _outil(hunter, "hunter_email_verify")
        assert fn(email="a@example.com") == {"data": {"status": "valid"}}
    assert notes == [{"units": 1}]


@pytest.mark.parametrize("retry_after,attendu", [(12.0, "wait 12 s"),
                                                 (None, "wait a few seconds")])
def test_un_debit_kaspr_depasse_rend_l_attente_demandee(retry_after, attendu):
    from oto.tools.kaspr.client import KasprRateLimited

    from oto_mcp.tools import kaspr

    class _Resp:
        status_code = 429
        headers: dict = {}

    class _Stub:
        def __init__(self, *a, **k):
            pass

        def enrich_linkedin(self, **k):
            raise KasprRateLimited(_Resp(), retry_after)

    with patch("oto.tools.kaspr.client.KasprClient", _Stub), \
            patch("oto_mcp.access.resolve_api_key", return_value=("k", False)):
        fn = _outil(kaspr, "kaspr_enrich_linkedin")
        with pytest.raises(Exception) as e:
            fn(linkedin_id="jane-doe")
    assert attendu in str(e.value)
    assert getattr(e.value, "retry_after", None) == retry_after
    info = error_taxonomy.classify(e.value)
    assert info.code == "rate_limited" and info.retryable is True
