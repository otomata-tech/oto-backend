"""Les recherches de personnes de `pipecorn` (`tools/pipecorn_searches.py`), dans la base de Pipecorn.

Ce fichier verrouille ce qui est propre à ces ops :
- trois ops de l'outil `pipecorn` (le connecteur ne sert que sa paire) : `people` crée,
  `people_result` relève, `people_preview` répond ;
- aucun crédit : chaque appel trace `provider_credits` 0 et `quantity` 0, quel que soit le nombre de
  lignes rendues (le relevé agrégé somme `quantity` par outil, sans l'op) ; sur la clé de plateforme,
  une recherche trace une `units`, un aperçu et une relève zéro ;
- la clé partagée ne sert ces recherches que si l'instance les ouvre (`platform.ops`), refus AVANT
  tout envoi sinon ; ouverte, une recherche et un aperçu se résolvent AVEC les contrôles d'usage (équité
  par org, quota, blocages de dépense), une relève sans ; une recherche y extrait au plus
  `SHARED_LIMIT_MAX` personnes ;
- une piste n'est jamais servie avec un email ni un téléphone, vue resserrée ou entière ;
- une société inconnue (200 sans recherche) est un non-trouvé, pas un refus ; un statut d'erreur de
  Pipecorn à la relève est un refus nommé.

Porte `exige_pin_oto_core` : les méthodes de recherche viennent de la bibliothèque des connecteurs.
Toutes les valeurs sont factices.
"""
import asyncio
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from oto_mcp.mcp_errors import McpError

pytestmark = pytest.mark.exige_pin_oto_core

PAGE = "https://www.linkedin.com/company/acme/"
SEARCH = "9d8c7b6a-5f4e-4d3c-8b2a-1f0e9d8c7b6a"
LEAD = {"lead": {"first_name": "Jane", "last_name": "Doe", "title": "Head of Sales",
                 "linkedin_url": "https://www.linkedin.com/in/jane-doe/", "location": "Paris",
                 "email": "jane@acme.example", "email_status": "valid", "phone": ["+33600000000"],
                 "positions": [{"title": "Head of Sales", "work_email": "j@acme.example"}]},
        "company": {"name": "Acme", "website": "acme.com", "linkedin_url": PAGE}}
LISTE = "7b2e4f6a-1c3d-4e5f-8a9b-0c1d2e3f4a5b"
LISTE_FINIE = {"id": LISTE, "status": "FINISHED", "companies_not_found": ["tailspin"],
               "companies": [{"company_name": "Acme", "company_website": "https://acme.example",
                              "linkedin_url": "https://www.linkedin.com/company/acme/",
                              "employee_count": 248, "industry": "Software",
                              "phone": "+33100000000"}]}
FINIE = {"search": {"uuid": SEARCH, "status": "finished", "results_ready": True},
         "leads": [LEAD], "pagination": {"page": 1, "per_page": 100, "total_count": 1, "has_more": False}}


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
    ops = set()
    monkeypatch.setattr("oto_mcp.tools.pipecorn_shared.platform_ops", lambda: frozenset(ops))
    return ops


@pytest.fixture()
def trace(monkeypatch):
    noted = {}
    monkeypatch.setattr("oto_mcp.session_org.note_call_trace", lambda **values: noted.update(values))
    return noted


@pytest.fixture()
def client():
    with patch("oto.tools.pipecorn.PipecornClient") as cls:
        cls.return_value.search_people_at_company.return_value = {
            "message": {"id": SEARCH, "search_name": "People at acme", "expected_profiles_count": 12},
            "status_url": f"https://app.pipecorn.example/api/v2/searches/{SEARCH}"}
        cls.return_value.get_search.return_value = FINIE
        cls.return_value.preview_people.return_value = {
            "total_count": 1234, "preview": [{"full_name": "Ada Lovelace", "current_title": "VP Sales"}]}
        cls.return_value.search_companies.return_value = {
            "message": "Account search started successfully.", "id": LISTE, "total": 342,
            "preview": [{"company_name": "Acme", "domain": "acme.example", "employee_count": 248}]}
        cls.return_value.get_list.return_value = LISTE_FINIE
        cls.return_value.preview_companies.return_value = {
            "total_count": 342, "preview": [{"company_name": "Acme", "employee_range": "201-500"}]}
        yield cls


