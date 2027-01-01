"""« Connect HubSpot » — the OAuth flow next to the pasted key (`auth/hubspot.py`).

Checked here: each level connects with ITS app (personal → user-level, org/team →
account-level) and the consent asks for that app's scopes (and each app config
declares the same), the state is bound to its flow, its app and single-use, the return writes
the refresh token with `meta.auth = "oauth"`, `bearer()` hands the tools a pasted key
as is and mints (then caches) an access token for an OAuth row, a rotated refresh
token is written back, a dead grant marks the row, and the probe of an OAuth row
introspects instead of calling the pasted-key endpoints.

⚠️ No real call to HubSpot: `_post` and `oauth_flow.exchange_code` are faked.
"""
from __future__ import annotations

import contextlib
import json
import logging
import threading
import pathlib
import types
from urllib.parse import parse_qs, urlparse

import pytest

import _coffre_memoire

from _app_instance_simule import coffre_depuis_les_reglages

ORG = 42
SUB = "user-de-test"
MEMBRE = f"{ORG}:{SUB}"
ROOT = pathlib.Path(__file__).resolve().parents[1]


class _Reponse:
    def __init__(self, status: int, body: dict):
        self.status_code = status
        self._body = body
        self.text = json.dumps(body)

    def json(self):
        return self._body


class _Coffre:
    def __init__(self):
        self.lignes: dict[tuple, dict] = {}
        self.rejets: list[tuple] = []
        self.ecritures: list = []   # the `conn` of each write (None = outside the lock)

    def get(self, entity_type, entity_id, connector, account=""):
        assert connector == "hubspot"
        ligne = self.lignes.get((entity_type, entity_id, account))
        return dict(ligne) if ligne else None

    def set(self, entity_type, entity_id, connector, secret, set_by=None,
            meta=None, conn=None, account="", expected_version=None):
        assert connector == "hubspot"
        self.lignes[(entity_type, entity_id, account)] = {
            "secret": secret, "meta": dict(meta or {}), "set_by": set_by}
        self.ecritures.append(conn)

    def marquer(self, entity_type, entity_id, provider, account, error, verdict=None,
                conn=None):
        self.rejets.append((entity_type, entity_id, account, verdict))


@pytest.fixture
def env(monkeypatch):
    from oto_mcp import credentials_store
    from oto_mcp.auth import hubspot as hs
    from oto_mcp.connectors import health as connector_health
    from oto_mcp.db import connector_settings as store

    monkeypatch.setattr(store, "list_connector_settings",
                        lambda key=None, conn=None: [
                            {"scope_type": "platform", "scope_id": "platform",
                             "connector": "hubspot", "key": k, "value": v}
                            for k, v in (("client_id", "cid"), ("client_secret", "csec"),
                                         ("user_client_id", "ucid"),
                                         ("user_client_secret", "ucsec"))])
    coffre_depuis_les_reglages(monkeypatch)
    coffre = _Coffre()
    monkeypatch.setattr(credentials_store, "get_credential_with_meta", coffre.get)
    monkeypatch.setattr(credentials_store, "set_credential", coffre.set)
    _coffre_memoire.brancher(monkeypatch)
    monkeypatch.setattr(connector_health, "mark_rejected", coffre.marquer)
    monkeypatch.setattr("oto_mcp.access.current_org", lambda sub: ORG)
    monkeypatch.setattr("oto_mcp.access.current_group", lambda sub: None)
    monkeypatch.setattr("oto_mcp.roles.is_org_admin", lambda sub, org: False)
    monkeypatch.setattr("oto_mcp.auth.flow.consume_state", lambda aud, data: True)
    monkeypatch.setenv("OTO_MCP_PUBLIC_URL", "https://mcp.exemple.test")
    monkeypatch.setenv("OTO_MCP_OAUTH_STATE_SECRET", "secret-de-signature-de-test")
    appels: list[tuple[str, dict]] = []
    reponses: dict[str, list] = {}

    def faux_post(url, data):
        appels.append((url, dict(data)))
        file = reponses.get(url) or []
        assert file, f"no fake answer for {url}"
        return file.pop(0)

    monkeypatch.setattr(hs, "_post", faux_post)
    # The row lock is a PG advisory lock: here an in-memory lock that yields a marker
    # connection, so a test can say a write happened UNDER it.
    verrou = threading.Lock()
    conn = object()

    @contextlib.contextmanager
    def faux_verrou(row):
        with verrou:
            yield conn

    monkeypatch.setattr(hs, "_verrou_ligne", faux_verrou)
    hs._TOKENS.clear()
    hs._PORTALS.clear()
    # `bearer()` records which shape served the call in a ContextVar: in production a
    # call's context ends with it; a test run shares one, so it is put back here.
    jeton = hs._SERVED_BY.set("")
    jeton_owner = hs._OWNER.set("")
    owners: list[tuple] = []

    def faux_owners(email, token):
        owners.append((email, token))
        return "owner-7"

    vrai_owner_id_of = hs.owner_id_of
    monkeypatch.setattr(hs, "owner_id_of", lambda token, email: faux_owners(email, token))
    yield types.SimpleNamespace(hs=hs, coffre=coffre, appels=appels, reponses=reponses,
                                owners=owners, conn=conn,
                                vrai_owner_id_of=vrai_owner_id_of)
    hs._SERVED_BY.reset(jeton)
    hs._OWNER.reset(jeton_owner)


def _introspection(**extra):
    return _Reponse(200, {"active": True, "hub_id": 123, "hub_domain": "portal.example",
                          "user": "someone@example.test", "token_use": "refresh_token",
                          "scopes": ["crm.objects.contacts.read", "crm.lists.read"],
                          **extra})


# ── Scopes ──────────────────────────────────────────────────────────────────

def test_les_scopes_viennent_de_la_reference():
    from oto_mcp.auth import hubspot as hs
    from oto_mcp.tools.hubspot_scopes import SCOPES, known_scope

    org_req, org_opt = hs.SCOPES_BY_APP[hs.APP_ACCOUNT]
    perso_req, perso_opt = hs.SCOPES_BY_APP[hs.APP_USER]
    for fam in ("contacts", "companies", "deals"):
        read, write = SCOPES[fam]
        for req in (org_req, perso_req):
            assert read[0] in req and write[0] in req
    for req in (org_req, perso_req):
        assert "crm.objects.owners.read" in req   # the personal owner lookup needs it
    for req, opt in ((org_req, org_opt), (perso_req, perso_opt)):
        assert not set(req) & set(opt)
        assert all(known_scope(s) for s in (*req, *opt))
        # Events and tickets optional: a portal without them still installs.
        assert "business-intelligence" in opt and "crm.objects.tickets.read" in opt
        assert "crm.objects.custom.read" in opt
    # Lists: required for the org, never asked by the personal app — HubSpot's Lists
    # API refuses user-level OAuth tokens whatever they carry.
    assert "crm.lists.write" in org_req
    assert not any(s.startswith("crm.lists.") for s in (*perso_req, *perso_opt))
    # Writing fields: an admin's gesture, the org app only.
    assert "crm.schemas.contacts.write" in org_opt
    assert not any(".write" in s and "schemas" in s for s in (*perso_req, *perso_opt))


@pytest.mark.parametrize("dossier,kind,user_level", [
    ("org", "account", False), ("personal", "user", True)])
