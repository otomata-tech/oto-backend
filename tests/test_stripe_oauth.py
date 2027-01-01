"""« Connect with Stripe » — Stripe App OAuth next to the pasted key (`auth/stripe.py`).

Checked here: the install link carries the instance's app and a state bound to this
flow; without the app the card offers nothing and a start refuses naming the settings;
the return exchanges the code with the instance's secret key (HTTP Basic) and writes the
refresh token packed with `meta.auth = "oauth"` and the connected account; the tools
get an access token (cached), a ROTATED refresh token is written back under the row's
lock, concurrent callers renew once, a dead grant marks the row, a refusal of our key
does not; a pasted key keeps working unchanged and `stripe_account` is ignored under
OAuth; a refused write under OAuth says to paste a key.

⚠️ No real call to Stripe: `_post` is faked.
"""
from __future__ import annotations

import contextlib
import json
import threading
import types
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

import pytest

import _coffre_memoire

from _app_instance_simule import coffre_depuis_les_reglages

ORG = 42
SUB = "user-de-test"
MEMBRE = f"{ORG}:{SUB}"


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
        self.ecritures: list = []
        self.relectures: list = []

    def get(self, entity_type, entity_id, connector, account=""):
        assert connector == "stripe"
        ligne = self.lignes.get((entity_type, entity_id, account))
        return dict(ligne) if ligne else None

    def set(self, entity_type, entity_id, connector, secret, set_by=None,
            meta=None, conn=None, account="", expected_version=None):
        assert connector == "stripe"
        self.lignes[(entity_type, entity_id, account)] = {
            "secret": secret, "meta": dict(meta or {}), "set_by": set_by}
        self.ecritures.append(conn)

    def relire(self, conn, entity_type, entity_id, connector, account=""):
        self.relectures.append(conn)
        return self.get(entity_type, entity_id, connector, account)

    def marquer(self, entity_type, entity_id, provider, account, error, verdict=None,
                conn=None):
        self.rejets.append((entity_type, entity_id, account, verdict))


def _reglages(monkeypatch, **valeurs):
    from oto_mcp.db import connector_settings as store

    monkeypatch.setattr(store, "list_connector_settings", lambda key=None, conn=None: [
        {"scope_type": "platform", "scope_id": "platform", "connector": "stripe",
         "key": k, "value": v} for k, v in valeurs.items()])
    coffre_depuis_les_reglages(monkeypatch)


@pytest.fixture
def env(monkeypatch):
    from oto_mcp import credentials_store
    from oto_mcp.auth import stripe as st
    from oto_mcp.connectors import health as connector_health

    _reglages(monkeypatch, client_id="ca_test", client_secret="sk_live_instance")
    coffre = _Coffre()
    monkeypatch.setattr(credentials_store, "get_credential_with_meta", coffre.get)
    monkeypatch.setattr(credentials_store, "get_credential_for_update", coffre.relire)
    monkeypatch.setattr(credentials_store, "set_credential", coffre.set)
    monkeypatch.setattr(credentials_store, "remplacer_secret", _coffre_memoire.remplacer)
    monkeypatch.setattr(connector_health, "mark_rejected", coffre.marquer)
    monkeypatch.setattr("oto_mcp.access.current_org", lambda sub: ORG)
    monkeypatch.setattr("oto_mcp.access.current_group", lambda sub: None)
    monkeypatch.setattr("oto_mcp.roles.is_org_admin", lambda sub, org: False)
    monkeypatch.setattr("oto_mcp.auth.flow.consume_state", lambda aud, data: True)
    monkeypatch.setenv("OTO_MCP_PUBLIC_URL", "https://mcp.exemple.test")
    monkeypatch.setenv("OTO_MCP_OAUTH_STATE_SECRET", "secret-de-signature-de-test")
    appels: list[tuple[dict, str]] = []
    reponses: list = []
    titulaires: list[tuple] = []
    vrai_post = st._post

    def faux_post(data, secret_key, *, titulaire):
        titulaires.append(titulaire)
        appels.append((dict(data), secret_key))
        assert reponses, "no fake answer left"
        return reponses.pop(0)

    monkeypatch.setattr(st, "_post", faux_post)
    verrou = threading.Lock()
    conn = object()

    @contextlib.contextmanager
    def faux_verrou(row):
        with verrou:
            yield conn

    monkeypatch.setattr(st, "_verrou_ligne", faux_verrou)
    st._TOKENS.clear()
    yield types.SimpleNamespace(st=st, coffre=coffre, appels=appels, reponses=reponses,
                                conn=conn, titulaires=titulaires, vrai_post=vrai_post)
    st._TOKENS.clear()