def _tools():
    from fastmcp import FastMCP
    from oto_mcp.tools import pipecorn

    m = FastMCP("t")
    pipecorn.register(m)
    return {t.name: t for t in asyncio.run(m._list_tools())}


def _pipecorn(**kwargs):
    kwargs["op"] = {"search": "people", "result": "people_result",
                    "preview": "people_preview"}[kwargs.get("op", "search")]
    return _tools()["pipecorn"].fn(**kwargs)


def _fn():
    return _pipecorn


def test_trois_ops_de_l_outil_pipecorn_en_lecture():
    tools = _tools()
    assert set(tools) == {"pipecorn", "pipecorn_act"} and tools["pipecorn"].annotations.read_only_hint is True
    ops = set(tools["pipecorn"].parameters["properties"]["op"]["enum"])
    assert {"people", "people_result", "people_preview"} <= ops


def test_une_recherche_cree_et_rend_son_id(key, trace, client):
    out = _fn()(company_linkedin_url=PAGE, job_titles=["head of sales"], limit=10)
    assert out["found"] is True and out["search_id"] == SEARCH and out["expected_count"] == 12
    assert out["pipecorn_credits"] == 0
    kwargs = client.return_value.search_people_at_company.call_args.kwargs
    assert kwargs["company_linkedin_url"] == PAGE and kwargs["job_titles"] == ["head of sales"]
    assert kwargs["limit"] == 10 and kwargs["name"] == "People at acme"
    assert trace == {"quantity": 0, "provider_credits": 0}


def test_une_recherche_sans_limite_prend_le_defaut(key, trace, client):
    from oto_mcp.tools.pipecorn_searches import DEFAULT_LIMIT
    _fn()(company_linkedin_url=PAGE, seniority_levels=["300"])
    assert client.return_value.search_people_at_company.call_args.kwargs["limit"] == DEFAULT_LIMIT


def test_une_societe_inconnue_est_un_non_trouve(key, trace, client):
    client.return_value.search_people_at_company.return_value = {"data": None,
                                                                 "message": "No company found"}
    out = _fn()(company_linkedin_url=PAGE, job_titles=["cfo"])
    assert out["found"] is False and out["search_id"] is None and "No company" in out["message"]


def test_une_recherche_sans_societe_est_refusee_avant_toute_cle(key, trace, client):
    with pytest.raises(McpError, match="needs the company"):
        _fn()(job_titles=["cfo"])
    assert "check_usage" not in key
    client.return_value.search_people_at_company.assert_not_called()


def test_un_argument_d_une_autre_op_est_refuse(key, trace, client):
    with pytest.raises(McpError, match="does not take `search_id`"):
        _fn()(company_linkedin_url=PAGE, job_titles=["cfo"], search_id=SEARCH)


def test_la_releve_sert_les_personnes_sans_aucun_contact(key, trace, client):
    out = _fn()(op="result", search_id=SEARCH)
    assert out["done"] is True and out["count"] == 1
    assert out["people"] == [{"full_name": "Jane Doe", "title": "Head of Sales",
                               "linkedin_url": "https://www.linkedin.com/in/jane-doe/",
                               "location": "Paris", "company": "Acme", "company_website": "acme.com",
                               "company_linkedin_url": PAGE}]
    assert trace == {"quantity": 0, "provider_credits": 0}
    entiere = _fn()(op="result", search_id=SEARCH, full=True)["people"][0]
    assert "email" not in entiere["lead"] and "phone" not in entiere["lead"]
    assert "email_status" not in entiere["lead"]
    assert entiere["lead"]["positions"] == [{"title": "Head of Sales"}]


