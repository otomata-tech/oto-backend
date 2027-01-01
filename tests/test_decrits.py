"""The generic reader of a description (`tools/decrits.py`, `connectors/descriptions.py`), decided 05/11/2026, which
runs each call by the library's engine (`oto.connectors.engine`, 09/11/2026).

On a described connector of test (`_decrit_d_essai`), against a fake vendor (the engine's own `requests` session,
mounted on an adapter, no network): the pair and its schemas, the call with the caller's key, the named refusal,
`strip` and `projection`, the pages, the probe, the effects and batches derived (`effect: send` and `destroy`
included), recipes and the call log, the inscription that changes nothing else; then the real Search Console
description, its service account key and its probe; then the real SE Ranking description, a key and its act side;
then the real Demodesk description, read only; then the real Metricool description, a token and its act side; then
the real Alma description, read only, one merchant key per named account of the org.
"""
from __future__ import annotations

import asyncio
import json

import pytest
from fastmcp import FastMCP

import _decrit_d_essai as essai
from oto_mcp import calllog, egress, error_taxonomy, journal_secrets, providers
from oto_mcp.connectors import descriptions
from oto_mcp.connectors import verify as connector_verify
from oto_mcp.mcp_errors import McpError
from oto_mcp.recipes import effets as effets_recette
from oto_mcp.tools import decrits, effets
from oto_mcp.tools.lecture import ACTE, LECTURE, SIMULATION
from oto.connectors import engine
from oto.tools.common.errors import UpstreamHTTPError

pytestmark = pytest.mark.exige_pin_oto_core   # the library's served descriptions, `serve` and the engine


@pytest.fixture
def vendeur(monkeypatch):
    """The vendor the engine reaches: its own session replaced by one mounted on the fake, a 429 replayed at once."""
    v = essai.Vendeur()
    monkeypatch.setattr(engine.run, "_session", v.session)
    monkeypatch.setattr(engine.transport, "_sleep", lambda s: None)
    return v


@pytest.fixture
def monte(vendeur, monkeypatch):
    monkeypatch.setattr(decrits.access, "resolve_api_key", lambda name, *a, **k: (f"key-of-{name}", False))
    mcp = FastMCP("essai")
    outils = {t.name: t for t in decrits.monter(mcp, "essai", essai.description())}
    yield outils
    connector_verify._REGISTRY.pop("essai", None)
    connector_verify._COUVERTURE.pop("essai", None)


def _appel(outil, **arguments):
    return asyncio.run(outil.run(arguments)).structured_content


# --- the pair -----------------------------------------------------------------------------------------------------


def test_the_pair_splits_on_act(monte):
    assert set(monte) == {"essai", "essai_act"}
    lecteur, acteur = monte["essai"], monte["essai_act"]
    assert lecteur.parameters["properties"]["op"]["enum"] == ["get_account", "list_things", "get_thing", "save_draft"]
    assert acteur.parameters["properties"]["op"]["enum"] == ["update_thing", "add_people", "tag_things",
                                                             "delete_thing"]
    assert lecteur.annotations == SIMULATION and acteur.annotations == ACTE
    assert lecteur.parameters["required"] == ["op"] and lecteur.parameters["additionalProperties"] is False
    assert {"limit", "cursor", "all_pages", "max_pages", "thing_id", "text"} == set(lecteur.parameters["properties"]) - {"op"}


def test_a_side_without_a_write_is_lecture():
    d = essai.description()
    d["functions"] = [f for f in d["functions"] if f["class"] == "read"]
    assert not descriptions.lecteur_simule(descriptions.outils(d)["essai"])
    assert "essai" not in descriptions.effets(d)


def test_the_description_names_one_sentence_per_op(monte):
    texte = monte["essai_act"].description
    assert "- `add_people` — Add people." in texte and "More detail" not in texte
    assert "Reading is `essai`" in texte


def test_an_argument_declared_twice_differently_is_either():
    f1 = {"name": "a", "input": {"properties": {"x": {"type": "string"}}}}
    f2 = {"name": "b", "input": {"properties": {"x": {"type": "integer"}}}}
    f3 = {"name": "c", "input": {"properties": {"x": {"type": "string"}}}}
    assert decrits.schema_union([f1, f2, f3])["properties"]["x"] == {"anyOf": [{"type": "string"}, {"type": "integer"}]}


# --- the call -----------------------------------------------------------------------------------------------------


def test_a_call_is_sent_by_the_engine_with_the_callers_key(monte, vendeur):
    vendeur.answers.append((200, {"id": 3, "owner": {"photo": "https://files.example.test/p.png", "name": "a"}}))
    assert _appel(monte["essai"], op="get_thing", thing_id=3) == {"id": 3, "owner": {"name": "a"}}
    envoi = essai.envoyee(vendeur.requests[0])
    assert (envoi["method"], envoi["url"], envoi["headers"]["x-key"]) == (
        "GET", "https://api.example.test/things/3", "key-of-essai")


def test_a_body_is_placed_as_the_call_says(monte, vendeur):
    vendeur.answers.append((200, None))
    assert _appel(monte["essai_act"], op="add_people", list_id=4, people=[{"email": "a@example.test"}]) == {}
    envoi = essai.envoyee(vendeur.requests[0])
    assert (envoi["method"], envoi["path"], envoi["body"]) == (
        "POST", "/lists/4/people", {"people": [{"email": "a@example.test"}]})


def test_a_list_is_shaped_and_pages_followed_on_all_pages(monte, vendeur):
    pages = {None: {"data": [{"id": 1, "secret": "s", "extra": 0}], "next": "c1"},
             "c1": {"data": [{"id": 2, "owner": {"photo": "p"}}], "next": "c2"},
             "c2": {"data": [{"id": 3}], "next": None}}

    def page(request):
        return 200, pages[dict(essai.envoyee(request)["query"]).get("cursor")]

    vendeur.answers.extend([page, page, page])
    one = _appel(monte["essai"], op="list_things", limit=10)
    assert one == {"items": [{"id": 1}], "next_cursor": "c1", "pages": 1}
    every = _appel(monte["essai"], op="list_things", limit=10, all_pages=True, max_pages=2)
    assert every == {"items": [{"id": 1}, {"id": 2, "owner": {}}], "next_cursor": "c2", "pages": 2}
    assert [essai.envoyee(r)["query"] for r in vendeur.requests[1:]] == [[("limit", "10")],
                                                                        [("limit", "10"), ("cursor", "c1")]]


@pytest.mark.parametrize("arguments, attendu", [
    ({"op": "get_thing"}, "'thing_id' is a required property"),
    ({"op": "get_thing", "thing_id": 0}, "0 is less than the minimum of 1 (at thing_id)"),
    ({"op": "get_thing", "thing_id": 1, "limit": 3}, "Additional properties are not allowed"),
    ({"op": "update_thing", "thing_id": 1}, "`op` must be one of get_account, list_things"),
    ({"thing_id": 1}, "`op` must be one of"),
])
def test_a_malformed_call_is_refused_with_the_op_s_detail(monte, vendeur, arguments, attendu):
    with pytest.raises(McpError) as refus:
        asyncio.run(monte["essai"].run(arguments))
    message = refus.value.error.message
    assert attendu in message and "Nothing was done." in message
    if "op" in arguments and arguments["op"] == "get_thing":
        assert "Get thing. More detail here." in message and "Input schema:" in message
        assert 'Example: {"op": "get_thing", "thing_id": 1}' in message
    assert vendeur.requests == []


def test_an_argument_the_engine_refuses_hides_the_personal_values(monte, monkeypatch):
    def refuse(description, function, arguments, **_):
        raise engine.InvalidArguments(f"{function}: `name` {arguments['name']!r} is refused.")
    monkeypatch.setattr(decrits.engine, "execute", refuse)
    with pytest.raises(McpError) as refus:
        _appel(monte["essai_act"], op="update_thing", thing_id=1, name="bad")
    assert refus.value.error.message == "update_thing: `name` '[personal]' is refused. Nothing was done."


# --- the named refusal --------------------------------------------------------------------------------------------


def _refus(outil, vendeur, *reponses, **arguments):
    vendeur.answers.extend(reponses)
    try:
        _appel(outil, **arguments)
    except Exception as e:  # noqa: BLE001 — classified below
        return e
    pytest.fail("the call should have been refused")


def test_the_function_s_refusal_comes_before_the_table(monte, vendeur):
    e = _refus(monte["essai"], vendeur, (404, {"detail": "nope"}), op="get_thing", thing_id=9)
    assert isinstance(e, decrits.RefusNomme) and (e.code, e.status_code) == ("thing_not_found", 404)
    info = error_taxonomy.classify(e)
    assert (info.code, info.message) == ("not_found", "No thing with this id. (thing_not_found)")


def test_a_refusal_that_marks_the_key_is_read_by_the_taxonomy(monte, vendeur):
    e = _refus(monte["essai"], vendeur, (401, "Unauthorized"), op="get_thing", thing_id=9)
    assert e.marks_account == "credential_rejected" and error_taxonomy.credential_rejected_in_chain(e)
    assert error_taxonomy.classify(e).code == "not_authorized"


def test_a_condition_on_the_body_and_the_retry(monte, vendeur):
    e = _refus(monte["essai_act"], vendeur, (422, {"error": "Record LOCKED"}), op="update_thing", thing_id=1)
    assert (e.code, e.retryable, e.credential_rejected) == ("locked", False, False)
    e = _refus(monte["essai"], vendeur, (429, {}), (429, {}), (429, {}), op="get_account")
    assert error_taxonomy.classify(e).code == "rate_limited" and len(vendeur.requests) == 4


def test_a_refusal_under_a_success_status_is_served(vendeur, monkeypatch):
    """The engine reads a refusal under a 2xx (the client of old returned its JSON only): no longer refused at mount."""
    monkeypatch.setattr(decrits.access, "resolve_api_key", lambda name, *a, **k: ("k", False))
    d = essai.description()
    d["connector"]["errors"].insert(0, {"status": 200, "code": "soft_error", "message": "Refused under a 200.",
                                        "retryable": False, "body": {"path": "error", "equals": ["nope"]}})
    assert descriptions.refus_de_montage(d) == []
    servi = decrits.Servi("essai", d)
    vendeur.answers.append((200, {"error": "nope"}))
    with pytest.raises(decrits.RefusNomme, match=r"Refused under a 200. \(soft_error\)"):
        servi.appeler(servi.fonctions["get_account"], {})


def test_an_undeclared_status_passes_as_the_engine_raised_it(monte, vendeur):
    e = _refus(monte["essai"], vendeur, (418, {"x": "key-of-essai"}), op="get_account")
    assert isinstance(e, UpstreamHTTPError) and e.status_code == 418
    assert "key-of-essai" not in str(e)   # the engine masks the call's secrets in the body


# --- the probe ----------------------------------------------------------------------------------------------------


def test_the_probe_is_registered_with_its_balance(monte, vendeur):
    assert connector_verify.couverture("essai") == connector_verify.AUTH_QUOTA
    sonde = connector_verify.probe_for("essai")
    vendeur.answers.append((200, {"id": "a", "credits": 7}))
    assert sonde({"key": "k"}, {}) == {"quota": {"restant": 7, "unite": "credits", "seuil": 1}}
    assert essai.envoyee(vendeur.requests[-1])["headers"]["x-key"] == "k"
    vendeur.answers.append((200, {"id": "a", "credits": 0}))
    with pytest.raises(connector_verify.QuotaEpuise, match="under 1 credits"):
        sonde({"key": "k"}, {})
    vendeur.answers.append((200, {"id": "", "credits": 3}))
    with pytest.raises(RuntimeError, match="Essai answered without id."):
        sonde({"key": "k"}, {})
    vendeur.answers.append((401, {}))
    with pytest.raises(connector_verify.NonAutorise, match="key_refused"):
        sonde({"key": "k"}, {})
    vendeur.answers.append((402, {}))
    with pytest.raises(connector_verify.QuotaEpuise):
        sonde({"key": "k"}, {})
    vendeur.answers.append((404, {}))
    with pytest.raises(engine.Refused, match="not_found"):
        sonde({"key": "k"}, {})


# --- effects and batches ------------------------------------------------------------------------------------------


def test_effects_are_derived_from_class_act_and_effect():
    assert descriptions.effets(essai.description()) == {
        "essai": {"lire": "get_account list_things get_thing", "ecrire": "save_draft"},
        "essai_act": {"envoyer": "update_thing add_people tag_things", "detruire": "delete_thing"},
    }


