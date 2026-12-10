"""A person's consent (`auth: oauth2_user`) served by the generic reader (`tools/decrits.py`, 04/12/2026).

Two described connectors in `oauth2_user`: the library's real Google Drive description, with its two access levels,
on the oto 1 `drive` card (the functions the reader refuses whatever the auth set aside: three the Python engine
does not run, three sensitive ones that do not say their effect); and the connector of test (`_decrit_d_essai`) turned into a consent without
levels, on the `calendar` card. The account is chosen by the REAL resolution (`auth/google.credentials_for` over the
in-memory vault of `_coffre_google`), the token the process holds for it is the one the engine signs with, against
a fake vendor: no network, no base.
"""
from __future__ import annotations

import asyncio

import pytest
from fastmcp import FastMCP

import _decrit_d_essai as essai
from _coffre_google import installer
from oto_mcp import providers
from oto_mcp.auth import google as google_oauth
from oto_mcp.connectors import activation, descriptions
from oto_mcp.connectors import verify as connector_verify
from oto_mcp.mcp_errors import McpError
from oto_mcp.tools import decrits
from oto.connectors import descriptions as servies
from oto.connectors import engine

pytestmark = pytest.mark.exige_pin_oto_core   # the library's Google Drive description and its engine

DRIVE = google_oauth.SERVICE_SCOPES["drive"]
CALENDAR = google_oauth.SERVICE_SCOPES["calendar"]
GMAIL = google_oauth.SERVICE_SCOPES["gmail"]
LECTURE_DRIVE = "https://www.googleapis.com/auth/drive.readonly"


def _scopes(*services) -> str:
    return " ".join(google_oauth.IDENTITY_SCOPES + tuple(s for svc in services for s in svc))


def description_drive() -> dict:
    """The served Google Drive description, less the functions the reader refuses whatever the auth."""
    d = servies.load("google_drive")
    d["functions"] = [f for f in d["functions"] if not descriptions._refus_de_la_fonction(d, f)]
    assert {f["name"] for f in d["functions"]} >= {"get_file", "create_folder"}
    return d


def description_essai() -> dict:
    """The connector of test as a consent: no credential, no level, no probe of its own."""
    d = essai.description()
    d["connector"]["base_url"] = "https://www.googleapis.com/essai/v1"
    d["connector"]["auth"] = {"kind": "oauth2_user", "authorize_url": "https://accounts.google.com/o/oauth2/v2/auth",
                              "token_url": "https://oauth2.googleapis.com/token"}
    d["connector"].pop("credential")
    d["connector"]["modes"] = ["byo_user"]
    return d


@pytest.fixture
def vendeur(monkeypatch):
    v = essai.Vendeur()
    monkeypatch.setattr(engine.run, "_session", v.session)
    monkeypatch.setattr(engine.transport, "_sleep", lambda s: None)
    return v


@pytest.fixture
def coffre(monkeypatch):
    """Two Google accounts of the caller in the vault, the default one granted Drive and Calendar, the other Gmail
    only; each with the access token this process already holds for it (no refresh)."""
    env = installer(monkeypatch, org=7, sub="sub")
    env.coffre.poser("a@example.test", "rt-a", defaut=True, scopes=_scopes(DRIVE, CALENDAR), access_token="AT-a")
    env.coffre.poser("b@example.test", "rt-b", scopes=_scopes(GMAIL), access_token="AT-b")
    monkeypatch.setattr(decrits.access, "current_user_sub_or_raise", lambda: "sub")
    monkeypatch.setattr(google_oauth, "app_for", lambda sub: google_oauth.OAuthApp("cid-env", "sec", "https://x/cb"))
    monkeypatch.setattr(google_oauth, "config_dashboard", lambda sub: "https://dashboard.example.test")
    # Activation, read from the base: every card active unless a test cuts it at the org's tier.
    env.coupees = {}
    monkeypatch.setattr(activation, "cran_qui_coupe",
                        lambda connector, org_id=None, group_id=None: env.coupees.get(connector))
    return env