def test_la_config_de_chaque_app_declare_ses_scopes(dossier, kind, user_level):
    """HubSpot refuses an authorize URL whose required scopes the app does not
    declare: each uploaded config and the code must be the same lists."""
    from oto_mcp.auth import hubspot as hs

    cfg = json.loads((ROOT / f"docs/hubspot-app/{dossier}/src/app/app-hsmeta.json")
                     .read_text())
    assert cfg["config"]["isUserLevel"] is user_level
    auth = cfg["config"]["auth"]
    required, optional = hs.SCOPES_BY_APP[kind]
    assert auth["type"] == "oauth"
    assert auth["requiredScopes"] == list(required)
    assert auth["optionalScopes"] == list(optional)
    assert all(u.endswith(hs.CALLBACK_PATH) for u in auth["redirectUrls"])


# ── Start ───────────────────────────────────────────────────────────────────

def _consent(env, scope):
    url = urlparse(env.hs.build_auth_url(SUB, scope))
    return url, {k: v[0] for k, v in parse_qs(url.query).items()}


def test_le_consentement_perso_part_avec_l_app_user_level(env):
    url, q = _consent(env, "member")
    assert f"{url.scheme}://{url.netloc}{url.path}" == env.hs.AUTHORIZE_URL
    assert q["client_id"] == "ucid"
    assert q["redirect_uri"] == "https://mcp.exemple.test/api/hubspot/oauth/callback"
    required, optional = env.hs.SCOPES_BY_APP["user"]
    assert q["scope"].split() == list(required)
    assert q["optional_scope"].split() == list(optional)
    data = env.hs.read_state(q["state"])
    assert data["sub"] == SUB and data["org"] == ORG and data["scope"] == "member"
    assert data["kind"] == "user" and data["jti"]
    assert "csec" not in url.query and "ucsec" not in url.query   # never in a URL


def test_le_consentement_org_part_avec_l_app_account_level(env, monkeypatch):
    monkeypatch.setattr("oto_mcp.roles.is_org_admin", lambda sub, org: True)
    _, q = _consent(env, "org")
    assert q["client_id"] == "cid"
    required, optional = env.hs.SCOPES_BY_APP["account"]
    assert q["scope"].split() == list(required)
    assert q["optional_scope"].split() == list(optional)
    assert env.hs.read_state(q["state"])["kind"] == "account"


def test_un_state_dont_l_app_ne_suit_pas_le_niveau_est_refuse(env):
    """A personal level signed with the org app (or the reverse) would store a grant
    at the wrong level: refused, whatever signed it."""
    from oto_mcp.auth import flow as oauth_flow

    for scope, kind in (("member", "account"), ("org", "user"), ("member", None)):
        payload = {"sub": SUB, "org": ORG, "scope": scope, "app": "", "jti": "j"}
        if kind:
            payload["kind"] = kind
        assert env.hs.read_state(oauth_flow.sign_state("hubspot", payload)) is None


def test_le_state_ne_vaut_que_pour_ce_flux(env):
    from oto_mcp.auth import flow as oauth_flow

    autre = oauth_flow.sign_state("meta_ads", {"sub": SUB, "org": ORG, "scope": "member"})
    assert env.hs.read_state(autre) is None
    assert env.hs.read_state("faux") is None


def test_pour_l_org_il_faut_etre_admin(env):
    with pytest.raises(PermissionError):
        env.hs.build_auth_url(SUB, "org")


def _reglages(monkeypatch, **valeurs):
    from oto_mcp.db import connector_settings as store

    monkeypatch.setattr(store, "list_connector_settings", lambda key=None, conn=None: [
        {"scope_type": "platform", "scope_id": "platform", "connector": "hubspot",
         "key": k, "value": v} for k, v in valeurs.items()])


def test_sans_app_le_refus_nomme_le_reglage(env, monkeypatch):
    _reglages(monkeypatch)
    with pytest.raises(env.hs.HubSpotOAuthError,
                       match="personal HubSpot app.*user_client_id, user_client_secret"):
        env.hs.build_auth_url(SUB, "member")
    assert env.hs.app_ready(SUB) is False
    assert env.hs.app_ready_scopes(SUB) == []


def test_chaque_onglet_suit_son_app(env, monkeypatch):
    """Only the org app set: "Connect" on the org and team tabs, the form on personal
    — and the personal start names the missing settings."""
    from oto_mcp.connectors import flow as connector_flow

    _reglages(monkeypatch, client_id="cid", client_secret="csec")
    assert env.hs.app_ready_scopes(SUB) == ["org", "group"]
    assert connector_flow.readiness("hubspot", SUB) == (True, ["org", "group"])
    with pytest.raises(env.hs.HubSpotOAuthError, match="user_client_id"):
        env.hs.build_auth_url(SUB, "member")
    _reglages(monkeypatch, user_client_id="ucid", user_client_secret="ucsec")
    assert connector_flow.readiness("hubspot", SUB) == (True, ["member"])


def test_le_flux_est_declare_avec_sa_promesse(env):
    from oto_mcp.connectors import flow as connector_flow

    assert connector_flow.supports("hubspot")
    assert connector_flow.entries()["hubspot"].app_ready(SUB) is True
    assert connector_flow.readiness("hubspot", SUB) == (True, ["member", "org", "group"])
    # A connector that does not answer per level keeps the single answer.
    assert connector_flow.readiness("pas-un-connecteur", SUB) == (None, None)


# ── Return ──────────────────────────────────────────────────────────────────

def _callback(query: dict):
    """The real callback, then the front's completion (`auth/flow.complete`)."""
    from _retour_oauth import terminer

    return terminer("/api/hubspot/oauth/callback", query)


def test_le_retour_perso_range_le_refresh_token_le_portail_et_le_owner(env, monkeypatch):
    from oto_mcp.auth import flow as oauth_flow

    echanges: list[dict] = []
    monkeypatch.setattr(oauth_flow, "exchange_code", lambda url, **k: (
        echanges.append(k) or {"access_token": "at-1", "refresh_token": "rt-1",
                               "expires_in": 1800}))
    env.reponses[env.hs.INTROSPECT_URL] = [_introspection()]
    state = env.hs.make_state(SUB, ORG, "member")
    issue, out = _callback({"code": "c0de", "state": state})
    assert (issue, out["connector"], out["scope"]) == ("connected", "hubspot", "member")
    ligne = env.coffre.lignes[("member", MEMBRE, "")]
    assert ligne["secret"] == "rt-1"
    assert ligne["meta"]["auth"] == "oauth" and ligne["meta"]["hub_id"] == 123
    assert ligne["meta"]["app"] == "user" and ligne["meta"]["owner_id"] == "owner-7"
    assert ligne["meta"]["scopes"] == "crm.lists.read crm.objects.contacts.read"
    # The personal app's client did the exchange and the introspection (secret in
    # the BODY), and the owner was looked up with the exchange's access token.
    assert echanges[0]["client_id"] == "ucid"
    url, data = env.appels[0]
    assert url == env.hs.INTROSPECT_URL and data["client_secret"] == "ucsec"
    assert env.owners == [("someone@example.test", "at-1")]


def test_le_retour_org_range_l_app_account_sans_owner(env, monkeypatch):
    from oto_mcp.auth import flow as oauth_flow

    monkeypatch.setattr("oto_mcp.roles.is_org_admin", lambda sub, org: True)
    monkeypatch.setattr(oauth_flow, "exchange_code", lambda url, **k: {
        "access_token": "at-1", "refresh_token": "rt-1", "expires_in": 1800})
    env.reponses[env.hs.INTROSPECT_URL] = [_introspection()]
    issue, out = _callback({"code": "c0de", "state": env.hs.make_state(SUB, ORG, "org")})
    assert (issue, out["scope"]) == ("connected", "org")
    (cle, ligne), = env.coffre.lignes.items()
    assert cle[0] == "org"
    assert ligne["meta"]["app"] == "account" and "owner_id" not in ligne["meta"]
    assert env.appels[0][1]["client_id"] == "cid" and not env.owners