def test_batches_are_every_list_of_an_op_that_writes_or_sends():
    """`update_thing` takes no list: it carries the tool's first batch, as `LOTS` asks of every op that writes on a
    tool with a list argument; `save_draft` is on a tool without one."""
    assert descriptions.lots(essai.description(), effets.LOT_MAX) == {
        "essai_act:update_thing": ("people", 20, ()),
        "essai_act:add_people": ("people", 20, ()),
        "essai_act:tag_things": ("ids", 50, ("tags",)),
    }
    assert descriptions.pas_un_lot(essai.description(), effets.LOT_MAX) == {}


def test_a_list_of_a_destruction_is_not_a_batch():
    d = essai.description()
    delete = next(f for f in d["functions"] if f["name"] == "delete_thing")
    delete["input"]["properties"]["also"] = {"type": "array", "items": {"type": "integer"}}
    assert descriptions.pas_un_lot(d, effets.LOT_MAX) == {"essai_act": "also"}


def test_a_sensitive_function_without_effect_is_refused_at_mount():
    d = essai.description()
    next(f for f in d["functions"] if f["name"] == "delete_thing").pop("effect")
    with pytest.raises(descriptions.DescriptionNonServie, match="delete_thing: sensitive without `effect`"):
        decrits.monter(FastMCP("x"), "essai", d)


@pytest.mark.parametrize("mutate, raison", [
    (lambda d: d["functions"][0].update({"async": {"collect": "get_thing"}}), "function get_account: async"),
    (lambda d: d["functions"][0].update({"checks": []}), "function get_account: checks"),
    # The reader notes one settled quantity per call: a cost in several units would raise after the vendor billed it.
    (lambda d: d["functions"][0].update({"cost": {"per": "request", "units": [
        {"unit": "input_tokens", "worst": 1000}, {"unit": "output_tokens", "worst": 1000}]}}),
     r"function get_account: a cost in several units \(cost.units\)"),
    (lambda d: d["functions"][0].update({"background": True}),
     "essai.get_account: a background function is not run by the Python engine"),
    (lambda d: d["functions"][0].update({"output": {"file": {"from": "body"}}}), "essai.get_account: a rendered file"),
    (lambda d: d["functions"][0]["call"].update({"files": {}}), r"essai.get_account: a multipart body \(call.files\)"),
    (lambda d: d["functions"][0].pop("call"), "essai.get_account: a function without call"),
    (lambda d: d["connector"].update(settings=[{"name": "region", "type": "choice", "choices": ["eu"]}],
                                     modes=["byo_org", "platform"]),
     "connector.settings with mode platform"),
    (lambda d: d["connector"].update(settings=[{"name": "api_key", "label": "K", "type": "url"}]),
     "connector.settings: api_key is also a credential field"),
    # A consent has no record in the vault to hold a setting (`test_decrits_consentement.py`, its import).
    (lambda d: d["connector"].update(settings=[{"name": "region", "type": "choice", "choices": ["eu"]}],
                                     auth={"kind": "oauth2_user"}),
     r"connector.settings with a consent \(oauth2_user\)"),
    (lambda d: d["connector"]["credential"].append({"name": "secret", "label": "S", "secret": True}),
     "the credential is not one secret of the account"),
    # A consent is served since 04/12/2026 (`tests/test_decrits_consentement.py`), but no account types in a key.
    (lambda d: d["connector"].update(auth={"kind": "oauth2_user"}),
     r"a consent whose account holds credential fields \(api_key\)"),
    (lambda d: d["connector"].update(auth={"kind": "basic", "username": "api_key", "password": "api_key"}),
     "the credential is not one secret"),
])
def test_what_the_reader_cannot_serve_is_refused_at_mount(mutate, raison):
    d = essai.description()
    mutate(d)
    with pytest.raises(descriptions.DescriptionNonServie, match=raison):
        decrits.monter(FastMCP("x"), "essai", d)


def test_a_tool_declared_by_hand_and_by_its_description_raises():
    with pytest.raises(ValueError, match=r"\['amplemarket_act'\] declared twice"):
        effets._fusionner(dict(effets.EFFETS), {"amplemarket_act": {"lire": "x"}}, "EFFETS")


# --- recipes and the call log --------------------------------------------------------------------------------------


@pytest.fixture
def inscrit(monkeypatch):
    """`essai` inscribed as the registry would (`_decrit`), the caches of the index reset around."""
    entree = type("Entree", (), {"name": "essai", "decrit": True, "fonctions_servies": ()})()
    monkeypatch.setattr(descriptions, "inscrits", lambda: (entree,))
    monkeypatch.setattr(descriptions, "charger", lambda nom: essai.description())
    descriptions.classes_des_outils.cache_clear()
    descriptions.personnels_des_outils.cache_clear()
    monkeypatch.setattr(journal_secrets, "_ARG_NAMES", None)
    yield
    descriptions.classes_des_outils.cache_clear()
    descriptions.personnels_des_outils.cache_clear()


def test_a_recipe_classes_a_served_tool_by_its_description(inscrit):
    assert effets_recette.classer("essai_act", "add_people") == "envoyer"
    assert effets_recette.classer("essai_act", "delete_thing") == "detruire"
    assert effets_recette.classer("essai_act", "tag_things") == "envoyer"
    assert effets_recette.classer("essai", "save_draft") == "ecrire"
    assert effets_recette.classer("essai", "list_things") == "lire"
    with pytest.raises(ValueError, match="serves no op 'send_all'"):
        effets_recette.classer("essai_act", "send_all")
    assert effets_recette.classer("lemlist_act", "send_linkedin") == "envoyer"   # the verb, elsewhere


def test_the_call_log_masks_the_personal_arguments(inscrit):
    assert journal_secrets.secret_arg_names("essai_act") == {"name", "email"}
    ligne = calllog.truncated_args({"op": "add_people", "list_id": 1, "people": [{"email": "a@example.test"}]},
                                   tool="essai_act")
    assert "a@example.test" not in str(ligne) and ligne["list_id"] == 1


# --- the inscription ----------------------------------------------------------------------------------------------


def test_decrit_reads_a_key_in_the_description(monkeypatch):
    from oto_mcp.providers._model import _decrit
    monkeypatch.setattr(descriptions, "charger", lambda nom: essai.description())
    c = _decrit("essai", help="h", href="https://example.test", key_help="where to find it")
    assert (c.label, c.namespaces, c.auth_modes, c.keyed, c.secret_kind, c.decrit) == (
        "Essai", ("essai",), frozenset({"byo_user", "byo_org"}), True, "api_key", True)
    assert [(f.name, f.label, f.secret, f.help, f.whitespace_significant) for f in c.secret_fields] == [
        ("key", "Essai API key", True, "where to find it", False)]


def test_decrit_reads_a_service_account_key_in_the_description(monkeypatch):
    """The JSON key file of a service account, kept as `google_analytics` keeps its own: one field of
    `secret_kind="fields"`, under the description's name, its whitespace kept (the PEM private key holds spaces)."""
    from oto_mcp.providers._model import _decrit
    d = essai.description()
    d["connector"]["auth"] = {"kind": "oauth2_jwt_bearer", "token_url": "https://oauth2.example.test/token",
                              "scopes": ["read"], "key": "service_account_key"}
    d["connector"]["credential"] = [{"name": "service_account_key", "label": "Service account key", "secret": True}]
    monkeypatch.setattr(descriptions, "charger", lambda nom: d)
    c = _decrit("essai", help="h", href="https://example.test", key_help="the JSON file")
    assert (c.keyed, c.secret_kind, c.decrit) == (False, "fields", True)
    assert [(f.name, f.label, f.secret, f.help, f.whitespace_significant) for f in c.secret_fields] == [
        ("service_account_key", "Service account key", True, "the JSON file", True)]


def test_nothing_is_inscribed_but_what_decrit_builds():
    """Every inscribed entry is described; a hand-written connector is not, and keeps its tool file."""
    for c in providers.REGISTRY.values():
        assert (c in descriptions.inscrits()) == c.decrit, c.name
    inscrits = {c.name for c in descriptions.inscrits()}
    assert {"google_search_console", "seranking"} <= inscrits and "amplemarket" not in inscrits


def test_the_real_amplemarket_description_is_judged():
    """Amplemarket, described and served by hand today: the reader would still refuse it, saying why — three
    functions submit an asynchronous job, and its sensitive functions do not say their effect."""
    raisons = descriptions.refus_de_montage(descriptions.charger("amplemarket"))
    assert "function start_person_enrichment: async" in raisons
    assert all(r.startswith("function ") for r in raisons), raisons


# --- Google Search Console: a service account, served from its description alone --------------------------------


@pytest.fixture(scope="module")
def cle_de_compte_de_service():
    """A service account's JSON key file around a throwaway RSA key, generated for this test: never a real key."""
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    privee = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = privee.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                               serialization.NoEncryption()).decode("ascii")
    return json.dumps({"type": "service_account", "client_email": "reader@project-not-real.example.test",
                       "token_uri": "https://oauth2.googleapis.com/token", "private_key": pem})


@pytest.fixture
def search_console(vendeur, monkeypatch, cle_de_compte_de_service):
    """The real description mounted as the registry inscribes it, the caller's key resolved from the vault's field, a
    token cache of its own."""
    monkeypatch.setattr(engine.tokens, "TOKENS", engine.tokens.TokenCache())
    resolus = []

    def resoudre(nom, *a, **k):
        resolus.append(nom)
        return {"service_account_key": cle_de_compte_de_service}
    monkeypatch.setattr(decrits.access, "resolve_credential_fields", resoudre)
    outils = {t.name: t for t in decrits.monter(FastMCP("gsc"), "google_search_console",
                                                 descriptions.charger("google_search_console"))}
    yield outils, resolus
    connector_verify._REGISTRY.pop("google_search_console", None)
    connector_verify._COUVERTURE.pop("google_search_console", None)


def test_search_console_is_inscribed_with_its_service_account_key():
    c = providers.REGISTRY["google_search_console"]
    assert (c.namespaces, c.auth_modes, c.secret_kind, c.keyed, c.decrit) == (
        ("google_search_console",), frozenset({"byo_org"}), "fields", False, True)
    assert [(f.name, f.secret, f.whitespace_significant, f.help) for f in c.secret_fields] == [
        ("service_account_key", True, True,
         "JSON key of the service account; add its email as a user of the Search Console property")]
    assert descriptions.refus_de_montage(descriptions.charger("google_search_console")) == []


def test_search_console_is_read_by_its_service_account_access_only(monkeypatch):
    """google_search_console 2.0.0 opens by two accesses; oto 1 serves the service account's, and a connector with
    several accesses that `ACCES_SERVIS` does not name is refused at load, never served by a default one."""
    from oto.connectors import descriptions as servies
    from oto.connectors.engine import UnknownAccess
    assert [a["name"] for a in servies.load("google_search_console")["connector"]["accesses"]] == [
        "service_account", "google_account"]
    vue = descriptions.charger("google_search_console")["connector"]
    assert "accesses" not in vue and vue["auth"]["kind"] == "oauth2_jwt_bearer" and vue["modes"] == ["byo_org"]
    monkeypatch.setattr(descriptions, "ACCES_SERVIS", {})
    with pytest.raises(UnknownAccess, match="several accesses"):
        descriptions.charger("google_search_console")


def test_search_console_serves_its_reads_and_an_act_side_that_submits(search_console):
    outils, _ = search_console
    assert set(outils) == {"google_search_console", "google_search_console_act"}
    assert outils["google_search_console"].parameters["properties"]["op"]["enum"] == [
        "list_sites", "query_search_analytics", "inspect_url", "list_sitemaps", "get_sitemap"]
    assert outils["google_search_console_act"].parameters["properties"]["op"]["enum"] == ["add_sitemap"]
    assert outils["google_search_console_act"].annotations == ACTE
    assert descriptions.effets(descriptions.charger("google_search_console")) == {
        "google_search_console_act": {"envoyer": "add_sitemap"}}


def _scope_de_l_assertion(requete) -> str:
    """The `scope` claim of the service account's assertion, read in the token request's form."""
    import base64
    from urllib.parse import parse_qs
    jwt = parse_qs(essai.envoyee(requete)["body"])["assertion"][0]
    claims = jwt.split(".")[1]
    return json.loads(base64.urlsafe_b64decode(claims + "=" * (-len(claims) % 4)))["scope"]


