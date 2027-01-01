"""« Connecter Sellsy » — code d'autorisation + PKCE avec l'app Sellsy de l'instance.

Verrouille : l'URL de connexion (PKCE S256, vérificateur porté par le state signé, pas
de `scope`), le retour (échange avec le vérificateur, rangement `{"refresh_token"}` +
`meta.auth="oauth"` au palier demandé, droits revérifiés), le renouvellement (rotation
écrite SOUS le verrou de la ligne, grant mort ⇒ ligne marquée, faute de config ⇒ rien
de détruit), la carte (Connect offert seulement une fois l'app posée), et le branchement
des outils (jeton d'accès + rappel sur 401, l'accès personnel collé reste servi).

Le protocole vit dans oto-core (`oto.tools.sellsy.auth`) : ici un faux module, pour que
la suite ne dépende pas du tag épinglé.
"""
from __future__ import annotations

import contextlib
import json
import threading
import types
from urllib.parse import parse_qs, urlparse

import pytest

from _app_instance_simule import coffre_depuis_les_reglages

ORG = 7
SUB = "sub-1"


class _AuthError(RuntimeError):
    def __init__(self, msg, status_code=None, error=None):
        super().__init__(msg)
        self.status_code, self.error = status_code, error


class _GrantExpired(_AuthError):
    pass


def _grant(access="at-1", refresh="rt-1", expires_in=86400):
    return types.SimpleNamespace(access_token=access, refresh_token=refresh,
                                 expires_in=expires_in, scope=None)


class _Coeur:
    """Le faux `oto.tools.sellsy.auth` : enregistre les appels, rend des réponses en file."""
    SellsyAuthError = _AuthError
    SellsyGrantExpired = _GrantExpired

    def __init__(self):
        self.appels: list[tuple] = []
        self.refreshs: list = []

    def authorize_url(self, client_id, redirect_uri, state, challenge):
        from urllib.parse import urlencode
        return "https://login.sellsy.test/oauth2/authorization?" + urlencode({
            "response_type": "code", "client_id": client_id, "redirect_uri": redirect_uri,
            "state": state, "code_challenge": challenge, "code_challenge_method": "S256"})

    def exchange_code(self, client_id, client_secret, code, redirect_uri, verifier):
        self.appels.append(("exchange", client_id, client_secret, code, redirect_uri, verifier))
        return _grant()

    def refresh(self, client_id, client_secret, refresh_token):
        self.appels.append(("refresh", client_id, client_secret, refresh_token))
        r = self.refreshs.pop(0)
        if isinstance(r, Exception):
            raise r
        return r


class _Coffre:
    def __init__(self):
        self.lignes: dict[tuple, dict] = {}
        self.rejets: list[tuple] = []
        self.ecritures: list = []

    def get(self, entity_type, entity_id, connector, account=""):
        assert connector == "sellsy"
        ligne = self.lignes.get((entity_type, entity_id, account))
        return dict(ligne) if ligne else None

    def set(self, entity_type, entity_id, connector, secret, set_by=None,
            meta=None, conn=None, account="", expected_version=None):
        assert connector == "sellsy"
        self.lignes[(entity_type, entity_id, account)] = {
            "secret": secret, "meta": dict(meta or {}), "set_by": set_by}
        self.ecritures.append(conn)

    def relire(self, conn, entity_type, entity_id, connector, account=""):
        return self.get(entity_type, entity_id, connector, account)

    def remplacer(self, conn, entity_type, entity_id, connector, account="", *,
                  attendu, nouveau):
        ligne = self.lignes.get((entity_type, entity_id, account))
        if ligne is None or ligne["secret"] != attendu:
            return False
        if nouveau != attendu:
            ligne["secret"] = nouveau
            self.ecritures.append(conn)
        return True

    def marquer(self, entity_type, entity_id, provider, account, error, verdict=None,
                conn=None):
        self.rejets.append((entity_type, entity_id, account, verdict))