def test_une_releve_en_cours_n_est_pas_finie(key, trace, client):
    client.return_value.get_search.return_value = {"search": {"status": "ongoing",
                                                              "results_ready": False}}
    out = _fn()(op="result", search_id=SEARCH)
    assert out["done"] is False and out["status"] == "ongoing"
    assert trace == {"quantity": 0, "provider_credits": 0}


def test_un_statut_d_erreur_est_un_refus_nomme(key, trace, client):
    client.return_value.get_search.return_value = {"search": {"status": "rate_limited",
                                                              "results_ready": False}}
    with pytest.raises(McpError, match="pipecorn_search_failed"):
        _fn()(op="result", search_id=SEARCH)


def test_l_apercu_rend_le_compte_et_25_personnes(key, trace, client):
    out = _fn()(op="preview", job_titles=["vp sales"], included_locations=["country:fr"])
    assert out["total_count"] == 1234 and out["count"] == 1
    assert trace == {"quantity": 0, "provider_credits": 0}


# --- la clé partagée ---------------------------------------------------------------------------

@pytest.mark.parametrize("op, args", [
    ("search", {"company_linkedin_url": PAGE, "job_titles": ["cfo"]}),
    ("result", {"search_id": SEARCH}), ("preview", {"keyword": "saas"})])
@pytest.mark.parametrize("mode", ["platform", "tenant"])
def test_fermee_par_defaut_sur_la_cle_partagee(key, trace, client, op, args, mode):
    key["mode"] = mode
    with pytest.raises(McpError, match="needs your own Pipecorn key"):
        _fn()(op=op, **args)
    for method in ("search_people_at_company", "get_search", "preview_people"):
        getattr(client.return_value, method).assert_not_called()
    assert trace == {}


@pytest.mark.parametrize("op, args, check_usage, units", [
    ("search", {"company_linkedin_url": PAGE, "job_titles": ["cfo"]}, True, 1),
    ("result", {"search_id": SEARCH}, False, 0),
    ("preview", {"keyword": "saas"}, True, 0)])
def test_ouverte_par_l_instance_elle_passe_sous_les_controles_d_usage(key, trace, client, ouvert,
                                                                      op, args, check_usage, units):
    ouvert.add(("pipecorn", "people"))
    key["mode"] = "platform"
    _fn()(op=op, **args)
    assert key["check_usage"] is check_usage
    assert trace == {"quantity": 0, "provider_credits": 0, "units": units}


def test_ouvrir_la_societe_n_ouvre_pas_les_personnes(key, trace, client, ouvert):
    ouvert.add(("pipecorn", "company"))
    key["mode"] = "platform"
    with pytest.raises(McpError, match="does not open these searches"):
        _fn()(company_linkedin_url=PAGE, job_titles=["cfo"])


def test_sur_la_cle_partagee_une_recherche_est_bornee(key, trace, client, ouvert):
    from oto_mcp.tools.pipecorn_searches import SHARED_LIMIT_MAX
    ouvert.add(("pipecorn", "people"))
    key["mode"] = "platform"
    with pytest.raises(McpError, match=f"at most {SHARED_LIMIT_MAX} people"):
        _fn()(company_linkedin_url=PAGE, job_titles=["cfo"], limit=SHARED_LIMIT_MAX + 1)
    client.return_value.search_people_at_company.assert_not_called()
    key["mode"] = "org"
    _fn()(company_linkedin_url=PAGE, job_titles=["cfo"], limit=SHARED_LIMIT_MAX + 1)
    assert client.return_value.search_people_at_company.call_args.kwargs["limit"] == SHARED_LIMIT_MAX + 1