def test_search_console_reads_at_the_default_level_with_the_read_scope(search_console, vendeur):
    """No level set: the description's `default_level`, `read` — the key asks for webmasters.readonly, as before the
    levels existed."""
    outils, _ = search_console
    vendeur.answers.extend([(200, {"access_token": "ya29.not-real", "expires_in": 3599}),
                            (200, {"siteEntry": []})])
    _appel(outils["google_search_console"], op="list_sites")
    assert _scope_de_l_assertion(vendeur.requests[0]) == "https://www.googleapis.com/auth/webmasters.readonly"


def test_search_console_refuses_a_submit_at_read_before_sending_anything(search_console, vendeur):
    outils, _ = search_console
    with pytest.raises(decrits.RefusNomme) as refus:
        _appel(outils["google_search_console_act"], op="add_sitemap", site_url="sc-domain:example.com",
               feedpath="https://www.example.com/sitemap.xml")
    assert (refus.value.code, refus.value.status_code) == ("access_level_denied", None)
    message = str(refus.value)
    assert "'read'" in message and "oto_connector_access_level(op='set', scope='org'" in message
    assert "level='full'" in message and "Nothing was sent." in message
    assert vendeur.requests == []
    info = error_taxonomy.classify(refus.value)
    assert (info.code, info.retryable) == ("access_level_denied", False)


@pytest.fixture
def niveau(monkeypatch):
    """The level the org set, as the guard resolves it at the call."""
    def poser(valeur):
        monkeypatch.setattr(decrits.access_level_gate, "level_of_the_call", lambda nom: valeur)
    return poser


def test_search_console_submits_a_sitemap_at_full(search_console, vendeur, niveau):
    outils, _ = search_console
    niveau("full")
    vendeur.answers.extend([(200, {"access_token": "ya29.not-real-full", "expires_in": 3599}), (200, {})])
    rendu = _appel(outils["google_search_console_act"], op="add_sitemap", site_url="sc-domain:example.com",
                   feedpath="https://www.example.com/sitemap.xml")
    assert rendu == {}
    jeton, appel = vendeur.requests
    assert _scope_de_l_assertion(jeton) == "https://www.googleapis.com/auth/webmasters"
    assert appel.method == "PUT" and appel.url == (
        "https://searchconsole.googleapis.com/webmasters/v3/sites/sc-domain%3Aexample.com/sitemaps/"
        "https%3A%2F%2Fwww.example.com%2Fsitemap.xml")


def test_search_console_names_a_property_shared_restricted(search_console, vendeur, niveau):
    """`full` bounds, it does not grant: a property that shares the key as Restricted refuses the submit, under the
    description's code and message (the gesture: Owner or Full), and the key is not painted red."""
    outils, _ = search_console
    niveau("full")
    vendeur.answers.extend([(200, {"access_token": "ya29.not-real-full", "expires_in": 3599}),
                            (403, {"error": {"code": 403, "message": "User does not have sufficient permission for "
                                                                    "site 'sc-domain:example.com'.",
                                             "errors": [{"reason": "insufficientPermissions"}]}})])
    with pytest.raises(decrits.RefusNomme) as refus:
        _appel(outils["google_search_console_act"], op="add_sitemap", site_url="sc-domain:example.com",
               feedpath="https://www.example.com/sitemap.xml")
    assert (refus.value.code, refus.value.status_code) == ("owner_or_full_required", 403)
    info = error_taxonomy.classify(refus.value)
    assert (info.code, info.hint) == ("owner_or_full_required", None)
    assert "Owner or Full" in info.message
    assert not error_taxonomy.credential_rejected_in_chain(refus.value)


def test_search_console_refuses_a_level_its_description_does_not_declare(search_console, vendeur, niveau):
    outils, _ = search_console
    niveau("admin")
    with pytest.raises(decrits.RefusNomme) as refus:
        _appel(outils["google_search_console"], op="list_sites")
    assert refus.value.code == "unknown_access_level"
    assert "oto_connector_access_level(op='set'" in str(refus.value) and "Nothing was sent." in str(refus.value)
    assert vendeur.requests == []


def test_search_console_exchanges_the_key_then_calls_with_the_token(search_console, vendeur):
    outils, resolus = search_console
    vendeur.answers.extend([(200, {"access_token": "ya29.not-real", "token_type": "Bearer", "expires_in": 3599}),
                            (200, {"rows": [{"keys": ["oto"], "clicks": 3}]})])
    rendu = _appel(outils["google_search_console"], op="query_search_analytics", site_url="sc-domain:example.com",
                   start_date="2026-10-01", end_date="2026-10-31", dimensions=["query"], row_limit=100)
    assert rendu == {"rows": [{"keys": ["oto"], "clicks": 3}]} and resolus == ["google_search_console"]
    jeton, appel = (essai.envoyee(r) for r in vendeur.requests)
    assert (jeton["method"], jeton["url"]) == ("POST", "https://oauth2.googleapis.com/token")
    assert "grant_type=urn%3Aietf%3Aparams%3Aoauth%3Agrant-type%3Ajwt-bearer" in jeton["body"]
    assert appel["headers"]["authorization"] == "Bearer ya29.not-real"
    assert vendeur.requests[1].url == ("https://searchconsole.googleapis.com/webmasters/v3/sites/"
                                       "sc-domain%3Aexample.com/searchAnalytics/query")
    assert appel["body"] == {"startDate": "2026-10-01", "endDate": "2026-10-31", "dimensions": ["query"],
                             "rowLimit": 100}


def test_search_console_names_a_property_not_shared(search_console, vendeur):
    outils, _ = search_console
    vendeur.answers.extend([(200, {"access_token": "ya29.not-real", "expires_in": 3599}),
                            (403, {"error": {"code": 403, "message": "User does not have sufficient permission for "
                                                                    "site 'sc-domain:example.com'."}})])
    with pytest.raises(decrits.RefusNomme) as refus:
        _appel(outils["google_search_console"], op="list_sitemaps", site_url="sc-domain:example.com")
    assert (refus.value.code, refus.value.status_code) == ("property_not_shared", 403)


def test_search_console_probe_reads_the_vault_field(search_console, vendeur, cle_de_compte_de_service):
    sonde = connector_verify.probe_for("google_search_console")
    assert connector_verify.couverture("google_search_console") == connector_verify.AUTH
    vendeur.answers.extend([(200, {"access_token": "ya29.not-real", "expires_in": 3599}),
                            (200, {"siteEntry": [{"siteUrl": "sc-domain:example.com"}]})])
    assert sonde({"service_account_key": cle_de_compte_de_service}, {}) is None
    vendeur.answers.append((200, {}))
    with pytest.raises(RuntimeError, match="answered without siteEntry"):
        sonde({"service_account_key": cle_de_compte_de_service}, {})


def test_search_console_probe_says_a_revoked_key(search_console, vendeur, cle_de_compte_de_service):
    vendeur.answers.append((400, {"error": "invalid_grant"}))
    with pytest.raises(connector_verify.NonAutorise, match="invalid_grant"):
        connector_verify.probe_for("google_search_console")({"service_account_key": cle_de_compte_de_service}, {})


def test_search_console_refuses_a_key_that_is_not_json(search_console, vendeur):
    with pytest.raises(engine.Refused, match="service_account_key_not_json"):
        connector_verify.probe_for("google_search_console")({"service_account_key": "not json"}, {})
    assert vendeur.requests == []


# --- SE Ranking: one key, a read side and an act side that spends credits ------------------------------------------


_SERANKING_LIT = ["get_subscription", "list_sites", "list_site_search_engines", "list_site_keywords",
                  "get_site_summary", "get_site_positions", "list_competitors", "get_competitor_positions",
                  "list_audits", "get_audit_status", "get_audit_report"]
_SERANKING_AGIT = ["domain_overview", "domain_overview_history", "domain_keywords", "domain_competitors",
                   "backlinks_summary", "list_backlinks", "list_referring_domains", "keyword_metrics",
                   "similar_keywords", "related_keywords", "question_keywords", "recheck_positions", "create_audit"]


@pytest.fixture
def seranking(vendeur, monkeypatch):
    """The real description mounted as the registry inscribes it, the caller's key resolved by `resolve_api_key`."""
    resolus = []

    def resoudre(nom, *a, **k):
        resolus.append(nom)
        return "key-not-real", False
    monkeypatch.setattr(decrits.access, "resolve_api_key", resoudre)
    outils = {t.name: t for t in decrits.monter(FastMCP("seranking"), "seranking", descriptions.charger("seranking"))}
    yield outils, resolus
    connector_verify._REGISTRY.pop("seranking", None)
    connector_verify._COUVERTURE.pop("seranking", None)


def test_seranking_is_inscribed_with_one_key():
    c = providers.REGISTRY["seranking"]
    assert (c.namespaces, c.auth_modes, c.secret_kind, c.keyed, c.decrit) == (
        ("seranking",), frozenset({"byo_user", "byo_org"}), "api_key", True, True)
    assert [(f.name, f.secret, f.whitespace_significant) for f in c.secret_fields] == [("key", True, False)]
    assert descriptions.refus_de_montage(descriptions.charger("seranking")) == []


def test_seranking_serves_a_reading_tool_and_an_acting_one(seranking):
    outils, _ = seranking
    assert set(outils) == {"seranking", "seranking_act"}
    assert outils["seranking"].parameters["properties"]["op"]["enum"] == _SERANKING_LIT
    assert outils["seranking_act"].parameters["properties"]["op"]["enum"] == _SERANKING_AGIT
    assert (outils["seranking"].annotations, outils["seranking_act"].annotations) == (LECTURE, ACTE)
    assert descriptions.effets(descriptions.charger("seranking")) == {
        "seranking_act": {"envoyer": " ".join(_SERANKING_AGIT)}}
    assert effets.EFFETS["seranking_act"] == {"envoyer": " ".join(_SERANKING_AGIT)}


def test_seranking_a_recipe_classes_its_ops_by_the_description():
    assert effets_recette.classer("seranking_act", "domain_overview") == "envoyer"
    assert effets_recette.classer("seranking_act", "create_audit") == "envoyer"
    assert effets_recette.classer("seranking", "list_sites") == "lire"


def test_seranking_every_op_that_spends_credits_is_on_the_act_side():
    """The cost the library declares (`oto.connectors.declared`): every function with a cost acts, so a call that
    spends the account's Data API credits is never on the reading tool. The credits it spends are the customer's
    own key's (`byo_user`, `byo_org`, no platform key): `access/credits.py` reserves none of them."""
    from oto.connectors.declared import DECLARED
    couts = {n: d["cost"] for n, d in DECLARED["seranking"].items() if "cost" in d}
    assert set(couts) == set(_SERANKING_AGIT) - {"recheck_positions", "create_audit"}
    assert couts["domain_overview"] == {"per": "request", "quantity": 100, "unit": "credits"}
    assert couts["keyword_metrics"] == {"per": "item", "items": "keywords", "unit": "keywords"}
    assert "platform" not in providers.REGISTRY["seranking"].auth_modes


def test_seranking_calls_with_the_token_header(seranking, vendeur):
    outils, resolus = seranking
    vendeur.answers.append((200, {"organic": {"keywords_count": 12}}))
    rendu = _appel(outils["seranking_act"], op="domain_overview", source="fr", domain="example.com")
    assert rendu == {"organic": {"keywords_count": 12}} and resolus == ["seranking"]
    envoi = essai.envoyee(vendeur.requests[0])
    assert (envoi["method"], envoi["url"]) == ("GET", "https://api.seranking.com/v1/domain/overview/db")
    assert envoi["query"] == [("source", "fr"), ("domain", "example.com")]
    assert envoi["headers"]["authorization"] == "Token key-not-real"


def test_seranking_strips_the_share_link_of_a_project(seranking, vendeur):
    outils, _ = seranking
    vendeur.answers.append((200, [{"id": 1, "name": "example.com", "guest_link": "https://share.example.test/x"}]))
    rendu = _appel(outils["seranking"], op="list_sites")
    assert "share.example.test" not in json.dumps(rendu) and "example.com" in json.dumps(rendu)


def test_seranking_names_credits_exhausted_and_a_refused_key(seranking, vendeur):
    outils, _ = seranking
    e = _refus(outils["seranking_act"], vendeur, (400, {"message": "Insufficient funds"}),
               op="domain_overview", source="fr", domain="example.com")
    assert (e.code, e.status_code, e.retryable, e.marks_account) == ("credits_exhausted", 400, False, "quota_exhausted")
    e = _refus(outils["seranking"], vendeur, (403, {"message": "Incorrect token"}), op="list_sites")
    assert e.code == "key_refused" and error_taxonomy.credential_rejected_in_chain(e)