def _reglages(monkeypatch, poses):
    from oto_mcp.db import connector_settings as store
    monkeypatch.setattr(store, "list_connector_settings",
                        lambda key=None, conn=None: [
                            {"scope_type": "platform", "scope_id": "platform",
                             "connector": "sellsy", "key": k, "value": v}
                            for k, v in poses.items()])
    coffre_depuis_les_reglages(monkeypatch)


@pytest.fixture
def env(monkeypatch):
    from oto_mcp import credentials_store
    from oto_mcp.auth import sellsy as sa
    from oto_mcp.connectors import health as connector_health

    _reglages(monkeypatch, {"client_id": "cid", "client_secret": "csec"})
    coffre = _Coffre()
    monkeypatch.setattr(credentials_store, "get_credential_with_meta", coffre.get)
    monkeypatch.setattr(credentials_store, "set_credential", coffre.set)
    monkeypatch.setattr(connector_health, "mark_rejected", coffre.marquer)
    monkeypatch.setattr(credentials_store, "remplacer_secret", coffre.remplacer)
    monkeypatch.setattr(credentials_store, "get_credential_for_update", coffre.relire)
    monkeypatch.setattr("oto_mcp.access.current_org", lambda sub: ORG)
    monkeypatch.setattr("oto_mcp.access.current_group", lambda sub: None)
    monkeypatch.setattr("oto_mcp.roles.is_org_admin", lambda sub, org: False)
    monkeypatch.setattr("oto_mcp.roles.is_org_member", lambda sub, org: True)
    monkeypatch.setattr("oto_mcp.connectors.activation.cran_qui_coupe",
                        lambda c, org=None, group=None: None)
    monkeypatch.setattr("oto_mcp.auth.flow.consume_state", lambda aud, data: True)
    monkeypatch.setenv("OTO_MCP_PUBLIC_URL", "https://mcp.exemple.test")
    monkeypatch.setenv("OTO_MCP_OAUTH_STATE_SECRET", "secret-de-signature-de-test")
    coeur = _Coeur()
    monkeypatch.setattr(sa, "_coeur", lambda: coeur)
    verrou, conn = threading.Lock(), object()

    @contextlib.contextmanager
    def faux_verrou(row):
        with verrou:
            yield conn

    monkeypatch.setattr(sa, "_verrou_ligne", faux_verrou)
    sa._TOKENS.clear()
    yield types.SimpleNamespace(sa=sa, coffre=coffre, coeur=coeur, conn=conn)
    sa._TOKENS.clear()


def _member_row():
    from oto_mcp import credentials_store
    return ("member", credentials_store.member_id(ORG, SUB), "")


def _start(env, scope="member"):
    url = env.sa.build_auth_url(SUB, scope)
    q = {k: v[0] for k, v in parse_qs(urlparse(url).query).items()}
    return url, q


# ── Démarrage ───────────────────────────────────────────────────────────────

def test_auth_url_is_pkce_s256_with_the_instance_app_and_our_callback(env):
    _, q = _start(env)
    assert q["client_id"] == "cid"
    assert q["code_challenge_method"] == "S256" and q["code_challenge"]
    assert q["redirect_uri"] == "https://mcp.exemple.test/api/sellsy/oauth/callback"
    assert "scope" not in q   # Sellsy grants the scopes ticked on the app
    d = env.sa.read_state(q["state"])
    assert d["sub"] == SUB and d["org"] == ORG and d["scope"] == "member" and d["v"]


def test_org_level_needs_an_org_admin(env):
    with pytest.raises(PermissionError):
        env.sa.build_auth_url(SUB, "org")


def test_missing_app_is_named_with_the_command(env, monkeypatch):
    _reglages(monkeypatch, {"client_id": "cid"})
    with pytest.raises(env.sa.SellsyOAuthError) as e:
        env.sa.build_auth_url(SUB)
    assert "client_secret" in str(e.value) and "POST /api/admin/connectors/settings" in str(e.value)