def _grant(at="at-1", rt="rt-1", **extra):
    return _Reponse(200, {"access_token": at, "refresh_token": rt, "livemode": True,
                          "scope": "stripe_apps", "stripe_user_id": "acct_123",
                          "token_type": "bearer", **extra})


# ── Start ───────────────────────────────────────────────────────────────────

def test_le_lien_d_installation_porte_l_app_et_un_state_de_ce_flux(env):
    url = urlparse(env.st.build_auth_url(SUB, "member"))
    q = {k: v[0] for k, v in parse_qs(url.query).items()}
    assert f"{url.scheme}://{url.netloc}{url.path}" == \
        "https://marketplace.stripe.com/oauth/v2/authorize"
    assert q["client_id"] == "ca_test"
    assert q["redirect_uri"] == "https://mcp.exemple.test/api/stripe/oauth/callback"
    data = env.st.read_state(q["state"])
    assert data["sub"] == SUB and data["org"] == ORG and data["scope"] == "member"
    assert data["mode"] == "live" and data["jti"]
    assert "sk_live_instance" not in url.query   # never in a URL


def test_le_state_ne_vaut_que_pour_ce_flux(env):
    from oto_mcp.auth import flow as oauth_flow

    autre = oauth_flow.sign_state("hubspot", {"sub": SUB, "org": ORG, "scope": "member",
                                              "mode": "live", "jti": "j"})
    assert env.st.read_state(autre) is None
    assert env.st.read_state("faux") is None
    sans_jti = oauth_flow.sign_state("stripe", {"sub": SUB, "org": ORG,
                                                "scope": "member", "mode": "live"})
    assert env.st.read_state(sans_jti) is None


def test_pour_l_org_il_faut_etre_admin(env):
    with pytest.raises(PermissionError):
        env.st.build_auth_url(SUB, "org")


def test_sans_app_rien_n_est_offert_et_le_depart_nomme_le_reglage(env, monkeypatch):
    from oto_mcp.capabilities._types import AuthzDenied
    from oto_mcp.connectors import flow as connector_flow

    _reglages(monkeypatch, client_id="ca_test")
    assert env.st.app_ready(SUB) is False
    assert connector_flow.readiness("stripe", SUB) == (False, [])
    with pytest.raises(AuthzDenied) as e:
        env.st._start_flow(types.SimpleNamespace(sub=SUB), {"scope": "member"})
    assert (e.value.status, e.value.code) == (503, "oauth_misconfigured")
    assert "client_secret" in e.value.message and "sk_live" not in e.value.message


def test_le_flux_est_declare(env):
    from oto_mcp.connectors import flow as connector_flow

    assert connector_flow.supports("stripe")
    assert connector_flow.entries()["stripe"].label == "Connect with Stripe"
    assert connector_flow.readiness("stripe", SUB) == (True, ["member", "org", "group"])


# ── Return ──────────────────────────────────────────────────────────────────

def _callback(query: dict):
    from _retour_oauth import terminer

    return terminer("/api/stripe/oauth/callback", query)


def test_le_retour_range_le_refresh_token_et_le_compte(env):
    env.reponses.append(_grant())
    state = env.st.make_state(SUB, ORG, "member")
    issue, out = _callback({"code": "ac_c0de", "state": state})
    assert (issue, out["connector"], out["scope"]) == ("connected", "stripe", "member")
    data, cle = env.appels[0]
    assert data == {"grant_type": "authorization_code", "code": "ac_c0de"}
    assert cle == "sk_live_instance"   # the instance's key authenticates the exchange
    ligne = env.coffre.lignes[("member", MEMBRE, "")]
    assert json.loads(ligne["secret"]) == {"refresh_token": "rt-1"}
    meta = ligne["meta"]
    assert meta["auth"] == "oauth" and meta["stripe_user_id"] == "acct_123"
    assert meta["livemode"] is True and meta["installed_by"] == SUB
    assert env.coffre.ecritures == [env.conn]
    # The exchange's access token is cached: the first tool call costs no refresh.
    assert env.st.access_token_for_row(("member", MEMBRE, ""), ligne["secret"]) == "at-1"
    assert len(env.appels) == 1