def test_seranking_probe_reads_the_credits_left(seranking, vendeur):
    sonde = connector_verify.probe_for("seranking")
    assert connector_verify.couverture("seranking") == connector_verify.AUTH_QUOTA
    vendeur.answers.append((200, {"subscription_info": {"status": "active", "units_left": 4200}}))
    assert sonde({"key": "k"}, {}) == {"quota": {"restant": 4200, "unite": "credits", "seuil": 1}}
    assert essai.envoyee(vendeur.requests[-1])["headers"]["authorization"] == "Token k"
    vendeur.answers.append((200, {"subscription_info": {"status": "active", "units_left": 0}}))
    with pytest.raises(connector_verify.QuotaEpuise):
        sonde({"key": "k"}, {})
    vendeur.answers.append((403, {"message": "Incorrect token"}))
    with pytest.raises(connector_verify.NonAutorise):
        sonde({"key": "k"}, {})


def test_seranking_lists_come_back_reduced_to_what_an_agent_reads(seranking, vendeur):
    """seranking 1.1.0: a list of backlinks keeps its declared keys only; a keyword search keeps its `total` and
    loses each keyword's history trend."""
    outils, _ = seranking
    vendeur.answers.append((200, {"backlinks": [{"url_from": "https://a.example.test/", "url_to": "https://example.com/",
                                                 "anchor": "oto", "inlink_rank": 3, "ip_from": "192.0.2.1"}]}))
    rendu = _appel(outils["seranking_act"], op="list_backlinks", target="example.com", mode="domain", limit=10)
    assert "ip_from" not in json.dumps(rendu) and "url_from" in json.dumps(rendu)
    vendeur.answers.append((200, {"total": 42, "keywords": [{"keyword": "crm", "volume": 900,
                                                             "history_trend": {"2026-10": 880}}]}))
    rendu = _appel(outils["seranking_act"], op="similar_keywords", source="fr", keyword="crm", limit=10)
    assert rendu["total"] == 42 and "history_trend" not in json.dumps(rendu) and "volume" in json.dumps(rendu)


# --- HeyReach and Instantly: one key each, a read side and an act side that reaches people --------------------------


@pytest.fixture
def prospection(vendeur, monkeypatch):
    """The two real descriptions mounted as the registry inscribes them, the caller's key by `resolve_api_key`."""
    monkeypatch.setattr(decrits.access, "resolve_api_key", lambda nom, *a, **k: (f"key-of-{nom}", False))
    outils = {}
    for nom in ("heyreach", "instantly"):
        outils.update({t.name: t for t in decrits.monter(FastMCP(nom), nom, descriptions.charger(nom))})
    yield outils
    for nom in ("heyreach", "instantly"):
        connector_verify._REGISTRY.pop(nom, None)
        connector_verify._COUVERTURE.pop(nom, None)


@pytest.mark.parametrize("nom", ["heyreach", "instantly"])
def test_outreach_connectors_are_inscribed_with_the_customers_key(nom):
    c = providers.REGISTRY[nom]
    assert (c.namespaces, c.auth_modes, c.secret_kind, c.keyed, c.decrit) == (
        (nom,), frozenset({"byo_user", "byo_org"}), "api_key", True, True)
    assert descriptions.refus_de_montage(descriptions.charger(nom)) == []


def test_outreach_what_reaches_people_is_on_the_act_side(prospection):
    """Every function that sends, starts outreach or destroys is an op of `<ns>_act`, declared by the description's
    class and effect; the reading side reads only."""
    assert {"heyreach", "heyreach_act", "instantly", "instantly_act"} <= set(prospection)
    for nom in ("heyreach", "instantly"):
        assert prospection[nom].annotations == LECTURE and prospection[f"{nom}_act"].annotations == ACTE
        assert effets.EFFETS[f"{nom}_act"] == descriptions.effets(descriptions.charger(nom))[f"{nom}_act"]
    assert "send_message" in effets.EFFETS["heyreach_act"]["envoyer"].split()
    assert "stop_lead_in_campaign" in effets.EFFETS["heyreach_act"]["detruire"].split()
    assert "reply_to_email" in effets.EFFETS["instantly_act"]["envoyer"].split()
    assert "move_leads" in effets.EFFETS["instantly_act"]["detruire"].split()


def test_heyreach_lists_one_page_by_offset_each_item_projected(prospection, vendeur):
    """heyreach 1.0.1: the page is `items`, each item keeps its declared keys; `totalCount` is not served, the next page
    is `offset` + `limit`."""
    vendeur.answers.append((200, {"totalCount": 1, "items": [
        {"id": 1001, "name": "Q4", "status": "IN_PROGRESS", "excludeListsIds": [7], "campaignAccountIds": [3001]}]}))
    rendu = _appel(prospection["heyreach"], op="list_campaigns", limit=50, offset=50, statuses=["IN_PROGRESS"])
    assert "excludeListsIds" not in json.dumps(rendu) and "totalCount" not in json.dumps(rendu)
    assert "Q4" in json.dumps(rendu)
    envoi = essai.envoyee(vendeur.requests[0])
    assert (envoi["method"], envoi["url"]) == ("POST", "https://api.heyreach.io/api/public/campaign/GetAll")
    assert envoi["headers"]["x-api-key"] == "key-of-heyreach"
    assert envoi["body"] == {"limit": 50, "offset": 50, "statuses": ["IN_PROGRESS"]}


def test_instantly_move_leads_answers_its_job_projected(prospection, vendeur):
    """instantly 1.0.1: `move_leads` does not paginate — its `limit` bounds the leads moved, sent as is — and its
    answer, a background job, keeps its declared keys."""
    vendeur.answers.append((200, {"id": "job-1", "type": "move-leads", "status": "pending", "progress": 0,
                                  "workspace_id": "ws-1", "data": {"secret_like": "x"}}))
    rendu = _appel(prospection["instantly_act"], op="move_leads", campaign="0199a1b2-c3d4-7e5f-8a9b-0c1d2e3f4a5b",
                   to_list_id="0199a1b2-c3d4-7e5f-8a9b-0c1d2e3f4a5d", limit=25)
    assert rendu == {"id": "job-1", "type": "move-leads", "status": "pending", "progress": 0}
    envoi = essai.envoyee(vendeur.requests[0])
    assert (envoi["method"], envoi["url"]) == ("POST", "https://api.instantly.ai/api/v2/leads/move")
    assert envoi["headers"]["authorization"] == "Bearer key-of-instantly"
    assert envoi["body"]["limit"] == 25 and len(vendeur.requests) == 1


# --- Skipcall: one workspace key (bearer), call lists and their results, writes on the act side ---------------------

_SKIPCALL_LIT = ["get_me", "list_workspaces", "list_workspace_members", "list_users", "list_phone_numbers", "list_tags",
                 "list_custom_fields", "list_contacts", "get_contact", "list_contact_notes", "get_contacts_bulk_job",
                 "list_tasks", "list_calls", "get_call", "get_call_transcription", "list_call_summaries",
                 "search_calls", "list_sequences", "get_sequence", "get_sequence_stats", "list_sequence_contacts",
                 "get_sequence_bulk_job", "get_activity_overview", "get_team_performance", "get_call_stats",
                 "get_call_status_distribution", "get_tag_distribution"]
_SKIPCALL_AGIT = ["create_contact", "update_contact", "upsert_contacts", "add_contact_note", "create_task",
                  "complete_task", "update_call_note", "create_sequence", "rename_sequence", "add_sequence_contacts",
                  "add_sequence_contacts_bulk", "remove_sequence_contacts", "remove_sequence_contacts_bulk",
                  "tag_sequence_contact", "untag_sequence_contact", "archive_sequence", "unarchive_sequence"]


@pytest.fixture
def skipcall(vendeur, monkeypatch):
    """The real description mounted as the registry inscribes it, the caller's key by `resolve_api_key`."""
    monkeypatch.setattr(decrits.access, "resolve_api_key", lambda nom, *a, **k: (f"key-of-{nom}", False))
    yield {t.name: t for t in decrits.monter(FastMCP("skipcall"), "skipcall", descriptions.charger("skipcall"))}
    connector_verify._REGISTRY.pop("skipcall", None)
    connector_verify._COUVERTURE.pop("skipcall", None)


def test_skipcall_is_inscribed_with_the_customers_key():
    c = providers.REGISTRY["skipcall"]
    assert (c.namespaces, c.auth_modes, c.secret_kind, c.keyed, c.decrit) == (
        ("skipcall",), frozenset({"byo_user", "byo_org"}), "api_key", True, True)
    assert [f.name for f in c.credential_fields] == ["key"]
    assert descriptions.refus_de_montage(descriptions.charger("skipcall")) == []
    assert "skipcall" not in providers.DEFAULT_ACTIVE_CONNECTORS


def test_skipcall_writes_are_on_the_act_side_and_leaving_a_sequence_destroys(skipcall):
    """Contacts, notes, tasks and sequences are written by `skipcall_act`; taking contacts out of a sequence drops
    their result tags there and archiving one takes it off the reps' lists (`destroy`). Nothing dials or texts: a rep runs the sequence in Skipcall."""
    assert set(skipcall) == {"skipcall", "skipcall_act"}
    assert skipcall["skipcall"].parameters["properties"]["op"]["enum"] == _SKIPCALL_LIT
    assert skipcall["skipcall_act"].parameters["properties"]["op"]["enum"] == _SKIPCALL_AGIT
    assert (skipcall["skipcall"].annotations, skipcall["skipcall_act"].annotations) == (LECTURE, ACTE)
    assert effets.EFFETS["skipcall_act"] == descriptions.effets(descriptions.charger("skipcall"))["skipcall_act"]
    assert effets.EFFETS["skipcall_act"]["detruire"] == ("remove_sequence_contacts remove_sequence_contacts_bulk "
                                                         "archive_sequence")


def test_skipcall_reads_a_sequences_calls_with_the_bearer_key(skipcall, vendeur):
    """skipcall 1.0.0: the calls of a sequence, their page in `data`, the key as a bearer token, lists by commas."""
    vendeur.answers.append((200, {"data": [{"id": "c-1", "status": "CONNECTED"}], "total": 1, "page": 1,
                                  "limit": 50, "totalPages": 1}))
    rendu = _appel(skipcall["skipcall"], op="list_calls", sequence_id="9b2d4f6a-1c3e-4a5b-8d7f-0e1a2b3c4d5e",
                   tag_ids=["2c1d0e9f-8a7b-4c6d-9e5f-4a3b2c1d0e9f", "16fd2706-8baf-433b-82eb-8c7fada847da"], limit=50)
    assert "c-1" in json.dumps(rendu)
    envoi = essai.envoyee(vendeur.requests[0])
    assert (envoi["method"], envoi["url"]) == ("GET", "https://api-public.skipcall.app/v1/calls")
    assert dict(envoi["query"]) == {"sequenceId": "9b2d4f6a-1c3e-4a5b-8d7f-0e1a2b3c4d5e",
                                    "tagIds": "2c1d0e9f-8a7b-4c6d-9e5f-4a3b2c1d0e9f,16fd2706-8baf-433b-82eb-8c7fada847da",
                                    "limit": "50"}
    assert envoi["headers"]["authorization"] == "Bearer key-of-skipcall"


# --- Metricool: one user token, the planner on the act side, closed until opened ------------------------------------

_METRICOOL_LIT = ["get_account", "list_brands", "list_scheduled_posts", "get_scheduled_post", "prepare_media",
                  "get_best_times", "get_metric_timeline", "get_metric_total", "list_instagram_posts",
                  "list_linkedin_posts"]
_METRICOOL_AGIT = ["create_scheduled_post", "reschedule_post", "delete_scheduled_post"]


@pytest.fixture
def ligne_metricool():
    return {"secret": "key-of-metricool", "meta": {"user_id": "1234567", "verified_at": "2026-12-01"}}


@pytest.fixture
def metricool(vendeur, monkeypatch, ligne_metricool):
    """The real description mounted as the registry inscribes it, on a real vault row: the raw token, as it was set
    before 2.0.0, and the user id in `meta` (`ligne_metricool`)."""
    from oto_mcp import credentials_store
    from oto_mcp.access.resolved_credential import ResolvedCredential
    monkeypatch.setattr(credentials_store, "get_credential_with_meta", lambda *a, **k: ligne_metricool)
    monkeypatch.setattr(decrits.access, "resolve_credential", lambda nom, want, **k: ResolvedCredential(
        nom, ligne_metricool["secret"], False, "user", "user", "u-1"))
    _session_espionnee(vendeur, monkeypatch)
    yield {t.name: t for t in decrits.monter(FastMCP("metricool"), "metricool", descriptions.charger("metricool"))}
    connector_verify._REGISTRY.pop("metricool", None)
    connector_verify._COUVERTURE.pop("metricool", None)


