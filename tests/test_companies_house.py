"""`companies_house`, the UK register, served by the generic reader of its REAL description (`tools/decrits.py`): its
registry entry (free platform key open to every org, the key kept under `key`), the one tool and its ops, the key
sent as the whole Authorization header, the answer kept whole, the refusals named, and the
probe. The vendor is the reader tests' fake (`_decrit_d_essai.Vendeur`): no network."""
from __future__ import annotations

import asyncio

import pytest
from fastmcp import FastMCP

import _decrit_d_essai as essai
from oto_mcp import error_taxonomy, providers
from oto_mcp.connectors import descriptions
from oto_mcp.connectors import verify as connector_verify
from oto_mcp.mcp_errors import McpError
from oto_mcp.providers import companies_house
from oto_mcp.tools import decrits
from oto.connectors import engine

pytestmark = pytest.mark.exige_pin_oto_core   # the library's served description and engine

BASE = "https://api.company-information.service.gov.uk"


@pytest.fixture
def vendeur(monkeypatch):
    v = essai.Vendeur()
    monkeypatch.setattr(engine.run, "_session", v.session)
    monkeypatch.setattr(engine.transport, "_sleep", lambda s: None)
    return v


@pytest.fixture
def outil(vendeur, monkeypatch):
    monkeypatch.setattr(decrits.access, "resolve_api_key", lambda name, *a, **k: (f"key-of-{name}", False))
    mcp = FastMCP("ch")
    outils = {t.name: t for t in decrits.monter(mcp, "companies_house", descriptions.charger("companies_house"))}
    yield outils
    connector_verify._REGISTRY.pop("companies_house", None)
    connector_verify._COUVERTURE.pop("companies_house", None)


def _appel(outil, **arguments):
    return asyncio.run(outil.run(arguments)).structured_content


def test_the_entry_is_a_free_open_platform_key_kept_under_key():
    c = companies_house.CONNECTOR
    assert (c.name, c.namespaces, c.keyed, c.secret_kind, c.decrit) == (
        "companies_house", ("companies_house",), True, "api_key", True)
    assert c.auth_modes == frozenset({"platform", "byo_user", "byo_org"})
    assert (c.platform_key_open, c.default_quota) == (True, 0)
    assert [(f.name, f.secret) for f in c.secret_fields] == [("key", True)]
    assert "companies_house" in providers._DECLARATIONS


def test_the_credential_is_one_key_kept_under_key():
    d = descriptions.charger("companies_house")
    assert not descriptions.identifiant_et_mot_de_passe(d)
    assert [c["name"] for c in descriptions.champs_du_compte(d)] == ["api_key"]
    assert descriptions.champ_du_coffre(d) == descriptions.CHAMP_DE_CLE
    assert descriptions.refus_de_montage(d) == []


def test_one_read_tool_whose_ops_are_the_functions(outil):
    assert set(outil) == {"companies_house"}
    fonctions = {f["name"] for f in descriptions.charger("companies_house")["functions"]}
    schema = outil["companies_house"].parameters
    assert set(schema["properties"]["op"]["enum"]) == fonctions


def test_a_company_is_read_with_the_key_as_the_header(outil, vendeur):
    profil = {"company_number": "00445790", "company_name": "TESCO PLC", "company_status": "active",
              "sic_codes": ["47110"], "has_charges": True}
    vendeur.answers.append((200, profil))
    assert _appel(outil["companies_house"], op="get_company", company_number="00445790") == profil
    envoi = essai.envoyee(vendeur.requests[0])
    assert (envoi["method"], envoi["url"]) == ("GET", f"{BASE}/company/00445790")
    assert envoi["headers"]["authorization"] == "key-of-companies_house"