def test_state_of_another_flow_is_refused(env):
    from oto_mcp.auth import flow as oauth_flow
    alien = oauth_flow.sign_state("hubspot", {"sub": SUB, "org": ORG, "scope": "member",
                                              "v": "x", "jti": "j", "app": ""})
    assert env.sa.read_state(alien) is None


def test_card_offers_connect_only_once_the_app_is_set(env, monkeypatch):
    assert env.sa.app_ready_scopes(SUB) == ["member", "org", "group"]
    _reglages(monkeypatch, {})
    assert env.sa.app_ready_scopes(SUB) == []


def test_callback_route_is_mounted_and_its_query_is_never_logged():
    from oto_mcp.auth import flow as oauth_flow
    from oto_mcp.journal_secrets import requete_secrete
    assert "sellsy" in oauth_flow.load_returns()
    assert oauth_flow.return_for_card("sellsy").callback_path == "/api/sellsy/oauth/callback"
    assert requete_secrete("/api/sellsy/oauth/callback")


# ── Retour ──────────────────────────────────────────────────────────────────

def test_return_exchanges_with_the_verifier_and_stores_the_refresh_token(env):
    _, q = _start(env)
    verifier = env.sa.read_state(q["state"])["v"]
    out = env.sa.RETURN.finish(env.sa.read_state(q["state"]), "the-code")
    assert out == {"account": None, "scope": "member"}
    assert env.coeur.appels == [("exchange", "cid", "csec", "the-code",
                                 "https://mcp.exemple.test/api/sellsy/oauth/callback",
                                 verifier)]
    ligne = env.coffre.lignes[_member_row()]
    assert json.loads(ligne["secret"]) == {"refresh_token": "rt-1"}
    assert ligne["meta"]["auth"] == "oauth" and ligne["meta"]["client_id"] == "cid"
    assert env.coffre.ecritures == [env.conn]          # written under the row lock
    # the exchange's access token is cached: the first call pays no refresh
    assert env.sa.access_token_for_row(_member_row(), ligne["secret"]) == "at-1"
    assert not [a for a in env.coeur.appels if a[0] == "refresh"]


def test_return_rechecks_the_right_to_write_at_org_level(env, monkeypatch):
    monkeypatch.setattr("oto_mcp.roles.is_org_admin", lambda sub, org: True)
    _, q = _start(env, "org")
    monkeypatch.setattr("oto_mcp.roles.is_org_admin", lambda sub, org: False)
    from oto_mcp.auth.flow import CompletionRefused
    with pytest.raises(CompletionRefused) as e:
        env.sa.RETURN.finish(env.sa.read_state(q["state"]), "code")
    assert e.value.status == 403 and not env.coffre.lignes


def test_refused_exchange_is_an_exchange_refusal(env, monkeypatch):
    from oto_mcp.auth.flow import OAuthExchangeRefused

    def refuse(*a):
        raise _AuthError("Sellsy refused the code exchange (HTTP 400): invalid_grant", 400)
    monkeypatch.setattr(env.coeur, "exchange_code", refuse)
    _, q = _start(env)
    with pytest.raises(OAuthExchangeRefused):
        env.sa.RETURN.finish(env.sa.read_state(q["state"]), "code")


@pytest.mark.parametrize("perdu,valeur", [
    ("oto_mcp.roles.is_org_member", lambda sub, org: False),
    ("oto_mcp.connectors.activation.cran_qui_coupe",
     lambda c, org=None, group=None: "org"),
])
def test_return_rechecks_membership_and_the_open_connector(env, monkeypatch, perdu, valeur):
    from oto_mcp.auth.flow import CompletionRefused

    _, q = _start(env)
    monkeypatch.setattr(perdu, valeur)
    with pytest.raises(CompletionRefused) as e:
        env.sa.RETURN.finish(env.sa.read_state(q["state"]), "code")
    assert e.value.status == 403 and not env.coffre.lignes and env.coeur.appels == []


