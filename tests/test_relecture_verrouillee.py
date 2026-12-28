"""`credentials_store.get_credential_for_update` et le renouvellement Stripe sur une VRAIE
base : la ligne relue est la dernière écrite, elle reste tenue jusqu'à la fin de la
transaction, et le renouvellement n'écrit que sur la ligne qu'il a lue."""
from __future__ import annotations

import base64
import json

import pytest

ORG, SUB = 42, "user-de-test"
LIGNE = ("member", f"{ORG}:{SUB}", "")
META = {"auth": "oauth", "stripe_user_id": "acct_123", "livemode": True}


@pytest.fixture
def coffre(live, monkeypatch):
    from oto_mcp import credentials_store as cs
    from oto_mcp.auth import stripe as st

    monkeypatch.setenv("OTO_MCP_MASTER_KEY", base64.b64encode(b"c" * 32).decode())
    monkeypatch.setattr(st, "app", lambda: ("ca_test", "sk_live_instance"))
    st._TOKENS.clear()
    cs.set_credential(*LIGNE[:2], "stripe", st.pack("rt-1"), set_by=SUB, meta=META)
    yield cs, st
    st._TOKENS.clear()
    cs.clear_credential(*LIGNE[:2], "stripe")


class _Reponse:
    def __init__(self, status, body):
        self.status_code, self._body = status, body

    def json(self):
        return self._body


GRANT = _Reponse(200, {"access_token": "at-2", "refresh_token": "rt-2",
                       "livemode": True, "stripe_user_id": "acct_123"})
MORT = _Reponse(400, {"error": "invalid_grant"})


def _renouveler(st, monkeypatch, reponse, geste=lambda: None):
    def post(data, secret_key, *, titulaire):
        geste()
        return reponse

    monkeypatch.setattr(st, "_post", post)
    return st.access_token_for_row(LIGNE, st.pack("rt-1"))


def _lire(cs):
    return cs.get_credential_with_meta(*LIGNE[:2], "stripe")


def test_la_ligne_relue_est_tenue_jusqu_a_la_fin_de_la_transaction(coffre):
    import psycopg

    from oto_mcp.db import _connect
    cs, _ = coffre
    with _connect() as c:
        assert cs.get_credential_for_update(c, *LIGNE[:2], "stripe") == _lire(cs)
        assert cs.get_credential_for_update(c, *LIGNE[:2], "stripe", "autre") is None
        with pytest.raises(psycopg.errors.LockNotAvailable):
            with _connect() as autre:
                autre.execute("SET LOCAL lock_timeout = '200ms'")
                cs.clear_credential(*LIGNE[:2], "stripe", conn=autre)


def test_le_renouvellement_ecrit_la_ligne_lue(coffre, monkeypatch):
    cs, st = coffre
    assert _renouveler(st, monkeypatch, GRANT) == "at-2"
    ligne = _lire(cs)
    assert json.loads(ligne["secret"]) == {"refresh_token": "rt-2"}
    assert ligne["meta"] == META and ligne["set_by"] == SUB


def test_un_grant_mort_marque_la_ligne_lue(coffre, monkeypatch):
    cs, st = coffre
    with pytest.raises(st.StripeReauthRequired):
        _renouveler(st, monkeypatch, MORT)
    assert _lire(cs)["meta"]["health_ko"] is True


@pytest.mark.parametrize("reponse", [GRANT, MORT])
def test_renouvellement_ligne_absente(coffre, monkeypatch, reponse):
    cs, st = coffre
    with pytest.raises(st.StripeOAuthError):
        _renouveler(st, monkeypatch, reponse,
                    lambda: cs.clear_credential(*LIGNE[:2], "stripe"))
    assert _lire(cs) is None and not st._TOKENS


@pytest.mark.parametrize("reponse", [GRANT, MORT])
def test_renouvellement_ligne_remplacee(coffre, monkeypatch, reponse):
    cs, st = coffre
    collee = json.dumps({"api_key": "rk_live_x"})
    with pytest.raises(st.StripeOAuthError):
        _renouveler(st, monkeypatch, reponse,
                    lambda: cs.set_credential(*LIGNE[:2], "stripe", collee, set_by="u2"))
    ligne = _lire(cs)
    assert (ligne["secret"], ligne["meta"], ligne["set_by"]) == (collee, {}, "u2")
    assert not st._TOKENS
