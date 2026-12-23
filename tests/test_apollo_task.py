"""Les tâches Apollo de l'équipe sur ses contacts (un appel à passer, un email manuel,
une étape LinkedIn) : `apollo_tasks` les lit, `apollo_act(op="create_task")` les crée
(convention act : une op à effet vit dans `<ns>_act` dès que le connecteur en a un).
Ce que ces tests figent :

1. **BYO-only**, lecture comprise : une tâche vit dans l'espace de l'équipe qui pose la
   clé, comme un contact.
2. **Rien n'est décompté sur le quota plateforme** : 0 crédit Apollo.
3. **Chaque appel atteint la bonne méthode du client**, avec ce qui a été donné et rien
   d'autre — `task_type` vaut `call` par défaut, la note d'un appel part telle quelle
   (c'est le brief lu par celui qui compose) ; `contact_id` crée une tâche,
   `contact_ids` la même tâche sur chacun (endpoint de lot).
4. **Les refus avant tout appel** : arguments requis absents (en nommant où les lire),
   titre sur un lot (l'endpoint n'en a pas), `contact_id` ET `contact_ids` ensemble.
5. **`dry_run` n'appelle aucune méthode d'écriture.**
6. **Le 403 nomme ses deux causes** (clé non Master, forfait) après le message
   d'Apollo ; une autre erreur amont remonte intacte.
7. **Les bornes avant tout appel** : 50 contacts au plus par lot (aucun outil ne
   supprime une tâche), `per_page` 1-100 et `page` 1-500 en lecture.

Mock la CLASSE client (jamais `requests`) — cf. `tests/test_apollo_contact.py`.
"""
from __future__ import annotations

import asyncio
from unittest.mock import MagicMock

import pytest
from oto_mcp.mcp_errors import McpError

#: An identifier of the shape Apollo gives.
_ID = "5e66b6381e05b4008c8331b8"


def _mount(monkeypatch, client=None, tool="apollo_act"):
    import oto.tools.apollo.client as apollo_client
    from fastmcp import FastMCP
    from oto_mcp import access
    from oto_mcp.tools import apollo as apollo_tool

    client = client or MagicMock()
    calls: list[str] = []

    def _resolve_api_key(provider, *a, **k):
        calls.append("api_key")
        return ("platform-key", True)

    class _RC:
        key = "byo-key"

    def _resolve_credential(provider, want="auto", *a, **k):
        assert want == "byo", "une tâche doit résoudre want=byo, jamais auto"
        calls.append("byo")
        return _RC()

    usage: list[str] = []
    monkeypatch.setattr(access, "resolve_api_key", _resolve_api_key)
    monkeypatch.setattr(access, "resolve_credential", _resolve_credential)
    from _releve import capter_units
    capter_units(monkeypatch, "apollo", lambda p, n: usage.append(p))
    monkeypatch.setattr(apollo_client, "ApolloClient", lambda **kw: client)

    m = FastMCP("t")
    apollo_tool.register(m)
    return asyncio.run(m.get_tool(tool)).fn, calls, client, usage


def _create(monkeypatch, client=None):
    fn, calls, client, usage = _mount(monkeypatch, client)
    return (lambda **kw: fn(op="create_task", **kw)), calls, client, usage


def _read(monkeypatch, client=None):
    return _mount(monkeypatch, client, tool="apollo_tasks")


def _ok_client():
    c = MagicMock()
    c.create_task.return_value = {"task": {"id": "t1"}}
    c.bulk_create_tasks.return_value = {"success": True, "tasks": [{"id": "t1"}, {"id": "t2"}]}
    c.search_tasks.return_value = {"tasks": [
        {"id": "t1", "type": "call", "contact_id": "c1", "note": "Brief",
         "contact": {"id": "c1", "huge": "x" * 500}, "account": {"id": "a1"}}],
        "pagination": {"page": 1}}
    return c


_DUE = "2026-12-08T09:00:00-06:00"


# ----------------------------------------------------------------------
# Surface
# ----------------------------------------------------------------------

