"""`silae_act` — the four Silae payroll entries, in their own tool (`tools/silae_act.py`).

What this file locks:
  1. each op → its `SilaeClient` write, with the dossier and the matricule positional and
     everything else by keyword (two strings side by side swap without a type error);
  2. the refusals: unknown op, missing argument naming the op, an argument the op does not
     use, both or neither of `montant` / `valeur_chaine`, labels over Silae's lengths,
     a confirmation that confirms nothing;
  3. `dry_run` checks everything and calls nothing;
  4. the gates that are ours: the tool is `ACTE` (the client confirms it), and the
     `read` access level — the default — does not cover any of its ops.
The request bodies themselves are tested client-side, in oto-core.
"""
import asyncio
from unittest.mock import MagicMock

import pytest
from oto_mcp.mcp_errors import McpError

_WRITES = ("ajouter_element_variable", "ajouter_prime", "ajouter_heures", "confirmer_saisies")
_EMP = {"numero_dossier": "001", "matricule_salarie": "0042", "periode": "2026-05"}


@pytest.fixture
def client(monkeypatch):
    inst = MagicMock()
    for m in _WRITES:
        getattr(inst, m).return_value = {"ok": True}
    monkeypatch.setattr("oto.tools.silae.SilaeClient", lambda **kw: inst)
    monkeypatch.setattr("oto_mcp.access.resolve_credential_fields",
                        lambda service: {"client_id": "i", "client_secret": "s",
                                         "subscription_key": "k"})
    return inst


def _tool():
    from fastmcp import FastMCP
    from oto_mcp.tools import silae_act

    m = FastMCP("t")
    silae_act.register(m)
    return asyncio.run(m.get_tool("silae_act"))


def _act(**kw):
    return _tool().fn(**kw)


def _only_called(client, method):
    for m in _WRITES:
        if m == method:
            getattr(client, m).assert_called_once()
        else:
            getattr(client, m).assert_not_called()


# --- routing ------------------------------------------------------------------

def test_variable_element_goes_to_its_write_with_keywords(client):
    _act(op="add_variable_element", code="EV12", montant=150.0, controle_existence=True, **_EMP)
    _only_called(client, "ajouter_element_variable")
    client.ajouter_element_variable.assert_called_once_with(
        "001", "0042", periode="2026-05", code="EV12", montant=150.0, valeur_chaine=None,
        controle_existence=True)


def test_bonus_passes_its_labels(client):
    _act(op="add_bonus", code="PR01", montant=300.0, prime_nette=False,
         intitule_bulletin="Prime exceptionnelle", intitule_court="P.EXC", **_EMP)
    _only_called(client, "ajouter_prime")
    client.ajouter_prime.assert_called_once_with(
        "001", "0042", periode="2026-05", code="PR01", montant=300.0, valeur_chaine=None,
        prime_nette=False, intitule_bulletin="Prime exceptionnelle", intitule_court="P.EXC")


def test_hours_say_add_or_replace(client):
    _act(op="add_hours", code="HS25", nombre=4.5, ajouter=False, **_EMP)
    _only_called(client, "ajouter_heures")
    client.ajouter_heures.assert_called_once_with(
        "001", "0042", periode="2026-05", code="HS25", nombre=4.5, ajouter=False)


def test_confirmation_is_dossier_wide(client):
    _act(op="set_entries_confirmed", numero_dossier="001", periode="2026-05",
         confirmer_heures=True, confirmer_primes=False)
    _only_called(client, "confirmer_saisies")
    client.confirmer_saisies.assert_called_once_with(
        "001", periode="2026-05", confirmer_heures=True, confirmer_primes=False)


def test_a_text_value_replaces_the_amount(client):
    _act(op="add_variable_element", code="EV13", valeur_chaine="OUI", **_EMP)
    kw = client.ajouter_element_variable.call_args.kwargs
    assert kw["montant"] is None and kw["valeur_chaine"] == "OUI"


# --- refusals -----------------------------------------------------------------

def test_unknown_op_names_the_valid_ones(client):
    with pytest.raises(McpError, match="op must be") as e:
        _act(op="delete_payslip", **_EMP)
    assert "'set_entries_confirmed'" in str(e.value)
    for m in _WRITES:
        getattr(client, m).assert_not_called()