def test_metricool_is_inscribed_with_the_customers_token():
    c = providers.REGISTRY["metricool"]
    assert (c.namespaces, c.auth_modes, c.secret_kind, c.keyed, c.decrit) == (
        ("metricool",), frozenset({"byo_user", "byo_org"}), "fields", False, True)
    assert [(f.name, f.secret, f.required, f.in_meta) for f in c.credential_fields] == [
        ("user_token", True, True, False), ("user_id", False, False, True)]
    assert c.auth_multi_account
    assert descriptions.refus_de_montage(descriptions.charger("metricool")) == []
    assert "metricool" not in providers.DEFAULT_ACTIVE_CONNECTORS


def test_metricool_what_goes_out_to_the_public_is_on_the_act_side(metricool):
    """Scheduling or rescheduling a post publishes it at its date (`send`); deleting one is `destroy`. Copying a media
    into Metricool's storage stays on the read side (`act: false`)."""
    assert set(metricool) == {"metricool", "metricool_act"}
    assert metricool["metricool"].parameters["properties"]["op"]["enum"] == _METRICOOL_LIT
    assert metricool["metricool_act"].parameters["properties"]["op"]["enum"] == _METRICOOL_AGIT
    assert (metricool["metricool"].annotations, metricool["metricool_act"].annotations) == (SIMULATION, ACTE)
    assert effets.EFFETS["metricool_act"] == {"envoyer": "create_scheduled_post reschedule_post",
                                              "detruire": "delete_scheduled_post"}


def test_metricool_calls_with_the_token_header_and_strips_the_creator(metricool, vendeur):
    vendeur.answers.append((200, {"data": [{"id": 98765, "text": "Our guide", "creatorUserMail": "someone@example.com",
                                            "postApprovalData": {"approvalStatus": "PENDING"}}]}))
    rendu = _appel(metricool["metricool"], op="list_scheduled_posts", blog_id=7654321,
                   start="2026-12-01T00:00:00", end="2026-12-31T23:59:59", timezone="Europe/Paris")
    assert rendu == {"data": [{"id": 98765, "text": "Our guide"}]}
    envoi = essai.envoyee(vendeur.requests[0])
    assert (envoi["method"], envoi["url"]) == ("GET", "https://app.metricool.com/api/v2/scheduler/posts")
    assert dict(envoi["query"]) == {"userId": "1234567", "blogId": "7654321", "start": "2026-12-01T00:00:00",
                                    "end": "2026-12-31T23:59:59", "timezone": "Europe/Paris"}
    assert envoi["headers"]["x-mc-auth"] == "key-of-metricool"


@pytest.fixture
def ranges(monkeypatch):
    """What the reader keeps in `meta`; the write itself is played on a real base (`test_reglages_appris_live`)."""
    gardes = []
    monkeypatch.setattr(decrits.reglages_appris, "ranger", lambda nom, ligne, secrets, valeurs: gardes.append(
        (ligne, secrets, valeurs)))
    return gardes


def test_a_metricool_token_set_before_the_user_id_reads_it_and_keeps_it(metricool, vendeur, ligne_metricool, ranges):
    ligne_metricool["meta"] = {}
    vendeur.answers += [(200, {"userId": 1234567}), (200, {"data": []})]
    _appel(metricool["metricool"], op="list_brands")
    sonde, appel = [essai.envoyee(r) for r in vendeur.requests]
    assert (sonde["url"], dict(sonde["query"])) == ("https://app.metricool.com/api/admin/userstatus", {})
    assert (appel["url"], dict(appel["query"])) == (
        "https://app.metricool.com/api/v2/settings/brands", {"userId": "1234567"})
    assert ranges == [(("user", "u-1", ""), {"user_token": "key-of-metricool"}, {"user_id": "1234567"})]


def test_a_metricool_token_refused_while_its_user_id_is_read_is_refused_by_name(
        metricool, vendeur, ligne_metricool, ranges):
    ligne_metricool["meta"] = {}
    vendeur.answers.append((401, {}))
    with pytest.raises(decrits.RefusNomme, match="Metricool rejected the user token"):
        _appel(metricool["metricool"], op="list_brands")
    assert len(vendeur.requests) == 1 and ranges == []


@pytest.mark.parametrize("reponse", [{}, {"userId": None}, {"userId": True}, {"userId": "a b"}])
def test_an_answer_without_a_usable_user_id_asks_for_it(metricool, vendeur, ligne_metricool, ranges, reponse):
    ligne_metricool["meta"] = {}
    vendeur.answers.append((200, reponse))
    with pytest.raises(McpError, match="account lacks user_id"):
        _appel(metricool["metricool"], op="list_brands")
    assert len(vendeur.requests) == 1 and not any(v for _, _, v in ranges)


def test_a_recorded_call_may_still_name_its_own_user_id_never_another(metricool, vendeur):
    vendeur.answers.append((200, {"data": []}))
    _appel(metricool["metricool"], op="list_brands", user_id=1234567)
    assert dict(essai.envoyee(vendeur.requests[0])["query"]) == {"userId": "1234567"}
    with pytest.raises(McpError, match="is a setting of the Metricool account"):
        _appel(metricool["metricool"], op="list_brands", user_id=7654321)
    assert len(vendeur.requests) == 1


def test_the_metricool_user_id_alone_completes_a_token_already_set(ligne_metricool, monkeypatch):
    """The token never has to be typed again, and the vault still holds it raw: the code before 2.0.0 reads it."""
    from oto_mcp import credentials_store
    ligne_metricool["meta"] = {}
    monkeypatch.setattr(credentials_store, "get_credential_with_meta", lambda *a, **k: ligne_metricool)
    assert credentials_store.preparer_pose("org", "42", "metricool", "", fields={"user_id": " 1234567 "}) == (
        "key-of-metricool", {"user_id": "1234567"})
    with pytest.raises(credentials_store.CredentialFieldsInvalid) as refus:
        credentials_store.preparer_pose("org", "42", "metricool", "", fields={"user_id": "a1"})
    assert refus.value.code == "invalid_field_value"


def test_a_new_token_set_alone_leaves_the_user_id_of_the_old_one(ligne_metricool, monkeypatch):
    from oto_mcp import credentials_store
    monkeypatch.setattr(credentials_store, "get_credential_with_meta", lambda *a, **k: ligne_metricool)
    assert credentials_store.preparer_pose("org", "42", "metricool", "", api_key="key-2") == ("key-2", {})
    assert credentials_store.preparer_pose("org", "42", "metricool", "", fields={
        "user_token": "key-2", "user_id": "7654321"}) == ("key-2", {"user_id": "7654321"})


def test_the_metricool_probe_refuses_the_user_id_of_another_token(metricool, vendeur, ranges):
    vendeur.answers += [(200, {"userId": 7654321})] * 2
    with pytest.raises(RuntimeError, match="user_id is not the one of this token"):
        connector_verify._REGISTRY["metricool"]({"user_token": "key-1"}, {"user_id": "1234567"})
    assert ranges == []
    connector_verify._REGISTRY["metricool"]({"user_token": "key-1", "user_id": ""}, {}, ("org", "42", ""))
    assert ranges == [(("org", "42", ""), {"user_token": "key-1"}, {"user_id": "7654321"})]


#: The connectors whose settings live in `meta`, one by one: a new one is read by hand first (a setting there is in
#: clear, beside a key kept raw).
_REGLAGES_EN_META = {"metricool"}


def test_the_settings_kept_in_meta_are_a_closed_list():
    assert {c.name for c in descriptions.inscrits() if any(
        f.in_meta for f in c.secret_fields)} == _REGLAGES_EN_META


def test_the_metricool_probe_reads_the_user_id_beside_the_token(metricool, vendeur):
    vendeur.answers += [(200, {"userId": 1234567})] * 2
    connector_verify._REGISTRY["metricool"]({"user_token": "key-1"}, {"user_id": "1234567"})
    connector_verify._REGISTRY["metricool"]({"user_token": "key-1", "user_id": "1234567"}, {})
    assert [essai.envoyee(r)["headers"]["x-mc-auth"] for r in vendeur.requests] == ["key-1", "key-1"]


# --- a login and a password, and the platform key (11/11/2026) ------------------------------------------------------


def _basique() -> dict:
    """`essai` with a login and a password (`basic`), and a platform key."""
    d = essai.description()
    d["connector"]["auth"] = {"kind": "basic", "username": "login", "password": "password"}
    d["connector"]["credential"] = [{"name": "login", "label": "Login", "secret": False},
                                    {"name": "password", "label": "Password", "secret": True}]
    d["connector"]["modes"] = ["byo_user", "byo_org", "platform"]
    d["functions"][1]["cost"] = {"per": "request", "quantity": 5000, "unit": "microdollars",
                                 "settle": {"path": "cost", "scale": 1000000}}
    return d


class _Resolu:
    """What `access.resolve_credential` returns, reduced to what the reader reads."""

    def __init__(self, fields: dict, is_platform: bool):
        self.fields, self.is_platform = fields, is_platform


@pytest.fixture
def basique(vendeur, monkeypatch):
    """`essai` in `basic`, mounted; `resolve_credential` answers `etat["rc"]` and notes what it was asked."""
    etat = {"rc": _Resolu({"login": "login-0", "password": "pass-0"}, False), "demandes": []}

    def resoudre(nom, want="auto", *a, **k):
        etat["demandes"].append((nom, want))
        return etat["rc"]
    monkeypatch.setattr(decrits.access, "resolve_credential", resoudre)
    monkeypatch.setattr("oto.connectors.cost._declared",
                        lambda c, f: {"cost": _basique()["functions"][1]["cost"]} if f == "list_things" else {})
    outils = {t.name: t for t in decrits.monter(FastMCP("essai"), "essai", _basique())}
    yield outils, etat
    connector_verify._REGISTRY.pop("essai", None)
    connector_verify._COUVERTURE.pop("essai", None)


def _avec_releve(fn):
    from oto_mcp import session_org
    releve: dict = {}
    jeton = session_org.set_call_trace(releve)
    try:
        return fn(), releve
    finally:
        session_org.reset_call_trace(jeton)


def test_a_login_and_a_password_are_sent_as_basic_auth(basique, vendeur):
    import base64
    outils, etat = basique
    vendeur.answers.append((200, {"id": 7, "credits": 3}))
    assert _appel(outils["essai"], op="get_account") == {"id": 7, "credits": 3}
    assert etat["demandes"] == [("essai", "auto")]
    attendu = "Basic " + base64.b64encode(b"login-0:pass-0").decode()
    assert essai.envoyee(vendeur.requests[0])["headers"]["authorization"] == attendu


def test_a_credential_without_its_password_is_refused_before_sending(basique, vendeur):
    outils, etat = basique
    etat["rc"] = _Resolu({"login": "login-0"}, False)
    with pytest.raises(McpError, match="lacks password"):
        _appel(outils["essai"], op="get_account")
    assert vendeur.requests == []


def test_each_call_notes_the_quantity_its_cost_settles(basique, vendeur):
    """`settle.scale`: 0.0126 USD read in the answer is 12600 microdollars; a function without cost notes 0, never
    NULL; a refused call notes nothing."""
    outils, _ = basique
    vendeur.answers.append((200, {"data": [{"id": 1}], "cost": 0.0126}))
    _, releve = _avec_releve(lambda: _appel(outils["essai"], op="list_things", limit=10))
    assert releve["quantity"] == 12600
    vendeur.answers.append((200, {"id": 7, "credits": 3}))
    _, releve = _avec_releve(lambda: _appel(outils["essai"], op="get_account"))
    assert releve["quantity"] == 0
    from oto_mcp import session_org
    vendeur.answers.append((404, {}))
    releve = {}
    jeton = session_org.set_call_trace(releve)
    try:
        with pytest.raises(decrits.RefusNomme):
            _appel(outils["essai"], op="get_thing", thing_id=1)
    finally:
        session_org.reset_call_trace(jeton)
    assert "quantity" not in releve


def test_the_probe_function_is_refused_on_the_platform_key(basique, vendeur):
    """The probe reads the account itself: on the shared key, the platform's account — refused, nothing sent. The
    other functions are served on it."""
    outils, etat = basique
    etat["rc"] = _Resolu({"login": "platform-login", "password": "platform-pass"}, True)
    with pytest.raises(McpError, match="shared platform key"):
        _appel(outils["essai"], op="get_account")
    assert vendeur.requests == []
    vendeur.answers.append((200, {"data": [], "cost": 0}))
    assert _appel(outils["essai"], op="list_things", limit=10)["items"] == []