def test_un_state_rejoue_n_ecrit_rien(env, monkeypatch):
    monkeypatch.setattr("oto_mcp.auth.flow.consume_state", lambda aud, data: False)
    issue, _ = _callback({"code": "c0de", "state": env.hs.make_state(SUB, ORG, "member")})
    assert issue == "state_used"
    assert not env.coffre.lignes


def test_un_role_perdu_entre_le_clic_et_le_retour_n_ecrit_rien(env):
    issue, _ = _callback({"code": "c0de", "state": env.hs.make_state(SUB, ORG, "org")})
    assert issue == "not_allowed"
    assert not env.coffre.lignes


def test_un_refus_chez_hubspot_revient_en_denied(env):
    issue, _ = _callback({"error": "access_denied",
                          "state": env.hs.make_state(SUB, ORG, "member")})
    assert issue == "denied"


# ── The Bearer the tools use ───────────────────────────────────────────────

def _rc(key, meta=None):
    return types.SimpleNamespace(key=key, config=dict(meta or {}), entity_type="member",
                                 entity_id=MEMBRE, account="")


def _connecter(env, monkeypatch, key, meta=None):
    """The member's row in the vault, and the cascade that resolves it."""
    env.coffre.lignes[("member", MEMBRE, "")] = {
        "secret": key, "meta": dict(meta or {}), "set_by": SUB}
    monkeypatch.setattr("oto_mcp.access.resolve_credential",
                        lambda *a, **k: _rc(key, meta))


def test_une_cle_collee_passe_telle_quelle(env, monkeypatch):
    _connecter(env, monkeypatch, "pat-eu1-xyz")
    assert env.hs.bearer() == "pat-eu1-xyz"
    assert not env.appels


def test_une_connexion_oauth_mint_un_jeton_puis_le_garde(env, monkeypatch):
    _connecter(env, monkeypatch, "rt-1", {"auth": "oauth"})
    env.reponses[env.hs.TOKEN_URL] = [_Reponse(200, {
        "access_token": "at-1", "refresh_token": "rt-1", "expires_in": 1800})]
    assert env.hs.bearer() == "at-1"
    assert env.hs.bearer() == "at-1"          # cached: one refresh only
    assert len(env.appels) == 1
    assert env.appels[0][1]["grant_type"] == "refresh_token"
    # No `meta.app`: a row from before the personal app, renewed by the org app.
    assert env.appels[0][1]["client_id"] == "cid"


def test_une_connexion_perso_se_renouvelle_avec_son_app(env, monkeypatch):
    _connecter(env, monkeypatch, "rt-1", {"auth": "oauth", "app": "user"})
    env.reponses[env.hs.TOKEN_URL] = [_Reponse(200, {
        "access_token": "at-1", "expires_in": 1800})]
    assert env.hs.bearer() == "at-1"
    assert env.appels[0][1]["client_id"] == "ucid"
    assert env.appels[0][1]["client_secret"] == "ucsec"


# ── The default owner of a personal connection ─────────────────────────────

def _servir(env, monkeypatch, meta):
    _connecter(env, monkeypatch, "rt-1" if meta else "pat-x", meta)
    env.reponses[env.hs.TOKEN_URL] = [_Reponse(200, {
        "access_token": "at-1", "expires_in": 1800})]
    env.hs.bearer()


def test_un_record_cree_en_perso_revient_a_qui_a_connecte(env, monkeypatch):
    _servir(env, monkeypatch, {"auth": "oauth", "app": "user", "owner_id": "owner-7"})
    d = env.hs.default_owner
    assert d("contacts", {"email": "a@b.test"}) == {
        "email": "a@b.test", "hubspot_owner_id": "owner-7"}
    assert d("deals", {})["hubspot_owner_id"] == "owner-7"
    # The call's own owner wins — even an empty one (a deliberate "unassigned").
    assert d("contacts", {"hubspot_owner_id": "9"}) == {"hubspot_owner_id": "9"}
    assert d("contacts", {"hubspot_owner_id": ""}) == {"hubspot_owner_id": ""}
    # An object without owners (a custom one) is left alone.
    assert d("2-7", {"name": "x"}) == {"name": "x"}


@pytest.mark.parametrize("meta", [
    {"auth": "oauth", "app": "account"},            # org connection
    {"auth": "oauth"},                              # row from before the personal app
    {"auth": "oauth", "app": "user"},               # personal, no owner record
    None])                                          # pasted key
def test_aucun_owner_par_defaut_hors_connexion_perso(env, monkeypatch, meta):
    _servir(env, monkeypatch, meta)
    assert env.hs.default_owner("contacts", {"email": "a@b.test"}) == {"email": "a@b.test"}


def test_un_refresh_token_qui_tourne_est_reecrit(env, monkeypatch):
    _connecter(env, monkeypatch, "rt-1", {"auth": "oauth", "hub_id": 123})
    env.reponses[env.hs.TOKEN_URL] = [_Reponse(200, {
        "access_token": "at-2", "refresh_token": "rt-2", "expires_in": 1800})]
    assert env.hs.bearer() == "at-2"
    ligne = env.coffre.lignes[("member", MEMBRE, "")]
    assert ligne["secret"] == "rt-2"
    assert ligne["meta"] == {"auth": "oauth", "hub_id": 123}   # meta passed back


def test_un_grant_mort_marque_la_ligne_et_demande_de_reconnecter(env, monkeypatch):
    _connecter(env, monkeypatch, "rt-1", {"auth": "oauth"})
    env.reponses[env.hs.TOKEN_URL] = [_Reponse(400, {"error": "invalid_grant"})]
    with pytest.raises(env.hs.HubSpotReauthRequired, match="Reconnect HubSpot"):
        env.hs.bearer()
    assert env.coffre.rejets == [("member", MEMBRE, "", "unauthorized")]


def test_une_config_fausse_ne_marque_pas_la_ligne(env, monkeypatch):
    _connecter(env, monkeypatch, "rt-1", {"auth": "oauth"})
    env.reponses[env.hs.TOKEN_URL] = [_Reponse(400, {"error": "invalid_client"})]
    with pytest.raises(env.hs.HubSpotOAuthError) as e:
        env.hs.bearer()
    assert not isinstance(e.value, env.hs.HubSpotReauthRequired)
    assert not env.coffre.rejets


# ── Probe ───────────────────────────────────────────────────────────────────

def test_la_sonde_d_une_connexion_oauth_introspecte(env):
    from oto_mcp.tools import hubspot as tools_hubspot

    env.reponses[env.hs.INTROSPECT_URL] = [_introspection()]
    out = tools_hubspot._verify({"key": "rt-1"}, {"auth": "oauth"})
    assert out["identity"] == {"portal_id": 123, "ui_domain": "portal.example",
                               "connected_as": "someone@example.test",
                               "connection": "org"}
    assert env.appels[0][1]["client_id"] == "cid"
    assert out["scopes"]["method"] == "introspection"
    assert out["scopes"]["families"]["contacts"] == "granted"
    assert out["scopes"]["families"]["tickets"] == "missing"
    assert [u for u, _ in env.appels] == [env.hs.INTROSPECT_URL]   # no token minted