@pytest.mark.parametrize("kwargs,missing", [
    ({"op": "add_bonus", "code": "PR01", "montant": 1.0, "numero_dossier": "001",
      "periode": "2026-05"}, "matricule_salarie"),
    ({"op": "add_bonus", "montant": 1.0, **_EMP}, "code"),
    ({"op": "add_hours", "code": "HS25", "nombre": 2.0, **_EMP}, "ajouter"),
    ({"op": "add_hours", "code": "HS25", "ajouter": True, **_EMP}, "nombre"),
    ({"op": "set_entries_confirmed", "numero_dossier": "001", "periode": "2026-05",
      "confirmer_heures": True}, "confirmer_primes"),
    ({"op": "add_variable_element", "code": "EV12", "montant": 1.0, "numero_dossier": "001",
      "matricule_salarie": "0042", "periode": ""}, "periode"),
])
def test_a_missing_argument_names_the_op_and_the_argument(client, kwargs, missing):
    with pytest.raises(McpError, match=missing):
        _act(**kwargs)
    for m in _WRITES:
        getattr(client, m).assert_not_called()


def test_an_argument_the_op_does_not_use_is_refused(client):
    with pytest.raises(McpError, match="does not use nombre"):
        _act(op="add_bonus", code="PR01", montant=1.0, nombre=3.0, **_EMP)
    with pytest.raises(McpError, match="does not use matricule_salarie"):
        _act(op="set_entries_confirmed", confirmer_heures=True, confirmer_primes=True, **_EMP)


@pytest.mark.parametrize("value", [{}, {"montant": 1.0, "valeur_chaine": "OUI"},
                                   {"valeur_chaine": ""}])
def test_exactly_one_value(client, value):
    with pytest.raises(McpError, match="exactly one of montant"):
        _act(op="add_variable_element", code="EV12", **value, **_EMP)


def test_bonus_labels_keep_silae_lengths(client):
    with pytest.raises(McpError, match="45"):
        _act(op="add_bonus", code="PR01", montant=1.0, intitule_bulletin="x" * 46, **_EMP)
    with pytest.raises(McpError, match="10"):
        _act(op="add_bonus", code="PR01", montant=1.0, intitule_court="x" * 11, **_EMP)


def test_a_confirmation_must_confirm_something(client):
    with pytest.raises(McpError, match="hours, the bonuses or both"):
        _act(op="set_entries_confirmed", numero_dossier="001", periode="2026-05",
             confirmer_heures=False, confirmer_primes=False)


def test_a_silae_refusal_becomes_a_named_tool_error(client):
    from oto.tools.common.errors import UpstreamHTTPError

    client.ajouter_prime.side_effect = UpstreamHTTPError(
        403, {"errors": [{"code": "403", "message": "fonction non autorisée"}]},
        service="silae")
    with pytest.raises(McpError, match="HTTP 403"):
        _act(op="add_bonus", code="PR01", montant=1.0, **_EMP)


# --- dry_run ------------------------------------------------------------------

def test_dry_run_checks_everything_and_calls_nothing(client):
    out = _act(op="add_hours", code="HS25", nombre=4.5, ajouter=True, dry_run=True, **_EMP)
    assert out["dry_run"] is True and out["would_call"] == "ajouter_heures"
    assert out["arguments"]["ajouter"] is True
    for m in _WRITES:
        getattr(client, m).assert_not_called()
    with pytest.raises(McpError):
        _act(op="add_hours", code="HS25", nombre=4.5, dry_run=True, **_EMP)


# --- our gates ----------------------------------------------------------------

def test_the_tool_is_declared_acting():
    ann = _tool().annotations
    assert ann.read_only_hint is False and ann.destructive_hint is True


def test_read_is_the_default_level_and_covers_no_entry():
    from oto_mcp.connectors import access_levels

    d = access_levels.DECLARED["silae"]
    assert d.default == "read"
    lu, tout = d.closure("read"), d.closure("full")
    for op, scopes in d.tools["silae_act"].items():
        assert not set(scopes) <= lu, op
        assert set(scopes) <= tout, op
    for tool, decl in d.tools.items():
        if tool == "silae_act":
            continue
        for scopes in (decl.values() if isinstance(decl, dict) else [decl]):
            assert set(scopes) <= lu, tool