def test_un_state_rejoue_n_ecrit_rien(env, monkeypatch):
    monkeypatch.setattr("oto_mcp.auth.flow.consume_state", lambda aud, data: False)
    issue, _ = _callback({"code": "c", "state": env.st.make_state(SUB, ORG, "member")})
    assert issue == "state_used" and not env.coffre.lignes


def test_un_role_perdu_entre_le_clic_et_le_retour_n_ecrit_rien(env):
    issue, _ = _callback({"code": "c", "state": env.st.make_state(SUB, ORG, "org")})
    assert issue == "not_allowed" and not env.coffre.lignes


def test_un_refus_chez_stripe_revient_en_denied(env):
    issue, _ = _callback({"error": "access_denied",
                          "state": env.st.make_state(SUB, ORG, "member")})
    assert issue == "denied"


def test_un_code_refuse_par_stripe_n_ecrit_rien(env):
    env.reponses.append(_Reponse(400, {"error": "invalid_grant",
                                       "error_description": "expired"}))
    issue, _ = _callback({"code": "c", "state": env.st.make_state(SUB, ORG, "member")})
    assert issue == "exchange_failed" and not env.coffre.lignes


def test_une_installation_en_mode_test_n_est_pas_rangee(env):
    env.reponses.append(_grant(livemode=False))
    issue, _ = _callback({"code": "c", "state": env.st.make_state(SUB, ORG, "member")})
    assert issue != "connected" and not env.coffre.lignes


def _cle_de_test(monkeypatch):
    _reglages(monkeypatch, client_id="ca_test", client_secret="rk_test_instance")


def test_avec_une_cle_de_test_l_installation_de_test_est_rangee(env, monkeypatch):
    _cle_de_test(monkeypatch)
    url = urlparse(env.st.build_auth_url(SUB, "member"))
    state = parse_qs(url.query)["state"][0]
    assert env.st.read_state(state)["mode"] == "test"
    env.reponses.append(_grant(livemode=False))
    issue, _ = _callback({"code": "c", "state": state})
    assert issue == "connected"
    assert env.appels[0][1] == "rk_test_instance"   # exchanged with the TEST key
    assert env.coffre.lignes[("member", MEMBRE, "")]["meta"]["livemode"] is False


def test_avec_une_cle_de_test_une_installation_live_est_refusee(env, monkeypatch):
    _cle_de_test(monkeypatch)
    env.reponses.append(_grant(livemode=True))
    state = env.st.make_state(SUB, ORG, "member", mode="test")
    issue, _ = _callback({"code": "c", "state": state})
    assert issue != "connected" and not env.coffre.lignes


def test_une_installation_sans_livemode_n_est_pas_rangee(env):
    env.reponses.append(_Reponse(200, {"access_token": "at", "refresh_token": "rt",
                                       "stripe_user_id": "acct_1"}))
    issue, _ = _callback({"code": "c", "state": env.st.make_state(SUB, ORG, "member")})
    assert issue != "connected" and not env.coffre.lignes


def test_une_cle_changee_de_mode_pendant_le_consentement_n_echange_rien(env, monkeypatch):
    state = env.st.make_state(SUB, ORG, "member", mode="live")
    _cle_de_test(monkeypatch)
    issue, _ = _callback({"code": "c", "state": state})
    assert issue != "connected" and not env.coffre.lignes and not env.appels


def test_le_mode_se_lit_sur_la_cle(env):
    for cle, mode in (("sk_test_x", "test"), ("rk_test_x", "test"), ("sk_live_x", "live"),
                      ("rk_live_x", "live")):
        assert env.st.key_mode(cle) == mode


# ── Renewal ─────────────────────────────────────────────────────────────────

def _rc(rt="rt-1"):
    return types.SimpleNamespace(secret=json.dumps({"refresh_token": rt}),
                                 config={"auth": "oauth"}, entity_type="member",
                                 entity_id=MEMBRE, account="")


def _connecter(env, rt="rt-1", livemode=True):
    env.coffre.lignes[("member", MEMBRE, "")] = {
        "secret": json.dumps({"refresh_token": rt}),
        "meta": {"auth": "oauth", "stripe_user_id": "acct_123", "livemode": livemode},
        "set_by": SUB}