def test_la_sonde_perso_introspecte_avec_son_app_et_dit_l_owner(env):
    from oto_mcp.tools import hubspot as tools_hubspot

    env.reponses[env.hs.INTROSPECT_URL] = [_introspection(), _introspection()]
    out = tools_hubspot._verify({"key": "rt-1"}, {"auth": "oauth", "app": "user",
                                                  "owner_id": "owner-7"})
    assert env.appels[0][1]["client_id"] == "ucid"
    assert out["identity"]["connection"] == "personal"
    assert out["identity"]["default_owner_id"] == "owner-7"
    # No "lists scope missing" on a personal connection: HubSpot refuses lists to it
    # whatever it holds, they go through the org's connection.
    assert "lists" not in out["scopes"]["families"]
    assert "lists" not in out["scopes"]["missing_scopes"]
    assert "lists" not in out["scopes"]["summary"]
    assert "org" in out["identity"]["lists"]
    out = tools_hubspot._verify({"key": "rt-1"}, {"auth": "oauth", "app": "user"})
    assert out["identity"]["default_owner_id"].startswith("none")


def test_la_sonde_d_une_connexion_desinstallee_echoue(env):
    from oto_mcp.tools import hubspot as tools_hubspot

    env.reponses[env.hs.INTROSPECT_URL] = [_Reponse(200, {"active": False})]
    with pytest.raises(env.hs.HubSpotReauthRequired):
        tools_hubspot._verify({"key": "rt-1"}, {"auth": "oauth"})


def test_un_scope_manquant_sur_une_connexion_oauth_dit_de_reconnecter(env, monkeypatch):
    from oto.tools.common.errors import UpstreamHTTPError

    from oto_mcp.tools.hubspot_scopes import missing_scopes_refusal

    _connecter(env, monkeypatch, "rt-1", {"auth": "oauth"})
    env.reponses[env.hs.TOKEN_URL] = [_Reponse(200, {
        "access_token": "at-1", "expires_in": 1800})]

    def appel():
        env.hs.bearer()
        e = UpstreamHTTPError(403, "missing", service="hubspot")
        e.body = {"category": "MISSING_SCOPES", "message": "x"}
        return missing_scopes_refusal(e, object_type="tickets")

    import contextvars
    refus = contextvars.copy_context().run(appel)
    assert refus is not None and "reconnect it from the connector card" in str(refus)


# ── Takeover: concurrency, failures that raise, nothing secret echoed ───────

def test_la_rotation_s_ecrit_sous_le_verrou_de_la_ligne(env, monkeypatch):
    _connecter(env, monkeypatch, "rt-1", {"auth": "oauth"})
    env.reponses[env.hs.TOKEN_URL] = [_Reponse(200, {
        "access_token": "at-2", "refresh_token": "rt-2", "expires_in": 1800})]
    assert env.hs.bearer() == "at-2"
    assert env.coffre.ecritures == [env.conn]


def test_un_renouvellement_concurrent_reprend_le_jeton_neuf_sans_rejouer(env, monkeypatch):
    """The second caller resolved RT1 but waited for the lock: it re-reads the row
    (RT2 now), finds RT2's access token in the cache, and does NOT replay the spent
    RT1 — one refresh for two callers."""
    _connecter(env, monkeypatch, "rt-1", {"auth": "oauth"})
    env.reponses[env.hs.TOKEN_URL] = [_Reponse(200, {
        "access_token": "at-2", "refresh_token": "rt-2", "expires_in": 1800})]
    assert env.hs.bearer() == "at-2"
    # Same resolution as before the rotation (the stale RT1), as a concurrent caller.
    assert env.hs.access_token_for(_rc("rt-1", {"auth": "oauth"})) == "at-2"
    assert len(env.appels) == 1


def test_des_appels_paralleles_ne_renouvellent_qu_une_fois(env, monkeypatch):
    _connecter(env, monkeypatch, "rt-1", {"auth": "oauth"})
    env.reponses[env.hs.TOKEN_URL] = [_Reponse(200, {
        "access_token": "at-2", "refresh_token": "rt-2", "expires_in": 1800})]
    vus: list[str] = []
    fils = [threading.Thread(target=lambda: vus.append(
        env.hs.access_token_for(_rc("rt-1", {"auth": "oauth"})))) for _ in range(4)]
    for f in fils:
        f.start()
    for f in fils:
        f.join()
    assert vus == ["at-2"] * 4 and len(env.appels) == 1


def test_un_grant_refuse_apres_une_reconnexion_n_est_pas_marque(env, monkeypatch):
    """RT1 refused because the person reconnected meanwhile (RT9 on the row): the
    renewal retries with RT9, nothing is marked."""
    _connecter(env, monkeypatch, "rt-1", {"auth": "oauth"})
    reponses = [_Reponse(400, {"error": "invalid_grant"}),
                _Reponse(200, {"access_token": "at-9", "expires_in": 1800})]

    def post(url, data):
        env.appels.append((url, dict(data)))
        if data["refresh_token"] == "rt-1":
            env.coffre.lignes[("member", MEMBRE, "")]["secret"] = "rt-9"
        return reponses.pop(0)

    monkeypatch.setattr(env.hs, "_post", post)
    assert env.hs.bearer() == "at-9"
    assert [d["refresh_token"] for _, d in env.appels] == ["rt-1", "rt-9"]
    assert not env.coffre.rejets


def test_une_cle_collee_pendant_le_renouvellement_refuse_l_appel(env, monkeypatch):
    _connecter(env, monkeypatch, "rt-1", {"auth": "oauth"})
    env.coffre.lignes[("member", MEMBRE, "")] = {"secret": "pat-x", "meta": {},
                                                 "set_by": SUB}
    with pytest.raises(env.hs.HubSpotOAuthError, match="changed during the call"):
        env.hs.bearer()
    assert not env.appels


def test_un_renouvellement_sans_duree_leve(env, monkeypatch):
    _connecter(env, monkeypatch, "rt-1", {"auth": "oauth"})
    env.reponses[env.hs.TOKEN_URL] = [_Reponse(200, {"access_token": "at-1"})]
    with pytest.raises(env.hs.HubSpotOAuthError):
        env.hs.bearer()
    assert not env.coffre.rejets


def test_le_refus_d_introspection_ne_renvoie_pas_le_corps(env):
    env.reponses[env.hs.INTROSPECT_URL] = [_Reponse(400, {"message": "token rt-secret bad"})]
    with pytest.raises(env.hs.HubSpotOAuthError) as e:
        env.hs.introspect("rt-secret")
    assert "rt-secret" not in str(e.value) and "HTTP 400" in str(e.value)


def test_un_owner_illisible_n_ecrit_rien(env, monkeypatch):
    """The owner lookup FAILS (HTTP 500): the personal connection is not stored
    without its owner, the person retries."""
    import requests

    from oto_mcp.auth import flow as oauth_flow

    monkeypatch.setattr(env.hs, "owner_id_of", env.vrai_owner_id_of)
    monkeypatch.setattr(requests, "get", lambda *a, **k: _Reponse(500, {}))
    monkeypatch.setattr(oauth_flow, "exchange_code", lambda url, **k: {
        "access_token": "at-1", "refresh_token": "rt-1", "expires_in": 1800})
    env.reponses[env.hs.INTROSPECT_URL] = [_introspection()]
    issue, _ = _callback({"code": "c0de", "state": env.hs.make_state(SUB, ORG, "member")})
    assert issue == "exchange_failed"
    assert not env.coffre.lignes


