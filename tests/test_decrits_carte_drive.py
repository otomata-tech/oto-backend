"""Three described connectors that borrow the consent of the `drive` card: `google_docs` (05/12/2026), the library's
whole Google Docs description; `google_slides` (06/12/2026), its whole Google Slides description; and `google_drive`,
two functions only of its Google Drive description (the comments), the files staying with the hand-written
`drive_file` / `drive_act`.

Each is mounted as the registry inscribes it (`descriptions.servie`): the account is chosen by the REAL resolution
(`auth/google.credentials_for` over the in-memory vault of `_coffre_google`), and the engine signs with the token the
process holds for it, against a fake vendor that notes every request: no network, no base. Also here: the scopes the
card covers (no scope of their own), the card's link state and "connect" action, the subset of functions a registry
entry serves, and the address a consent's call reaches.
"""
from __future__ import annotations

import asyncio
import copy
from types import SimpleNamespace

import pytest
from fastmcp import FastMCP

import _decrit_d_essai as essai
from _coffre_google import installer
from oto_mcp import providers
from oto_mcp.auth import google as google_oauth
from oto_mcp.connectors import activation, descriptions
from oto_mcp.connectors import flow as connector_flow
from oto_mcp.connectors import link as connector_link
from oto_mcp.mcp_errors import McpError
from oto_mcp.tools import decrits, effets
from oto.connectors import engine

pytestmark = pytest.mark.exige_pin_oto_core   # google_docs 1.0.x, google_slides 1.0.x, google_drive 1.4.x

DRIVE = google_oauth.SERVICE_SCOPES["drive"]
GMAIL = google_oauth.SERVICE_SCOPES["gmail"]
DOCS = "https://www.googleapis.com/auth/documents"
DOCS_LECTURE = "https://www.googleapis.com/auth/documents.readonly"
DOC = "1AbCdEfGhIjKlMnOpQrStUvWxYz0123456789AbCdEf"
SLIDES = "https://www.googleapis.com/auth/presentations"
SLIDES_LECTURE = "https://www.googleapis.com/auth/presentations.readonly"
DECK = "1ZyXwVuTsRqPoNmLkJiHgFeDcBa9876543210ZyXwVu"
EMPRUNTEURS = ("google_docs", "google_drive", "google_slides")


def _scopes(*services) -> str:
    return " ".join(google_oauth.IDENTITY_SCOPES + tuple(s for svc in services for s in svc))


def _servie(nom: str) -> dict:
    return descriptions.servie(providers.REGISTRY[nom])


@pytest.fixture
def vendeur(monkeypatch):
    v = essai.Vendeur()
    monkeypatch.setattr(engine.run, "_session", v.session)
    monkeypatch.setattr(engine.transport, "_sleep", lambda s: None)
    return v


@pytest.fixture
def coffre(monkeypatch):
    """Two Google accounts of the caller: the default one authorized Drive, the other Gmail only."""
    env = installer(monkeypatch, org=7, sub="sub")
    env.coffre.poser("a@example.test", "rt-a", defaut=True, scopes=_scopes(DRIVE), access_token="AT-a")
    env.coffre.poser("b@example.test", "rt-b", scopes=_scopes(GMAIL), access_token="AT-b")
    monkeypatch.setattr(decrits.access, "current_user_sub_or_raise", lambda: "sub")
    monkeypatch.setattr(google_oauth, "app_for", lambda sub: google_oauth.OAuthApp("cid-env", "sec", "https://x/cb"))
    monkeypatch.setattr(google_oauth, "config_dashboard", lambda sub: "https://dashboard.example.test")
    env.coupees = {}
    monkeypatch.setattr(activation, "cran_qui_coupe",
                        lambda connector, org_id=None, group_id=None: env.coupees.get(connector))
    return env


@pytest.fixture
def niveau(monkeypatch):
    valeur = {"niveau": "full"}
    monkeypatch.setattr(decrits.access_level_gate, "level_of_the_call", lambda nom: valeur["niveau"])
    return valeur


def _monter(nom: str) -> dict:
    c = providers.REGISTRY[nom]
    return {t.name: t for t in decrits.monter(FastMCP(nom), nom, descriptions.servie(c), c.tool_note,
                                              c.google_service)}


@pytest.fixture
def docs(vendeur, coffre, niveau):
    return _monter("google_docs")