@pytest.fixture
def niveau(monkeypatch):
    """The access level of the call, as the org would set it."""
    valeur = {"niveau": "full"}
    monkeypatch.setattr(decrits.access_level_gate, "level_of_the_call", lambda nom: valeur["niveau"])
    return valeur


@pytest.fixture
def drive(vendeur, coffre, niveau):
    yield {t.name: t for t in decrits.monter(FastMCP("drive"), "google_drive", description_drive(), service="drive")}


@pytest.fixture
def agenda(vendeur, coffre):
    yield {t.name: t for t in decrits.monter(FastMCP("essai"), "essai", description_essai(), service="calendar")}
    connector_verify._REGISTRY.pop("essai", None)
    connector_verify._COUVERTURE.pop("essai", None)


def _appel(outil, **arguments):
    return asyncio.run(outil.run(arguments)).structured_content


def _refus(outil, **arguments) -> str:
    with pytest.raises(McpError) as refus:
        asyncio.run(outil.run(arguments))
    return refus.value.error.message


def _jeton(vendeur, i=0) -> str:
    return essai.envoyee(vendeur.requests[i])["headers"]["authorization"]


# --- the registry entry -------------------------------------------------------------------------------------------


def test_decrit_inscribes_a_consent_as_a_service_of_the_google_account(monkeypatch):
    """No field, no key help: the entry borrows the Google account as every Google service does, and names the card
    whose consent it takes."""
    from oto_mcp.providers._model import _decrit
    monkeypatch.setattr(descriptions, "charger", lambda nom: description_drive())
    c = _decrit("google_drive", help="h", href="https://drive.example.test", google_service="drive")
    assert (c.decrit, c.google_service, c.credential_of, c.secret_kind, c.credential_fields, c.modules) == (
        True, "drive", "google", "oauth", (), ())
    assert (c.cardinality, c.account_axis_static, c.publisher, c.label) == ("multi", True, "Google", "Google Drive")
    assert not c.org_shareable and providers.credential_provider("drive") == "google"
    with pytest.raises(ValueError, match="names the Google service card"):
        _decrit("google_drive", help="h", href="https://drive.example.test")
    with pytest.raises(ValueError, match="no `key_help`"):
        _decrit("google_drive", help="h", href="https://drive.example.test", key_help="k", google_service="drive")


def test_a_consent_holds_no_setting(monkeypatch):
    """A consent has no record in the vault to hold a setting: a description that declares one is refused at mount
    (so at import), and `settings_help` is refused at import."""
    from oto_mcp.providers._model import _decrit
    d = description_essai()
    d["connector"]["settings"] = [{"name": "region", "label": "Region", "type": "choice", "choices": ["eu"]}]
    assert "connector.settings with a consent (oauth2_user): no record in the vault holds a setting" in \
        descriptions.refus_de_montage(d)
    monkeypatch.setattr(descriptions, "charger", lambda nom: d)
    with pytest.raises(descriptions.DescriptionNonServie, match="connector.settings with a consent"):
        _decrit("essai", help="h", href="https://example.test", google_service="drive",
                settings_help={"region": "the region"})
    monkeypatch.setattr(descriptions, "charger", lambda nom: description_drive())
    with pytest.raises(ValueError, match="no record to hold a setting"):
        _decrit("google_drive", help="h", href="https://drive.example.test", google_service="drive",
                settings_help={"region": "the region"})


def test_a_key_connector_borrows_no_card(monkeypatch):
    from oto_mcp.providers._model import _decrit
    monkeypatch.setattr(descriptions, "charger", lambda nom: essai.description())
    with pytest.raises(ValueError, match="only a consent"):
        _decrit("essai", help="h", href="https://example.test", key_help="k", google_service="drive")
    with pytest.raises(ValueError, match="`key_help`"):
        _decrit("essai", help="h", href="https://example.test")


def test_the_connectors_of_the_registry_that_borrow_a_card():
    """The consents inscribed, each on the card it borrows (`tests/test_decrits_carte_drive.py`)."""
    assert {c.name: c.google_service for c in providers.REGISTRY.values() if c.google_service} == {
        "google_docs": "drive", "google_drive": "drive", "google_slides": "drive"}