def test_sans_owner_hubspot_la_connexion_perso_reste_sans_owner(env, monkeypatch):
    """HubSpot ANSWERS that the user has no owner record (no seat): that is not a
    failure — `None`, records stay unassigned."""
    import requests

    monkeypatch.setattr(env.hs, "owner_id_of", env.vrai_owner_id_of)
    monkeypatch.setattr(requests, "get", lambda *a, **k: _Reponse(200, {"results": []}))
    assert env.hs.owner_id_of("at-1", "someone@example.test") is None
    monkeypatch.setattr(requests, "get", lambda *a, **k: _Reponse(
        200, {"results": [{"id": 77}]}))
    assert env.hs.owner_id_of("at-1", "someone@example.test") == "77"


def test_un_echange_refuse_par_hubspot_ne_part_pas_en_exception(env, monkeypatch, caplog):
    from oto_mcp.auth import flow as oauth_flow

    def refuse(url, **k):
        raise oauth_flow.OAuthExchangeRefused("code expired")

    monkeypatch.setattr(oauth_flow, "exchange_code", refuse)
    with caplog.at_level(logging.INFO, logger="oto_mcp.auth.flow"):
        issue, _ = _callback({"code": "c0de", "state": env.hs.make_state(SUB, ORG, "member")})
    assert issue == "exchange_failed"
    assert not [r for r in caplog.records if r.exc_info]
    assert not env.coffre.lignes


def test_un_refus_ne_consomme_rien(env, monkeypatch):
    """The callback reads the state, it never consumes it: a refusal at HubSpot comes
    back `denied`, and nothing is written."""
    vus = []
    monkeypatch.setattr("oto_mcp.auth.flow.consume_state",
                        lambda aud, data: vus.append(aud) or True)
    issue, _ = _callback({"error": "access_denied",
                          "state": env.hs.make_state(SUB, ORG, "member")})
    assert issue == "denied" and vus == []


def test_un_state_sans_jti_est_refuse(env):
    from oto_mcp.auth import flow as oauth_flow

    payload = {"sub": SUB, "org": ORG, "scope": "member", "app": "", "kind": "user"}
    assert env.hs.read_state(oauth_flow.sign_state("hubspot", payload)) is None


def test_la_connexion_perso_reste_a_son_proprietaire(env, monkeypatch):
    """A personal connection is written on the MEMBER row of the person whose state
    it is — never on the org's, whoever else is in the org."""
    from oto_mcp.auth import flow as oauth_flow

    monkeypatch.setattr(oauth_flow, "exchange_code", lambda url, **k: {
        "access_token": "at-1", "refresh_token": "rt-1", "expires_in": 1800})
    env.reponses[env.hs.INTROSPECT_URL] = [_introspection()]
    _callback({"code": "c0de", "state": env.hs.make_state(SUB, ORG, "member")})
    assert list(env.coffre.lignes) == [("member", MEMBRE, "")]
    assert env.coffre.lignes[("member", MEMBRE, "")]["set_by"] == SUB
    assert env.coffre.ecritures == [env.conn]   # written under the row's lock


# ── Removal: uninstall the app from the portal ──────────────────────────────

AUTRE = f"{ORG}:un-collegue"


def _oauth(app="account", hub_id=123):
    return {"secret": "rt-1", "meta": {"auth": "oauth", "app": app, "hub_id": hub_id}}


@pytest.fixture
def retrait(env, monkeypatch):
    """The vault's other rows (by `hub_id`) and the uninstall calls, both faked."""
    from oto_mcp import credentials_store

    autres: list[dict] = []
    desinstallations: list[str] = []
    monkeypatch.setattr(credentials_store, "holders_by_meta",
                        lambda connector, field, value: [
                            h for h in autres if str(h["meta"].get(field)) == value])
    monkeypatch.setattr(env.hs, "_uninstall_call", lambda token: (
        desinstallations.append(token) or _Reponse(204, {})))
    env.autres, env.desinstallations = autres, desinstallations
    return env


@pytest.mark.parametrize("app", ["account", "user"])
def test_le_retrait_desinstalle_l_app_quand_personne_d_autre_ne_la_tient(retrait, app):
    retrait.coffre.lignes[("member", MEMBRE, "")] = _oauth(app)
    retrait.autres.append({"entity_type": "member", "entity_id": MEMBRE, "account": "",
                           "meta": _oauth(app)["meta"]})
    retrait.reponses[retrait.hs.TOKEN_URL] = [_Reponse(200, {
        "access_token": "at-1", "expires_in": 1800})]
    retrait.hs.uninstall_before_clear("member", MEMBRE)
    assert retrait.desinstallations == ["at-1"]
    assert retrait.appels[0][1]["client_id"] == ("ucid" if app == "user" else "cid")


@pytest.mark.parametrize("app", ["account", "user"])
def test_le_retrait_ne_desinstalle_pas_une_app_qu_une_autre_ligne_tient(retrait, app):
    """HubSpot uninstalls from the WHOLE portal, the personal app too: a colleague's
    connection through the same app in the same portal keeps it installed."""
    retrait.coffre.lignes[("member", MEMBRE, "")] = _oauth(app)
    retrait.autres.append({"entity_type": "member", "entity_id": AUTRE, "account": "",
                           "meta": _oauth(app)["meta"]})
    retrait.hs.uninstall_before_clear("member", MEMBRE)
    assert retrait.desinstallations == [] and retrait.appels == []


def test_l_autre_app_du_meme_portail_ne_retient_pas_la_desinstallation(retrait):
    retrait.coffre.lignes[("org", str(ORG), "")] = _oauth("account")
    retrait.autres.append({"entity_type": "member", "entity_id": AUTRE, "account": "",
                           "meta": _oauth("user")["meta"]})
    retrait.reponses[retrait.hs.TOKEN_URL] = [_Reponse(200, {
        "access_token": "at-1", "expires_in": 1800})]
    retrait.hs.uninstall_before_clear("org", str(ORG))
    assert retrait.desinstallations == ["at-1"]


def test_autres_lignes_illisibles_le_retrait_est_refuse(retrait, monkeypatch):
    """Neither guess is safe (cut colleagues / leave the app installed): the removal
    is refused, nothing is uninstalled."""
    from oto_mcp import credentials_store

    def illisible(*a):
        raise RuntimeError("vault unreachable")

    monkeypatch.setattr(credentials_store, "holders_by_meta", illisible)
    retrait.coffre.lignes[("member", MEMBRE, "")] = _oauth()
    with pytest.raises(retrait.hs.HubSpotUninstallFailed):
        retrait.hs.uninstall_before_clear("member", MEMBRE)
    assert retrait.desinstallations == []


def test_un_grant_mort_au_retrait_ne_bloque_rien(retrait):
    retrait.coffre.lignes[("member", MEMBRE, "")] = _oauth()
    retrait.reponses[retrait.hs.TOKEN_URL] = [_Reponse(400, {"error": "invalid_grant"})]
    retrait.hs.uninstall_before_clear("member", MEMBRE)
    assert retrait.desinstallations == []


@pytest.mark.parametrize("statut", [403, 429, 500])
def test_un_refus_de_desinstallation_refuse_le_retrait(retrait, monkeypatch, statut):
    """An app left installed with its rights is worse than a refused removal."""
    retrait.coffre.lignes[("member", MEMBRE, "")] = _oauth()
    retrait.reponses[retrait.hs.TOKEN_URL] = [_Reponse(200, {
        "access_token": "at-1", "expires_in": 1800})]
    monkeypatch.setattr(retrait.hs, "_uninstall_call",
                        lambda token: _Reponse(statut, {"message": "no"}))
    with pytest.raises(retrait.hs.HubSpotUninstallFailed, match="kept"):
        retrait.hs.uninstall_before_clear("member", MEMBRE)