def test_the_advanced_search_keeps_its_total_and_joins_lists_by_commas(outil, vendeur):
    societe = {"company_number": "01234567", "company_name": "ACME SOFTWARE LTD"}
    vendeur.answers.append((200, {"hits": 1234, "kind": "search#advanced-search", "top_hit": societe,
                                  "items": [{**societe, "links": {"company_profile": "/company/01234567"}}]}))
    assert _appel(outil["companies_house"], op="advanced_search_companies", sic_codes=["62012", "62020"],
                  company_status=["active"], location="Manchester", size=100) == {"hits": 1234, "items": [societe]}
    envoi = essai.envoyee(vendeur.requests[0])
    assert envoi["url"] == f"{BASE}/advanced-search/companies"
    assert [list(paire) for paire in envoi["query"]] == [["company_status", "active"], ["sic_codes", "62012,62020"],
                                                         ["location", "Manchester"], ["size", "100"]]


def test_a_company_number_without_its_zeros_is_refused_before_anything_is_sent(outil, vendeur):
    with pytest.raises(Exception, match="company_number"):
        _appel(outil["companies_house"], op="get_company", company_number="445790")
    assert vendeur.requests == []


def test_a_refused_key_is_read_by_the_taxonomy(outil, vendeur):
    vendeur.answers.append((401, {"error": "Invalid Authorization"}))
    with pytest.raises(Exception) as e:
        _appel(outil["companies_house"], op="get_company", company_number="00445790")
    assert error_taxonomy.credential_rejected_in_chain(e.value)


def test_no_insolvency_is_named_not_a_failure(outil, vendeur):
    vendeur.answers.append((404, {"error": "Not Found"}))
    with pytest.raises(Exception, match="no_insolvency"):
        _appel(outil["companies_house"], op="get_insolvency", company_number="00445790")


def test_no_charge_is_an_empty_list(outil, vendeur):
    vide = {"items": [], "total_count": 0, "satisfied_count": 0, "part_satisfied_count": 0, "unfiltered_count": 0}
    vendeur.answers.append((200, vide))
    assert _appel(outil["companies_house"], op="list_charges", company_number="00445790") == vide


def test_the_probe_reads_one_search_result(outil, vendeur):
    sonde = connector_verify.probe_for("companies_house")
    vendeur.answers.append((200, {"items": [{"company_number": "00445790"}]}))
    sonde({"key": "k"}, {})
    envoi = essai.envoyee(vendeur.requests[-1])
    assert envoi["url"] == f"{BASE}/search/companies"
    assert envoi["headers"]["authorization"] == "k"
    vendeur.answers.append((401, {}))
    with pytest.raises(connector_verify.NonAutorise, match="key_refused"):
        sonde({"key": "k"}, {})


@pytest.fixture
def outil_sur_plateforme(vendeur, monkeypatch):
    """Every org that brought no key of its own: the shared platform key resolves (`(key, True)`)."""
    monkeypatch.setattr(decrits.access, "resolve_api_key", lambda name, *a, **k: ("platform-key", True))
    mcp = FastMCP("ch-plateforme")
    outils = {t.name: t for t in decrits.monter(mcp, "companies_house", descriptions.charger("companies_house"))}
    yield outils
    connector_verify._REGISTRY.pop("companies_house", None)
    connector_verify._COUVERTURE.pop("companies_house", None)


def test_on_the_platform_key_a_read_is_served(outil_sur_plateforme, vendeur):
    vendeur.answers.append((200, {"company_number": "00445790", "company_name": "TESCO PLC"}))
    assert _appel(outil_sur_plateforme["companies_house"], op="get_company",
                  company_number="00445790")["company_name"] == "TESCO PLC"
    assert essai.envoyee(vendeur.requests[0])["headers"]["authorization"] == "platform-key"


def test_on_the_platform_key_the_probe_op_is_refused_and_nothing_is_sent(outil_sur_plateforme, vendeur):
    with pytest.raises(Exception, match="shared platform key"):
        _appel(outil_sur_plateforme["companies_house"], op="check_access")
    assert vendeur.requests == []