def test_the_verifier_travels_sealed_in_the_state(env):
    from oto_mcp.auth import flow as oauth_flow

    _, q = _start(env)
    brut = oauth_flow.read_state(env.sa.AUD, q["state"])
    assert "v" not in brut and brut["vs"]
    assert env.sa.read_state(q["state"])["v"] not in json.dumps(brut)


# ── Renouvellement ──────────────────────────────────────────────────────────

def _oauth_row(env, refresh="rt-1", client_id="cid"):
    row = _member_row()
    env.coffre.lignes[row] = {"secret": env.sa.pack(refresh), "set_by": SUB,
                              "meta": {"auth": "oauth", "client_id": client_id}}
    return row


def test_refresh_rotates_the_refresh_token_under_the_lock(env):
    row = _oauth_row(env)
    env.coeur.refreshs.append(_grant("at-2", "rt-2"))
    assert env.sa.access_token_for_row(row, env.sa.pack("rt-1")) == "at-2"
    assert env.coeur.appels == [("refresh", "cid", "csec", "rt-1")]
    assert json.loads(env.coffre.lignes[row]["secret"]) == {"refresh_token": "rt-2"}
    assert env.coffre.lignes[row]["meta"]["auth"] == "oauth"
    assert env.coffre.ecritures == [env.conn]
    # cached under the NEW refresh token
    assert env.sa.access_token_for_row(row, env.sa.pack("rt-2")) == "at-2"
    assert len(env.coeur.appels) == 1


def test_dead_grant_marks_the_row_and_asks_to_reconnect(env):
    row = _oauth_row(env)
    env.coeur.refreshs.append(_GrantExpired("invalid_grant", 400))
    with pytest.raises(env.sa.SellsyReauthRequired, match="Reconnect"):
        env.sa.access_token_for_row(row, env.sa.pack("rt-1"))
    assert len(env.coffre.rejets) == 1 and env.coffre.rejets[0][:3] == row
    assert row in env.coffre.lignes            # marked, never purged


def test_configuration_fault_destroys_nothing(env):
    row = _oauth_row(env)
    env.coeur.refreshs.append(_AuthError("invalid_client", 401))
    with pytest.raises(env.sa.SellsyOAuthError) as e:
        env.sa.access_token_for_row(row, env.sa.pack("rt-1"))
    assert not isinstance(e.value, env.sa.SellsyReauthRequired)
    assert env.coffre.rejets == [] and env.coffre.ecritures == []


def test_grant_of_another_app_asks_to_reconnect(env):
    row = _oauth_row(env, client_id="old-app")
    with pytest.raises(env.sa.SellsyReauthRequired):
        env.sa.access_token_for_row(row, env.sa.pack("rt-1"))
    assert env.coeur.appels == []


def test_renew_after_401_drops_the_refused_token(env):
    row = _oauth_row(env)
    env.sa._keep(row, "rt-1", "at-old", 86400)
    env.coeur.refreshs.append(_grant("at-new", "rt-2"))
    rc = types.SimpleNamespace(entity_type=row[0], entity_id=row[1], account="",
                               secret=env.sa.pack("rt-1"))
    assert env.sa.renew_after_401(rc, "at-old") == "at-new"


def test_a_row_reconnected_during_the_call_is_neither_written_nor_marked(env, monkeypatch):
    row = _oauth_row(env)
    env.coffre.lignes[row]["meta"]["connected_at"] = "2026-12-01T00:00:00Z"

    def reconnect_meanwhile(client_id, client_secret, refresh_token):
        env.coffre.lignes[row] = {
            "secret": env.sa.pack("rt-other"), "set_by": SUB,
            "meta": {"auth": "oauth", "client_id": "cid",
                     "connected_at": "2026-12-02T00:00:00Z"}}
        raise _GrantExpired("invalid_grant", 400)

    monkeypatch.setattr(env.coeur, "refresh", reconnect_meanwhile)
    with pytest.raises(env.sa.SellsyOAuthError, match="changed during the call"):
        env.sa.access_token_for_row(row, env.sa.pack("rt-1"))
    assert env.coffre.rejets == [] and env.coffre.ecritures == []