@pytest.mark.parametrize("statut", [401, 404])
def test_une_installation_deja_partie_laisse_le_retrait_se_faire(retrait, monkeypatch,
                                                                 statut):
    retrait.coffre.lignes[("member", MEMBRE, "")] = _oauth()
    retrait.reponses[retrait.hs.TOKEN_URL] = [_Reponse(200, {
        "access_token": "at-1", "expires_in": 1800})]
    monkeypatch.setattr(retrait.hs, "_uninstall_call",
                        lambda token: _Reponse(statut, {"message": "gone"}))
    retrait.hs.uninstall_before_clear("member", MEMBRE)


def test_hubspot_injoignable_refuse_le_retrait(retrait, monkeypatch):
    import requests

    def injoignable(token):
        raise requests.ConnectionError("down")

    retrait.coffre.lignes[("member", MEMBRE, "")] = _oauth()
    retrait.reponses[retrait.hs.TOKEN_URL] = [_Reponse(200, {
        "access_token": "at-1", "expires_in": 1800})]
    monkeypatch.setattr(retrait.hs, "_uninstall_call", injoignable)
    with pytest.raises(retrait.hs.HubSpotUninstallFailed):
        retrait.hs.uninstall_before_clear("member", MEMBRE)


def test_un_renouvellement_en_panne_refuse_le_retrait(retrait):
    """A configuration fault on the token endpoint (not a dead grant): refused."""
    retrait.coffre.lignes[("member", MEMBRE, "")] = _oauth()
    retrait.reponses[retrait.hs.TOKEN_URL] = [_Reponse(400, {"error": "invalid_client"})]
    with pytest.raises(retrait.hs.HubSpotUninstallFailed):
        retrait.hs.uninstall_before_clear("member", MEMBRE)
    assert retrait.desinstallations == []


def test_le_retrait_reprend_le_jeton_en_cache_sans_renouveler(retrait):
    retrait.coffre.lignes[("member", MEMBRE, "")] = _oauth()
    retrait.hs._keep(("member", MEMBRE, ""), "rt-1", "at-cache", 1800)
    retrait.hs.uninstall_before_clear("member", MEMBRE)
    assert retrait.desinstallations == ["at-cache"] and retrait.appels == []
    assert retrait.hs._TOKENS == {}


def test_un_refus_apres_rotation_garde_le_jeton_neuf(retrait, monkeypatch):
    """The refresh done for the uninstall rotates the refresh token: it is written
    back, so the row a refused removal keeps still works."""
    retrait.coffre.lignes[("member", MEMBRE, "")] = _oauth()
    retrait.reponses[retrait.hs.TOKEN_URL] = [_Reponse(200, {
        "access_token": "at-2", "refresh_token": "rt-2", "expires_in": 1800})]
    monkeypatch.setattr(retrait.hs, "_uninstall_call",
                        lambda token: _Reponse(500, {}))
    with pytest.raises(retrait.hs.HubSpotUninstallFailed):
        retrait.hs.uninstall_before_clear("member", MEMBRE)
    assert retrait.coffre.lignes[("member", MEMBRE, "")]["secret"] == "rt-2"


@pytest.mark.parametrize("ligne", [None, {"secret": "pat-1", "meta": {}},
                                   _oauth(hub_id=None)])
def test_rien_a_desinstaller_pour_une_cle_collee_ou_sans_portail(retrait, ligne):
    if ligne is not None:
        retrait.coffre.lignes[("member", MEMBRE, "")] = ligne
    retrait.hs.uninstall_before_clear("member", MEMBRE)
    assert retrait.desinstallations == [] and retrait.appels == []


def test_le_retrait_oublie_le_jeton_d_acces_en_cache(retrait):
    retrait.coffre.lignes[("member", MEMBRE, "")] = _oauth()
    retrait.hs._keep(("member", MEMBRE, ""), "rt-1", "at-cache", 1800)
    retrait.autres.append({"entity_type": "member", "entity_id": AUTRE, "account": "",
                           "meta": _oauth()["meta"]})
    retrait.hs.uninstall_before_clear("member", MEMBRE)
    assert retrait.hs._TOKENS == {}


@pytest.mark.parametrize("surface", ["org", "group"])
def test_les_surfaces_de_retrait_desinstallent_avant_de_retirer(monkeypatch, surface):
    """The org and team removals call the uninstall BEFORE the row goes (it reads the
    row to find the portal), and only for HubSpot."""
    from oto_mcp.auth import hubspot as hs

    ordre: list[tuple] = []
    monkeypatch.setattr(hs, "uninstall_before_clear",
                        lambda et, eid, account: ordre.append(("uninstall", et, eid, account)))
    if surface == "org":
        from oto_mcp.capabilities.orgs import secrets as cap
        monkeypatch.setattr(cap.org_store, "delete_org_secret",
                            lambda oid, p, account="": ordre.append(("clear", p)) or True)
        inp = types.SimpleNamespace(org_id=ORG, provider="hubspot", account=" ")
    else:
        from oto_mcp.capabilities.groups import secrets as cap
        monkeypatch.setattr(cap.group_store, "delete_group_secret",
                            lambda gid, p, account="": ordre.append(("clear", p)) or True)
        inp = types.SimpleNamespace(group_id=7, provider="hubspot", account="")
    cap._delete_secret(None, inp)
    assert ordre == [("uninstall", surface, str(inp.org_id if surface == "org" else 7), ""),
                     ("clear", "hubspot")]
    ordre.clear()
    inp.provider = "pipedrive"
    cap._delete_secret(None, inp)
    assert ordre == [("clear", "pipedrive")]


@pytest.mark.parametrize("surface", ["org", "group", "member"])
def test_un_echec_de_desinstallation_est_un_refus_nomme_et_garde_la_ligne(monkeypatch,
                                                                         surface):
    from oto_mcp.auth import hubspot as hs
    from oto_mcp.capabilities._types import AuthzDenied

    def echec(et, eid, account):
        raise hs.HubSpotUninstallFailed("kept")

    effaces: list = []
    monkeypatch.setattr(hs, "uninstall_before_clear", echec)
    if surface == "org":
        from oto_mcp.capabilities.orgs import secrets as cap
        monkeypatch.setattr(cap.org_store, "delete_org_secret",
                            lambda *a, **k: effaces.append(a))
        appel = lambda: cap._delete_secret(None, types.SimpleNamespace(
            org_id=ORG, provider="hubspot", account=""))
    elif surface == "group":
        from oto_mcp.capabilities.groups import secrets as cap
        monkeypatch.setattr(cap.group_store, "delete_group_secret",
                            lambda *a, **k: effaces.append(a))
        appel = lambda: cap._delete_secret(None, types.SimpleNamespace(
            group_id=7, provider="hubspot", account=""))
    else:
        from oto_mcp.capabilities import me_credentials as cap
        monkeypatch.setattr(cap, "_exiger_credentialable", lambda *a, **k: None)
        monkeypatch.setattr(cap, "_org_of", lambda sub: ORG)
        monkeypatch.setattr(cap, "_scoped_entity", lambda ctx, scope, org: ("member", MEMBRE))
        monkeypatch.setattr(cap.credentials_store, "clear_credential",
                            lambda *a, **k: effaces.append(a))
        appel = lambda: cap._clear(types.SimpleNamespace(sub=SUB), types.SimpleNamespace(
            provider="hubspot", account="", scope="member"))
    with pytest.raises(AuthzDenied) as e:
        appel()
    assert (e.value.status, e.value.code) == (502, "hubspot_uninstall_failed")
    assert effaces == []