def test_un_refresh_token_qui_tourne_est_reecrit_sous_le_verrou(env):
    _connecter(env)
    env.reponses.append(_grant(at="at-2", rt="rt-2"))
    assert env.st.access_token_for(_rc()) == "at-2"
    assert env.appels[0][0] == {"grant_type": "refresh_token", "refresh_token": "rt-1"}
    assert env.appels[0][1] == "sk_live_instance"
    ligne = env.coffre.lignes[("member", MEMBRE, "")]
    assert json.loads(ligne["secret"]) == {"refresh_token": "rt-2"}
    assert ligne["meta"] == {"auth": "oauth", "stripe_user_id": "acct_123",
                             "livemode": True}
    assert env.coffre.ecritures == [env.conn] and set(env.coffre.relectures) == {env.conn}
    # Cached: a second call costs nothing.
    assert env.st.access_token_for(_rc("rt-2")) == "at-2"
    assert len(env.appels) == 1


def test_un_appelant_en_retard_ne_rejoue_pas_le_refresh_token_mort(env):
    """It resolved RT1 before the rotation, waited for the lock: it re-reads the row
    (RT2), finds RT2's access token, and does NOT replay RT1 (dead at Stripe)."""
    _connecter(env)
    env.reponses.append(_grant(at="at-2", rt="rt-2"))
    assert env.st.access_token_for(_rc()) == "at-2"
    assert env.st.access_token_for(_rc("rt-1")) == "at-2"
    assert len(env.appels) == 1


def test_des_appels_paralleles_ne_renouvellent_qu_une_fois(env):
    _connecter(env)
    env.reponses.append(_grant(at="at-2", rt="rt-2"))
    vus: list[str] = []
    fils = [threading.Thread(target=lambda: vus.append(env.st.access_token_for(_rc())))
            for _ in range(4)]
    for f in fils:
        f.start()
    for f in fils:
        f.join()
    assert vus == ["at-2"] * 4 and len(env.appels) == 1


def test_le_compte_est_releve_a_l_entree(env):
    _connecter(env, "rt-9")
    env.coffre.lignes[("member", MEMBRE, "")]["meta"]["stripe_user_id"] = "acct_456"
    with pytest.raises(env.st.StripeOAuthError, match="changed during the call"):
        env.st.access_token_for(_rc("rt-1"))
    assert not env.appels


def test_un_grant_mort_marque_la_ligne(env):
    _connecter(env)
    env.reponses.append(_Reponse(400, {"error": "invalid_grant"}))
    with pytest.raises(env.st.StripeReauthRequired, match="Reconnect Stripe"):
        env.st.access_token_for(_rc())
    assert env.coffre.rejets == [("member", MEMBRE, "", "unauthorized")]


def test_la_cle_de_l_instance_refusee_ne_marque_pas_la_ligne(env):
    _connecter(env)
    env.reponses.append(_Reponse(401, {"error": "invalid_client"}))
    with pytest.raises(env.st.StripeOAuthError) as e:
        env.st.access_token_for(_rc())
    assert not isinstance(e.value, env.st.StripeReauthRequired)
    assert not env.coffre.rejets


def test_un_grant_refuse_apres_une_reconnexion_n_est_pas_marque(env, monkeypatch):
    _connecter(env)
    reponses = [_Reponse(400, {"error": "invalid_grant"}), _grant(at="at-9", rt="rt-10")]

    def post(data, secret_key, *, titulaire):
        env.appels.append((dict(data), secret_key))
        if data["refresh_token"] == "rt-1":
            _connecter(env, "rt-9")
        return reponses.pop(0)

    monkeypatch.setattr(env.st, "_post", post)
    assert env.st.access_token_for(_rc()) == "at-9"
    assert [d["refresh_token"] for d, _ in env.appels] == ["rt-1", "rt-9"]
    assert not env.coffre.rejets


def test_une_cle_collee_pendant_le_renouvellement_refuse_l_appel(env):
    env.coffre.lignes[("member", MEMBRE, "")] = {
        "secret": json.dumps({"api_key": "rk_live_x"}), "meta": {}, "set_by": SUB}
    with pytest.raises(env.st.StripeOAuthError, match="changed during the call"):
        env.st.access_token_for(_rc())
    assert not env.appels