def test_a_call_at_the_read_level_is_refused_by_the_gate(monkeypatch):
    """Not only the declaration: the call itself, under `read` (the default, nothing
    set), is refused `access_level_denied` by the gate; under `full` it passes."""
    from oto_mcp import access, call_axes
    from oto_mcp.connectors import access_level_gate as gate
    from oto_mcp.connectors import access_levels as al

    monkeypatch.setattr(call_axes, "current_user_sub_from_token", lambda: "sub-x")
    monkeypatch.setattr(access, "current_org", lambda sub: 11)
    monkeypatch.setattr(access, "current_group", lambda sub: None)
    reglage: dict = {}
    monkeypatch.setattr(al, "settings", lambda org, group: reglage)

    async def schema():
        return None

    args = dict(op="add_bonus", code="PR01", montant=300.0, **_EMP)
    with pytest.raises(McpError) as e:
        asyncio.run(gate.require_covered("silae_act", args, schema))
    data = e.value.error.data
    assert data["code"] == "access_level_denied"
    assert (data["level"], data["tool"], data["op"]) == ("read", "silae_act", "add_bonus")
    reglage["silae"] = {"org": "full"}
    asyncio.run(gate.require_covered("silae_act", args, schema))


def test_payroll_values_leave_masked_in_the_log():
    """`tool_calls` is read by the supervision surfaces: the matricule, the amount, the
    value, the hours, the entry's code and a bonus's labels never reach it in clear."""
    from oto_mcp.calllog import truncated_args

    secrets = {"matricule_salarie": "0042-SECRET", "montant": 987654.25,
               "valeur_chaine": "VAL-SECRET", "nombre": 31.75,
               "intitule_bulletin": "Prime SECRET", "intitule_court": "PSECRET",
               "code": "CODE-SECRET"}
    for tool, args in (("silae_act", {"op": "add_bonus", **secrets}),
                       ("oto_call", {"name": "silae_act",
                                     "arguments": {"op": "add_bonus", **secrets}})):
        col = repr(truncated_args(args, tool=tool))
        for valeur in ("0042-SECRET", "987654.25", "VAL-SECRET", "31.75", "Prime SECRET",
                       "PSECRET", "CODE-SECRET"):
            assert valeur not in col, (tool, valeur)


@pytest.mark.parametrize("tool", ["silae_employee", "silae_payslip"])
def test_a_read_logs_the_matricule_as_the_write_does(tool):
    """Same employee, same fingerprint: a read and a write still correlate."""
    from oto_mcp.calllog import truncated_args

    ecrit = truncated_args({"matricule_salarie": "0042-SECRET"}, tool="silae_act")
    lu = truncated_args({"matricule_salarie": "0042-SECRET"}, tool=tool)
    assert lu == ecrit and "0042" not in repr(lu)


def test_the_internal_matricule_of_a_read_leaves_masked():
    from oto_mcp.calllog import truncated_args

    assert "0042" not in repr(truncated_args(
        {"op": "from_internal_id", "matricule_interne": "0042-SECRET"}, tool="silae_employee"))


# --- a person's interactive session only (replacing hours, confirming a month) -----

_REPLACE = dict(op="add_hours", code="HS25", nombre=4.5, ajouter=False, **_EMP)
_CONFIRM = dict(op="set_entries_confirmed", numero_dossier="001", periode="2026-05",
                confirmer_heures=True, confirmer_primes=True)


@pytest.fixture(params=["delegation", "job", "api_key", "rest_api_key", "relayed"])
def hors_session(request, monkeypatch):
    """Each way a call is not a person in their interactive session: a hosted agent's
    delegation token, the job a token carries, a person's API key (MCP and REST), and a
    call relayed by a recipe, a function, a cascade or the in-app agent."""
    from oto_mcp import session_humaine, verrou_org
    from oto_mcp.auth import hooks

    cas = request.param
    if cas == "delegation":
        monkeypatch.setattr(hooks, "current_token_axes", lambda: {"token_kind": "delegation"})
    elif cas == "job":
        monkeypatch.setattr(verrou_org, "travail_de_la_requete", lambda: object())
    elif cas == "api_key":
        monkeypatch.setattr(hooks, "current_token_axes", lambda: {"token_kind": "user"})
    elif cas == "rest_api_key":
        jeton = hooks.poser_porteur_rest({"token_kind": "user"})
        request.addfinalizer(lambda: hooks.retirer_porteur_rest(jeton))
    else:
        cm = session_humaine.relaye(False)
        cm.__enter__()
        request.addfinalizer(lambda: cm.__exit__(None, None, None))
    return cas