def test_the_reader_and_the_actor_are_mounted_on_the_real_registry():
    from fastmcp import FastMCP
    from oto_mcp.tools import register_all
    from oto_mcp.tool_visibility import namespace_of

    m = FastMCP("t")
    register_all(m)
    tools = {t.name: t for t in asyncio.run(m._list_tools())}
    assert "apollo_task" not in tools
    assert namespace_of("apollo_tasks") == "apollo"
    assert tools["apollo_tasks"].annotations.read_only_hint is True
    assert tools["apollo_act"].annotations.read_only_hint is False
    op = tools["apollo_act"].parameters["properties"]["op"]
    assert set(op["enum"]) == {"send_email", "create_task"}


def test_the_whole_docstrings_reach_the_model():
    """`Args by op:` et non `Args:`, que FastMCP coupe (cf. test_apollo_contact)."""
    from fastmcp import FastMCP
    from oto_mcp.tools import apollo as apollo_tool

    m = FastMCP("t")
    apollo_tool.register(m)
    act = asyncio.run(m.get_tool("apollo_act")).description
    assert "Args:" not in act and "Args by op:" in act
    for must in ("DOES NOT DEDUPLICATE", "CONTACT ID", "MASTER", "apollo_email_accounts",
                 "`send_email`:", "`create_task`:", "at most 50", "NO TOOL DELETES A TASK",
                 "dry_run=True", "apollo_tasks"):
        assert must in act, f"absent de apollo_act : {must}"
    read = asyncio.run(m.get_tool("apollo_tasks")).description
    assert "Args:" not in read
    for must in ("DOES NOT DEDUPLICATE", "MASTER", 'apollo_act(op="create_task")', "full=True"):
        assert must in read, f"absent de apollo_tasks : {must}"


def test_client_exposes_the_three_methods_these_tools_call():
    from oto.tools.apollo.client import ApolloClient
    for meth in ("create_task", "bulk_create_tasks", "search_tasks"):
        assert callable(getattr(ApolloClient, meth, None)), \
            f"ApolloClient.{meth} manquant — bumper le pin oto-core (pyproject)"


# ----------------------------------------------------------------------
# Régime de clé et coût
# ----------------------------------------------------------------------

@pytest.mark.parametrize("tool, kwargs", [
    ("apollo_tasks", {}),
    ("apollo_act", {"op": "create_task", "user_id": "u1", "contact_id": "c1", "due_at": _DUE}),
    ("apollo_act", {"op": "create_task", "user_id": "u1", "contact_ids": ["c1", "c2"],
                    "due_at": _DUE}),
])
def test_every_call_resolves_byo_only_and_meters_nothing(monkeypatch, tool, kwargs):
    fn, calls, _c, usage = _mount(monkeypatch, _ok_client(), tool=tool)
    fn(**kwargs)
    assert calls and set(calls) == {"byo"}
    assert usage == []


# ----------------------------------------------------------------------
# Ce qui part au client
# ----------------------------------------------------------------------

def test_create_sends_a_call_with_its_brief_by_default(monkeypatch):
    fn, _calls, client, _u = _create(monkeypatch, _ok_client())
    out = fn(user_id="u1", contact_id="c1", due_at=_DUE,
             note="Why now: hiring a deductions analyst. Ask how disputes are filed.")
    client.create_task.assert_called_once_with(
        user_id="u1", contact_id="c1", task_type="call", due_at=_DUE,
        note="Why now: hiring a deductions analyst. Ask how disputes are filed.")
    client.bulk_create_tasks.assert_not_called()
    assert out == {"task": {"id": "t1"}}


def test_create_passes_priority_title_and_another_type(monkeypatch):
    fn, _calls, client, _u = _create(monkeypatch, _ok_client())
    fn(user_id="u1", contact_id="c1", due_at=_DUE, task_type="action_item",
       priority="high", title="Send the deck")
    client.create_task.assert_called_once_with(
        user_id="u1", contact_id="c1", task_type="action_item", due_at=_DUE,
        priority="high", title="Send the deck")