def _pendant_l_appel(env, monkeypatch, geste, reponse):
    """Runs `geste` while Stripe is being called, then gives `reponse`."""
    def post(data, secret_key, *, titulaire):
        env.appels.append((dict(data), secret_key))
        geste()
        return reponse

    monkeypatch.setattr(env.st, "_post", post)


@pytest.mark.parametrize("reponse", [_grant(at="at-2", rt="rt-2"),
                                     _Reponse(400, {"error": "invalid_grant"})])
def test_renouvellement_ligne_absente(env, monkeypatch, reponse):
    _connecter(env)
    _pendant_l_appel(env, monkeypatch, env.coffre.lignes.clear, reponse)
    with pytest.raises(env.st.StripeOAuthError, match="connect it again"):
        env.st.access_token_for(_rc())
    assert not env.coffre.lignes and not env.coffre.ecritures
    assert not env.coffre.rejets and not env.st._TOKENS


@pytest.mark.parametrize("reponse", [_grant(at="at-2", rt="rt-2"),
                                     _Reponse(400, {"error": "invalid_grant"})])
def test_renouvellement_ligne_remplacee(env, monkeypatch, reponse):
    _connecter(env)
    collee = {"secret": json.dumps({"api_key": "rk_live_x"}), "meta": {}, "set_by": "u2"}
    _pendant_l_appel(env, monkeypatch,
                     lambda: env.coffre.lignes.update({("member", MEMBRE, ""): collee}),
                     reponse)
    with pytest.raises(env.st.StripeOAuthError, match="Retry the call"):
        env.st.access_token_for(_rc())
    assert env.coffre.lignes == {("member", MEMBRE, ""): collee}
    assert not env.coffre.ecritures and not env.coffre.rejets and not env.st._TOKENS


def test_renouvellement_garde_le_meta_en_place(env, monkeypatch):
    _connecter(env)
    neuf = {**env.coffre.lignes[("member", MEMBRE, "")]["meta"], "suspended": True}
    _pendant_l_appel(
        env, monkeypatch,
        lambda: env.coffre.lignes[("member", MEMBRE, "")].update(meta=neuf),
        _grant(at="at-2", rt="rt-2"))
    assert env.st.access_token_for(_rc()) == "at-2"
    assert env.coffre.lignes[("member", MEMBRE, "")]["meta"] == neuf


@pytest.mark.parametrize("livemode", [False, None])
def test_renouvellement_mode_de_la_cle(env, livemode):
    _connecter(env, livemode=livemode)
    with pytest.raises(env.st.StripeOAuthError, match="not made in live mode"):
        env.st.access_token_for(_rc())
    assert not env.appels and not env.coffre.ecritures and not env.coffre.rejets


@pytest.mark.parametrize("ecart", [{"livemode": False}, {"livemode": None},
                                   {"stripe_user_id": "acct_9"},
                                   {"stripe_user_id": None}])
def test_renouvellement_reponse_comparee_a_la_ligne(env, ecart):
    _connecter(env)
    env.reponses.append(_grant(at="at-2", rt="rt-2", **ecart))
    with pytest.raises(env.st.StripeOAuthError, match="does not match this connection"):
        env.st.access_token_for(_rc())
    assert not env.coffre.ecritures and not env.coffre.rejets and not env.st._TOKENS


def test_l_echange_et_le_renouvellement_sortent_au_nom_de_la_ligne(env):
    from oto_mcp import egress

    env.reponses.append(_grant())
    env.st._finish_return({"sub": SUB, "org": ORG, "scope": "member", "mode": "live"}, "ac_1")
    env.st._TOKENS.clear()
    env.reponses.append(_grant(at="at-2", rt="rt-2"))
    assert env.st.access_token_for(_rc()) == "at-2"
    assert env.titulaires == [egress.titulaire_de("member", MEMBRE)] * 2


def test_la_requete_de_jeton_passe_par_la_garde_d_egress(env, monkeypatch):
    from oto_mcp import egress_transport

    vus = {}

    class _Session:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def post(self, url, **kw):
            vus.update(kw, url=url)
            return _grant()

    def session(**kw):
        vus["garde"] = kw
        return _Session()

    monkeypatch.setattr(egress_transport, "session", session)
    env.vrai_post({"code": "ac_1"}, "sk_live_x", titulaire=("member", MEMBRE))
    assert vus["garde"] == {"connector": "stripe", "field": "token_url",
                            "titulaire": ("member", MEMBRE)}
    assert vus["url"] == env.st.TOKEN_URL and vus["auth"] == ("sk_live_x", "")


