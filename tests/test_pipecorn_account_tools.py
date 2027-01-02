"""Les recherches, listes et personas du compte Pipecorn (`tools/pipecorn_account.py`).

Ce fichier verrouille :
- les lectures sur `pipecorn` (`searches`, `lists`, `personas`, `persona`), les écritures sur
  `pipecorn_act` (ACTE), `create_search` compris : elle crée une recherche sur le compte et tire sur
  le quota d'extraction du plan ;
- la clé PROPRE de l'appelant, toujours : sur la clé partagée, CHAQUE op (lectures comprises) est
  refusée AVANT que le client soit construit — aucun envoi —, même si l'instance ouvre d'autres ops ;
  une clé posée au niveau de l'org est acceptée ;
- aucun crédit : `quantity` 0 et `provider_credits` 0 tracés à chaque appel ;
- `create_search` : webhook généré sur l'hôte de l'instance, limite 25 par défaut, 500 au plus
  (refus avant tout envoi au-delà), relevé par
  `people_result`, dont chaque piste porte son `lead_id` (ce que `update_lead_status` attend).

Porte `exige_pin_oto_core` : les méthodes viennent de la bibliothèque des connecteurs. Valeurs factices.
"""
import asyncio
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from oto_mcp.mcp_errors import McpError

pytestmark = pytest.mark.exige_pin_oto_core

SEARCH = "9d8c7b6a-5f4e-4d3c-8b2a-1f0e9d8c7b6a"
LEAD = "0b9c7d2e-3f4a-4b5c-8d6e-7f8a9b0c1d2e"
PERSONA = "8e1dcba0-f0bb-4071-99fc-f18ba6559ccc"


@pytest.fixture()
def key(monkeypatch):
    state = {"mode": "org"}

    def resolve(provider, account=None, check_usage=True):
        assert provider == "pipecorn"
        state["check_usage"] = check_usage
        return SimpleNamespace(key="pc_test_fake", is_platform=state["mode"] == "platform",
                               mode=state["mode"], entity_id="7")
    monkeypatch.setattr("oto_mcp.access.resolve_credential", resolve)
    monkeypatch.setattr("oto_mcp.access.current_org", lambda sub: None)
    monkeypatch.setattr("oto_mcp.auth.hooks.current_user_sub_from_token", lambda: "sub")
    return state


@pytest.fixture(autouse=True)
def ouvert(monkeypatch):
    # Even an instance that opens every search op on the shared key serves none of these.
    ops = {("pipecorn", "people"), ("pipecorn", "companies")}
    monkeypatch.setattr("oto_mcp.tools.pipecorn_shared.platform_ops", lambda: frozenset(ops))
    return ops


@pytest.fixture()
def trace(monkeypatch):
    noted = {}
    monkeypatch.setattr("oto_mcp.session_org.note_call_trace", lambda **values: noted.update(values))
    return noted


@pytest.fixture()
def classe(monkeypatch):
    """The client CLASS, patched: never constructed means nothing was sent."""
    monkeypatch.setattr("oto_mcp.pipecorn_receiver.url_de_reception",
                        lambda: "https://mcp.example/api/receivers/pipecorn/accounts/" + "a" * 43)
    with patch("oto.tools.pipecorn.PipecornClient") as cls:
        yield cls


