"""Capacité `me.agent_alert_emails.{get,set}` : recevoir ou non, par courriel, les
alertes de ses agents — lecture et écriture sous son propre `sub`, REST seule."""
from oto_mcp.capabilities import agent_alert_emails as C
from oto_mcp.capabilities._types import ResolvedCtx


def _faux_store(monkeypatch):
    refus: dict = {}
    R = C.refus_alertes_agents
    monkeypatch.setattr(R, "refuser", lambda sub, source="settings": refus.setdefault(sub, source))
    monkeypatch.setattr(R, "accepter", lambda sub: refus.pop(sub, None))
    monkeypatch.setattr(R, "refuse", lambda sub: sub in refus)
    return refus


def test_recu_par_defaut_puis_coupe_puis_reactive(monkeypatch):
    refus = _faux_store(monkeypatch)
    ctx = ResolvedCtx(sub="u1")
    assert C._get(ctx, C.AgentAlertEmailsGetInput()) == {"enabled": True}
    assert C._set(ctx, C.SetAgentAlertEmailsInput(enabled=False)) == {"enabled": False}
    assert refus == {"u1": "settings"}
    assert C._get(ctx, C.AgentAlertEmailsGetInput()) == {"enabled": False}
    assert C._get(ResolvedCtx(sub="u2"), C.AgentAlertEmailsGetInput()) == {"enabled": True}
    C._set(ctx, C.SetAgentAlertEmailsInput(enabled=True))
    assert refus == {} and C._get(ctx, C.AgentAlertEmailsGetInput()) == {"enabled": True}


def test_capacites_rest_seules():
    from oto_mcp.capabilities.registry import CAPABILITIES
    by_key = {c.key: c for c in CAPABILITIES}
    get, put = by_key["me.agent_alert_emails.get"], by_key["me.agent_alert_emails.set"]
    assert get.mcp is None and put.mcp is None
    assert (get.rest.verb, get.rest.path) == ("GET", "/api/me/agent-alert-emails")
    assert (put.rest.verb, put.rest.path) == ("PUT", "/api/me/agent-alert-emails")