# ── Lists: HubSpot refuses them to a personal (user-level) connection ──────

def _lists_env(env, monkeypatch, perso_meta, shared_meta=None, held=("org",), *,
               multi=False, accounts=("",), guard=True):
    """The member's row resolves by the cascade; a team's or org's row only when pinned
    (`_shared_credential` pins it as an explicit instance). `held` = the levels whose
    row the cascade's presence probe finds; `multi` = the connector's cardinality;
    `guard=False` keeps the real `guard_instance_access`."""
    from oto_mcp import credentials_store, group_store, session_org

    def resoudre(*a, **k):
        pin = session_org.current_call_instance()
        if pin is not None and pin.level in ("group", "org"):
            return types.SimpleNamespace(
                key="team-secret" if pin.level == "group" else "org-secret",
                config=dict(shared_meta or {}), entity_type=pin.level,
                entity_id=str(pin.group_id if pin.level == "group" else pin.org_id),
                account=pin.account or "")
        return _rc("rt-perso", perso_meta)

    monkeypatch.setattr("oto_mcp.access.resolve_credential", resoudre)
    monkeypatch.setattr(credentials_store, "has_credential",
                        lambda etype, eid, conn, account=None: etype in held)
    monkeypatch.setattr(group_store, "lent_instances", lambda gid, provider=None: [])
    monkeypatch.setattr(credentials_store, "list_accounts",
                        lambda etype, eid, conn: [{"account": a, "meta": {}}
                                                  for a in accounts]
                        if etype in held else [])
    monkeypatch.setattr("oto_mcp.access._is_multi_account", lambda p, org=None: multi)
    if guard:
        monkeypatch.setattr("oto_mcp.access.guard_instance_access", lambda sub, ref: ORG)
    monkeypatch.setattr("oto_mcp.access.current_user_sub_or_raise", lambda: SUB)


def _epingles(monkeypatch) -> list:
    """The instances `_shared_credential` pins, in order."""
    from oto_mcp import session_org

    epingles = []
    vrai_pin = session_org.set_call_instance
    monkeypatch.setattr(session_org, "set_call_instance",
                        lambda ref: epingles.append(ref) or vrai_pin(ref))
    return epingles


def test_lists_on_a_pasted_key_serve_it(env, monkeypatch):
    _lists_env(env, monkeypatch, None, held=())
    assert env.hs.bearer_for_lists() == "rt-perso"
    assert not env.appels


def test_lists_on_a_personal_connection_use_the_org_connection(env, monkeypatch):
    _lists_env(env, monkeypatch, {"auth": "oauth", "app": "user", "owner_id": "owner-7",
                                  "hub_id": 7},
               {"auth": "oauth", "app": "account", "hub_id": 7})
    env.coffre.lignes[("org", str(ORG), "")] = {"secret": "org-secret", "meta": {"auth": "oauth", "app": "account"},
                                                "set_by": SUB}
    env.reponses[env.hs.TOKEN_URL] = [_Reponse(200, {
        "access_token": "at-org", "expires_in": 1800})]
    assert env.hs.bearer_for_lists() == "at-org"
    # Renewed with the ORG app, never the personal one; no personal default owner.
    assert env.appels[0][1]["client_id"] == "cid"
    assert env.hs.default_owner("contacts", {}) == {}


def test_lists_on_a_personal_connection_use_an_org_pasted_key(env, monkeypatch):
    _lists_env(env, monkeypatch, {"auth": "oauth", "app": "user", "hub_id": 7}, None)
    lus = []

    def lire_compte(url, headers, timeout):
        lus.append(headers["Authorization"])
        return _Reponse(200, {"portalId": 7})

    monkeypatch.setattr(env.hs.requests, "get", lire_compte)
    # A pasted key names no portal: read once, then cached — not one read per call.
    assert env.hs.bearer_for_lists() == "org-secret"
    assert env.hs.bearer_for_lists() == "org-secret"
    assert lus == ["Bearer org-secret"]
    assert not env.appels


@pytest.mark.parametrize("reponse", [_Reponse(200, {}), _Reponse(401, {"portalId": 7}),
                                     _Reponse(200, {"portalId": 8})])
def test_lists_refuse_a_pasted_org_key_whose_portal_is_not_confirmed(env, monkeypatch,
                                                                     reponse):
    """No portal named (or another one): refused, never a silent "same portal"."""
    from oto_mcp.mcp_errors import McpError

    _lists_env(env, monkeypatch, {"auth": "oauth", "app": "user", "hub_id": 7}, None)
    monkeypatch.setattr(env.hs.requests, "get", lambda url, headers, timeout: reponse)
    with pytest.raises(McpError) as e:
        env.hs.bearer_for_lists()
    assert "portal" in str(e.value) and "your org's" in str(e.value)


def test_lists_without_rights_on_the_shared_connection_are_refused(env, monkeypatch):
    """The team/org row exists but the caller may not use it: the lists refusal, and
    that row is never even read."""
    from oto_mcp.mcp_errors import McpError
    from mcp.types import ErrorData, INVALID_PARAMS

    _lists_env(env, monkeypatch, {"auth": "oauth", "app": "user", "hub_id": 7},
               {"auth": "oauth", "app": "account", "hub_id": 7}, held=("group", "org"))
    monkeypatch.setattr("oto_mcp.access.current_group", lambda sub: 9)

    def refuser(sub, ref):
        raise McpError(ErrorData(code=INVALID_PARAMS, message="no access"))

    monkeypatch.setattr("oto_mcp.access.guard_instance_access", refuser)
    epingles = _epingles(monkeypatch)
    with pytest.raises(McpError) as e:
        env.hs.bearer_for_lists()
    assert str(e.value) == env.hs.LISTS_NEED_ORG
    assert epingles == []
    assert not env.appels


def test_lists_refuse_an_org_row_of_an_org_the_caller_is_not_in(env, monkeypatch):
    """The REAL access guard, no stub: a caller who is not a member of the org is
    refused its row — never pinned, never read."""
    from oto_mcp import roles
    from oto_mcp.mcp_errors import McpError

    _lists_env(env, monkeypatch, {"auth": "oauth", "app": "user", "hub_id": 7},
               {"auth": "oauth", "app": "account", "hub_id": 7}, guard=False)
    membres = []
    monkeypatch.setattr(roles, "is_org_member",
                        lambda sub, org: membres.append((sub, org)) or False)
    epingles = _epingles(monkeypatch)
    with pytest.raises(McpError) as e:
        env.hs.bearer_for_lists()
    assert str(e.value) == env.hs.LISTS_NEED_ORG
    assert membres == [(SUB, ORG)]
    assert epingles == []
    assert not env.appels


def test_lists_go_through_the_team_connection_first(env, monkeypatch):
    """The team's row comes before the org's, as in the cascade — under the real
    access guard (a reader of the team)."""
    from oto_mcp import group_store, roles

    _lists_env(env, monkeypatch, {"auth": "oauth", "app": "user", "hub_id": 7},
               {"hub_id": 7}, held=("group", "org"), guard=False)
    monkeypatch.setattr("oto_mcp.access.current_group", lambda sub: 9)
    monkeypatch.setattr(roles, "can_read_group", lambda sub, gid: (sub, gid) == (SUB, 9))
    monkeypatch.setattr(group_store, "get_group", lambda gid: {"org_id": ORG})
    epingles = _epingles(monkeypatch)
    assert env.hs.bearer_for_lists() == "team-secret"
    assert [(p.level, p.group_id) for p in epingles] == [("group", 9)]


