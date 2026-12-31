"""Un refus de Zoho qui n'est pas celui du renouvellement ne marque pas la connexion :
`zoho_modules` distingue `OAUTH_SCOPE_MISMATCH` (`UpstreamHTTPError`) d'un grant mort. Le
marquage lui-même et la levée de la marque : `test_renouvellement_ligne_relue.py`."""
from __future__ import annotations

import asyncio
from unittest.mock import MagicMock

import pytest


def _tool(name: str):
    from fastmcp import FastMCP
    from oto_mcp.tools import zoho as Z

    m = FastMCP("t")
    Z.register(m)
    return asyncio.run(m.get_tool(name)).fn


class _RC:
    """Substitut de `ResolvedCredential` — une entité au palier MEMBRE (flaggable)."""
    entity_type, entity_id, account = "member", "2:sub-x", ""
    fields = {"client_id": "c", "client_secret": "s", "refresh_token": "r",
              "data_center": "eu"}


def test_un_scope_mismatch_ne_marque_rien(monkeypatch):
    """Contrefactuel : `zoho_modules` distingue déjà un `OAUTH_SCOPE_MISMATCH`
    (`UpstreamHTTPError`, token authentifié mais sans le scope settings) d'un grant
    mort — pas un refus du refresh, aucun marquage ne doit en résulter."""
    from oto.tools.common.errors import UpstreamHTTPError
    from oto.tools.zoho import client as zoho_client_mod
    from oto_mcp import access, credentials_store
    from oto_mcp.mcp_errors import McpError

    inst = MagicMock()
    inst.list_modules.side_effect = UpstreamHTTPError(403, "OAUTH_SCOPE_MISMATCH")
    monkeypatch.setattr(zoho_client_mod, "ZohoClient", lambda **kw: inst)
    monkeypatch.setattr(access, "resolve_credential", lambda *a, **k: _RC())

    calls = []
    monkeypatch.setattr(credentials_store, "update_meta",
                        lambda *a, **k: calls.append(a) or True)

    with pytest.raises(McpError):
        _tool("zoho_modules")()
    assert calls == [], "un scope mismatch n'est pas un grant mort : rien à marquer"
