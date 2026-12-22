"""Connecteur Cognism — verrouille : l'entrée registre (keyed API, BYO user/org
SEULEMENT — pas de mode plateforme tant qu'il n'y a pas d'accord commercial
Otomata↔Cognism, contrairement à AI Ark/Kaspr), la surface MCP curée (6 tools
depuis la consolidation ADR 0047 §Amendement : la cible contact/account est
passée en `op=`, cf. `test_cognism_op_dispatch.py` pour le dispatch lui-même),
la jointure tool↔client oto-core (garde version-skew), le contrat HTTP côté
tool layer (traduction erreurs -> McpError, y compris ValueError de filtre
invalide -> message actionnable AVANT tout appel réseau côté client), et les
contraintes XOR (redeem: ids/redeem_ids ; enrich: au moins un champ d'identité).
"""
import asyncio
from unittest.mock import MagicMock, patch

import pytest
from oto_mcp.mcp_errors import McpError
from oto_mcp import providers
from oto_mcp.tool_visibility import namespace_of

EXPECTED_TOOLS = {
    "cognism_search",            # op=contact|account — preview GRATUIT
    "cognism_redeem",            # op=contact|account — reveal, CONSOMME DES CRÉDITS
    "cognism_enrich_contact",    # variantes disjointes : laissées seules
    "cognism_enrich_account",
    "cognism_entitlement",       # op=contact|account
    "cognism_filter_values",     # vocabulaire `kind` propre : laissé seul
    "cognism_opt_out",           # Compliance API — gratuit
}


@pytest.fixture(scope="module")
def all_tools():
    from fastmcp import FastMCP
    from oto_mcp.tools import register_all

    m = FastMCP("t")
    register_all(m)
    tools = asyncio.run(m._list_tools())
    return {t.name: t for t in tools}


# --- registre -----------------------------------------------------------------

def test_cognism_is_classic_keyed_connector():
    c = providers.REGISTRY["cognism"]
    assert c.kind == "tools"
    assert c.keyed and c.secret_kind == "api_key"
    assert "cognism" in providers.KEY_PROVIDERS


def test_cognism_platform_mode_is_grant_only():
    # Revente au crédit : "platform" accepté, mais jamais en libre-service
    # (platform_key_open=False, quota 0) — comme AI Ark.
    c = providers.REGISTRY["cognism"]
    assert c.auth_modes == frozenset({"byo_user", "byo_org", "platform"})
    assert c.platform_key_open is False
    assert c.default_quota == 0


def test_cognism_deny_by_default():
    c = providers.REGISTRY["cognism"]
    assert c.default_active is False


# --- surface MCP --------------------------------------------------------------

def test_cognism_tools_register_under_namespace(all_tools):
    assert EXPECTED_TOOLS <= set(all_tools)
    assert all(namespace_of(t) == "cognism"
               for t in all_tools if t.startswith("cognism_"))


def test_cognism_tools_all_have_descriptions(all_tools):
    # Régression du piège f-string-docstring (f"""..." n'alimente PAS
    # __doc__ -> FastMCP l'expose sans description).
    for name in EXPECTED_TOOLS:
        assert all_tools[name].description, f"{name} has no description"


# --- jointure tool ↔ client oto-core (garde version-skew) ---------------------

def test_client_exposes_methods_called_by_tools():
    from oto.tools.cognism.client import CognismClient
    for meth in ("search_contacts", "search_accounts", "redeem_contacts",
                 "redeem_accounts", "enrich_contact", "enrich_account",
                 "contact_entitlement", "account_entitlement", "filter_values"):
        assert callable(getattr(CognismClient, meth, None)), \
            f"CognismClient.{meth} manquant"


# --- contrat HTTP (mocké) — via le tool layer ----------------------------------

def _resp(status=200, body=None):
    r = MagicMock()
    r.status_code = status
    r.content = b"{}" if body is not None else b""
    r.json.return_value = body if body is not None else {}
    if status >= 400:
        from requests import HTTPError
        r.raise_for_status.side_effect = HTTPError(response=r)
    else:
        r.raise_for_status.return_value = None
    return r