# --- what the reader refuses at mount -----------------------------------------------------------------------------


def test_both_consents_are_served_by_the_reader():
    assert descriptions.refus_de_montage(description_drive()) == []
    assert descriptions.refus_de_montage(description_essai()) == []
    assert descriptions.champs_du_compte(description_drive()) == ()


def test_a_consent_on_a_platform_key_a_field_of_the_account_or_an_account_argument_is_refused():
    d = description_essai()
    d["connector"]["modes"] = ["byo_user", "platform"]
    d["connector"]["credential"] = [{"name": "client_secret", "label": "Secret", "secret": True}]
    d["functions"][2]["input"]["properties"]["account"] = {"type": "string"}
    raisons = descriptions.refus_de_montage(d)
    assert "a consent (oauth2_user) on a platform key" in raisons
    assert "function get_thing: declares `account`, the argument of the account to use" in raisons
    assert any("a consent whose account holds credential fields (client_secret)" in r for r in raisons), raisons


@pytest.mark.parametrize("mutate, raison", [
    (lambda c: c.update(base_url="https://api.example.test/v1"),
     "API address 'https://api.example.test/v1': not https on a Google API host"),
    (lambda c: c.update(base_url="http://www.googleapis.com/essai/v1"),
     "API address 'http://www.googleapis.com/essai/v1': not https on a Google API host"),
    (lambda c: c.update(base_url="https://www.googleapis.com:8443/essai"), "not https on a Google API host"),
    (lambda c: c.update(base_url="https://storage.googleapis.com/essai"), "not https on a Google API host"),
    (lambda c: (c.pop("base_url"), c.update(base_urls={"setting": "region", "values": {
        "eu": "https://www.googleapis.com/essai", "us": "https://api.example.test/essai"}})),
     "API address 'https://api.example.test/essai': not https on a Google API host"),
    (lambda c: c["auth"].update(authorize_url="https://auth.example.test/authorize"),
     "auth.authorize_url 'https://auth.example.test/authorize': not https on accounts.google.com"),
    (lambda c: c["auth"].update(token_url="https://auth.example.test/token"),
     "auth.token_url 'https://auth.example.test/token': not https on oauth2.googleapis.com"),
    (lambda c: c["auth"].update(token_url="http://oauth2.googleapis.com/token"),
     "auth.token_url 'http://oauth2.googleapis.com/token': not https on oauth2.googleapis.com"),
])
def test_a_consent_reaches_google_s_own_hosts_only(mutate, raison):
    """Refused at mount, named, before any tool exists."""
    d = description_essai()
    mutate(d["connector"])
    assert raison in "; ".join(descriptions.refus_de_montage(d))
    with pytest.raises(descriptions.DescriptionNonServie, match="not https on"):
        decrits.monter(FastMCP("essai"), "essai", d, service="calendar")


def test_every_served_google_consent_of_the_library_is_on_the_listed_hosts():
    for nom in ("google_drive", "gmail", "google_calendar", "google_sheets"):
        assert descriptions.refus_d_adresses_du_consentement(servies.load(nom)) == [], nom


def test_a_field_the_host_holds_is_not_the_accounts():
    d = description_essai()
    d["connector"]["credential"] = [{"name": "client_id", "label": "Client", "holder": "host"}]
    assert descriptions.champs_du_compte(d) == ()


@pytest.mark.parametrize("service, attendu", [
    ("", "borrows one of the Google service cards"),
    ("docs", "borrows one of the Google service cards"),
    ("sheets", "the scopes of the card 'sheets' never cover the access level(s) read, full"),
])
def test_a_consent_mounts_only_on_a_card_whose_scopes_cover_its_levels(service, attendu):
    with pytest.raises(descriptions.DescriptionNonServie, match=attendu.replace("(", r"\(").replace(")", r"\)")):
        decrits.monter(FastMCP("drive"), "google_drive", description_drive(), service=service)


def test_a_key_connector_mounted_with_a_card_is_refused():
    with pytest.raises(descriptions.DescriptionNonServie, match="only a consent"):
        decrits.monter(FastMCP("essai"), "essai", essai.description(), service="drive")