def test_une_reponse_sans_id_qui_n_est_pas_une_societe_inconnue_est_un_refus_nomme(key, trace, client):
    """Une recherche mise en file (202 sur un plan Scale) ou toute réponse sans id n'est jamais lue
    comme « aucune société » : refus nommé, avec la réponse de Pipecorn."""
    client.return_value.search_people_at_company.return_value = {"status": "queued"}
    with pytest.raises(McpError, match="pipecorn_search_not_created"):
        _fn()(company_linkedin_url=PAGE, job_titles=["cfo"])


def test_l_epingle_d_oto_core_porte_les_trois_methodes():
    """Les appels du client vivent dans `tools/pipecorn_searches.py`, que la sonde version-skew ne lit
    pas (pas de `_client()`) : la vraie classe, pas un mock, doit les porter — sinon une épingle
    d'oto-core en retard passerait ce fichier au vert et lèverait en production."""
    import inspect
    from oto.tools.pipecorn import PipecornClient
    for method, params in (("search_people_at_company", {"name", "company_linkedin_url", "limit"}),
                           ("get_search", {"search_id", "page", "per_page"}),
                           ("preview_people", {"included_companies", "keyword", "job_titles"})):
        assert callable(getattr(PipecornClient, method, None)), method
        assert params <= set(inspect.signature(getattr(PipecornClient, method)).parameters), method



# --- les recherches de sociétés ----------------------------------------------------------------

def _societes(**kwargs):
    kwargs["op"] = {"search": "companies", "result": "companies_result",
                    "preview": "companies_preview"}[kwargs.get("op", "search")]
    return _tools()["pipecorn"].fn(**kwargs)


def test_une_recherche_de_societes_part_avec_une_adresse_de_reception_a_nous(key, trace, client,
                                                                              monkeypatch):
    """Pipecorn EXIGE une `webhook_url` : l'adresse est générée sur l'hôte de l'instance, jamais
    fournie par l'appelant ; l'import se relit par son `list_id`."""
    monkeypatch.setenv("OTO_MCP_PUBLIC_URL", "https://mcp.acme.test")
    out = _societes(keyword="saas", company_size=["51-200"], naf_codes=["62.01Z"])
    assert out["found"] is True and out["list_id"] == LISTE and out["total"] == 342
    assert out["pipecorn_credits"] == 0
    kwargs = client.return_value.search_companies.call_args.kwargs
    assert kwargs["webhook_url"].startswith("https://mcp.acme.test/api/receivers/pipecorn/accounts/")
    assert kwargs["limit"] == 100 and kwargs["naf_codes"] == ["62.01Z"]
    assert trace == {"quantity": 0, "provider_credits": 0}


def test_la_releve_rend_les_societes_sans_aucun_contact(key, trace, client):
    out = _societes(op="result", list_id=LISTE)
    assert out["done"] is True and out["count"] == 1 and out["not_found"] == ["tailspin"]
    assert out["companies"] == [{"name": "Acme", "website": "https://acme.example",
                                 "linkedin_url": "https://www.linkedin.com/company/acme/",
                                 "industry": "Software", "employees": 248}]
    assert "phone" not in _societes(op="result", list_id=LISTE, full=True)["companies"][0]
    assert trace == {"quantity": 0, "provider_credits": 0}


@pytest.mark.parametrize("status, done", [("ONGOING", False), ("SCHEDULED", False)])
def test_un_import_en_cours_n_est_pas_fini(key, trace, client, status, done):
    client.return_value.get_list.return_value = {"id": LISTE, "status": status}
    assert _societes(op="result", list_id=LISTE)["done"] is done


def test_un_import_echoue_est_un_refus_nomme(key, trace, client):
    client.return_value.get_list.return_value = {"id": LISTE, "status": "LIMIT_REACHED"}
    with pytest.raises(McpError, match="pipecorn_import_failed"):
        _societes(op="result", list_id=LISTE)


