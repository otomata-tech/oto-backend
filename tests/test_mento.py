"""Le connecteur `mento` — connexion OAuth de la personne (code d'autorisation avec PKCE,
application plateforme, indicateur de ressource, refresh token qui tourne) et l'outil de
lecture.

⚠️ HTTP MOQUÉ à sa frontière : la session gardée (`egress_transport.session`) est un
faux qui note au nom de qui elle sort ; le coffre et les réglages sont des faux en
mémoire : aucun appel réel ni base. La RÉSOLUTION du credential, elle, est la vraie (`access.resolve_credential`).
Vérifié : le registre, l'application absente nommée, le flux hébergé (state signé à usage
unique, vérificateur PKCE), `resource` aux trois endroits (autorisation, échange,
renouvellement) et `prompt=consent`, le retour de connexion (identité en meta), le
renouvellement (cache, rotation écrite sous le verrou, concurrence, autorisation morte
MARQUÉE et jamais purgée, application refusée sans marque), et côté outil : un seul outil,
en lecture, aucun en écriture, le refus propre sans compte connecté, la correspondance op →
route, les refus d'arguments, la pagination, le 401 rejoué une fois, la table d'erreurs.
"""
from __future__ import annotations

import asyncio
import base64
import contextlib
import hashlib
import threading
import types
import urllib.parse

import pytest

import _coffre_memoire

from _app_instance_simule import coffre_depuis_les_reglages

from oto_mcp import providers
from oto_mcp.mcp_errors import McpError

CONNECTEUR = "mento"
ORG = 42
SUB = "user-de-test"
MEMBRE = f"{ORG}:{SUB}"
_RETOUR = "https://mcp.exemple.test/api/mento/oauth/callback"
_RESSOURCE = "https://mento.cc/api"
_JETON = "https://auth.mento.cc/oidc/token"
_API = "https://mento.cc/api/v1"
_REUNION = "0f6c2d0e-6b1a-4f0e-9a51-2c4d1f7e8a90"
_APP = {"client_id": "id-de-l-application", "client_secret": "secret-de-l-application"}


class _Reponse:
    def __init__(self, status=200, body=None, url=""):
        self.status_code, self._body = status, body
        self.headers: dict = {}
        self.request = types.SimpleNamespace(method="GET", url=url)

    @property
    def text(self):
        return "" if self._body is None else str(self._body)

    def json(self):
        if isinstance(self._body, (dict, list)):
            return self._body
        raise ValueError("pas du JSON")


class _Http:
    """Le serveur de jetons et l'API, en mémoire : chaque requête est notée, et chaque
    session gardée ouverte (`connector`, `titulaire`)."""

    def __init__(self):
        self.sessions: list[dict] = []
        self.posts: list[dict] = []
        self.gets: list[tuple] = []
        self.jetons = [{"access_token": "AT1", "refresh_token": "RT1", "expires_in": 3600,
                        "scope": "openid offline_access read:recordings"}]
        self.refus_jeton = None  # (status, body) d'un refus du serveur de jetons
        self.api: dict = {"/me": [(200, {"owner_id": "proprietaire-1",
                                         "email": "personne@example.test"})]}

    def post(self, url, data=None, timeout=None, **_):
        assert url == _JETON
        self.posts.append(dict(data))
        if self.refus_jeton is not None:
            status, body = self.refus_jeton
            return _Reponse(status, body)
        return _Reponse(200, self.jetons.pop(0) if len(self.jetons) > 1 else self.jetons[0])

    def get(self, url, params=None, headers=None, timeout=None, **_):
        assert url.startswith(_API)
        chemin = url[len(_API):]
        self.gets.append((chemin, dict(params or {}), dict(headers or {})))
        reponses = self.api.get(chemin) or [(404, {"detail": "inconnu"})]
        status, body = reponses.pop(0) if len(reponses) > 1 else reponses[0]
        return _Reponse(status, body, url)


class _SessionGardee:
    def __init__(self, http, politique):
        self.http = http
        http.sessions.append(politique)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def post(self, *a, **k):
        return self.http.post(*a, **k)

    def get(self, *a, **k):
        return self.http.get(*a, **k)