@pytest.fixture
def commentaires(vendeur, coffre, niveau):
    return _monter("google_drive")


@pytest.fixture
def presentations(vendeur, coffre, niveau):
    return _monter("google_slides")


def _appel(outil, **arguments):
    return asyncio.run(outil.run(arguments)).structured_content


def _refus(outil, **arguments) -> str:
    with pytest.raises(McpError) as refus:
        asyncio.run(outil.run(arguments))
    return refus.value.error.message


def _envoyee(vendeur, i=0) -> dict:
    return essai.envoyee(vendeur.requests[i])


# --- the registry: all borrow the drive card, no scope of their own ------------------------------------------------


def test_all_are_google_services_on_the_drive_card():
    for nom in EMPRUNTEURS:
        c = providers.REGISTRY[nom]
        assert (c.decrit, c.google_service, c.credential_of, c.secret_kind, c.modules) == (
            True, "drive", "google", "oauth", ()), nom
        assert c in descriptions.inscrits()
    assert providers.REGISTRY["google_docs"].fonctions_servies == ()
    assert providers.REGISTRY["google_slides"].fonctions_servies == ()
    assert providers.REGISTRY["google_drive"].fonctions_servies == ("list_comments", "reply_comment")


def test_no_label_doubles_another_card():
    labels = [c.label for c in providers.REGISTRY.values()]
    for nom in EMPRUNTEURS:
        assert labels.count(providers.REGISTRY[nom].label) == 1, nom
    assert providers.REGISTRY["google_drive"].label != providers.REGISTRY["drive"].label


def test_no_scope_is_asked_for_docs_or_slides():
    """The card asks for what it asked before: the Docs and Slides scopes are neither a card's nor known to the vault,
    and the borrowers have no consent of their own (`scopes_for` refuses them)."""
    assert google_oauth.SERVICE_SCOPES["drive"] == ("https://www.googleapis.com/auth/drive",)
    for scope in (DOCS, DOCS_LECTURE, SLIDES, SLIDES_LECTURE):
        assert scope not in google_oauth.KNOWN_SCOPES, scope
    assert "email" not in google_oauth.KNOWN_SCOPES
    app = google_oauth.OAuthApp("cid", "sec", "https://x/cb")
    assert google_oauth.scopes_for("drive", app) == [*google_oauth.IDENTITY_SCOPES, *DRIVE]
    for nom in EMPRUNTEURS:
        with pytest.raises(RuntimeError, match="not a known Google service"):
            google_oauth.scopes_for(nom, app)


def test_drive_covers_both_levels_of_docs_by_oto_1_s_table():
    """`drive` → `documents`, `documents.readonly` (Google's reference of documents.get and batchUpdate), and the
    short `email` of a level is the card's `userinfo.email`: without those two lines, no level would be covered."""
    d = _servie("google_docs")
    card = google_oauth.IDENTITY_SCOPES + DRIVE
    assert descriptions.niveaux_non_couverts(d, card, google_oauth.SCOPE_IMPLIES) == []
    assert descriptions.niveaux_non_couverts(d, card, {}) == ["read", "full"]
    sans_email = {k: v for k, v in google_oauth.SCOPE_IMPLIES.items() if k != google_oauth.IDENTITY_SCOPES[1]}
    assert descriptions.niveaux_non_couverts(d, card, sans_email) == ["read", "full"]
    assert descriptions.niveaux_non_couverts(_servie("google_drive"), card, google_oauth.SCOPE_IMPLIES) == []
    # Implying Docs scopes changes no service a grant covers.
    assert google_oauth.services_granted(_scopes(DRIVE)) == ["drive"]


def test_drive_covers_both_levels_of_slides_by_oto_1_s_table():
    """`drive` → `presentations`, `presentations.readonly` (Google's reference of presentations.get and
    batchUpdate): without that line, no level of Slides would be covered."""
    d = _servie("google_slides")
    card = google_oauth.IDENTITY_SCOPES + DRIVE
    assert descriptions.niveaux_non_couverts(d, card, google_oauth.SCOPE_IMPLIES) == []
    sans_slides = {**google_oauth.SCOPE_IMPLIES,
                   DRIVE[0]: tuple(s for s in google_oauth.SCOPE_IMPLIES[DRIVE[0]] if "presentations" not in s)}
    assert descriptions.niveaux_non_couverts(d, card, sans_slides) == ["read", "full"]
    # Implying Slides scopes changes no service a grant covers.
    assert google_oauth.services_granted(_scopes(DRIVE)) == ["drive"]