def test_the_probe_of_a_login_and_a_password_reads_both_fields(basique, vendeur):
    import base64
    sonde = connector_verify.probe_for("essai")
    vendeur.answers.append((200, {"id": 7, "credits": 3}))
    assert sonde({"login": "l", "password": "p"}, {}) == {"quota": {"restant": 3, "unite": "credits", "seuil": 1}}
    assert essai.envoyee(vendeur.requests[-1])["headers"]["authorization"] == (
        "Basic " + base64.b64encode(b"l:p").decode())


@pytest.mark.parametrize("champs", [
    [{"name": "login", "label": "L", "secret": True}, {"name": "password", "label": "P", "secret": True}],
    [{"name": "login", "label": "L", "secret": False}, {"name": "password", "label": "P", "secret": False}],
    [{"name": "login", "label": "L", "secret": False}, {"name": "password", "label": "P", "secret": True},
     {"name": "extra", "label": "E", "secret": True}],
    [{"name": "login", "label": "L", "secret": False},
     {"name": "password", "label": "P", "secret": True, "holder": "host"}],
])
def test_basic_is_served_only_as_a_login_and_a_password_of_the_account(champs):
    d = _basique()
    d["connector"]["credential"] = champs
    with pytest.raises(descriptions.DescriptionNonServie, match="nor its login and password"):
        decrits.monter(FastMCP("x"), "essai", d)


def test_decrit_reads_a_login_and_a_password_and_the_platform_choices(monkeypatch):
    from oto_mcp.providers._model import _decrit
    monkeypatch.setattr(descriptions, "charger", lambda nom: _basique())
    aide = {"login": "where the login is", "password": "where the password is"}
    c = _decrit("essai", help="h", href="https://example.test", key_help=aide, platform_key_open=False,
                default_quota=0)
    assert (c.keyed, c.secret_kind, c.decrit, c.platform_key_open, c.default_quota) == (
        False, "fields", True, False, 0)
    assert "platform" in c.auth_modes
    assert [(f.name, f.label, f.secret, f.help) for f in c.secret_fields] == [
        ("login", "Login", False, "where the login is"), ("password", "Password", True, "where the password is")]
    with pytest.raises(ValueError, match="`platform_key_open` and `default_quota` are to be given"):
        _decrit("essai", help="h", href="https://example.test", key_help=aide)
    with pytest.raises(ValueError, match="names the help of each credential field"):
        _decrit("essai", help="h", href="https://example.test", key_help="one help", platform_key_open=False,
                default_quota=0)
    monkeypatch.setattr(descriptions, "charger", lambda nom: essai.description())
    with pytest.raises(ValueError, match="no mode platform"):
        _decrit("essai", help="h", href="https://example.test", key_help="k", platform_key_open=True,
                default_quota=5)


# --- DataForSEO, served from its description since 11/11/2026 ------------------------------------------------------


@pytest.fixture
def dataforseo(vendeur, monkeypatch):
    """The real description mounted as the registry inscribes it; `resolve_credential` answers `etat["rc"]`."""
    etat = {"rc": _Resolu({"login": "login-not-real", "password": "pass-not-real"}, False)}
    monkeypatch.setattr(decrits.access, "resolve_credential", lambda nom, *a, **k: etat["rc"])
    outils = {t.name: t for t in decrits.monter(FastMCP("dataforseo"), "dataforseo",
                                                descriptions.charger("dataforseo"))}
    yield outils, etat
    connector_verify._REGISTRY.pop("dataforseo", None)
    connector_verify._COUVERTURE.pop("dataforseo", None)


def _tache(resultat: list, cout: float = 0.0126, code: int = 20000) -> dict:
    return {"status_code": 20000, "cost": cout, "tasks": [
        {"id": "t-1", "status_code": code, "status_message": "Ok.", "cost": cout, "path": ["v3"], "data": {},
         "time": "0.1 sec.", "result": resultat}]}


def test_dataforseo_is_inscribed_as_the_hand_written_entry_was():
    """The two fields under the same names (`login` not secret, `password` secret) and the same JSON pack: every
    credential already posted (byo_user, byo_org, the platform key) unpacks unchanged."""
    from oto_mcp import credentials_store
    c = providers.REGISTRY["dataforseo"]
    assert (c.namespaces, c.auth_modes, c.secret_kind, c.keyed, c.decrit) == (
        ("dataforseo",), frozenset({"byo_user", "byo_org", "platform"}), "fields", False, True)
    assert (c.platform_key_open, c.default_quota, c.modules) == (False, 0, ())
    assert [(f.name, f.label, f.secret) for f in c.secret_fields] == [
        ("login", "API login", False), ("password", "API password", True)]
    pose = credentials_store.pack_secret("dataforseo", {"login": "l", "password": "p"})
    assert json.loads(pose) == {"login": "l", "password": "p"}
    assert credentials_store.unpack_secret("dataforseo", pose) == {"login": "l", "password": "p"}
    assert descriptions.refus_de_montage(descriptions.charger("dataforseo")) == []


def test_dataforseo_serves_one_tool_that_simulates(dataforseo):
    outils, _ = dataforseo
    assert set(outils) == {"dataforseo"}
    ops = outils["dataforseo"].parameters["properties"]["op"]["enum"]
    assert len(ops) == 62 and {"keyword_overview", "domain_technologies", "user_data", "serp_organic_post",
                               "serp_organic_get", "goto_url_resolve"} <= set(ops)
    assert outils["dataforseo"].annotations == SIMULATION
    assert effets.EFFETS["dataforseo"]["ecrire"] == "onpage_crawl_start serp_organic_post google_reviews_post"
    assert effets_recette.classer("dataforseo", "keyword_overview") == "lire"


def test_dataforseo_sends_one_task_with_basic_auth_and_bills_its_real_cost(dataforseo, vendeur):
    import base64
    outils, _ = dataforseo
    vendeur.answers.append((200, _tache([{"items": [{"keyword": "crm"}]}])))
    rendu, releve = _avec_releve(lambda: _appel(outils["dataforseo"], op="keyword_overview", keywords=["crm"],
                                                location_code=2250, language_code="fr"))
    envoi = essai.envoyee(vendeur.requests[0])
    assert (envoi["method"], envoi["url"]) == (
        "POST", "https://api.dataforseo.com/v3/dataforseo_labs/google/keyword_overview/live")
    assert envoi["body"] == [{"keywords": ["crm"], "location_code": 2250, "language_code": "fr"}]
    assert envoi["headers"]["authorization"] == "Basic " + base64.b64encode(b"login-not-real:pass-not-real").decode()
    assert releve["quantity"] == 12600
    assert rendu["tasks"][0]["result"] == [{"items": [{"keyword": "crm"}]}] and "data" not in rendu["tasks"][0]


def test_dataforseo_names_an_error_carried_in_a_200(dataforseo, vendeur):
    outils, _ = dataforseo
    e = _refus(outils["dataforseo"], vendeur, (200, {"status_code": 40200, "status_message": "Payment required."}),
               op="domain_technologies", target="example.com")
    assert (e.code, e.retryable, e.marks_account) == ("balance_exhausted", False, "quota_exhausted")
    e = _refus(outils["dataforseo"], vendeur, (200, _tache(None, cout=0, code=40104)),
               op="domain_technologies", target="example.com")
    assert e.code == "account_not_verified"


def test_dataforseo_reads_the_balance_of_its_own_key_never_of_the_shared_one(dataforseo, vendeur):
    outils, etat = dataforseo
    vendeur.answers.append((200, _tache([{"login": "login-0", "money": {"balance": 10.5}}], cout=0)))
    assert _appel(outils["dataforseo"], op="user_data")["tasks"][0]["result"][0]["money"] == {"balance": 10.5}
    etat["rc"] = _Resolu({"login": "platform-login", "password": "platform-pass"}, True)
    with pytest.raises(McpError, match="shared platform key"):
        _appel(outils["dataforseo"], op="user_data")
    vendeur.answers.append((200, _tache([{"technologies": {}}], cout=0.012)))
    _appel(outils["dataforseo"], op="domain_technologies", target="example.com")


def test_dataforseo_probe_raises_on_an_account_run_dry(dataforseo, vendeur):
    """The probe promises the quota (`balance`, min 1 USD): an account whose balance is under it, or that DataForSEO
    refuses for its balance (40200, under HTTP 200), raises `QuotaEpuise` — never a green probe; a refused login is
    `NonAutorise`; a funded account reads its balance."""
    import base64
    sonde = connector_verify.probe_for("dataforseo")
    assert connector_verify.couverture("dataforseo") == connector_verify.AUTH_QUOTA
    champs = {"login": "l", "password": "p"}

    def compte(solde):
        return (200, _tache([{"login": "l", "money": {"balance": solde, "total": 50}}], cout=0))
    vendeur.answers.append(compte(10.5))
    assert sonde(champs, {}) == {"quota": {"restant": 10.5, "unite": "USD", "seuil": 1}}
    envoi = essai.envoyee(vendeur.requests[-1])
    assert (envoi["method"], envoi["url"]) == ("GET", "https://api.dataforseo.com/v3/appendix/user_data")
    assert envoi["headers"]["authorization"] == "Basic " + base64.b64encode(b"l:p").decode()
    vendeur.answers.append(compte(0.4))
    with pytest.raises(connector_verify.QuotaEpuise):
        sonde(champs, {})
    vendeur.answers.append((200, {"status_code": 40200, "status_message": "Payment required.", "tasks": []}))
    with pytest.raises(connector_verify.QuotaEpuise):
        sonde(champs, {})
    vendeur.answers.append((200, {"status_code": 40100, "status_message": "Not authorized.", "tasks": []}))
    with pytest.raises(connector_verify.NonAutorise):
        sonde(champs, {})


def test_dataforseo_old_tool_names_refuse_naming_the_new_call():
    from oto_mcp import outils_retires
    for r in outils_retires.RENOMMAGES_DECRITS:
        assert r.op in {f["name"] for f in descriptions.charger("dataforseo")["functions"]}, r
        message = outils_retires.retrait(r.ancien).message
        assert f'`{r.outil}(op="{r.op}"' in message and "11/11/2026" in message, r
    assert outils_retires.retrait("dataforseo") is None


# --- Demodesk: one key, read only, the signed video link never served --------------------------------------------


_DEMODESK_LIT = ["get_current_user", "list_users", "list_meetings", "list_recordings", "get_recording",
                 "get_transcript", "get_transcripts", "list_summaries", "list_scorecards"]


@pytest.fixture
def demodesk(vendeur, monkeypatch):
    """The real description mounted as the registry inscribes it, the caller's key resolved by `resolve_api_key`."""
    monkeypatch.setattr(decrits.access, "resolve_api_key", lambda nom, *a, **k: (f"key-of-{nom}", False))
    outils = {t.name: t for t in decrits.monter(FastMCP("demodesk"), "demodesk", descriptions.charger("demodesk"))}
    yield outils
    connector_verify._REGISTRY.pop("demodesk", None)
    connector_verify._COUVERTURE.pop("demodesk", None)


def test_demodesk_is_inscribed_with_the_customers_key():
    c = providers.REGISTRY["demodesk"]
    assert (c.namespaces, c.auth_modes, c.secret_kind, c.keyed, c.decrit) == (
        ("demodesk",), frozenset({"byo_user", "byo_org"}), "api_key", True, True)
    assert [(f.name, f.secret) for f in c.secret_fields] == [("key", True)]
    assert descriptions.refus_de_montage(descriptions.charger("demodesk")) == []


def test_demodesk_serves_one_reading_tool_and_no_act(demodesk):
    assert set(demodesk) == {"demodesk"}
    assert demodesk["demodesk"].parameters["properties"]["op"]["enum"] == _DEMODESK_LIT
    assert demodesk["demodesk"].annotations == LECTURE
    assert "demodesk_act" not in effets.EFFETS
    assert effets_recette.classer("demodesk", "get_transcript") == "lire"