# ── Outils ──────────────────────────────────────────────────────────────────

def _tool(monkeypatch, rc):
    import asyncio
    from unittest.mock import MagicMock
    from fastmcp import FastMCP
    from oto_mcp.tools import sellsy

    cls = MagicMock()
    monkeypatch.setattr("oto.tools.sellsy.SellsyClient", cls)
    monkeypatch.setattr("oto_mcp.access.resolve_credential", lambda provider, **kw: rc)
    m = FastMCP("t")
    sellsy.register(m)
    return asyncio.run(m.get_tool("sellsy_ref")), cls


def test_tools_use_the_access_token_of_an_oauth_row(env, monkeypatch):
    row = _oauth_row(env)
    env.sa._keep(row, "rt-1", "at-cached", 86400)
    rc = types.SimpleNamespace(entity_type=row[0], entity_id=row[1], account="",
                               secret=env.sa.pack("rt-1"),
                               config={"auth": "oauth", "client_id": "cid"},
                               fields={"refresh_token": "rt-1"})
    tool, cls = _tool(monkeypatch, rc)
    tool.fn(kind="steps", pipeline_id=5)
    kwargs = cls.call_args.kwargs
    assert kwargs["access_token"] == "at-cached" and callable(kwargs["renew_token"])
    cls.return_value.list_records.assert_called_once_with(
        "opportunities/pipelines/5/steps", limit=None)


def test_tools_still_serve_a_pasted_personal_access(env, monkeypatch):
    rc = types.SimpleNamespace(config={}, fields={"client_id": "id", "client_secret": "sec"})
    tool, cls = _tool(monkeypatch, rc)
    tool.fn(kind="staffs")
    assert cls.call_args.kwargs == {"client_id": "id", "client_secret": "sec",
                                    "max_retry_wait": 65.0}


def test_tool_client_caps_retry_waits_below_the_tool_timeout():
    """The per-request retry budget stays below the 120 s tool cut."""
    from oto_mcp.tools.sellsy import _MAX_RETRY_WAIT_S

    assert 60 < _MAX_RETRY_WAIT_S < 120 - 30


def test_quota_refusal_names_the_exhausted_window():
    from oto_mcp.tools.sellsy import _upstream_message
    e = types.SimpleNamespace(status_code=429, body={}, window="day", retry_after=None)
    assert "daily" in _upstream_message(e) and "every integration" in _upstream_message(e)
    e = types.SimpleNamespace(status_code=429, body={}, window="minute", retry_after=41.2)
    assert "42 s" in _upstream_message(e)


def test_oauth_401_says_reconnect():
    from oto_mcp.tools.sellsy import _upstream_message
    e = types.SimpleNamespace(status_code=401, body="x")
    assert "reconnect" in _upstream_message(e, oauth=True)
    assert "client_id" in _upstream_message(e)


def test_verify_probe_of_an_oauth_row_goes_through_the_locked_path(env, monkeypatch):
    """`connectors.verify` hands the probe `rc.fields`, `rc.config` and the tested row
    (`instance`): a signed-in row is renewed under its lock, never refreshed blind."""
    from unittest.mock import MagicMock
    from oto_mcp.tools.sellsy import _verify

    row = _oauth_row(env)
    env.coeur.refreshs.append(_grant("at-v", "rt-2"))
    cls = MagicMock()
    monkeypatch.setattr("oto.tools.sellsy.SellsyClient", cls)
    _verify({"refresh_token": "rt-1"}, {"auth": "oauth", "client_id": "cid"}, instance=row)
    assert cls.call_args.kwargs == {"access_token": "at-v"}
    assert json.loads(env.coffre.lignes[row]["secret"]) == {"refresh_token": "rt-2"}
    cls.return_value.list_records.assert_called_once_with("staffs", limit=1)
    with pytest.raises(RuntimeError):
        _verify({"refresh_token": "rt-2"}, {"auth": "oauth"}, instance=None)