def test_none_mounts_on_a_card_that_does_not_cover_it():
    for nom in EMPRUNTEURS:
        with pytest.raises(descriptions.DescriptionNonServie, match="never cover the access level"):
            decrits.monter(FastMCP(nom), nom, _servie(nom), service="sheets")


# --- the subset of functions a registry entry serves ---------------------------------------------------------------


def test_the_subset_is_judged_alone_and_mounts_two_tools_beside_drive():
    """The whole Drive description is not served by the reader (functions it does not run); the two functions are,
    under `google_drive` and `google_drive_act`, never `drive_file` nor `drive_act`."""
    from oto.connectors import descriptions as servies
    assert descriptions.refus_de_montage(descriptions.charger("google_drive")) != []
    assert descriptions.refus_de_montage(_servie("google_drive")) == []
    assert {outil: [f["name"] for f in fonctions] for outil, fonctions in descriptions.outils(
        _servie("google_drive")).items()} == {"google_drive": ["list_comments"], "google_drive_act": ["reply_comment"]}
    assert len(servies.load("google_drive")["functions"]) > 2


def test_a_subset_naming_a_function_absent_or_twice_is_refused_at_mount():
    d = descriptions.charger("google_drive")
    with pytest.raises(descriptions.DescriptionNonServie, match="not declared: post_comment"):
        descriptions.sous_ensemble(d, ("list_comments", "post_comment"))
    with pytest.raises(descriptions.DescriptionNonServie, match="named twice: list_comments"):
        descriptions.sous_ensemble(d, ("list_comments", "list_comments"))
    assert descriptions.sous_ensemble(d, ()) is d


def test_decrit_refuses_a_subset_the_description_does_not_declare():
    from oto_mcp.providers._model import _decrit
    with pytest.raises(descriptions.DescriptionNonServie, match="not declared: post_comment"):
        _decrit("google_drive", help="h", href="https://drive.example.test", google_service="drive",
                fonctions=("list_comments", "post_comment"))


def test_effects_batches_and_personal_arguments_follow_the_subset():
    assert effets.EFFETS["google_drive_act"] == {"envoyer": "reply_comment"}
    assert effets.EFFETS["google_docs_act"] == {"envoyer": "insert_text replace_all_text insert_inline_image",
                                                "detruire": "delete_range"}
    assert "google_drive" not in effets.EFFETS     # a LECTURE tool, declared by its annotation
    personnels = descriptions.personnels_des_outils()
    assert personnels["google_drive_act"] == frozenset({"content"})
    assert {"text", "replaceText"} <= personnels["google_docs_act"]
    assert effets.EFFETS["google_slides_act"] == {"envoyer": "replace_all_text insert_text add_slide duplicate_slide",
                                                  "detruire": "delete_text delete_object"}
    assert {"text", "replaceText"} <= personnels["google_slides_act"]
    assert descriptions.classe_d_un_appel("google_drive_act", "reply_comment") == "envoyer"
    with pytest.raises(ValueError, match="serves no op 'trash_file'"):
        descriptions.classe_d_un_appel("google_drive_act", "trash_file")


def test_the_levels_are_set_under_each_borrower_s_own_name():
    from oto_mcp.connectors import access_levels
    for nom in EMPRUNTEURS:
        decl = access_levels.declared(nom)
        assert decl is not None and decl.own_setting is True, nom
    assert set(access_levels.declared("google_drive").tools) == {"google_drive", "google_drive_act"}


# --- google_docs: the call --------------------------------------------------------------------------------------------


def test_docs_reads_with_the_token_of_the_drive_account(docs, vendeur):
    vendeur.answers.append((200, {"documentId": DOC, "title": "Note", "revisionId": "r1", "body": {"content": []}}))
    assert _appel(docs["google_docs"], op="get_document", document_id=DOC)["title"] == "Note"
    envoyee = _envoyee(vendeur)
    assert envoyee["url"] == f"https://docs.googleapis.com/v1/documents/{DOC}"
    assert envoyee["headers"]["authorization"] == "Bearer AT-a"
    assert dict(envoyee["query"])["fields"].startswith("documentId,title,revisionId,body/content(")