def test_demodesk_filters_recordings_with_the_bearer_key(demodesk, vendeur):
    vendeur.answers.append((200, {"data": [{"recordingToken": "d0584dc4e31be4a0", "name": "Discovery call",
                                            "temporaryDirectUrl": "https://media.example.test/v.mp4?token=t"}],
                                  "meta": {"hasNext": False, "limit": 100, "nextCursor": None}}))
    rendu = _appel(demodesk["demodesk"], op="list_recordings", hosts=["me"], attendee_domains=["example.com"],
                   postprocessing_statuses=["done"])
    assert "media.example.test" not in json.dumps(rendu) and "Discovery call" in json.dumps(rendu)
    envoi = essai.envoyee(vendeur.requests[0])
    assert (envoi["method"], envoi["url"]) == ("GET", "https://demodesk.com/api/v2/recordings")
    assert envoi["query"] == [("filter[host_in][]", "me"), ("filter[attendee_domain_in][]", "example.com"),
                              ("filter[postprocessing_status_in][]", "done")]
    assert envoi["headers"]["authorization"] == "Bearer key-of-demodesk"


def test_demodesk_reads_transcripts_in_one_batch(demodesk, vendeur):
    vendeur.answers.append((200, {"data": [{"recordingToken": "d0584dc4e31be4a0", "status": "ready",
                                            "transcript": {"language": "en", "text": "Host:\nHello."}}],
                                  "meta": {"requestedCount": 1}}))
    rendu = _appel(demodesk["demodesk"], op="get_transcripts", tokens=["d0584dc4e31be4a0"], format="plaintext")
    assert rendu["data"][0]["transcript"]["text"] == "Host:\nHello."
    envoi = essai.envoyee(vendeur.requests[0])
    assert (envoi["method"], envoi["url"]) == ("POST", "https://demodesk.com/api/v2/transcripts/batch")
    assert envoi["body"] == {"recordingTokens": ["d0584dc4e31be4a0"], "format": "plaintext"}


def test_demodesk_names_a_refused_key_and_a_hidden_recording(demodesk, vendeur):
    e = _refus(demodesk["demodesk"], vendeur, (401, {"error": {"code": "unauthorized", "message": "Invalid"}}),
               op="get_current_user")
    assert e.code == "key_refused" and error_taxonomy.credential_rejected_in_chain(e)
    e = _refus(demodesk["demodesk"], vendeur, (404, {"error": {"code": "not_found", "message": "Not found"}}),
               op="get_recording", token="d0584dc4e31be4a0")
    assert (e.code, e.status_code) == ("not_found", 404) and not error_taxonomy.credential_rejected_in_chain(e)


def test_demodesk_probe_reads_who_the_key_is(demodesk, vendeur):
    sonde = connector_verify.probe_for("demodesk")
    vendeur.answers.append((200, {"data": {"id": "1", "email": "rep@example.test"}}))
    sonde({"key": "k"}, {})
    envoi = essai.envoyee(vendeur.requests[-1])
    assert (envoi["url"], envoi["headers"]["authorization"]) == ("https://demodesk.com/api/v2/me", "Bearer k")
    vendeur.answers.append((401, {"error": {"message": "Invalid"}}))
    with pytest.raises(connector_verify.NonAutorise):
        sonde({"key": "k"}, {})


# --- Alma: one merchant key per named account of the org, read only, closed until opened ----------------------------

_ALMA_LIT = ["list_payments", "get_payment", "list_balance_transactions"]


@pytest.fixture
def alma(vendeur, monkeypatch):
    """The real description mounted as the registry inscribes it, the org's key resolved by `resolve_api_key`."""
    monkeypatch.setattr(decrits.access, "resolve_api_key", lambda nom, *a, **k: (f"key-of-{nom}", False))
    yield {t.name: t for t in decrits.monter(FastMCP("alma"), "alma", descriptions.charger("alma"))}
    connector_verify._REGISTRY.pop("alma", None)
    connector_verify._COUVERTURE.pop("alma", None)


def test_alma_is_inscribed_at_the_org_tier_with_named_accounts():
    """`byo_org` only, no platform key; a single stored key, hence multi-account by derivation (one named account per
    merchant account), served as such on its card. Closed by default."""
    c = providers.REGISTRY["alma"]
    assert (c.namespaces, c.auth_modes, c.secret_kind, c.keyed, c.decrit) == (
        ("alma",), frozenset({"byo_org"}), "api_key", True, True)
    assert [(f.name, f.secret) for f in c.secret_fields] == [("key", True)]
    assert descriptions.refus_de_montage(descriptions.charger("alma")) == []
    assert (c.cardinality, c.auth_multi_account, c.auth["cardinality"]) == ("", True, "multi_account")
    assert providers.is_org_shareable("alma") and not providers.is_byo_user("alma")
    assert providers.org_secret_meta("alma", None) == (None, None)
    assert "alma" not in providers.DEFAULT_ACTIVE_CONNECTORS


def test_alma_serves_one_reading_tool_and_no_act(alma):
    assert set(alma) == {"alma"}
    assert alma["alma"].parameters["properties"]["op"]["enum"] == _ALMA_LIT
    assert alma["alma"].annotations == LECTURE
    assert "alma_act" not in effets.EFFETS
    assert effets_recette.classer("alma", "list_payments") == "lire"


def test_alma_lists_payments_with_its_auth_header_and_strips_the_customer(alma, vendeur):
    vendeur.answers.append((200, {"data": [{
        "id": "payment_0", "purchase_amount": 120000, "kind": "P3X",
        "customer": {"first_name": "Jane", "email": "jane@example.test"},
        "billing_address": {"line1": "1 rue de Test"}, "seller": {"email": "seller@example.test"},
        "custom_data": {"invoice": "inv-0"}, "url": "https://pay.example.test/payment_0",
        "orders": [{"id": "order_0", "merchant_reference": "inv-0", "customer_url": "https://shop.example.test/o/0"}],
    }], "has_more": False}))
    rendu = _appel(alma["alma"], op="list_payments", created_after=1790805600, state="paid", limit=100)
    assert "example.test" not in json.dumps(rendu)
    assert rendu["items"] == [{"id": "payment_0", "purchase_amount": 120000, "kind": "P3X",
                               "orders": [{"id": "order_0", "merchant_reference": "inv-0"}]}]
    envoi = essai.envoyee(vendeur.requests[0])
    assert (envoi["method"], envoi["url"]) == ("GET", "https://api.getalma.eu/v1/payments")
    assert dict(envoi["query"]) == {"created_after": "1790805600", "state": "paid", "limit": "100"}
    assert envoi["headers"]["authorization"] == "Alma-Auth key-of-alma"


def test_alma_names_a_refused_key(alma, vendeur):
    e = _refus(alma["alma"], vendeur, (401, {"error": "unauthorized"}), op="get_payment",
               payment_id="payment_11aaaa")
    assert e.code == "key_refused" and error_taxonomy.credential_rejected_in_chain(e)


def test_alma_probe_lists_the_latest_payments(alma, vendeur):
    sonde = connector_verify.probe_for("alma")
    vendeur.answers.append((200, {"data": [], "has_more": False}))
    sonde({"key": "k"}, {})
    envoi = essai.envoyee(vendeur.requests[-1])
    assert (envoi["url"], envoi["headers"]["authorization"]) == ("https://api.getalma.eu/v1/payments", "Alma-Auth k")
    vendeur.answers.append((401, {}))
    with pytest.raises(connector_verify.NonAutorise):
        sonde({"key": "k"}, {})


# --- the settings of an account (23/11/2026): an address beside the key ---------------------------------------------


def _a_reglage() -> dict:
    """`essai` on an address its account sets (`url`), cited by `base_url`."""
    d = essai.description()
    d["connector"]["base_url"] = "{instance_url}/api"
    d["connector"]["settings"] = [{"name": "instance_url", "label": "Instance address", "type": "url"}]
    return d