class _Coffre:
    def __init__(self):
        self.lignes: dict[tuple, dict] = {}

    def poser(self, secret, meta=None):
        self.lignes[("member", MEMBRE, "")] = {
            "secret": secret, "meta": dict(meta or {}), "set_by": SUB,
            "set_at": "2026-12-21T00:00:00Z"}

    def get_with_meta(self, entity_type, entity_id, connector, account=""):
        assert connector == CONNECTEUR
        ligne = self.lignes.get((entity_type, entity_id, account))
        return {**ligne, "meta": dict(ligne["meta"])} if ligne else None

    def get(self, entity_type, entity_id, connector, account=""):
        ligne = self.get_with_meta(entity_type, entity_id, connector, account)
        return ligne["secret"] if ligne else None

    def set(self, entity_type, entity_id, connector, secret, set_by=None,
            meta=None, conn=None, account="", expected_version=None):
        assert connector == CONNECTEUR
        self.lignes[(entity_type, entity_id, account)] = {
            "secret": secret, "meta": dict(meta or {}), "set_by": set_by,
            "set_at": "2026-12-21T01:00:00Z", "conn": conn}

    def list_credentials(self, entity_type, entity_id):
        return [{"connector": CONNECTEUR, "account": a, "secret_kind": "oauth",
                 "set_by": l["set_by"], "set_at": l["set_at"], "meta": dict(l["meta"])}
                for (et, eid, a), l in sorted(self.lignes.items())
                if (et, eid) == (entity_type, entity_id)]

    def list_accounts(self, entity_type, entity_id, connector):
        return [{"account": a, "meta": dict(l["meta"]), "set_at": l["set_at"]}
                for (et, eid, a), l in sorted(self.lignes.items())
                if (et, eid) == (entity_type, entity_id)]

    def update_meta(self, entity_type, entity_id, connector, account, patch, conn=None):
        ligne = self.lignes.get((entity_type, entity_id, account))
        if ligne is None:
            return False
        ligne["meta"].update(patch)
        return True


@pytest.fixture
def env(monkeypatch):
    from oto_mcp import access, credentials_store, db, egress_transport, roles
    from oto_mcp.auth import mento as mento_auth
    from oto_mcp.connectors import activation, cardinality
    from oto_mcp.db import connector_settings as store

    http = _Http()
    monkeypatch.setattr(egress_transport, "session",
                        lambda **politique: _SessionGardee(http, politique))
    reglages = dict(_APP)
    monkeypatch.setattr(store, "list_connector_settings", lambda *a, **k: [
        {"scope_type": "platform", "scope_id": "platform", "connector": CONNECTEUR,
         "key": k_, "value": v} for k_, v in reglages.items()])
    coffre_depuis_les_reglages(monkeypatch)
    coffre = _Coffre()
    monkeypatch.setattr(credentials_store, "get_credential_with_meta", coffre.get_with_meta)
    monkeypatch.setattr(credentials_store, "get_credential", coffre.get)
    monkeypatch.setattr(credentials_store, "set_credential", coffre.set)
    _coffre_memoire.brancher(monkeypatch)
    monkeypatch.setattr(credentials_store, "list_accounts", coffre.list_accounts)
    monkeypatch.setattr(credentials_store, "list_credentials", coffre.list_credentials)
    monkeypatch.setattr(credentials_store, "update_meta", coffre.update_meta)
    monkeypatch.setattr(db, "member_instance_suspended", lambda *a, **k: False)
    monkeypatch.setattr(db, "insert_tool_call", lambda *a, **k: None)
    monkeypatch.setenv("OTO_L7_SHADOW", "0")
    monkeypatch.setattr(access, "current_org", lambda sub: ORG)
    monkeypatch.setattr(access, "current_group", lambda sub: None)
    monkeypatch.setattr(access, "project_pinned_identity", lambda p, project_id=None: None)
    monkeypatch.setattr(access, "current_user_sub_or_raise", lambda: SUB)
    monkeypatch.setattr(cardinality, "_OVERRIDES", {})
    monkeypatch.setattr(cardinality, "_LOADED", True)
    monkeypatch.setenv("OTO_MCP_PUBLIC_URL", "https://mcp.exemple.test")
    monkeypatch.setenv("OTO_MCP_OAUTH_STATE_SECRET", "secret-de-signature-de-test")
    monkeypatch.setattr(mento_auth, "_JETONS", {})
    # Le verrou de ligne est un verrou consultatif PG : ici, un verrou en mémoire qui
    # VOIT les prises et rend une connexion repérable.
    verrou = threading.Lock()
    prises: list = []
    conn = object()

    @contextlib.contextmanager
    def _verrou_ligne(ligne):
        with verrou:
            prises.append(ligne)
            yield conn
    monkeypatch.setattr(mento_auth, "_verrou_ligne", _verrou_ligne)
    consommes: set = set()

    def _consume(aud, jti):
        if (aud, jti) in consommes:
            return False
        consommes.add((aud, jti))
        return True
    monkeypatch.setattr(db, "consume_state_jti", _consume)
    membres = {(SUB, ORG)}
    coupes: set = set()
    monkeypatch.setattr(roles, "is_org_member", lambda sub, org: (sub, org) in membres)
    monkeypatch.setattr(activation, "cran_qui_coupe",
                        lambda c, org=None, group=None: "org" if (c, org) in coupes else None)
    return types.SimpleNamespace(http=http, coffre=coffre, auth=mento_auth,
                                 reglages=reglages, prises=prises, conn=conn,
                                 membres=membres, coupes=coupes)