def _register_and_get(name: str):
    from fastmcp import FastMCP
    from oto_mcp.tools import cognism as cognism_tool

    m = FastMCP("t")
    cognism_tool.register(m)
    tools = asyncio.run(m._list_tools())
    return next(t for t in tools if t.name == name)


@pytest.fixture(autouse=True)
def _fake_key(monkeypatch):
    monkeypatch.setattr(
        "oto_mcp.access.resolve_api_key", lambda provider, account=None, units=1: ("k", False)
    )


def _call(tool_name, **kwargs):
    from fastmcp import FastMCP
    from oto_mcp.tools import cognism as cognism_tool

    m = FastMCP("t")
    cognism_tool.register(m)
    fn = asyncio.run(m.get_tool(tool_name)).fn
    return fn(**kwargs)


def test_search_contacts_sends_bearer_and_query_params():
    with patch("oto.tools.cognism.client.requests.request") as req:
        req.return_value = _resp(200, {"results": [], "totalResults": 0})
        _call("cognism_search", op="contact", filters={"firstName": "Stjepan"},
              index_size=25, last_returned_key=None)
    args, kwargs = req.call_args
    assert args[0] == "POST"
    assert args[1] == "https://app.cognism.com/api/search/contact/search"
    assert kwargs["headers"]["Authorization"] == "Bearer k"
    assert kwargs["params"] == {"indexSize": 25, "lastReturnedKey": ""}
    assert kwargs["json"] == {"firstName": "Stjepan"}


def test_search_contacts_invalid_enum_never_hits_network():
    with patch("oto.tools.cognism.client.requests.request") as req:
        with pytest.raises(McpError) as exc:
            _call("cognism_search", op="contact", filters={"seniority": ["Founder"]})
    req.assert_not_called()
    assert "seniority" in str(exc.value)


def test_redeem_contacts_requires_ids_or_redeem_ids():
    with pytest.raises(McpError):
        _call("cognism_redeem", op="contact")


def test_redeem_contacts_body_shape():
    with patch("oto.tools.cognism.client.requests.request") as req:
        req.return_value = _resp(200, {"total": 0, "result": []})
        _call("cognism_redeem", op="contact", ids=["abc"])
    args, kwargs = req.call_args
    assert args[1] == "https://app.cognism.com/api/search/contact/redeem"
    assert kwargs["json"] == {"ids": ["abc"]}
    assert kwargs["params"] == {"mergePhonesAndLocations": "false"}


def test_enrich_contact_requires_at_least_one_identity_field():
    with patch("oto.tools.cognism.client.requests.request") as req:
        with pytest.raises(McpError):
            _call("cognism_enrich_contact")
    req.assert_not_called()


def test_enrich_contact_body_shape():
    with patch("oto.tools.cognism.client.requests.request") as req:
        req.return_value = _resp(200, {"matchScore": 60, "results": []})
        _call("cognism_enrich_contact", email="jane.doe@acme.test")
    args, kwargs = req.call_args
    assert args[1] == "https://app.cognism.com/api/search/contact/enrich"
    assert kwargs["json"] == {"email": "jane.doe@acme.test"}


def test_401_maps_to_actionable_message():
    with patch("oto.tools.cognism.client.requests.request") as req:
        req.return_value = _resp(401)
        with pytest.raises(McpError) as exc:
            _call("cognism_entitlement", op="contact")
    assert "401" in str(exc.value) or "invalid" in str(exc.value)


def test_5xx_maps_to_retry_message():
    with patch("oto.tools.cognism.client.requests.request") as req:
        req.return_value = _resp(503)
        with pytest.raises(McpError) as exc:
            _call("cognism_entitlement", op="account")
    assert "503" in str(exc.value)


def test_filter_values_unknown_kind_maps_to_mcp_error():
    with patch("oto.tools.cognism.client.requests.request") as req:
        with pytest.raises(McpError):
            _call("cognism_filter_values", kind="bogus")
    req.assert_not_called()