def _resoudre_vers(adresse: str):
    import socket

    def resolver(host, port, *args, **kwargs):
        return [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", (adresse, port))]
    return resolver


def _session_espionnee(vendeur, monkeypatch) -> list:
    """The guarded session the reader asks for (`egress_transport.session`), noted, and served by the fake vendor:
    the guard at the connection is proved on the real transport in `tests/test_egress_guard.py`."""
    demandees: list = []

    def session(**kw):
        demandees.append(kw)
        return vendeur.session()
    monkeypatch.setattr(decrits.egress_transport, "session", session)
    return demandees


@pytest.fixture
def a_reglage(vendeur, monkeypatch):
    """`essai` on an address, mounted; `resolve_credential_fields` answers `etat["champs"]`, the instance resolves to
    a public address (the engine's guard, no network); the guarded sessions asked for in `etat["sessions"]`."""
    from oto.tools.common import url_guard
    etat = {"champs": {"api_key": "key-0", "instance_url": "https://send.example.test"}, "demandes": [],
            "sessions": _session_espionnee(vendeur, monkeypatch)}

    def resoudre(nom, *a, **k):
        etat["demandes"].append(nom)
        return dict(etat["champs"])
    monkeypatch.setattr(decrits.access, "resolve_credential_fields", resoudre)
    monkeypatch.setattr(decrits.access, "resolve_api_key", lambda *a, **k: pytest.fail("a key alone is not read"))
    monkeypatch.setattr(url_guard.socket, "getaddrinfo", _resoudre_vers("93.184.216.34"))
    outils = {t.name: t for t in decrits.monter(FastMCP("essai"), "essai", _a_reglage())}
    yield outils, etat
    connector_verify._REGISTRY.pop("essai", None)
    connector_verify._COUVERTURE.pop("essai", None)


def test_decrit_keeps_a_setting_as_a_field_of_the_record(monkeypatch):
    """The key and the address are one record (`secret_kind="fields"`), the key under the description's name, the
    address not secret, its help from `settings_help`; a setting without its help, or a help without a setting,
    raises at import."""
    from oto_mcp.providers._model import _decrit
    monkeypatch.setattr(descriptions, "charger", lambda nom: _a_reglage())
    c = _decrit("essai", help="h", href="https://example.test", key_help="the token",
                settings_help={"instance_url": "the address you log in to"})
    assert (c.keyed, c.secret_kind, c.decrit) == (False, "fields", True)
    assert [(f.name, f.label, f.secret, f.help, f.required) for f in c.secret_fields] == [
        ("api_key", "Essai API key", True, "the token", True),
        ("instance_url", "Instance address", False, "the address you log in to", True)]
    with pytest.raises(ValueError, match="`settings_help` names the help of each setting"):
        _decrit("essai", help="h", href="https://example.test", key_help="the token")
    monkeypatch.setattr(descriptions, "charger", lambda nom: essai.description())
    with pytest.raises(ValueError, match="no setting in the description"):
        _decrit("essai", help="h", href="https://example.test", key_help="k", settings_help={"x": "y"})


def test_settings_in_meta_never_hold_an_address_nor_go_without_a_setting(monkeypatch):
    from oto_mcp.providers._model import _decrit
    monkeypatch.setattr(descriptions, "charger", lambda nom: _a_reglage())
    with pytest.raises(ValueError, match="never an address"):
        _decrit("essai", help="h", href="https://example.test", key_help="k", settings_in_meta=True,
                settings_help={"instance_url": "the address you log in to"})
    monkeypatch.setattr(descriptions, "charger", lambda nom: essai.description())
    with pytest.raises(ValueError, match="no `settings_in_meta`"):
        _decrit("essai", help="h", href="https://example.test", key_help="k", settings_in_meta=True)


def test_a_call_goes_to_the_address_of_the_account_with_its_key(a_reglage, vendeur):
    outils, etat = a_reglage
    vendeur.answers.append((200, {"id": 7, "credits": 3}))
    assert _appel(outils["essai"], op="get_account") == {"id": 7, "credits": 3}
    envoi = essai.envoyee(vendeur.requests[0])
    assert envoi["url"] == "https://send.example.test/api/account"
    assert envoi["headers"]["x-key"] == "key-0" and etat["demandes"] == ["essai"]
    # sent through oto's egress guard, in the name of the account's row (a bare dict here: nobody)
    assert etat["sessions"] == [{"connector": "essai", "field": "instance_url", "titulaire": egress.AUCUN}]


def test_an_account_without_its_address_is_refused_before_sending(a_reglage, vendeur):
    outils, etat = a_reglage
    etat["champs"] = {"api_key": "key-0"}
    with pytest.raises(McpError, match="lacks instance_url: set it again on the connector"):
        _appel(outils["essai"], op="get_account")
    assert vendeur.requests == []


@pytest.mark.parametrize("adresse, resolue", [("http://send.example.test", "93.184.216.34"),
                                              ("https://send.example.test", "10.0.0.7")])
def test_an_address_that_is_not_public_https_is_refused_before_sending(a_reglage, vendeur, monkeypatch, adresse,
                                                                       resolue):
    from oto.tools.common import url_guard
    outils, etat = a_reglage
    etat["champs"]["instance_url"] = adresse
    monkeypatch.setattr(url_guard.socket, "getaddrinfo", _resoudre_vers(resolue))
    with pytest.raises(McpError, match="settings stop this call") as refus:
        _appel(outils["essai"], op="get_account")
    assert "send.example.test" not in str(refus.value) and vendeur.requests == []


def test_the_probe_reads_the_address_from_the_fields_tested(a_reglage, vendeur):
    """The record tested, never `config`: the call reads the record only, the probe does as well (one builder,
    `_reglages_du_compte`). Its session goes out in the name of the row probed (`instance`)."""
    outils, etat = a_reglage
    vendeur.answers.append((200, {"id": 7, "credits": 3}))
    connector_verify._REGISTRY["essai"]({"api_key": "key-1", "instance_url": "https://other.example.test"}, {},
                                        instance=("org", "5", ""))
    envoi = essai.envoyee(vendeur.requests[0])
    assert envoi["url"] == "https://other.example.test/api/account" and envoi["headers"]["x-key"] == "key-1"
    assert etat["sessions"] == [{"connector": "essai", "field": "instance_url", "titulaire": ("org", "5")}]
    with pytest.raises(RuntimeError, match="settings are refused: setting instance_url is not set"):
        connector_verify._REGISTRY["essai"]({"api_key": "key-1"}, {})
    with pytest.raises(RuntimeError, match="settings are refused: setting instance_url is not set"):
        connector_verify._REGISTRY["essai"]({"api_key": "key-1"}, {"instance_url": "https://other.example.test"})
    assert len(vendeur.requests) == 1


def test_a_choice_left_empty_takes_its_default(vendeur, monkeypatch):
    """A `choice` with a default is an optional field: left empty, the call goes to the default's address, never
    refused as missing; given, to its own."""
    d = essai.description()
    d["connector"]["base_url"] = "https://{region}.example.test"
    d["connector"]["settings"] = [{"name": "region", "label": "Region", "type": "choice", "choices": ["eu", "us"],
                                   "default": "eu"}]
    champs = {"api_key": "key-0"}
    monkeypatch.setattr(decrits.access, "resolve_credential_fields", lambda nom, *a, **k: dict(champs))
    _session_espionnee(vendeur, monkeypatch)
    outils = {t.name: t for t in decrits.monter(FastMCP("essai"), "essai", d)}
    try:
        vendeur.answers += [(200, {"id": 7, "credits": 3}), (200, {"id": 7, "credits": 3})]
        _appel(outils["essai"], op="get_account")
        champs["region"] = "us"
        _appel(outils["essai"], op="get_account")
    finally:
        connector_verify._REGISTRY.pop("essai", None)
        connector_verify._COUVERTURE.pop("essai", None)
    assert [essai.envoyee(r)["url"] for r in vendeur.requests] == [
        "https://eu.example.test/account", "https://us.example.test/account"]


def test_a_setting_is_checked_when_it_is_written(monkeypatch):
    """The engine's own rule (`engine.address.account_settings`), at the write: a value every call would refuse is not
    kept, and the refusal names the setting and what it must be, never the value. A setting left empty is judged
    with the other missing fields."""
    from oto_mcp import credentials_store
    from oto_mcp.providers._model import _decrit
    monkeypatch.setattr(descriptions, "charger", lambda nom: _a_reglage())
    monkeypatch.setitem(providers.REGISTRY, "essai", _decrit(
        "essai", help="h", href="https://example.test", key_help="the token",
        settings_help={"instance_url": "the address you log in to"}))
    for adresse, attendu in (("http://send.example.test", "must start with https://"),
                             ("https://send.example.test/?k=1", "must have no credentials, query")):
        with pytest.raises(credentials_store.CredentialFieldsInvalid) as refus:
            credentials_store.validate_fields("essai", {"api_key": "k", "instance_url": adresse})
        assert refus.value.code == "invalid_field_value" and attendu in refus.value.message
        assert refus.value.message.startswith("Instance address : setting instance_url")
        assert "send.example.test" not in refus.value.message
    assert credentials_store.validate_fields("essai", {"api_key": "k", "instance_url": "https://send.example.test"}) \
        == {"api_key": "k", "instance_url": "https://send.example.test"}
    with pytest.raises(credentials_store.CredentialFieldsInvalid) as refus:
        credentials_store.validate_fields("essai", {"api_key": "k"})
    assert refus.value.code == "missing_credentials" and "Instance address" in refus.value.message


#: The described connectors whose accounts the vault keeps as a raw `key` (`keyed`, `secret_kind="api_key"`), on
#: 09/12/2026. A setting added to one of them (a bump of the library) would move its key under the description's
#: field name, in a `fields` record (`descriptions.champ_du_coffre`): every key already set would no longer be read,
#: silently. One leaves this list only with the takeover of its rows written; a new one keyed enters it. A setting
#: kept in `meta` (`_decrit(settings_in_meta=True)`, metricool 2.0.0) leaves the key raw: no row to take over.
_A_CLE_BRUTE = frozenset({"alma", "demodesk", "heyreach", "instantly", "metricool", "pharow", "seranking",
                          "skipcall"})


def _cles_brutes_qui_changent_de_forme() -> list[str]:
    inscrits = {c.name: c for c in descriptions.inscrits()}
    return sorted(n for n in _A_CLE_BRUTE if n in inscrits
                  and (len(inscrits[n].vault_fields) != 1
                       or {r["name"] for r in descriptions.reglages(descriptions.servie(inscrits[n]))}
                       - {f.name for f in inscrits[n].secret_fields if f.in_meta}))


def test_a_connector_kept_as_a_raw_key_gains_no_setting_before_its_rows_are_taken_over():
    assert not _cles_brutes_qui_changent_de_forme(), (
        "a described connector whose keys the vault keeps raw (`key`) declares a setting: its record would change "
        "shape and the keys already set would no longer be read. Write the takeover of its rows first.")
    inscrits = {c.name for c in descriptions.inscrits()}
    a_cle = {c.name for c in descriptions.inscrits() if c.keyed}
    assert a_cle - _A_CLE_BRUTE == set(), "a new described connector kept as a raw key: add it to `_A_CLE_BRUTE`"
    assert _A_CLE_BRUTE <= inscrits, f"no longer inscribed, take out of `_A_CLE_BRUTE`: {_A_CLE_BRUTE - inscrits}"


def test_the_raw_key_ratchet_sees_a_setting_appear(monkeypatch):
    """The ratchet can redden: a library that gives `alma` a setting is caught."""
    reel = descriptions.charger

    def avec_reglage(nom):
        d = reel(nom)
        if nom == "alma":
            d = {**d, "connector": {**d["connector"], "settings": [
                {"name": "instance_url", "label": "Instance address", "type": "url"}]}}
        return d
    monkeypatch.setattr(descriptions, "charger", avec_reglage)
    assert _cles_brutes_qui_changent_de_forme() == ["alma"]


# --- Pharow: the customer's key and credits; every call that spends credits is an act ---------------------------------


@pytest.fixture
def pharow(vendeur, monkeypatch):
    """The real description mounted as the registry inscribes it, the caller's key by `resolve_api_key`."""
    monkeypatch.setattr(decrits.access, "resolve_api_key", lambda nom, *a, **k: (f"key-of-{nom}", False))
    yield {t.name: t for t in decrits.monter(FastMCP("pharow"), "pharow", descriptions.charger("pharow"))}
    connector_verify._REGISTRY.pop("pharow", None)
    connector_verify._COUVERTURE.pop("pharow", None)


def test_pharow_is_inscribed_with_the_customers_key():
    c = providers.REGISTRY["pharow"]
    assert (c.namespaces, c.auth_modes, c.secret_kind, c.keyed, c.decrit) == (
        ("pharow",), frozenset({"byo_user", "byo_org"}), "api_key", True, True)
    assert descriptions.refus_de_montage(descriptions.charger("pharow")) == []


def test_pharow_reads_for_free_and_spends_credits_on_the_act_side(pharow):
    assert set(pharow) == {"pharow", "pharow_act"}
    assert pharow["pharow"].annotations == LECTURE and pharow["pharow_act"].annotations == ACTE
    assert set(pharow["pharow"].parameters["properties"]["op"]["enum"]) == {
        "get_credits", "get_company_enrichment", "get_position_enrichment"}
    assert set(pharow["pharow_act"].parameters["properties"]["op"]["enum"]) == {
        "lookup_company", "search_positions_in_company", "lookup_position",
        "start_company_enrichment", "start_position_enrichment"}


def test_pharow_lookup_company_posts_its_identifiers_with_the_bearer_key(pharow, vendeur):
    vendeur.answers.append((200, {"data": [{"company": {"pharow_company_id": "1835583", "company_name": "Example"}}],
                                  "meta": {"credits": {"consumed": 0.1, "remaining": 99.9}}}))
    rendu = _appel(pharow["pharow_act"], op="lookup_company", company_siren="000001768", per_page=5)
    assert "1835583" in json.dumps(rendu)
    envoi = essai.envoyee(vendeur.requests[0])
    assert (envoi["method"], envoi["url"]) == ("POST", "https://api.pharow.com/v1/company/lookup")
    assert envoi["headers"]["authorization"] == "Bearer key-of-pharow"
    assert envoi["body"] == {"company_siren": "000001768", "per_page": 5}


def test_pharow_an_enrichment_still_running_answers_pending(pharow, vendeur):
    """The collect answers 202 `pending` with the delay to wait: a success the agent reads, never a refusal."""
    vendeur.answers.append((202, {"status": "pending", "retry_after_seconds": 5}))
    uuid = "3f8a1c2e-5b7d-4e9a-8c61-2d4f7a9b0e13"
    rendu = _appel(pharow["pharow"], op="get_position_enrichment", enrichment_uuid=uuid)
    assert '"pending"' in json.dumps(rendu) and '"retry_after_seconds": 5' in json.dumps(rendu)
    envoi = essai.envoyee(vendeur.requests[0])
    assert (envoi["method"], envoi["url"]) == ("GET", f"https://api.pharow.com/v1/position/enrich/{uuid}")


def test_pharow_probe_reads_the_credits_left(pharow, vendeur):
    sonde = connector_verify.probe_for("pharow")
    assert connector_verify.couverture("pharow") == connector_verify.AUTH_QUOTA
    vendeur.answers.append((200, {"data": {"credits": {"remaining": 1489.9}}}))
    assert sonde({"key": "k"}, {}) == {"quota": {"restant": 1489.9, "unite": "credits", "seuil": 0.1}}
    envoi = essai.envoyee(vendeur.requests[-1])
    assert (envoi["method"], envoi["url"]) == ("GET", "https://api.pharow.com/v1/credits")
    assert envoi["headers"]["authorization"] == "Bearer k"
    vendeur.answers.append((200, {"data": {"credits": {"remaining": 0.05}}}))
    with pytest.raises(connector_verify.QuotaEpuise):
        sonde({"key": "k"}, {})
    vendeur.answers.append((401, {"error": {"type": "authentication_error", "code": "invalid_api_key"}}))
    with pytest.raises(connector_verify.NonAutorise):
        sonde({"key": "k"}, {})


def test_pharow_lists_drop_the_legal_clause_and_crm_matches(pharow, vendeur):
    vendeur.answers.append((200, {"data": [{"company": {"pharow_company_id": "1000001", "company_name": "Example",
                                                        "company_legal_description": "clause",
                                                        "company_integration_matches": [{"integration": "crm-0"}]}}],
                                  "meta": {"pagination": {"page": 1, "total_pages": 1}}}))
    rendu = json.dumps(_appel(pharow["pharow_act"], op="lookup_company", company_name="example"))
    assert "Example" in rendu and "total_pages" in rendu
    assert "company_legal_description" not in rendu and "integration_matches" not in rendu


def test_pharow_a_batch_over_the_balance_names_its_reservation_and_marks_nothing(pharow, vendeur):
    """402 on an enrichment start: the reservation of the batch exceeds the balance, the account is not empty."""
    corps = {"error": {"type": "insufficient_credits_error", "code": "insufficient_credits", "message": "m",
                       "param": None}}
    e = _refus(pharow["pharow_act"], vendeur, (402, corps), op="start_position_enrichment",
               items=[{"pharow_people_id": "2000001", "pharow_company_id": "1000001"}], search_phone=True)
    assert (e.code, e.marks_account) == ("reservation_exceeds_balance", None)
    assert "search_phone" in str(e)
    e = _refus(pharow["pharow_act"], vendeur, (402, corps), op="lookup_company", company_name="example")
    assert (e.code, e.marks_account) == ("insufficient_credits", "quota_exhausted")