# ── Registre ────────────────────────────────────────────────────────────────

def test_registre():
    c = providers.REGISTRY[CONNECTEUR]
    assert c.secret_kind == "oauth" and c.auth_modes == frozenset({"byo_user"})
    assert "platform" not in c.auth_modes and "byo_org" not in c.auth_modes, (
        "chaque personne connecte son propre compte : ni clé d'org, ni clé plateforme")
    assert c.personal_session
    assert c.publisher_name
    assert not c.credential_fields
    assert c.doc_sections, "la fiche doit être servie depuis son markdown"


# ── Application plateforme ──────────────────────────────────────────────────

def test_application_absente_nommee_au_depart_et_sur_la_carte(env):
    from oto_mcp.capabilities._types import AuthzDenied

    del env.reglages["client_secret"]
    with pytest.raises(RuntimeError, match="missing client_secret"):
        env.auth.app()
    assert not env.auth.app_disponible(SUB)
    with pytest.raises(AuthzDenied) as e:
        env.auth._start_flow(types.SimpleNamespace(sub=SUB), {})
    assert "client_secret" in str(e.value)
    assert env.auth._etape_manquante(SUB, None, None, {}) == (
        "mento app to be configured by the operator")


# ── Flux hébergé ────────────────────────────────────────────────────────────

def test_url_de_retour_derivee_de_l_environnement(env):
    from oto_mcp.connectors import flow as connector_flow

    assert connector_flow.supports(CONNECTEUR)
    assert connector_flow.callback_url(CONNECTEUR) == _RETOUR


def _etat(env, verifier="verificateur-de-test"):
    return env.auth.make_state(SUB, ORG, verifier, "")


def test_state_ne_vaut_que_pour_ce_flux_et_porte_son_jti_et_son_verificateur(env):
    from oto_mcp.auth import flow as oauth_flow

    lu = env.auth.verify_state(_etat(env))
    assert (lu["sub"], lu["org"], lu["app"], lu["v"]) == (SUB, ORG, "", "verificateur-de-test")
    assert lu["jti"]
    assert env.auth.verify_state(oauth_flow.sign_state(
        "jefacture", {"sub": SUB, "org": ORG, "v": "v", "jti": "j"})) is None
    assert env.auth.verify_state(oauth_flow.sign_state(
        "mento", {"sub": SUB, "org": ORG, "v": "v"})) is None  # sans jti : refusé
    assert env.auth.verify_state(oauth_flow.sign_state(
        "mento", {"sub": SUB, "org": ORG, "jti": "j"})) is None  # sans vérificateur