def test_verify_probe_of_a_pasted_access_uses_client_credentials(monkeypatch):
    from unittest.mock import MagicMock
    from oto_mcp.tools.sellsy import _verify
    cls = MagicMock()
    monkeypatch.setattr("oto.tools.sellsy.SellsyClient", cls)
    _verify({"client_id": "id", "client_secret": "sec"}, {})
    assert cls.call_args.kwargs == {"client_id": "id", "client_secret": "sec"}


# ── Sans app d'instance : repli sur l'accès personnel collé ─────────────────
# Une instance (ou un tenant servi par elle) sans `client_id` / `client_secret` Sellsy
# ne doit rien casser : la carte garde le formulaire, Connecter n'est ni promis ni
# exploitable, et les lignes collées d'avant servent comme avant.

def _sans_app(monkeypatch):
    _reglages(monkeypatch, {})


def test_without_the_app_the_card_keeps_the_pasted_fields_and_promises_no_connect(
        env, monkeypatch):
    from oto_mcp import providers
    from oto_mcp.connectors import flow as connector_flow

    _sans_app(monkeypatch)
    c = providers.REGISTRY["sellsy"]
    assert [f.name for f in c.credential_fields] == ["client_id", "client_secret"]
    assert {"byo_user", "byo_org"} <= set(c.auth_modes)
    assert connector_flow.readiness("sellsy", SUB) == (False, [])
    assert "only without" not in c.credential_fields[0].help
    # a pasted pair is a COMPLETE credential: verified before persist, never "pending"
    # an authorization step that needs the instance's app
    from oto_mcp import status_hints
    assert status_hints.credential_state(
        "sellsy", {"client_id": "id", "client_secret": "sec"}) is None


def test_without_the_app_connect_start_is_a_named_503(env, monkeypatch):
    from oto_mcp.capabilities._types import AuthzDenied

    _sans_app(monkeypatch)
    with pytest.raises(AuthzDenied) as e:
        env.sa._start_flow(types.SimpleNamespace(sub=SUB), {})
    assert e.value.status == 503 and e.value.code == "oauth_misconfigured"
    assert "personal API access" in e.value.message
    assert env.coeur.appels == [] and not env.coffre.lignes


def test_app_removed_before_the_return_is_a_named_refusal(env, monkeypatch):
    from oto_mcp.auth.flow import CompletionRefused

    _, q = _start(env)
    _sans_app(monkeypatch)
    with pytest.raises(CompletionRefused) as e:
        env.sa.RETURN.finish(env.sa.read_state(q["state"]), "code")
    assert e.value.status == 503 and e.value.code == "oauth_misconfigured"
    assert "client_id" in e.value.message
    assert env.coeur.appels == [] and not env.coffre.lignes


def _app_interdite(monkeypatch, sa):
    """Toute lecture de l'app d'instance fait échouer le test : une ligne collée ne la
    lit jamais."""
    from oto_mcp.auth import app_instance

    def interdit(*a, **k):
        raise AssertionError("a pasted personal access must not read the instance app")
    monkeypatch.setattr(sa, "_settings", interdit)
    monkeypatch.setattr(sa, "_coeur", interdit)
    monkeypatch.setattr(app_instance, "reglages", interdit)


@pytest.mark.parametrize("app_posee", [True, False])
def test_pasted_access_works_the_same_with_or_without_the_app(env, monkeypatch, app_posee):
    from unittest.mock import MagicMock
    from oto_mcp.tools.sellsy import _verify

    if not app_posee:
        _sans_app(monkeypatch)
    _app_interdite(monkeypatch, env.sa)
    # a legacy row: no `auth` in meta (maybe a `verified_at` from the paste)
    rc = types.SimpleNamespace(config={"verified_at": "2026-11-02T10:00:00+00:00"},
                               fields={"client_id": "id", "client_secret": "sec"})
    tool, cls = _tool(monkeypatch, rc)
    tool.fn(kind="staffs")
    assert cls.call_args.kwargs == {"client_id": "id", "client_secret": "sec",
                                    "max_retry_wait": 65.0}
    # "Test the connection" and verify-before-persist: client_credentials, as before
    cls = MagicMock()
    monkeypatch.setattr("oto.tools.sellsy.SellsyClient", cls)
    _verify({"client_id": "id", "client_secret": "sec"}, {}, instance=_member_row())
    assert cls.call_args.kwargs == {"client_id": "id", "client_secret": "sec"}
    cls.return_value.list_records.assert_called_once_with("staffs", limit=1)