def test_a_list_of_contacts_sends_the_same_task_for_each(monkeypatch):
    fn, _calls, client, _u = _create(monkeypatch, _ok_client())
    fn(user_id="u1", contact_ids=["c1", "c2"], due_at=_DUE, priority="low",
       note="Follow-up call")
    client.bulk_create_tasks.assert_called_once_with(
        user_id="u1", contact_ids=["c1", "c2"], task_type="call", due_at=_DUE,
        priority="low", note="Follow-up call")
    client.create_task.assert_not_called()


def test_the_reader_reads_one_page_and_asks_the_count_by_type_only_when_wanted(monkeypatch):
    fn, _calls, client, _u = _read(monkeypatch, _ok_client())
    fn(sort_by_field="task_due_at", per_page=100, page=2)
    client.search_tasks.assert_called_once_with(
        sort_by_field="task_due_at", open_factor_names=None, per_page=100, page=2)
    client.search_tasks.reset_mock()
    fn(count_by_type=True)
    client.search_tasks.assert_called_once_with(
        sort_by_field=None, open_factor_names=["task_types"], per_page=25, page=1)
    client.create_task.assert_not_called()
    client.bulk_create_tasks.assert_not_called()


def test_send_email_is_unchanged(monkeypatch):
    fn, _calls, client, _u = _mount(monkeypatch, _ok_client())
    fn(op="send_email", message_id=_ID)
    client.send_email_now.assert_called_once_with(_ID, surface=None)
    with pytest.raises(McpError, match="message_id required"):
        fn(op="send_email")
    client.create_task.assert_not_called()


# ----------------------------------------------------------------------
# Refus avant tout appel
# ----------------------------------------------------------------------

def test_unknown_op_is_refused_before_any_credential_is_resolved(monkeypatch):
    fn, calls, client, _u = _mount(monkeypatch)
    with pytest.raises(McpError, match="unknown op"):
        fn(op="delete_task")
    assert calls == []


@pytest.mark.parametrize("kwargs, missing", [
    ({"contact_id": "c1", "due_at": _DUE}, "user_id"),
    ({"user_id": "u1", "contact_id": "c1"}, "due_at"),
    ({"user_id": "u1", "due_at": _DUE}, "contact_id or contact_ids"),
])
def test_a_missing_required_argument_is_named_with_where_to_read_it(monkeypatch, kwargs, missing):
    fn, calls, client, _u = _create(monkeypatch, _ok_client())
    with pytest.raises(McpError) as e:
        fn(**kwargs)
    message = e.value.error.message
    assert missing in message and "apollo_email_accounts" in message
    assert calls == []
    client.create_task.assert_not_called()
    client.bulk_create_tasks.assert_not_called()


def test_a_title_on_a_list_of_contacts_is_refused(monkeypatch):
    fn, calls, client, _u = _create(monkeypatch, _ok_client())
    with pytest.raises(McpError, match="no title"):
        fn(user_id="u1", contact_ids=["c1"], due_at=_DUE, title="T")
    assert calls == []
    client.bulk_create_tasks.assert_not_called()


def test_a_list_is_capped_at_fifty_contacts_before_any_call(monkeypatch):
    """Aucun outil ne supprime une tâche : un lot trop gros se défait à la main."""
    fn, calls, client, _u = _create(monkeypatch, _ok_client())
    with pytest.raises(McpError, match="at most 50"):
        fn(user_id="u1", contact_ids=[f"c{i}" for i in range(51)], due_at=_DUE)
    assert calls == []
    client.bulk_create_tasks.assert_not_called()
    fn(user_id="u1", contact_ids=[f"c{i}" for i in range(50)], due_at=_DUE)
    client.bulk_create_tasks.assert_called_once()


def test_the_cap_is_the_declared_batch():
    from oto_mcp.tools import effets
    assert effets.effet("apollo_act", {"op": "create_task"}) == (
        "ecrire", effets.Lot("contact_ids", max=50))


def test_one_contact_and_a_list_together_are_refused_not_guessed(monkeypatch):
    fn, calls, client, _u = _create(monkeypatch, _ok_client())
    with pytest.raises(McpError, match="not both"):
        fn(user_id="u1", contact_id="c1", contact_ids=["c2"], due_at=_DUE)
    assert calls == []
    client.create_task.assert_not_called()
    client.bulk_create_tasks.assert_not_called()


