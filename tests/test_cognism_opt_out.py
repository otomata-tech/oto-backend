"""`cognism_opt_out` — Cognism's Compliance API on the tool side: one value,
up to 50 values (receipt), or the paged list; exactly one of the singular /
plural params; free (never a credit)."""
import asyncio
from unittest.mock import MagicMock

import pytest
from oto_mcp.mcp_errors import McpError


def _tool():
    from fastmcp import FastMCP
    from oto_mcp.tools import cognism as C

    m = FastMCP("t")
    C.register(m)
    return asyncio.run(m.get_tool("cognism_opt_out")).fn


@pytest.fixture
def client(monkeypatch):
    inst = MagicMock()
    monkeypatch.setattr("oto.tools.cognism.client.CognismClient",
                        lambda api_key=None: inst)
    monkeypatch.setattr("oto_mcp.access.resolve_api_key",
                        lambda provider, account=None, units=1: ("k", False))
    return inst


def test_one_email(client):
    client.opt_out_by_email.return_value = {"opted_out": False}
    assert _tool()(op="email", email="a@b.io") == {"opted_out": False}
    client.opt_out_by_email.assert_called_once_with("a@b.io")


def test_many_ids_receipt(client):
    client.opt_out_by_id.side_effect = lambda v: (
        {"opted_out": True} if v == "x" else
        (_ for _ in ()).throw(RuntimeError("boom")) if v == "z" else {"opted_out": False})
    out = _tool()(op="id", redeem_ids=["x", "y", "z"])
    assert out["opted_out"] == ["x"] and out["not_opted_out"] == ["y"]
    assert out["failed"] == [{"value": "z", "error": "Cognism could not process the request (boom)."}]
    assert out["total"] == 3


def test_many_partial_receipt_names_what_was_never_checked(client, monkeypatch):
    monkeypatch.setattr("oto_mcp.tools.cognism._run_batch",
                        lambda items, fn: ([(0, True, {"opted_out": False})], [1, 2], None))
    out = _tool()(op="email", emails=["a@x.io", "b@x.io", "c@x.io"])
    assert out["not_opted_out"] == ["a@x.io"]
    assert out["not_attempted"] == ["b@x.io", "c@x.io"]
    assert out["next_step"].startswith("PARTIAL: 2 value(s) never checked")


def test_many_fatal_error_before_any_answer_fails_the_call(client, monkeypatch):
    monkeypatch.setattr("oto_mcp.tools.cognism._run_batch",
                        lambda items, fn: ([], [0, 1], RuntimeError("quota exhausted")))
    with pytest.raises(McpError):
        _tool()(op="id", redeem_ids=["x", "y"])


def test_list_keeps_only_the_fields_asked_and_the_page_key(client):
    client.opt_out_list.return_value = {"results": [{"email": "a@x.io", "createdAt": "t", "extra": 1}],
                                        "pageKey": "n"}
    out = _tool()(op="list", fields=["email"])
    assert out == {"results": [{"email": "a@x.io"}], "pageKey": "n"}


def test_fields_outside_the_list_is_refused(client):
    with pytest.raises(McpError):
        _tool()(op="email", email="a@x.io", fields=["email"])


def test_list_paging(client):
    client.opt_out_list.return_value = {"results": [], "pageKey": "n"}
    assert _tool()(op="list", page_key="p", page_size=10)["pageKey"] == "n"
    client.opt_out_list.assert_called_once_with(page_size=10, page_key="p")


@pytest.mark.parametrize("kwargs", [
    dict(op="email"),
    dict(op="email", email="a@b.io", emails=["c@d.io"]),
    dict(op="id", redeem_ids=[]),
    dict(op="email", emails=[f"{i}@x.io" for i in range(51)]),
])
def test_refused_before_any_call(client, kwargs):
    with pytest.raises(McpError):
        _tool()(**kwargs)
    client.opt_out_by_email.assert_not_called()
    client.opt_out_by_id.assert_not_called()