def test_l_apercu_de_societes_rend_le_compte(key, trace, client):
    out = _societes(op="preview", included_locations=["country:fr"])
    assert out["total_count"] == 342 and out["companies"] == [{"name": "Acme",
                                                               "employees_band": "201-500"}]
    assert trace == {"quantity": 0, "provider_credits": 0}


def test_la_releve_sans_list_id_est_refusee_avant_toute_cle(key, trace, client):
    with pytest.raises(McpError, match="needs the `list_id`"):
        _societes(op="result")
    assert "check_usage" not in key


@pytest.mark.parametrize("op, args, check_usage, units", [
    ("search", {"keyword": "saas"}, True, 1), ("result", {"list_id": LISTE}, False, 0),
    ("preview", {"keyword": "saas"}, True, 0)])
def test_societes_ouvertes_par_l_instance_sous_les_controles_d_usage(key, trace, client, ouvert,
                                                                      monkeypatch, op, args,
                                                                      check_usage, units):
    monkeypatch.setenv("OTO_MCP_PUBLIC_URL", "https://mcp.acme.test")
    ouvert.add(("pipecorn", "companies"))
    key["mode"] = "platform"
    _societes(op=op, **args)
    assert key["check_usage"] is check_usage
    assert trace == {"quantity": 0, "provider_credits": 0, "units": units}


def test_ouvrir_les_personnes_n_ouvre_pas_les_societes(key, trace, client, ouvert):
    ouvert.add(("pipecorn", "people"))
    key["mode"] = "platform"
    with pytest.raises(McpError, match="does not open these searches"):
        _societes(keyword="saas")
    client.return_value.search_companies.assert_not_called()


def test_sur_la_cle_partagee_un_import_est_borne(key, trace, client, ouvert, monkeypatch):
    from oto_mcp.tools.pipecorn_searches import SHARED_COMPANIES_MAX
    monkeypatch.setenv("OTO_MCP_PUBLIC_URL", "https://mcp.acme.test")
    ouvert.add(("pipecorn", "companies"))
    key["mode"] = "platform"
    with pytest.raises(McpError, match=f"at most {SHARED_COMPANIES_MAX} companies"):
        _societes(keyword="saas", limit=SHARED_COMPANIES_MAX + 1)
    client.return_value.search_companies.assert_not_called()


def test_l_epingle_d_oto_core_porte_les_methodes_de_societes():
    import inspect
    from oto.tools.pipecorn import PipecornClient
    for method, params in (("search_companies", {"webhook_url", "name", "naf_codes", "limit"}),
                           ("get_list", {"list_id"}),
                           ("preview_companies", {"keyword", "company_size", "naf_codes"})):
        assert callable(getattr(PipecornClient, method, None)), method
        assert params <= set(inspect.signature(getattr(PipecornClient, method)).parameters), method


# --- le receveur ---------------------------------------------------------------------------------

@pytest.fixture
def http():
    from starlette.applications import Starlette
    from starlette.responses import Response
    from starlette.testclient import TestClient

    from oto_mcp.api import receveurs
    return TestClient(Starlette(routes=receveurs.make_routes(lambda r: Response(status_code=204))))


def test_le_receveur_accuse_reception_sans_rien_garder(http, monkeypatch):
    monkeypatch.setenv("OTO_MCP_PUBLIC_URL", "https://mcp.acme.test")
    from oto_mcp import pipecorn_receiver
    url = pipecorn_receiver.url_de_reception()
    assert url.startswith("https://mcp.acme.test/api/receivers/pipecorn/accounts/")
    assert url != pipecorn_receiver.url_de_reception()       # une adresse par import
    r = http.post(url.split("mcp.acme.test", 1)[1], json={"companies": [{"company_name": "Acme"}]})
    assert r.status_code == 200 and r.json() == {"received": True}


def test_le_receveur_refuse_un_jeton_mal_forme(http):
    r = http.post("/api/receivers/pipecorn/accounts/pas-un-jeton", json={})
    assert r.status_code == 404