@pytest.fixture()
def client(classe):
    c = classe.return_value
    c.list_searches.return_value = {"searches": [{"id": SEARCH, "name": "x", "leads_count": 3}],
                                    "pagination": {"page": 1, "per_page": 100, "total_count": 1,
                                                   "has_more": False}}
    c.list_lists.return_value = {"lists": [], "pagination": {"has_more": False}}
    c.list_personas.return_value = {"personas": [{"uuid": PERSONA, "name": "VP"}]}
    c.get_persona.return_value = {"uuid": PERSONA, "name": "VP"}
    c.advanced_search.return_value = {"message": {"id": SEARCH, "expected_profiles_count": 40}}
    c.update_search_lead_status.return_value = {"search_id": SEARCH, "updated": 1}
    c.delete_search.return_value = {"message": "Search deleted successfully"}
    c.create_list.return_value = {"id": SEARCH, "status": "NOT_STARTED"}
    c.update_list.return_value = {"id": SEARCH, "status": "ONGOING"}
    c.create_persona.return_value = {"uuid": PERSONA}
    c.update_persona.return_value = {"uuid": PERSONA}
    c.delete_persona.return_value = {"message": "Persona deleted successfully"}
    c.get_search.return_value = {
        "search": {"status": "finished", "results_ready": True},
        "leads": [{"lead": {"id": LEAD, "first_name": "Jane", "email": "j@acme.example"},
                   "company": {"name": "Acme"}}]}
    yield c


def _tools():
    from fastmcp import FastMCP
    from oto_mcp.tools import pipecorn

    m = FastMCP("t")
    pipecorn.register(m)
    return {t.name: t for t in asyncio.run(m._list_tools())}


def _read(**kw):
    return _tools()["pipecorn"].fn(**kw)


def _act(**kw):
    return _tools()["pipecorn_act"].fn(**kw)


def test_les_ops_et_les_annotations():
    tools = _tools()
    reads = set(tools["pipecorn"].parameters["properties"]["op"]["enum"])
    assert {"searches", "lists", "personas", "persona"} <= reads
    assert "advanced_search" not in reads and "create_search" not in reads
    assert set(tools["pipecorn_act"].parameters["properties"]["op"]["enum"]) == {
        "create_search", "update_lead_status", "delete_search", "create_list", "update_list", "create_persona",
        "update_persona", "delete_persona"}
    assert tools["pipecorn_act"].annotations.destructive_hint is True


@pytest.mark.parametrize("op, kw, method", [
    ("searches", {"enriched": False, "per_page": 50}, "list_searches"),
    ("lists", {"cursor": "abc"}, "list_lists"),
    ("personas", {}, "list_personas"),
    ("persona", {"persona_id": PERSONA}, "get_persona"),
])
def test_les_lectures(key, trace, client, op, kw, method):
    out = _read(op=op, **kw)
    assert out == getattr(client, method).return_value
    assert trace == {"quantity": 0, "provider_credits": 0}
    assert key["check_usage"] is False


def test_advanced_search_sur_la_base_avec_une_limite_bornee(key, trace, client):
    out = _act(op="create_search", persona_id=PERSONA, included_locations=["country:fr"],
                firstname="Jane")
    assert out["search_id"] == SEARCH and out["expected_count"] == 40 and out["pipecorn_credits"] == 0
    kw = client.advanced_search.call_args.kwargs
    assert kw["limit"] == 25 and kw["persona_id"] == PERSONA and kw["first_name"] == "Jane"
    assert kw["webhook_url"].startswith("https://mcp.example/api/receivers/pipecorn/")
    assert trace == {"quantity": 0, "provider_credits": 0}


def test_people_result_rend_le_lead_id(key, trace, client):
    out = _read(op="people_result", search_id=SEARCH)
    assert out["people"] == [{"lead_id": LEAD, "full_name": "Jane", "company": "Acme"}]
    assert "email" not in str(out)


@pytest.mark.parametrize("op, kw, method", [
    ("update_lead_status", {"search_id": SEARCH, "lead_ids": [LEAD], "status": "disqualified",
                            "reason": "Not ICP"}, "update_search_lead_status"),
    ("delete_search", {"search_id": SEARCH}, "delete_search"),
    ("create_list", {"name": "T", "companies": [{"name": "Acme"}]}, "create_list"),
    ("update_list", {"list_id": SEARCH, "companies": [{"name": "Acme"}]}, "update_list"),
    ("create_persona", {"name": "VP", "job_titles": ["VP Sales"]}, "create_persona"),
    ("update_persona", {"persona_id": PERSONA, "excluded_job_titles": []}, "update_persona"),
    ("delete_persona", {"persona_id": PERSONA}, "delete_persona"),
])
def test_les_ecritures(key, trace, client, op, kw, method):
    out = _act(op=op, **kw)
    assert getattr(client, method).called
    assert trace == {"quantity": 0, "provider_credits": 0}
    if op in ("create_list", "update_list"):
        assert "companies_result" in out["next_step"]