def test_l_autorisation_porte_resource_prompt_consent_et_pkce(env):
    url = env.auth.build_auth_url(SUB, "")
    base, _, requete = url.partition("?")
    q = dict(urllib.parse.parse_qsl(requete))
    assert base == "https://auth.mento.cc/oidc/auth"
    assert q["resource"] == _RESSOURCE
    assert q["prompt"] == "consent"
    assert q["scope"] == "openid offline_access read:recordings"
    assert (q["client_id"], q["redirect_uri"], q["response_type"]) == (
        "id-de-l-application", _RETOUR, "code")
    assert q["code_challenge_method"] == "S256"
    verifier = env.auth.verify_state(q["state"])["v"]
    attendu = base64.urlsafe_b64encode(
        hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    assert q["code_challenge"] == attendu
    assert "secret-de-l-application" not in url


# ── Retour de connexion ─────────────────────────────────────────────────────

def _callback(query: dict):
    """The real callback, then the front's completion (`auth/flow.complete`):
    `(issue, detail)`."""
    from _retour_oauth import terminer

    return terminer("/api/mento/oauth/callback", query)


def test_retour_echange_avec_resource_et_verificateur_puis_range_le_refresh_token(env):
    issue, _out = _callback({"code": "le-code", "state": _etat(env)})
    assert issue == "connected"
    (corps,) = env.http.posts
    assert corps["grant_type"] == "authorization_code" and corps["code"] == "le-code"
    assert corps["resource"] == _RESSOURCE
    assert corps["code_verifier"] == "verificateur-de-test"
    assert corps["redirect_uri"] == _RETOUR
    assert (corps["client_id"], corps["client_secret"]) == (
        "id-de-l-application", "secret-de-l-application"), "secret dans le corps"
    ((chemin, _p, entetes),) = env.http.gets
    assert chemin == "/me" and entetes["Authorization"] == "Bearer AT1"
    assert [p["titulaire"] for p in env.http.sessions] == [("member", MEMBRE)] * 2, (
        "l'échange et l'identité sortent par la garde d'egress, au nom de la ligne")
    ligne = env.coffre.lignes[("member", MEMBRE, "")]
    assert ligne["secret"] == "RT1"
    assert ligne["meta"]["owner_id"] == "proprietaire-1"
    assert ligne["meta"]["email"] == "personne@example.test"
    assert ligne["meta"]["connected_at"]
    assert ligne["conn"] is env.conn, "la pose se fait sous le verrou de la ligne"
    # le jeton d'accès de l'échange sert tout de suite, sans renouvellement
    assert env.auth.access_token_for(SUB) == "AT1"
    assert len(env.http.posts) == 1


def test_retour_sans_identite_ne_range_rien(env):
    env.http.api["/me"] = [(200, {"email": "personne@example.test"})]
    issue, _out = _callback({"code": "c", "state": _etat(env)})
    assert issue == "exchange_failed"
    assert not env.coffre.lignes


def test_retour_sans_refresh_token_ne_range_rien(env):
    env.http.jetons = [{"access_token": "AT1", "expires_in": 3600}]
    issue, _out = _callback({"code": "c", "state": _etat(env)})
    assert issue == "exchange_failed"
    assert not env.coffre.lignes


def test_retour_sans_duree_du_jeton_ne_range_rien(env):
    """Pas de durée par défaut : un jeton dont le fournisseur ne dit pas la durée est
    refusé, nommément, et rien n'est rangé."""
    env.http.jetons = [{"access_token": "AT1", "refresh_token": "RT1"}]
    issue, _out = _callback({"code": "c", "state": _etat(env)})
    assert issue == "exchange_failed"
    assert not env.coffre.lignes
    assert not env.http.gets, "l'identité n'est pas lue avec un jeton refusé"


def test_le_retour_ne_journalise_ni_le_code_ni_le_jeton(env, caplog):
    env.http.refus_jeton = (400, {"error": "invalid_grant"})
    with caplog.at_level("DEBUG"):
        issue, _out = _callback({"code": "code-tres-secret", "state": _etat(env)})
    assert issue == "exchange_failed"
    assert "code-tres-secret" not in caplog.text


def test_un_state_rejoue_est_refuse(env):
    etat = _etat(env)
    assert _callback({"code": "c1", "state": etat})[0] == "connected"
    assert _callback({"code": "c2", "state": etat})[0] == "state_used"
    assert len(env.http.posts) == 1


def test_droits_retires_entre_le_depart_et_le_retour(env):
    etat = _etat(env)
    env.membres.clear()
    assert _callback({"code": "c", "state": etat})[0] == "not_allowed"
    etat = _etat(env)
    env.membres.add((SUB, ORG))
    env.coupes.add((CONNECTEUR, ORG))
    assert _callback({"code": "c", "state": etat})[0] == "not_allowed"
    assert not env.http.posts


def test_retour_refuse_par_la_personne(env):
    issue, _out = _callback({"error": "access_denied", "state": _etat(env)})
    assert issue == "denied"
    assert not env.http.posts


def test_la_query_du_retour_est_masquee_au_journal_d_acces():
    from oto_mcp import journal_secrets

    ligne = journal_secrets.chemin_pour_journal_acces(
        "/api/mento/oauth/callback?code=c-secret&state=s-secret")
    assert "c-secret" not in ligne and "s-secret" not in ligne


# ── Renouvellement ──────────────────────────────────────────────────────────

_META = {"owner_id": "proprietaire-1"}


def _rotation(env):
    env.http.jetons = [{"access_token": "AT2", "refresh_token": "RT2", "expires_in": 3600}]


def test_renouvelle_avec_resource_garde_en_cache_et_ecrit_la_rotation_sous_le_verrou(env):
    env.coffre.poser("RT1", _META)
    _rotation(env)
    assert env.auth.access_token_for(SUB) == "AT2"
    (corps,) = env.http.posts
    assert corps == {"grant_type": "refresh_token", "refresh_token": "RT1",
                     "client_id": "id-de-l-application",
                     "client_secret": "secret-de-l-application", "resource": _RESSOURCE}
    ligne = env.coffre.lignes[("member", MEMBRE, "")]
    assert ligne["secret"] == "RT2" and ligne["conn"] is env.conn
    assert ligne["meta"]["owner_id"] == "proprietaire-1"
    assert env.auth.access_token_for(SUB) == "AT2"
    assert len(env.http.posts) == 1


def test_renouvellement_concurrent_reprend_le_jeton_neuf_sans_rejouer(env):
    """Le second appelant a résolu RT1 mais attendait le verrou : il relit la ligne
    (RT2), trouve le jeton neuf, ne rejoue pas RT1 — déjà consommé chez l'éditeur."""
    env.coffre.poser("RT1", _META)
    _rotation(env)
    assert env.auth.access_token_for(SUB) == "AT2"
    assert env.auth._renouveler(("member", MEMBRE, ""), "RT1") == "AT2"
    assert len(env.http.posts) == 1


def test_un_refus_apres_reconnexion_n_est_pas_une_autorisation_morte(env, monkeypatch):
    env.coffre.poser("RT1", _META)

    def post(url, data=None, timeout=None, **_):  # noqa: ARG001
        env.http.posts.append(dict(data))
        if data["refresh_token"] == "RT1":
            env.coffre.poser("RT9", _META)  # reconnecté pendant l'appel
            return _Reponse(400, {"error": "invalid_grant"})
        return _Reponse(200, {"access_token": "AT9", "refresh_token": "RT9",
                              "expires_in": 3600})
    monkeypatch.setattr(env.http, "post", post)
    assert env.auth.access_token_for(SUB) == "AT9"
    assert not env.coffre.lignes[("member", MEMBRE, "")]["meta"].get("health_ko")


def test_autorisation_morte_marque_la_ligne_sans_la_purger(env):
    env.coffre.poser("RT1", _META)
    env.http.refus_jeton = (400, {"error": "invalid_grant"})
    with pytest.raises(env.auth.MentoReauthRequired, match="reconnect"):
        env.auth.access_token_for(SUB)
    ligne = env.coffre.lignes[("member", MEMBRE, "")]
    assert ligne["secret"] == "RT1" and ligne["meta"]["health_ko"] is True
    assert env.auth._etape_manquante(SUB, None, None, {}) == "Sign-in expired — reconnect"


def test_application_refusee_ne_marque_pas_la_personne(env):
    env.coffre.poser("RT1", _META)
    env.http.refus_jeton = (401, {"error": "invalid_client"})
    with pytest.raises(env.auth.MentoRenewalRefused, match="HTTP 401"):
        env.auth.access_token_for(SUB)
    assert not env.coffre.lignes[("member", MEMBRE, "")]["meta"].get("health_ko")


def test_renouvellement_sans_duree_refuse_mais_garde_la_rotation(env):
    """Le refresh token neuf est rangé (l'ancien est déjà consommé), le jeton d'accès
    sans durée n'est ni servi ni mis en cache, et la personne n'est pas marquée."""
    env.coffre.poser("RT1", _META)
    env.http.jetons = [{"access_token": "AT2", "refresh_token": "RT2"}]
    with pytest.raises(env.auth.MentoRenewalRefused, match="expires_in"):
        env.auth.access_token_for(SUB)
    ligne = env.coffre.lignes[("member", MEMBRE, "")]
    assert ligne["secret"] == "RT2" and not ligne["meta"].get("health_ko")
    assert not env.auth._JETONS


def test_non_connecte_dit_quoi_faire(env):
    assert env.auth._etape_manquante(SUB, None, None, {}) == "Sign in with mento"


# ── Outil ───────────────────────────────────────────────────────────────────

def _monter():
    from fastmcp import FastMCP

    from oto_mcp.tools import mento as mento_outil

    m = FastMCP("t")
    mento_outil.register(m)
    return m


@pytest.fixture
def outil(env):
    env.coffre.poser("RT1", _META)
    _rotation(env)
    t = asyncio.run(_monter().get_tool("mento"))
    return types.SimpleNamespace(tool=t, fn=t.fn)


def test_un_seul_outil_en_lecture_et_aucun_en_ecriture():
    from oto_mcp.tools.lecture import LECTURE

    outils = asyncio.run(_monter().list_tools())
    assert [t.name for t in outils] == ["mento"]
    assert outils[0].annotations == LECTURE


def test_refus_propre_sans_compte_connecte(env):
    """Personne n'a connecté son compte : refus nommé, aucun appel ni au serveur de
    jetons ni à l'API."""
    fn = asyncio.run(_monter().get_tool("mento")).fn
    with pytest.raises(McpError):
        fn(op="get_me")
    assert not env.http.posts and not env.http.gets


def test_op_appelle_la_route_de_la_description(env, outil):
    env.http.api["/me"] = [(200, {"owner_id": "proprietaire-1"})]
    assert outil.fn(op="get_me") == {"owner_id": "proprietaire-1"}
    env.http.api[f"/recordings/{_REUNION}"] = [(200, {"id": _REUNION})]
    assert outil.fn(op="get_meeting", id=_REUNION) == {"id": _REUNION}
    env.http.api[f"/recordings/{_REUNION}/transcript"] = [
        (200, {"recording_id": _REUNION, "from": None, "to": "10:00", "text": "…"})]
    outil.fn(op="get_transcript", id=_REUNION, to="10:00")
    chemin, params, entetes = env.http.gets[-1]
    assert chemin == f"/recordings/{_REUNION}/transcript" and params == {"to": "10:00"}
    assert entetes["Accept"] == "application/json"
    assert entetes["Authorization"] == "Bearer AT2"


def test_l_api_sort_par_la_garde_d_egress_au_nom_de_la_ligne(env, outil):
    outil.fn(op="get_me")
    assert env.http.sessions and all(
        p["connector"] == "mento" and p["titulaire"] == ("member", MEMBRE)
        for p in env.http.sessions)


def test_les_listes_resserrent_l_entete_par_defaut_et_full_rend_le_brut(env, outil):
    tete = {"title": "Point", "summary": "Résumé", "author": "agent",
            "updated_at": "2026-12-20T10:00:00Z"}
    page = {"items": [{"id": "a", "headline": tete}, {"id": "b", "headline": None}],
            "next_cursor": None}
    env.http.api["/recordings"] = [(200, page)]
    out = outil.fn(op="list_meetings")
    assert out["items"] == [{"id": "a", "headline": {"title": "Point", "summary": "Résumé"}},
                            {"id": "b", "headline": None}]
    assert (out["next_cursor"], out["pages"]) == (None, 1)
    assert outil.fn(op="search_meetings", q="point", full=True)["items"] == page["items"]
    with pytest.raises(McpError, match="does not take `full`"):
        outil.fn(op="get_meeting", id=_REUNION, full=True)


def test_liste_et_recherche_rendent_une_page_et_suivent_le_curseur(env, outil):
    env.http.api["/recordings"] = [(200, {"items": [{"id": "a"}], "next_cursor": "c2"}),
                                   (200, {"items": [{"id": "b"}], "next_cursor": None})]
    out = outil.fn(op="list_meetings", has="transcript", lacks="headline")
    assert out == {"items": [{"id": "a"}], "next_cursor": "c2", "pages": 1}
    assert env.http.gets[-1][1] == {"has": "transcript", "lacks": "headline"}
    out = outil.fn(op="search_meetings", q="pompe à chaleur", from_="2026-12-01",
                   all_pages=True)
    assert out == {"items": [{"id": "b"}], "next_cursor": None, "pages": 1}
    assert env.http.gets[-1][1] == {"q": "pompe à chaleur", "from": "2026-12-01"}

    env.http.api["/recordings"] = [(200, {"items": [{"id": i}], "next_cursor": f"c{i}"})
                                   for i in range(9)]
    out = outil.fn(op="list_meetings", all_pages=True, max_pages=3)
    assert out == {"items": [{"id": 0}, {"id": 1}, {"id": 2}], "next_cursor": "c2",
                   "pages": 3}
    assert [g[1].get("cursor") for g in env.http.gets[-3:]] == [None, "c0", "c1"]


def test_argument_que_l_op_ne_lit_pas_est_refuse(env, outil):
    with pytest.raises(McpError, match="does not take `tag`"):
        outil.fn(op="search_meetings", q="x", tag="t")
    with pytest.raises(McpError, match="does not take `id`"):
        outil.fn(op="get_me", id=_REUNION)
    with pytest.raises(McpError, match="does not take `all_pages`"):
        outil.fn(op="get_meeting", id=_REUNION, all_pages=True)
    assert not env.http.gets


def test_argument_requis_nomme(env, outil):
    with pytest.raises(McpError, match="requires `q`"):
        outil.fn(op="search_meetings")
    with pytest.raises(McpError, match="requires `id`.*list_meetings"):
        outil.fn(op="get_transcript")
    assert not env.http.gets


def test_valeurs_tenues_aux_motifs_de_la_description(env, outil):
    with pytest.raises(McpError, match="`from` is a day"):
        outil.fn(op="list_meetings", from_="21/12/2026")
    with pytest.raises(McpError, match="`to` is a position"):
        outil.fn(op="get_transcript", id=_REUNION, to="2026-12-21")
    with pytest.raises(McpError, match="`id` is a meeting id"):
        outil.fn(op="get_meeting", id="../me")
    with pytest.raises(McpError, match="`team`"):
        outil.fn(op="list_meetings", team="equipe")
    with pytest.raises(McpError, match="`max_pages` is 1 to 5"):
        outil.fn(op="list_meetings", all_pages=True, max_pages=9)
    with pytest.raises(McpError, match="`max_pages` only counts with `all_pages=true`"):
        outil.fn(op="search_meetings", q="x", max_pages=2)
    # un saut de ligne final ne passe pas (`fullmatch`, pas `match` + `$`)
    with pytest.raises(McpError, match="`from` is a day"):
        outil.fn(op="list_meetings", from_="2026-12-21\n")
    with pytest.raises(McpError, match="`id` is a meeting id"):
        outil.fn(op="get_meeting", id=_REUNION + "\n")
    with pytest.raises(McpError, match="`team`"):
        outil.fn(op="list_meetings", team="personal\n")
    with pytest.raises(McpError, match="`from` is a position"):
        outil.fn(op="get_transcript", id=_REUNION, from_="10:00\n")
    assert not env.http.gets


def test_un_401_oublie_le_jeton_et_reessaie_une_fois(env, outil):
    env.http.jetons = [{"access_token": "AT2", "refresh_token": "RT2", "expires_in": 3600},
                       {"access_token": "AT3", "refresh_token": "RT3", "expires_in": 3600}]
    env.http.api["/me"] = [(401, {"detail": "expired"}), (200, {"owner_id": "p"})]
    assert outil.fn(op="get_me") == {"owner_id": "p"}
    assert len(env.http.posts) == 2
    assert env.http.gets[-1][2]["Authorization"] == "Bearer AT3"


def test_le_compte_au_second_envoi(env, outil):
    env.http.jetons = [{"access_token": "AT2", "refresh_token": "RT2", "expires_in": 3600},
                       {"access_token": "AT3", "refresh_token": "RT3", "expires_in": 3600}]
    env.http.api["/me"] = [(401, {"detail": "expired"}), (200, {"owner_id": "p"})]
    lire = env.http.get

    def lire_puis_poser(*a, **k):
        rendu = lire(*a, **k)
        env.coffre.poser("NEUF", {"owner_id": "proprietaire-2"})
        return rendu

    env.http.get = lire_puis_poser
    with pytest.raises(McpError, match="changed during the call"):
        outil.fn(op="get_me")
    assert len(env.http.gets) == 1


def test_un_401_persistant_est_refuse_sans_marquer_la_personne(env, outil):
    """Le second jeton vient d'être délivré : l'autorisation vit chez le fournisseur,
    c'est le jeton lui-même que l'API refuse. Refus nommé, ligne non marquée."""
    env.http.jetons = [{"access_token": "AT2", "refresh_token": "RT2", "expires_in": 3600},
                       {"access_token": "AT3", "refresh_token": "RT3", "expires_in": 3600}]
    env.http.api["/me"] = [(401, {"detail": "audience"})]
    with pytest.raises(McpError, match="freshly renewed token.*nothing was marked"):
        outil.fn(op="get_me")
    assert len(env.http.gets) == 2
    assert not env.coffre.lignes[("member", MEMBRE, "")]["meta"].get("health_ko")


def test_refus_amont_de_la_table_d_erreurs_nomme_et_clos(env, outil):
    env.http.api["/me"] = [(403, {"detail": "terms", "code": "conditions"})]
    with pytest.raises(McpError, match="terms of use") as e:
        outil.fn(op="get_me")
    assert "<upstream-error-body>" in e.value.error.message
    env.http.api["/me"] = [(403, {"detail": "inactive"})]
    with pytest.raises(McpError, match="not active yet"):
        outil.fn(op="get_me")
    with pytest.raises(McpError, match="Meeting unknown"):
        outil.fn(op="get_meeting", id=_REUNION)


def test_5xx_reste_ce_qu_il_est(env, outil):
    from oto.tools.common.errors import UpstreamHTTPError

    env.http.api["/me"] = [(503, "down")]
    with pytest.raises(UpstreamHTTPError):
        outil.fn(op="get_me")


def test_autorisation_morte_devient_un_refus_nomme(env, outil):
    env.http.refus_jeton = (400, {"error": "invalid_grant"})
    with pytest.raises(McpError, match="reconnect"):
        outil.fn(op="get_me")
    assert not env.http.gets