def test_the_card_covers_a_level_by_the_descriptions_scope_implies():
    """`drive` implies `drive.readonly` by the description's `scope_implies`, not by oto 1's table: the `read` level
    is covered by the card; a level asking for a scope no grant implies is not."""
    d = description_drive()
    assert descriptions.niveaux_non_couverts(d, DRIVE, google_oauth.SCOPE_IMPLIES) == []
    assert descriptions.niveaux_non_couverts(d, (LECTURE_DRIVE,), google_oauth.SCOPE_IMPLIES) == ["full"]
    assert descriptions.niveaux_non_couverts(description_essai(), (), {}) == []


def test_a_consents_level_is_set_under_its_own_name():
    """The account carries other services: a level stored under `google` would be every service's."""
    assert descriptions.niveaux_d_acces(description_drive())["own_setting"] is True
    cle = essai.description()
    cle["connector"]["auth"]["access_levels"] = {"full": {"scopes": ["s"]}}
    for f in cle["functions"]:
        f["scopes"] = ["s"]
    assert descriptions.niveaux_d_acces(cle)["own_setting"] is False


# --- the pair -----------------------------------------------------------------------------------------------------


def test_both_tools_take_the_account_and_no_probe_is_registered(drive, agenda):
    for outils in (drive, agenda):
        for outil in outils.values():
            assert outil.parameters["properties"]["account"] == {
                "type": "string", "description": "Email of the Google account to use — same choice as `_account`."}
    assert set(drive) == {"google_drive", "google_drive_act"}
    assert "essai" not in connector_verify._REGISTRY


# --- the call: the account, the token, the refusals ---------------------------------------------------------------


@pytest.mark.parametrize("connecteur, outil, arguments, chemin", [
    ("drive", "google_drive", {"op": "get_file", "file_id": "f1"}, "/drive/v3/files/f1"),
    ("agenda", "essai", {"op": "get_thing", "thing_id": 3}, "/essai/v1/things/3"),
])
def test_the_engine_signs_with_the_token_of_the_default_account(request, vendeur, connecteur, outil, arguments,
                                                                chemin):
    outils = request.getfixturevalue(connecteur)
    vendeur.answers.append((200, {"id": "f1"}))
    _appel(outils[outil], **arguments)
    assert essai.envoyee(vendeur.requests[0])["path"] == chemin
    assert _jeton(vendeur) == "Bearer AT-a"


def test_the_account_argument_chooses_the_account(drive, coffre, vendeur):
    """`b` is chosen by name, and refused by name: it never authorized Drive."""
    message = _refus(drive["google_drive"], op="get_file", file_id="f1", account="b@example.test")
    assert "has not yet authorized Google Drive" in message and "Nothing was done." in message
    assert vendeur.requests == []


def test_the_account_argument_reaches_the_account_it_names(agenda, coffre, vendeur):
    coffre.coffre.poser("c@example.test", "rt-c", scopes=_scopes(CALENDAR), access_token="AT-c")
    vendeur.answers.append((200, {"id": 3}))
    _appel(agenda["essai"], op="get_thing", thing_id=3, account="c@example.test")
    assert _jeton(vendeur) == "Bearer AT-c"


def test_the_account_axis_is_the_same_choice(agenda, coffre, vendeur):
    coffre.coffre.poser("c@example.test", "rt-c", scopes=_scopes(CALENDAR), access_token="AT-c")
    vendeur.answers.append((200, {"id": 3}))
    coffre.sous_compte("c@example.test", _appel, agenda["essai"], op="get_thing", thing_id=3)
    assert _jeton(vendeur) == "Bearer AT-c"
    message = coffre.sous_compte("c@example.test", _refus, agenda["essai"], op="get_thing", thing_id=3,
                                 account="a@example.test")
    assert "name two different Google accounts" in message


def test_an_unknown_account_is_refused_never_replaced(agenda, vendeur):
    message = _refus(agenda["essai"], op="get_thing", thing_id=3, account="nobody@example.test")
    assert "No Google account connected for `nobody@example.test` — no other account was used" in message
    assert vendeur.requests == []