def test_oauth_row_after_the_app_was_removed_is_a_clean_error(env, monkeypatch):
    from oto_mcp.mcp_errors import McpError
    from unittest.mock import MagicMock
    from oto_mcp.tools.sellsy import _verify

    row = _oauth_row(env)
    _sans_app(monkeypatch)
    rc = types.SimpleNamespace(entity_type=row[0], entity_id=row[1], account="",
                               secret=env.sa.pack("rt-1"),
                               config={"auth": "oauth", "client_id": "cid"},
                               fields={"refresh_token": "rt-1"})
    tool, cls = _tool(monkeypatch, rc)
    with pytest.raises(McpError) as e:
        tool.fn(kind="staffs")
    msg = e.value.error.message
    assert "not configured on this instance" in msg and "personal API access" in msg
    assert not cls.called
    # a 401 renewal on that row: the same named refusal, no crash
    env.sa._keep(row, "rt-1", "at-old", 86400)
    with pytest.raises(env.sa.SellsyOAuthError) as e2:
        env.sa.renew_after_401(rc, "at-old")
    assert not isinstance(e2.value, env.sa.SellsyReauthRequired)
    # "Test the connection": the probe raises the named message (verify → ok:false)
    cls = MagicMock()
    monkeypatch.setattr("oto.tools.sellsy.SellsyClient", cls)
    with pytest.raises(env.sa.SellsyOAuthError, match="not configured"):
        _verify({"refresh_token": "rt-1"}, {"auth": "oauth", "client_id": "cid"},
                instance=row)
    # nothing destroyed, nothing marked "to reconnect": setting the app back revives it
    assert env.coffre.rejets == [] and env.coffre.ecritures == []
    assert json.loads(env.coffre.lignes[row]["secret"]) == {"refresh_token": "rt-1"}
    assert env.coeur.appels == []


def test_only_the_platform_scope_of_this_instance_sets_the_app(env, monkeypatch):
    """The app is read from THIS instance's platform settings only: a sellsy row at
    another scope, or another connector's app, promises nothing. (Each instance has its
    own database: prod's app is never seen by preprod.)"""
    from oto_mcp.db import connector_settings as store

    rows = [{"scope_type": "org", "scope_id": str(ORG), "connector": "sellsy",
             "key": "client_id", "value": "cid-org"},
            {"scope_type": "group", "scope_id": "3", "connector": "sellsy",
             "key": "client_secret", "value": "csec-g"},
            {"scope_type": "platform", "scope_id": "platform", "connector": "hubspot",
             "key": "client_id", "value": "hub"},
            {"scope_type": "platform", "scope_id": "platform", "connector": "hubspot",
             "key": "client_secret", "value": "hubsec"}]
    monkeypatch.setattr(store, "list_connector_settings", lambda key=None, conn=None: rows)
    coffre_depuis_les_reglages(monkeypatch)
    assert env.sa.app_ready_scopes(SUB) == []
    with pytest.raises(env.sa.SellsyOAuthError):
        env.sa.app()


def test_settings_outage_promises_no_connect_and_keeps_the_form(env, monkeypatch):
    from oto_mcp.auth import app_instance

    def panne(*a, **k):
        raise RuntimeError("db down")
    monkeypatch.setattr(app_instance, "manquantes", panne)
    assert env.sa.app_ready_scopes(SUB) == []