def test_docs_writes_by_batch_update(docs, vendeur):
    vendeur.answers.append((200, {"documentId": DOC, "replies": [{}]}))
    _appel(docs["google_docs_act"], op="insert_text", document_id=DOC,
           requests=[{"insertText": {"text": "Next steps", "endOfSegmentLocation": {}}}])
    envoyee = _envoyee(vendeur)
    assert (envoyee["method"], envoyee["path"]) == ("POST", f"/v1/documents/{DOC}:batchUpdate")
    assert envoyee["body"]["requests"] == [{"insertText": {"text": "Next steps", "endOfSegmentLocation": {}}}]


def test_an_account_that_did_not_authorize_drive_is_refused_by_name(docs, vendeur):
    message = _refus(docs["google_docs"], op="get_document", document_id=DOC, account="b@example.test")
    assert "has not yet authorized Google Drive" in message and "Nothing was done." in message
    assert vendeur.requests == []


def test_disabling_drive_cuts_docs_and_the_comments(docs, commentaires, coffre, vendeur):
    coffre.coupees["drive"] = "org"
    for outil, arguments in ((docs["google_docs"], {"op": "get_document", "document_id": DOC}),
                             (commentaires["google_drive"], {"op": "list_comments", "file_id": "f1"})):
        with pytest.raises(McpError) as refus:
            asyncio.run(outil.run(arguments))
        assert refus.value.error.data["code"] == "connector_disabled"
        assert refus.value.error.data["connector"] == "drive"
    assert vendeur.requests == []


def test_the_read_level_reads_and_refuses_a_write_before_anything_is_sent(docs, niveau, vendeur):
    niveau["niveau"] = "read"
    vendeur.answers.append((200, {"documentId": DOC, "title": "Note"}))
    assert _appel(docs["google_docs"], op="get_document", document_id=DOC)["title"] == "Note"
    with pytest.raises(decrits.RefusNomme) as refus:
        _appel(docs["google_docs_act"], op="replace_all_text", document_id=DOC,
               requests=[{"replaceAllText": {"containsText": {"text": "a", "matchCase": True}, "replaceText": "b"}}])
    assert refus.value.code == "access_level_denied" and len(vendeur.requests) == 1


def test_a_word_file_is_refused_by_name(docs, vendeur):
    vendeur.answers.append((400, {"error": {"code": 400, "status": "FAILED_PRECONDITION",
                                            "message": "This operation is not supported for this document"}}))
    with pytest.raises(decrits.RefusNomme) as refus:
        _appel(docs["google_docs"], op="get_document", document_id=DOC)
    assert refus.value.code == "office_file_not_supported" and refus.value.status_code == 400
    assert "Word document" in str(refus.value) and refus.value.retryable is False


# --- google_slides: the call ------------------------------------------------------------------------------------------


def test_slides_reads_with_the_token_of_the_drive_account(presentations, vendeur):
    vendeur.answers.append((200, {"presentationId": DECK, "title": "Review", "revisionId": "r1", "slides": []}))
    assert _appel(presentations["google_slides"], op="get_presentation", presentation_id=DECK)["title"] == "Review"
    envoyee = _envoyee(vendeur)
    assert envoyee["url"] == f"https://slides.googleapis.com/v1/presentations/{DECK}"
    assert envoyee["headers"]["authorization"] == "Bearer AT-a"
    fields = dict(envoyee["query"])["fields"]
    assert fields.startswith("presentationId,title,revisionId,slides(") and "contentUrl" not in fields


def test_slides_writes_by_batch_update(presentations, vendeur):
    requests = [{"replaceAllText": {"containsText": {"text": "{{client}}", "matchCase": True},
                                    "replaceText": "Example", "pageObjectIds": ["p1"]}}]
    vendeur.answers.append((200, {"presentationId": DECK, "replies": [{"replaceAllText": {"occurrencesChanged": 2}}]}))
    _appel(presentations["google_slides_act"], op="replace_all_text", presentation_id=DECK, requests=requests)
    envoyee = _envoyee(vendeur)
    assert (envoyee["method"], envoyee["path"]) == ("POST", f"/v1/presentations/{DECK}:batchUpdate")
    assert envoyee["body"] == {"requests": requests}