@pytest.mark.parametrize("call,method", [(_REPLACE, "ajouter_heures"),
                                         (_CONFIRM, "confirmer_saisies")])
def test_replacing_hours_and_confirming_refused_outside_a_person_session(
        client, hors_session, call, method):
    with pytest.raises(McpError) as e:
        _act(**call)
    assert e.value.error.data["code"] == "silae_human_session_only"
    getattr(client, method).assert_not_called()


@pytest.mark.parametrize("call", [_REPLACE, _CONFIRM])
def test_their_dry_run_stays_open_to_every_caller(client, hors_session, call):
    out = _act(**call, dry_run=True)
    assert out["dry_run"] is True
    for m in _WRITES:
        getattr(client, m).assert_not_called()


def test_the_other_entries_still_go_from_an_agent(client, hors_session):
    _act(op="add_hours", code="HS25", nombre=1.0, ajouter=True, **_EMP)
    _act(op="add_bonus", code="PR01", montant=1.0, **_EMP)
    _act(op="add_variable_element", code="EV12", montant=1.0, **_EMP)
    client.ajouter_heures.assert_called_once()
    client.ajouter_prime.assert_called_once()
    client.ajouter_element_variable.assert_called_once()


def test_a_person_in_session_replaces_and_confirms(client):
    _act(**_REPLACE)
    _act(**_CONFIRM)
    client.ajouter_heures.assert_called_once()
    client.confirmer_saisies.assert_called_once()


@pytest.mark.parametrize("direct", [False, True])
def test_executer_cible_marks_a_relayed_call(monkeypatch, direct):
    """The real `meta.executer_cible` (what recipes, functions, cascades and the in-app
    agent call through, and `oto_call` with `direct=True`): its target sees whether the
    call is relayed."""
    from types import SimpleNamespace

    from oto_mcp import access, call_axes, outils_du_travail, run_org, session_humaine
    from oto_mcp.connectors import access_level_gate, activation_gate
    from oto_mcp.connectors import health as connector_health
    from oto_mcp.tools import meta

    vu = {}

    class _Cible:
        name = "silae_act"
        parameters: dict = {}

        async def run(self, args):
            vu["hors"] = session_humaine.hors_session()
            return SimpleNamespace(content=[], structured_content={"ok": True})

    async def rien(*a, **k):
        return None

    async def aucun(*a, **k):
        return []
    monkeypatch.setattr(call_axes, "axes_for_call", lambda name: [])
    monkeypatch.setattr(run_org, "pin_for_call", aucun)
    monkeypatch.setattr(outils_du_travail, "exiger", rien)
    monkeypatch.setattr(activation_gate, "require_active", rien)
    monkeypatch.setattr(access_level_gate, "require_covered", rien)
    monkeypatch.setattr(meta.budget, "ouvrir_appel", lambda *a, **k: None)
    monkeypatch.setattr(access, "current_org", lambda sub: 1)
    monkeypatch.setattr(access, "regler_appel", lambda *a, **k: None)
    monkeypatch.setattr(access, "regler_echec", lambda *a, **k: None)
    monkeypatch.setattr(meta, "_trace_target_call", rien)
    monkeypatch.setattr(connector_health, "suivre_appel", rien)
    monkeypatch.setattr(meta.redaction, "redact_result", lambda service, result: result)
    try:
        asyncio.run(meta.executer_cible(_Cible(), "sub", "silae_act", "silae_act",
                                        {"op": "add_hours"}, direct=direct))
    except Exception:  # noqa: SILENT — only what the target saw matters here
        pass
    assert "hors" in vu
    assert (vu["hors"] is None) is direct
    assert session_humaine.hors_session() is None
