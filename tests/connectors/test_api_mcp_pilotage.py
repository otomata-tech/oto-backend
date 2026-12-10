"""An agent on a custom connector that is an MCP server is steered to its tools: the
REST tools refuse it by name, `api(op="list", _account=…)` says how to reach it, and a
named app the caller has no key for says "not connected yet" rather than "not found"."""
from __future__ import annotations

from types import SimpleNamespace

import pytest
from mcp.types import ErrorData, INVALID_PARAMS

from oto_mcp import access as cascade
from oto_mcp.mcp_errors import McpError
from oto_mcp.tools import api as api_tool
from oto_mcp.tools import api_ops

MCP = {"base_url": "https://mcp.example.test/mcp", "protocol": "mcp",
       "auth_mode": "oauth2_user"}
REST = {"base_url": "https://api.example.test", "auth_mode": "bearer", "token": "t"}


def _rc(fields, account="Acme MCP"):
    return SimpleNamespace(fields=fields, account=account, entity_type="member",
                           entity_id="1:u", app=None)


def test_les_outils_rest_refusent_un_serveur_mcp_et_montrent_ses_outils():
    with pytest.raises(McpError) as e:
        api_tool._client_of(_rc(MCP))
    msg = e.value.error.message
    assert "Acme MCP" in msg and 'api(op="mcp_tools")' in msg and "call_mcp" in msg


def test_une_api_rest_passe_toujours(monkeypatch):
    api_ops.refuse_mcp(_rc(REST))          # no raise
    monkeypatch.setattr(api_tool, "client_from_fields", lambda f, row=None: "client")
    assert api_tool._client_of(_rc(REST)) == "client"


def _introuvable(account="Acme MCP"):
    return cascade.CompteIntrouvable(ErrorData(
        code=INVALID_PARAMS, message=f"Compte `{account}` not found for `api`"), account)


@pytest.fixture
def org(monkeypatch):
    monkeypatch.setattr(api_ops, "current_user_sub_from_token", lambda: "u")
    monkeypatch.setattr(api_ops.access, "current_org", lambda sub: 7)
    apps: dict = {}
    from oto_mcp.db import api_apps as store
    monkeypatch.setattr(store, "vivante", lambda o, a: apps.get((o, a)))
    return apps


def test_une_app_par_membre_sans_cle_dit_connecte_toi(org):
    org[(7, "Acme MCP")] = {"connection": MCP}
    e = api_ops._sans_cle_de_l_app(_introuvable())
    assert isinstance(e, cascade.CompteIntrouvable) and e.account == "Acme MCP"
    msg = e.error.message
    assert "not connected" in msg and "Connect" in msg and "not found" not in msg
    assert 'api(op="mcp_tools")' in msg


def test_une_app_a_cle_partagee_dit_pose_ta_cle(org):
    org[(7, "Acme")] = {"connection": REST}
    msg = api_ops._sans_cle_de_l_app(_introuvable("Acme")).error.message
    assert "set yours on its card" in msg and "mcp_tools" not in msg


def test_un_compte_qui_n_est_pas_une_app_garde_le_refus_d_origine(org):
    e = _introuvable("Inconnu")
    assert api_ops._sans_cle_de_l_app(e) is e


def test_une_lecture_qui_tombe_garde_le_refus_d_origine(monkeypatch):
    monkeypatch.setattr(api_ops, "current_user_sub_from_token", lambda: "u")
    def boom(sub):
        raise RuntimeError("db down")
    monkeypatch.setattr(api_ops.access, "current_org", boom)
    e = _introuvable()
    assert api_ops._sans_cle_de_l_app(e) is e


def test_resolve_api_reformule_le_refus(org, monkeypatch):
    org[(7, "Acme MCP")] = {"connection": MCP}
    def refus(*a, **k):
        raise _introuvable()
    monkeypatch.setattr(api_ops.access, "resolve_credential", refus)
    with pytest.raises(cascade.CompteIntrouvable) as e:
        api_ops.resolve_api()
    assert "not connected" in e.value.error.message