@pytest.mark.parametrize("kwargs", [
    {"op": "send_email", "message_id": "m1", "contact_id": "c1"},
    {"op": "send_email", "message_id": "m1", "note": "Brief"},
    {"op": "create_task", "user_id": "u1", "contact_id": "c1", "due_at": _DUE,
     "message_id": "m1"},
])
def test_an_argument_of_the_other_op_is_refused_not_dropped(monkeypatch, kwargs):
    fn, calls, client, _u = _mount(monkeypatch, _ok_client())
    with pytest.raises(McpError, match="does not take"):
        fn(**kwargs)
    assert calls == []
    client.send_email_now.assert_not_called()
    client.create_task.assert_not_called()


@pytest.mark.parametrize("kwargs, needle", [
    ({"per_page": 0}, "per_page"), ({"per_page": 101}, "per_page"),
    ({"page": 0}, "page"), ({"page": 501}, "page"),
])
def test_reading_is_bounded_before_any_call(monkeypatch, kwargs, needle):
    """Apollo répond 422 au-delà : l'outil le dit avant d'appeler."""
    fn, calls, client, _u = _read(monkeypatch, _ok_client())
    with pytest.raises(McpError, match=needle):
        fn(**kwargs)
    assert calls == []
    client.search_tasks.assert_not_called()


def test_a_value_the_client_refuses_comes_back_as_a_tool_error(monkeypatch):
    client = _ok_client()
    client.create_task.side_effect = ValueError("due_at required")
    fn, _calls, _c, _u = _create(monkeypatch, client)
    with pytest.raises(McpError, match="due_at required"):
        fn(user_id="u1", contact_id="c1", due_at=_DUE)


# ----------------------------------------------------------------------
# dry_run
# ----------------------------------------------------------------------

def test_dry_run_echoes_and_creates_nothing(monkeypatch):
    fn, _calls, client, _u = _create(monkeypatch, _ok_client())
    one = fn(user_id="u1", contact_id="c1", due_at=_DUE, note="Brief", dry_run=True)
    many = fn(user_id="u1", contact_ids=["c1", "c2"], due_at=_DUE, dry_run=True)
    assert one["dry_run"] is True and one["payload"]["note"] == "Brief"
    assert one["tasks_to_create"] == 1
    assert many["dry_run"] is True and many["tasks_to_create"] == 2
    client.create_task.assert_not_called()
    client.bulk_create_tasks.assert_not_called()


# ----------------------------------------------------------------------
# Erreurs amont
# ----------------------------------------------------------------------

def test_403_names_the_master_key_prerequisite(monkeypatch):
    from oto.tools.apollo.client import ApolloError
    client = _ok_client()
    client.search_tasks.side_effect = ApolloError("Apollo 403 on tasks/search", status_code=403)
    fn, _calls, _c, _u = _read(monkeypatch, client)
    with pytest.raises(McpError) as e:
        fn()
    message = e.value.error.message
    # Apollo's own message first (it says which cause), then both ways out: a 403 of
    # plan is not cured by regenerating the key.
    assert message.startswith("Apollo 403 on tasks/search")
    assert "Master" in message and "plan" in message


def test_other_upstream_errors_are_not_swallowed(monkeypatch):
    from oto.tools.apollo.client import ApolloError
    client = _ok_client()
    client.create_task.side_effect = ApolloError("Apollo 422: contact not found", status_code=422)
    fn, _calls, _c, _u = _create(monkeypatch, client)
    with pytest.raises(ApolloError, match="contact not found"):
        fn(user_id="u1", contact_id="c1", due_at=_DUE)


def test_the_reader_drops_the_nested_records_unless_full(monkeypatch):
    fn, _calls, _c, _u = _read(monkeypatch, _ok_client())
    lean = fn()
    [task] = lean["tasks"]
    assert task["contact_id"] == "c1" and task["note"] == "Brief"
    assert "contact" not in task and "account" not in task
    assert "contact" in lean["projection"]["dropped"]
    whole = fn(full=True)
    assert whole["tasks"][0]["contact"]["id"] == "c1"