def test_slides_at_the_read_level_refuses_a_write_before_anything_is_sent(presentations, niveau, vendeur):
    niveau["niveau"] = "read"
    with pytest.raises(decrits.RefusNomme) as refus:
        _appel(presentations["google_slides_act"], op="delete_object", presentation_id=DECK,
               requests=[{"deleteObject": {"objectId": "p1"}}])
    assert refus.value.code == "access_level_denied" and vendeur.requests == []


def test_an_account_connected_before_the_identity_scopes_serves_slides_and_docs(presentations, docs, coffre, niveau,
                                                                             vendeur):
    """An account connected before the card asked for the identity scopes (25/09/2026) recorded Drive without `openid`
    nor `userinfo.email`, and every level of Slides and Docs names them: its call was refused
    `access_level_not_granted` (« authorized Google Drive without what the access level `full` of Google Slides
    needs »). The identity scopes are counted as granted, as the mount counts them for the card: the call is served,
    with its explicit account as without it. Drive itself is still judged (`test_decrits_consentement`)."""
    avant = " ".join(google_oauth.SERVICE_SCOPES[svc][0] for svc in ("sheets", "drive", "gmail"))
    coffre.coffre.poser("a@example.test", "rt-a", defaut=True, scopes=avant, access_token="AT-a")
    for valeur in ("full", "read"):
        niveau["niveau"] = valeur
        vendeur.answers.append((200, {"presentationId": DECK, "title": "Review", "slides": []}))
        vendeur.answers.append((200, {"documentId": DOC, "title": "Note"}))
        assert _appel(presentations["google_slides"], op="get_presentation", presentation_id=DECK,
                      account="a@example.test")["title"] == "Review"
        assert _appel(docs["google_docs"], op="get_document", document_id=DOC)["title"] == "Note"
    assert [_envoyee(vendeur, i)["headers"]["authorization"] for i in range(4)] == ["Bearer AT-a"] * 4


# --- google_drive: the comments ------------------------------------------------------------------------------------


def test_the_comments_of_a_file_are_read_with_the_drive_token(commentaires, vendeur):
    vendeur.answers.append((200, {"comments": [{"id": "c1", "content": "Date?", "replies": []}]}))
    resultat = _appel(commentaires["google_drive"], op="list_comments", file_id="f1")
    assert "c1" in str(resultat)
    envoyee = _envoyee(vendeur)
    assert envoyee["url"] == "https://www.googleapis.com/drive/v3/files/f1/comments"
    assert envoyee["headers"]["authorization"] == "Bearer AT-a"
    assert "replies(" in dict(envoyee["query"])["fields"]


def test_a_reply_is_sent_and_resolves_the_comment(commentaires, vendeur):
    vendeur.answers.append((200, {"id": "r1", "content": "Done", "action": "resolve"}))
    _appel(commentaires["google_drive_act"], op="reply_comment", file_id="f1", comment_id="c1", content="Done",
           action="resolve")
    envoyee = _envoyee(vendeur)
    assert (envoyee["method"], envoyee["path"]) == ("POST", "/drive/v3/files/f1/comments/c1/replies")
    assert envoyee["body"] == {"content": "Done", "action": "resolve"}


def test_the_comment_tools_serve_no_other_drive_function(commentaires, vendeur):
    message = _refus(commentaires["google_drive_act"], op="trash_file", file_id="f1")
    assert "`op` must be one of reply_comment" in message and vendeur.requests == []


def test_a_reply_is_refused_at_the_read_level(commentaires, niveau, vendeur):
    niveau["niveau"] = "read"
    with pytest.raises(decrits.RefusNomme) as refus:
        _appel(commentaires["google_drive_act"], op="reply_comment", file_id="f1", comment_id="c1", content="x")
    assert refus.value.code == "access_level_denied" and vendeur.requests == []


# --- the card's link state and "connect" action --------------------------------------------------------------------


@pytest.fixture
def comptes(monkeypatch):
    lignes: list = []
    monkeypatch.setattr(google_oauth, "list_accounts", lambda sub: list(lignes))
    monkeypatch.setattr(google_oauth, "list_shared_accounts", lambda sub: [])
    return lignes


@pytest.mark.parametrize("nom", EMPRUNTEURS)
def test_linked_when_an_account_authorized_drive(comptes, nom):
    comptes.append({"email": "a@example.test", "scopes": _scopes(DRIVE), "set_at": "2026-12-01"})
    etat = connector_link.state(nom, "sub")
    assert (etat.linked, etat.accounts) == (True, 1)
    assert etat == connector_link.state("drive", "sub")