# ── The tools ───────────────────────────────────────────────────────────────

def _outil(monkeypatch, rc):
    import asyncio
    from fastmcp import FastMCP
    from oto_mcp.tools import stripe

    monkeypatch.setattr("oto_mcp.access.resolve_credential",
                        lambda provider, want="auto", **k: rc)
    patcher = patch("oto.tools.stripe.client.StripeClient")
    cls = patcher.start()
    m = FastMCP("t")
    stripe.register(m)
    fn = asyncio.run(m.get_tool("stripe_balance")).fn
    return fn, cls, patcher


def test_une_cle_collee_passe_inchangee(env, monkeypatch):
    rc = types.SimpleNamespace(config={}, fields={
        "api_key": "rk_live_x", "api_version": "2024-06-20", "stripe_account": "acct_9"})
    fn, cls, patcher = _outil(monkeypatch, rc)
    try:
        fn()
        cls.assert_called_once_with("rk_live_x", api_version="2024-06-20",
                                    stripe_account="acct_9")
    finally:
        patcher.stop()
    assert not env.appels


def test_sous_oauth_le_jeton_d_acces_sert_et_stripe_account_est_ignore(env, monkeypatch):
    _connecter(env)
    env.reponses.append(_grant(at="at-2", rt="rt-2"))
    fn, cls, patcher = _outil(monkeypatch, _rc())
    try:
        fn()
        cls.assert_called_once_with("at-2")
    finally:
        patcher.stop()


def test_une_ecriture_refusee_sous_oauth_dit_de_coller_une_cle(env, monkeypatch):
    from oto.tools.common.errors import UpstreamHTTPError
    from oto_mcp.mcp_errors import McpError

    _connecter(env)
    env.reponses.append(_grant(at="at-2", rt="rt-2"))
    fn, cls, patcher = _outil(monkeypatch, _rc())
    cls.return_value.balance.side_effect = UpstreamHTTPError(
        403, {"error": {"message": "no permission"}}, service="stripe")
    try:
        with pytest.raises(McpError, match="READ-ONLY.*pasted restricted key"):
            fn()
    finally:
        patcher.stop()


def test_la_sonde_d_une_connexion_oauth_passe_par_le_verrou(env):
    from oto_mcp.tools import stripe

    _connecter(env)
    env.reponses.append(_grant(at="at-2", rt="rt-2"))
    with patch("oto.tools.stripe.client.StripeClient") as cls:
        cls.return_value.balance.return_value = {"livemode": True}
        stripe._verify({"refresh_token": "rt-1"}, {"auth": "oauth"},
                       instance=("member", MEMBRE, ""))
        cls.assert_called_once_with("at-2")
    assert json.loads(env.coffre.lignes[("member", MEMBRE, "")]["secret"]) == \
        {"refresh_token": "rt-2"}
    with pytest.raises(RuntimeError, match="tested row is unknown"):
        stripe._verify({"refresh_token": "rt-2"}, {"auth": "oauth"})


def test_un_401_sous_oauth_dit_de_reconnecter_pas_de_coller_une_cle(env, monkeypatch):
    from oto.tools.common.errors import UpstreamHTTPError
    from oto_mcp.mcp_errors import McpError

    _connecter(env)
    env.reponses.append(_grant(at="at-2", rt="rt-2"))
    fn, cls, patcher = _outil(monkeypatch, _rc())
    cls.return_value.balance.side_effect = UpstreamHTTPError(
        401, {"error": {"message": "expired"}}, service="stripe")
    try:
        with pytest.raises(McpError, match="reconnect Stripe") as e:
            fn()
        assert "READ-ONLY" not in str(e.value)
    finally:
        patcher.stop()
    # The refused token is dropped: the next call renews instead of replaying it.
    assert not env.st._TOKENS