def test_lists_name_the_team_when_its_portal_differs(env, monkeypatch):
    from oto_mcp.mcp_errors import McpError

    _lists_env(env, monkeypatch, {"auth": "oauth", "app": "user", "hub_id": 7},
               {"hub_id": 8}, held=("group",))
    monkeypatch.setattr("oto_mcp.access.current_group", lambda sub: 9)
    with pytest.raises(McpError) as e:
        env.hs.bearer_for_lists()
    assert "your team's connection is on portal 8" in str(e.value)
    assert "your org's" not in str(e.value)


@pytest.mark.parametrize("multi, compte", [(True, "main"), (False, "")])
def test_lists_read_the_shared_account_the_cascade_reads(env, monkeypatch, multi, compte):
    """The account at the org is the cascade's: the single one on a multi-account
    connector, the mono row otherwise — never a row the cascade would not read."""
    _lists_env(env, monkeypatch, {"auth": "oauth", "app": "user", "hub_id": 7},
               {"hub_id": 7}, multi=multi, accounts=("main",))
    epingles = _epingles(monkeypatch)
    assert env.hs.bearer_for_lists() == "org-secret"
    assert [(p.level, p.org_id, p.account) for p in epingles] == [("org", ORG, compte)]


def _nommer(comment: str, monkeypatch) -> tuple[dict, list]:
    """How a call names the personal row: (kwargs of `bearer_for_lists`, tokens to
    reset)."""
    from oto_mcp import instance_refs, session_org

    perso = instance_refs.InstanceRef(level="member", connector="hubspot", org_id=ORG,
                                      sub=SUB)
    if comment == "account":
        return {"account": "moi"}, []
    if comment == "_account":
        return {}, [(session_org.reset_call_account, session_org.set_call_account("moi"))]
    if comment == "_instance":
        return {}, [(session_org.reset_call_instance, session_org.set_call_instance(perso))]
    if comment == "project_instance":
        monkeypatch.setattr("oto_mcp.access.project_pinned_instance",
                            lambda p, project_id=None: perso if p == "hubspot" else None)
        return {}, []
    monkeypatch.setattr("oto_mcp.access.project_pinned_identity",
                        lambda c, project_id=None: "moi" if c == "hubspot" else None)
    return {}, []


@pytest.mark.parametrize("comment, a_passer", [
    ("account", "`_account=`"), ("_account", "`_account=`"),
    ("_instance", "`_instance=`"), ("project_instance", "`_instance=`"),
    ("project_account", "`_account=`")])
def test_lists_never_replace_a_named_account(env, monkeypatch, comment, a_passer):
    """A named account is never replaced: the personal row the call named is refused
    with what to pass instead — the shared levels are not even walked."""
    from oto_mcp.mcp_errors import McpError

    _lists_env(env, monkeypatch, {"auth": "oauth", "app": "user", "hub_id": 7},
               {"auth": "oauth", "app": "account", "hub_id": 7}, multi=True)
    marches = []
    monkeypatch.setattr("oto_mcp.access.walk_cascade",
                        lambda *a, **k: marches.append(a) or iter(()))
    kwargs, jetons = _nommer(comment, monkeypatch)
    try:
        with pytest.raises(McpError) as e:
            env.hs.bearer_for_lists(**kwargs)
    finally:
        for reset, jeton in reversed(jetons):
            reset(jeton)
    message = str(e.value)
    assert message.startswith(env.hs.LISTS_NEED_ORG)
    assert "a named account is never replaced" in message and a_passer in message
    assert marches == []
    assert not env.appels


def test_lists_hand_over_when_the_account_name_is_not_read(env, monkeypatch):
    """On a single-account connector the cascade does not read `_account=`: the
    personal row was not named, the org's connection serves."""
    from oto_mcp import session_org

    _lists_env(env, monkeypatch, {"auth": "oauth", "app": "user", "hub_id": 7},
               {"hub_id": 7}, multi=False)
    jeton = session_org.set_call_account("moi")
    try:
        assert env.hs.bearer_for_lists() == "org-secret"
    finally:
        session_org.reset_call_account(jeton)


def test_lists_on_a_personal_connection_alone_are_refused_up_front(env, monkeypatch):
    from oto_mcp.mcp_errors import McpError

    _lists_env(env, monkeypatch, {"auth": "oauth", "app": "user"}, held=())
    with pytest.raises(McpError) as e:
        env.hs.bearer_for_lists()
    assert "org level" in str(e.value) and "private-app key" in str(e.value)
    assert not env.appels       # no token minted, nothing sent to HubSpot


def test_lists_refuse_an_org_connection_on_another_portal(env, monkeypatch):
    from oto_mcp.mcp_errors import McpError

    _lists_env(env, monkeypatch, {"auth": "oauth", "app": "user", "hub_id": 1},
               {"hub_id": 2})
    with pytest.raises(McpError) as e:
        env.hs.bearer_for_lists()
    assert "your org's connection is on portal 2" in str(e.value)
    assert not env.appels


@pytest.mark.parametrize("multi, servie", [(True, "pat-org"), (False, None)])
def test_lists_hand_over_through_the_real_pinned_resolution(env, monkeypatch, multi,
                                                            servie):
    """No stub on the pinned resolution: the org row (a named account, as a pasted
    key may be) is read by `_resolve_pinned_instance`, under the pin it set — on a
    multi-account connector only; on a single-account one the cascade reads the mono
    row, absent here, and the lists are refused."""
    from oto_mcp import access, credentials_store, group_store, session_org
    from oto_mcp.mcp_errors import McpError

    vraie = access.resolve_credential
    lus = []

    def resoudre(*a, **k):
        if session_org.current_call_instance() is not None:
            return vraie(*a, **k)
        return _rc("rt-perso", {"auth": "oauth", "app": "user", "hub_id": 7})

    monkeypatch.setattr(env.hs.requests, "get",
                        lambda url, headers, timeout: _Reponse(200, {"portalId": 7}))

    def lire(etype, eid, provider, account=""):
        lus.append((etype, eid, provider, account))
        return "pat-org" if (etype, eid, account) == ("org", str(ORG), "main") else None

    monkeypatch.setattr("oto_mcp.access.resolve_credential", resoudre)
    monkeypatch.setattr(credentials_store, "has_credential",
                        lambda etype, eid, conn, account=None: etype == "org")
    monkeypatch.setattr(group_store, "lent_instances", lambda gid, provider=None: [])
    monkeypatch.setattr(credentials_store, "list_accounts",
                        lambda etype, eid, conn: [{"account": "main", "meta": {}}]
                        if etype == "org" else [])
    monkeypatch.setattr("oto_mcp.access._is_multi_account", lambda p, org=None: multi)
    monkeypatch.setattr(credentials_store, "get_credential", lire)
    monkeypatch.setattr("oto_mcp.access.guard_instance_access", lambda sub, ref: ORG)
    monkeypatch.setattr("oto_mcp.access.current_user_sub_or_raise", lambda: SUB)
    monkeypatch.setattr("oto_mcp.access.exiger_service_prete", lambda *a, **k: None)
    if servie:
        assert env.hs.bearer_for_lists() == servie
    else:
        with pytest.raises(McpError) as e:
            env.hs.bearer_for_lists()
        assert str(e.value) == env.hs.LISTS_NEED_ORG
    assert lus == [("org", str(ORG), "hubspot", "main" if multi else "")]
    assert session_org.current_call_instance() is None   # the pin does not leak