def test_update_persona_envoie_une_liste_vide(key, trace, client):
    _act(op="update_persona", persona_id=PERSONA, excluded_job_titles=[])
    args, kw = client.update_persona.call_args
    assert args == (PERSONA,) and kw["excluded_job_titles"] == [] and kw["name"] is None


@pytest.mark.parametrize("limit", [0, 501, 2500, True])
def test_advanced_search_au_dela_du_plafond_est_refusee_avant_tout_envoi(key, classe, limit):
    with pytest.raises(McpError, match="1 to 500 people"):
        _act(op="create_search", keyword="saas", max_people=limit)
    assert not classe.called


def test_advanced_search_sans_filtre_est_refusee_avant_tout_envoi(key, classe):
    with pytest.raises(McpError, match="one filter at least"):
        _act(op="create_search", max_people=10)
    assert not classe.called


#: Every new op, with COMPLETE valid arguments: the refusal seen is the key's, not a missing argument's.
TOUTES = [
    (_read, "searches", {}),
    (_read, "lists", {}),
    (_read, "personas", {}),
    (_read, "persona", {"persona_id": PERSONA}),
    (_act, "create_search", {"keyword": "saas", "max_people": 10}),
    (_act, "update_lead_status", {"search_id": SEARCH, "lead_ids": [LEAD], "status": "qualified"}),
    (_act, "delete_search", {"search_id": SEARCH}),
    (_act, "create_list", {"name": "T", "companies": [{"name": "Acme"}]}),
    (_act, "update_list", {"list_id": SEARCH, "companies": [{"name": "Acme"}]}),
    (_act, "create_persona", {"name": "VP", "job_titles": ["VP Sales"]}),
    (_act, "update_persona", {"persona_id": PERSONA, "name": "VP"}),
    (_act, "delete_persona", {"persona_id": PERSONA}),
]


@pytest.mark.parametrize("tool, op, kw", TOUTES, ids=[t[1] for t in TOUTES])
def test_la_cle_partagee_est_refusee_avant_tout_envoi(key, classe, client, trace, tool, op, kw):
    key["mode"] = "platform"
    with pytest.raises(McpError, match="your own Pipecorn key"):
        tool(op=op, **kw)
    assert not classe.called, "the client was built: something could have been sent"
    assert not client.method_calls
    assert trace == {}


@pytest.mark.parametrize("tool, op, kw", TOUTES, ids=[t[1] for t in TOUTES])
def test_une_cle_posee_au_niveau_de_l_org_est_acceptee(key, classe, client, trace, tool, op, kw):
    from oto_mcp.waterfall.ordre import _OWN_KEY

    key["mode"] = "org"
    assert "org" in _OWN_KEY
    tool(op=op, **kw)
    classe.assert_called_once_with(api_key="pc_test_fake")
    assert client.method_calls
    assert trace == {"quantity": 0, "provider_credits": 0}


def test_un_argument_etranger_est_refuse_avant_tout(key, client):
    with pytest.raises(McpError, match="does not take"):
        _act(op="delete_search", search_id=SEARCH, persona_id=PERSONA)
    with pytest.raises(McpError, match="needs `lead_ids`"):
        _act(op="update_lead_status", search_id=SEARCH, status="qualified")
    assert not client.method_calls


def test_un_refus_du_client_est_traduit(key, client):
    client.create_list.side_effect = ValueError("`companies` must be a non-empty list.")
    with pytest.raises(McpError, match="Nothing was done"):
        _act(op="create_list", name="T", companies=[{"name": "x"}])