@pytest.mark.parametrize("nom", EMPRUNTEURS)
def test_not_linked_when_no_account_authorized_drive(comptes, nom):
    comptes.append({"email": "b@example.test", "scopes": _scopes(GMAIL), "set_at": "2026-12-01"})
    etat = connector_link.state(nom, "sub")
    assert (etat.linked, etat.accounts) == (False, 0)
    assert connector_link.state("gmail", "sub").linked is True


@pytest.mark.parametrize("nom", EMPRUNTEURS)
def test_connect_is_the_drive_card_s_consent(monkeypatch, nom):
    """The action asks Google for the drive card's consent (its scopes, the callback back to the card), never for a
    consent of the borrower."""
    demandes = []
    monkeypatch.setattr(google_oauth, "build_auth_url",
                        lambda sub, app_key, connector="google", scope="member":
                        demandes.append((sub, connector, scope)) or "https://accounts.google.com/o/oauth2/v2/auth?x")
    assert connector_flow.supports(nom)
    assert connector_flow.describe(nom)["label"] == "Authorize Google Drive"
    debut = connector_flow.entries()[nom].start(SimpleNamespace(sub="sub"), {})
    assert debut.auth_url.startswith("https://accounts.google.com/")
    assert demandes == [("sub", "drive", "member")]


# --- the address a consent's call reaches --------------------------------------------------------------------------


def test_a_path_that_does_not_start_with_a_slash_is_refused_at_mount():
    """The library's schema requires `call.path` to start with `/`; a description that did not pass the fabrique is
    refused at mount all the same, before any tool exists."""
    from oto.connectors.custom_api.schema import schema
    assert schema()["$defs"]["function"]["properties"]["call"]["properties"]["path"]["pattern"].startswith("^/")
    d = copy.deepcopy(_servie("google_docs"))
    d["functions"][0]["call"]["path"] = "documents/{document_id}"
    assert ("function get_document: call.path 'documents/{document_id}' is not a path under the base address "
            "(starts with /)") in descriptions.refus_de_montage(d)
    with pytest.raises(descriptions.DescriptionNonServie, match="is not a path under the base address"):
        decrits.monter(FastMCP("google_docs"), "google_docs", d, service="drive")


@pytest.mark.parametrize("valeur", ["@autre.hote/x", "//autre.hote/x", "x/../../@autre.hote"])
def test_a_path_argument_never_changes_the_host(docs, vendeur, valeur):
    """Refused by the op's schema before anything is sent; and, the schema set aside, the engine encodes the argument
    whole: the address called stays docs.googleapis.com."""
    assert "Nothing was done." in _refus(docs["google_docs"], op="get_document", document_id=valeur)
    assert vendeur.requests == []
    vendeur.answers.append((200, {"documentId": "x"}))
    servi = docs["google_docs"].servi
    servi.appeler(servi.fonctions["get_document"], {"document_id": valeur})
    envoyee = _envoyee(vendeur)
    assert envoyee["url"].startswith("https://docs.googleapis.com/v1/documents/")
    assert "/" not in envoyee["path"].removeprefix("/v1/documents/") and "@" not in envoyee["path"]
    assert envoyee["headers"]["authorization"] == "Bearer AT-a"


@pytest.mark.parametrize("nom", EMPRUNTEURS)
def test_the_identities_offered_are_the_accounts_that_authorized_drive(comptes, nom):
    """`oto_identity(connector=…)` offers the accounts its calls will take: those that authorized the drive card."""
    from oto_mcp.connectors import identities
    comptes.append({"google_email": "a@example.test", "is_default": True, "scopes": _scopes(DRIVE)})
    comptes.append({"google_email": "b@example.test", "is_default": False, "scopes": _scopes(GMAIL)})
    assert [i["id"] for i in identities._LISTERS[nom]("sub")] == ["a@example.test"]


def test_a_borrower_is_not_a_service_to_lend():
    """A loan of the drive card lends the borrowers: they are not services of the account."""
    from oto_mcp.connectors import services_accordes
    servis = services_accordes.services_du_porteur("google")
    assert not set(EMPRUNTEURS) & set(servis)
    assert servis == sorted(google_oauth.SERVICES)