# ── la surface servie : `api_act` call / request et `api(op="list")` sur un serveur MCP ──

MCP_APP = {"account": "Acme MCP", "connection": MCP, "definition": {}}


@pytest.fixture
def outils(monkeypatch):
    """Les vrais outils `api` et `api_act`, montés à nu, sous l'identité `u` ; le
    compte de l'appel (`_account`) est donné à l'appel. Sans base : la résolution est
    doublée par la carte MCP, dont la définition n'a AUCUNE action — c'est ce vide qui
    faisait répondre « no action … available: none yet » avant le guidage."""
    import asyncio
    from fastmcp import FastMCP
    from oto_mcp import session_org
    from oto_mcp.connectors import api_apps
    from oto_mcp.tools import api_calls
    m = FastMCP("pilotage")
    for mod in (api_ops, api_calls):
        mod.register(m)
    rc = _rc(MCP)
    d = api_apps.definition(MCP_APP)
    monkeypatch.setattr(api_ops, "current_user_sub_from_token", lambda: "u")
    for mod in (api_ops, api_calls):
        monkeypatch.setattr(mod, "_resolved", lambda account=None: rc)
        monkeypatch.setattr(mod, "_definition", lambda r: d)
    monkeypatch.setattr(api_calls, "_account_for", lambda sub, operation: None)
    monkeypatch.setattr(api_ops, "_org_connectors",
                        lambda sub: [api_apps.resume(MCP_APP, access="member")])

    def _sous(account=None):
        monkeypatch.setattr(session_org, "current_call_account", lambda: account)
        return lambda name: asyncio.run(m.get_tool(name)).fn
    return _sous


def _guide_vers_les_outils(msg: str) -> None:
    assert "Acme MCP" in msg and 'api(op="mcp_tools")' in msg and "call_mcp" in msg
    assert "no action" not in msg


@pytest.mark.parametrize("dry_run", [True, False])
def test_api_act_call_sur_un_serveur_mcp_guide_vers_ses_outils(outils, dry_run):
    with pytest.raises(McpError) as e:
        outils()("api_act")(op="call", operation="search", args={"q": "x"},
                            dry_run=dry_run)
    _guide_vers_les_outils(e.value.error.message)


def test_le_jugement_des_effets_recoit_le_meme_guidage(outils):
    """`action_jugee` (ce que `tools/effets` juge avant `api_act(op="call")`) résout
    comme l'appel : il guide aussi, au lieu de « no action »."""
    from oto_mcp.tools import api_calls
    outils()
    with pytest.raises(McpError) as e:
        api_calls.action_jugee("search")
    _guide_vers_les_outils(e.value.error.message)


def test_api_act_request_sur_un_serveur_mcp_guide_vers_ses_outils(outils):
    with pytest.raises(McpError) as e:
        outils()("api_act")(op="request", method="GET", path="/tools", dry_run=True)
    _guide_vers_les_outils(e.value.error.message)


def test_api_list_marque_le_serveur_mcp_et_dit_comment_l_atteindre(outils):
    vue = outils()("api")(op="list")
    (c,) = vue["connectors"]
    assert (c["account"], c["protocol"], c["actions"]) == ("Acme MCP", "mcp", [])
    assert '`protocol: "mcp"`' in vue["next"] and 'api(op="mcp_tools"' in vue["next"]


def test_api_list_d_un_compte_mcp_donne_la_suite(outils):
    out = outils(account="Acme MCP")("api")(op="list")
    assert (out["account"], out["protocol"], out["operations"]) == ("Acme MCP", "mcp", [])
    assert out["next"] == api_ops.MCP_NEXT


def test_une_app_rest_n_est_pas_marquee_mcp():
    from oto_mcp.connectors import api_apps
    app = {"account": "Acme", "connection": REST, "definition": {}}
    assert "protocol" not in api_apps.resume(app, access="member")