def test_une_cle_refusee_au_format_api_ne_met_pas_un_dict_dans_le_message(env):
    _connecter(env)
    env.reponses.append(_Reponse(401, {"error": {"type": "invalid_request_error",
                                                 "message": "Invalid API Key"}}))
    with pytest.raises(env.st.StripeOAuthError) as e:
        env.st.access_token_for(_rc())
    assert "invalid_request_error" in str(e.value) and "{" not in str(e.value)
    assert not env.coffre.rejets


# ── Install link override (External test link, before publication) ─────────

def test_le_lien_d_installation_peut_etre_remplace_par_un_lien_stripe(env, monkeypatch):
    _reglages(monkeypatch, client_id="ca_test", client_secret="sk_live_instance",
              authorize_url="https://marketplace.stripe.com/oauth/v2/test-link/authorize")
    url = urlparse(env.st.build_auth_url(SUB, "member"))
    assert url.path == "/oauth/v2/test-link/authorize"
    assert parse_qs(url.query)["client_id"] == ["ca_test"]


def test_le_lien_external_test_garde_son_chemin_et_prend_nos_parametres(env, monkeypatch):
    lien = ("https://marketplace.stripe.com/oauth/v2/chnlink_61VwI73OtZZijLtIw413ChDK7U9Mu1A8"
            "/authorize?client_id=ca_autre&redirect_uri=https%3A%2F%2Failleurs.test%2Fcb"
            "&state=vieux")
    _reglages(monkeypatch, client_id="ca_VoJJ52q7", client_secret="sk_test_instance",
              authorize_url=lien)
    url = urlparse(env.st.build_auth_url(SUB, "member"))
    q = parse_qs(url.query)
    assert url.netloc == "marketplace.stripe.com"
    assert url.path == "/oauth/v2/chnlink_61VwI73OtZZijLtIw413ChDK7U9Mu1A8/authorize"
    assert q["client_id"] == ["ca_VoJJ52q7"]
    assert q["redirect_uri"] == ["https://mcp.exemple.test/api/stripe/oauth/callback"]
    assert len(q["state"]) == 1 and env.st.read_state(q["state"][0])["mode"] == "test"


@pytest.mark.parametrize("lien", [
    "https://exemple.test/oauth",
    "http://marketplace.stripe.com/oauth",
    "//marketplace.stripe.com/oauth",
    "https://stripe.com/oauth",
    "https://dashboard.stripe.com/oauth",
    "https://marketplace.stripe.com.exemple.test/oauth",
    "https://marketplace.stripe.com./oauth",
    "https://exemple.test\\@marketplace.stripe.com/oauth",
    "https://marketplace.stripe.com\\@exemple.test/oauth",
    "https://u:p@marketplace.stripe.com/oauth",
    "https://@marketplace.stripe.com/oauth",
    "https://marketplace.stripe.com:443/oauth",
    "https://marketplace.stripe.com:/oauth",
    "https://marketplace.stripe.com/oa uth",
    "https://marketplace.\tstripe.com/oauth",
    "https://marketplace.stripe.com/oa\nuth",
    "https://marketplace.stripe.com/\x00oauth",
    "https://marketplace.stripe.com/\x7foauth",
    "https://marketplace\u3002stripe.com/oauth",
    "https://[marketplace.stripe.com/oauth",
])
def test_un_lien_d_installation_hors_stripe_est_refuse(env, monkeypatch, lien):
    _reglages(monkeypatch, client_id="ca_test", client_secret="sk_live_instance",
              authorize_url=lien)
    with pytest.raises(env.st.StripeOAuthError, match="marketplace.stripe.com"):
        env.st.build_auth_url(SUB, "member")


# ── The real vault shape of an OAuth row ───────────────────────────────────

def test_la_ligne_oauth_se_relit_sans_rien_servir_au_formulaire():
    """The real unpack / split of a `fields` row holding `{"refresh_token"}`: it reads
    back, and the refresh token (undeclared field) is classed SECRET — never config,
    never a value the form reads back."""
    from oto_mcp import credentials_store
    from oto_mcp.auth import stripe as st

    fields = credentials_store.unpack_secret("stripe", st.pack("rt-1"))
    assert fields == {"refresh_token": "rt-1"}
    secrets, config = credentials_store.split_secret_config("stripe", fields)
    assert secrets == {"refresh_token": "rt-1"} and config == {}
    assert credentials_store.meta_fields("stripe", {
        "auth": "oauth", "stripe_user_id": "acct_1", "refresh_token": "x"}) == {}