def test_a_service_the_account_did_not_authorize_is_refused_by_name(agenda, coffre, vendeur):
    """Without a default account granted Calendar, the cascade's choice is refused naming the card to open."""
    coffre.coffre.lignes.pop(("member", "7:sub", "a@example.test"))
    coffre.coffre.meta("b@example.test")["is_default"] = True
    message = _refus(agenda["essai"], op="get_thing", thing_id=3)
    assert "has not yet authorized Google Calendar" in message and "https://dashboard.example.test" in message
    assert vendeur.requests == []


def test_the_account_is_not_an_argument_of_the_function(agenda, vendeur):
    """The schema of the op is judged without `account`: the call is not refused for an extra property, and the vendor
    never receives it."""
    vendeur.answers.append((200, {"id": 3}))
    _appel(agenda["essai"], op="get_thing", thing_id=3, account="a@example.test")
    assert "account" not in str(essai.envoyee(vendeur.requests[0])["query"])


# --- the card the consent borrows must be active ---------------------------------------------------------------


@pytest.mark.parametrize("connecteur, outil, arguments, carte, nom", [
    ("drive", "google_drive", {"op": "get_file", "file_id": "f1"}, "drive", "Google Drive"),
    ("agenda", "essai", {"op": "get_thing", "thing_id": 3}, "calendar", "Google Calendar"),
])
def test_a_disabled_card_refuses_every_connector_that_borrows_it(request, coffre, vendeur, connecteur, outil,
                                                                 arguments, carte, nom):
    outils = request.getfixturevalue(connecteur)
    coffre.coupees[carte] = "org"
    with pytest.raises(McpError) as refus:
        asyncio.run(outils[outil].run(arguments))
    erreur = refus.value.error
    assert erreur.data["code"] == "connector_disabled" and erreur.data["connector"] == carte
    assert f"« {nom} » card (`{carte}`)" in erreur.message and f"To enable « {nom} »" in erreur.message
    assert f"name='{carte}', enabled=true" in erreur.message
    assert vendeur.requests == []


def test_an_active_card_serves_and_another_card_cut_changes_nothing(agenda, coffre, vendeur):
    coffre.coupees["drive"] = "org"
    vendeur.answers.append((200, {"id": 3}))
    assert _appel(agenda["essai"], op="get_thing", thing_id=3)["id"] == 3
    assert _jeton(vendeur) == "Bearer AT-a"


# --- the level of the call and the scopes granted -----------------------------------------------------------------


def test_the_read_level_is_served_by_a_full_drive_grant(drive, niveau, vendeur):
    niveau["niveau"] = "read"
    vendeur.answers.append((200, {"id": "f1"}))
    assert _appel(drive["google_drive"], op="get_file", file_id="f1")["id"] == "f1"


def test_the_read_level_refuses_a_write_before_anything_is_sent(drive, niveau, vendeur):
    niveau["niveau"] = "read"
    with pytest.raises(decrits.RefusNomme) as refus:
        _appel(drive["google_drive_act"], op="create_folder", name="x")
    assert refus.value.code == "access_level_denied" and vendeur.requests == []


def test_a_grant_that_does_not_cover_the_level_is_refused_by_name(drive, coffre, niveau, vendeur, monkeypatch):
    """The scopes the account actually granted are judged against the level of the call, not the card's: a token
    bounded short of the level (here the identity alone, the row's other scope being one oto 1 does not declare) does
    not serve it, even past the card's own check (set aside here)."""
    coffre.coffre.poser("a@example.test", "rt-a", defaut=True, scopes=_scopes((LECTURE_DRIVE,)), access_token="AT-a")
    monkeypatch.setattr(google_oauth, "services_granted", lambda scopes: ["drive"])
    with pytest.raises(decrits.RefusNomme) as refus:
        _appel(drive["google_drive"], op="get_file", file_id="f1")
    assert refus.value.code == "access_level_not_granted"
    assert "access level `full`" in str(refus.value) and "oto_connector_access_level" in str(refus.value)
    assert vendeur.requests == []
