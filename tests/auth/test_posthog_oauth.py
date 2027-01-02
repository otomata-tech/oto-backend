"""« Connect with PostHog » — client public par document de métadonnées (CIMD), PKCE,
région US/EU, rangement dans la ligne `fields` du connecteur, renouvellement sous le
verrou de la ligne ; et côté outils, la clé collée qui continue de marcher.

Le serveur PostHog est MOQUÉ à sa frontière (session gardée du module), le coffre est
un faux en mémoire : aucun appel réel."""
from __future__ import annotations

import asyncio
import contextlib
import json
import threading
import types
import urllib.parse
from unittest.mock import patch

import pytest

CONNECTEUR = "posthog"
ORG = 42
SUB = "user-de-test"
MEMBRE = f"{ORG}:{SUB}"
LIGNE = ("member", MEMBRE, "")
_PUBLIC = "https://mcp.exemple.test"
_RETOUR = f"{_PUBLIC}/api/posthog/oauth/callback"
_CLIENT = f"{_PUBLIC}/api/posthog/oauth/client.json"


class _Reponse:
    def __init__(self, status, body):
        self.status_code, self._body = status, body
        self.text = json.dumps(body) if not isinstance(body, str) else body

    def json(self):
        return json.loads(self.text)


class _PostHog:
    """Le serveur d'autorisation : enregistre chaque requête, répond ce qu'on lui dit."""

    def __init__(self):
        self.appels: list = []
        self.jeton = _Reponse(200, {"access_token": "pha_1", "refresh_token": "phr_1",
                                    "expires_in": 3600, "scope": "query:read"})
        self.renouv = _Reponse(200, {"access_token": "pha_2", "refresh_token": "phr_1",
                                     "expires_in": 3600})
        self.intro = _Reponse(200, {"active": True, "scoped_teams": [123]})

    def post(self, url, data=None, headers=None, **k):
        self.appels.append((url, dict(data or {}), dict(headers or {})))
        if url.endswith("/oauth/introspect/"):
            return self.intro
        if data.get("grant_type") == "refresh_token":
            r = self.renouv
            return r(data) if callable(r) else r
        return self.jeton


class _Coffre:
    def __init__(self):
        self.lignes: dict[tuple, dict] = {}

    def poser(self, fields, meta=None):
        self.lignes[LIGNE] = {"secret": json.dumps(fields), "meta": dict(meta or {}),
                              "set_by": SUB}

    def get_with_meta(self, entity_type, entity_id, connector, account=""):
        ligne = self.lignes.get((entity_type, entity_id, account))
        return {**ligne, "meta": dict(ligne["meta"])} if ligne else None

    def set(self, entity_type, entity_id, connector, secret, set_by=None, meta=None,
            conn=None, account="", expected_version=None):
        assert connector == CONNECTEUR
        self.lignes[(entity_type, entity_id, account)] = {
            "secret": secret, "meta": dict(meta or {}), "set_by": set_by, "conn": conn}

    def remplacer(self, conn, entity_type, entity_id, connector, account="", *,
                  attendu, nouveau):
        ligne = self.lignes.get((entity_type, entity_id, account))
        if ligne is None or ligne["secret"] != attendu:
            return False
        if nouveau != attendu:
            ligne.update(secret=nouveau, conn=conn)
        return True

    def champs(self):
        return json.loads(self.lignes[LIGNE]["secret"])


@pytest.fixture
def env(monkeypatch):
    from oto_mcp import access, credentials_store, db, roles
    from oto_mcp.auth import posthog as ph
    from oto_mcp.connectors import activation
    from oto_mcp.connectors import health as connector_health

    coffre = _Coffre()
    monkeypatch.setattr(credentials_store, "get_credential_with_meta", coffre.get_with_meta)
    monkeypatch.setattr(credentials_store, "set_credential", coffre.set)
    marques: list = []
    monkeypatch.setattr(connector_health, "mark_rejected",
                        lambda et, eid, c, a, msg, verdict=None: marques.append(msg))
    monkeypatch.setattr(connector_health, "record_health", lambda *a, **k: None)
    serveur = _PostHog()
    monkeypatch.setattr(ph, "_session", lambda titulaire: contextlib.nullcontext(
        types.SimpleNamespace(post=serveur.post)))
    monkeypatch.setattr(credentials_store, "remplacer_secret", coffre.remplacer)
    monkeypatch.setattr(
        connector_health, "mark_rejected_if_unchanged",
        lambda conn, et, eid, c, a, msg, *, sent, verdict=None:
            coffre.get_with_meta(et, eid, c, account=a)["secret"] == sent
            and not marques.append(msg))
    monkeypatch.setenv("OTO_BRAND_NAME", "Exemple")
    monkeypatch.setenv("OTO_POSTHOG_OAUTH_ENABLED", "1")
    monkeypatch.setenv("OTO_BRAND_SITE", "exemple.test")
    monkeypatch.setattr(access, "current_org", lambda sub: ORG)
    monkeypatch.setenv("OTO_MCP_PUBLIC_URL", _PUBLIC)
    monkeypatch.setenv("OTO_MCP_OAUTH_STATE_SECRET", "secret-de-signature-de-test")
    monkeypatch.setattr(ph, "_JETONS", {})
    verrou, prises, conn = threading.Lock(), [], object()

    @contextlib.contextmanager
    def _verrou_ligne(ligne):
        with verrou:
            prises.append(ligne)
            yield conn
    monkeypatch.setattr(ph, "_verrou_ligne", _verrou_ligne)
    consommes: set = set()

    def _consume(aud, jti):
        if (aud, jti) in consommes:
            return False
        consommes.add((aud, jti))
        return True
    monkeypatch.setattr(db, "consume_state_jti", _consume)
    membres = {(SUB, ORG)}
    monkeypatch.setattr(roles, "is_org_member", lambda sub, org: (sub, org) in membres)
    admins: set = set()
    monkeypatch.setattr(roles, "is_org_admin", lambda sub, org: (sub, org) in admins)
    chefs: set = set()
    monkeypatch.setattr(roles, "can_admin_group", lambda sub, g: (sub, g) in chefs)
    equipe = {"id": None}
    monkeypatch.setattr(access, "current_group", lambda sub: equipe["id"])
    monkeypatch.setattr(activation, "cran_qui_coupe", lambda c, org=None, group=None: None)
    return types.SimpleNamespace(auth=ph, coffre=coffre, serveur=serveur, prises=prises,
                                 conn=conn, marques=marques, membres=membres,
                                 admins=admins, chefs=chefs, equipe=equipe)


def _depart(env, region="eu", scope=None):
    values = {"region": region, **({"scope": scope} if scope else {})}
    url = env.auth._start_flow(types.SimpleNamespace(sub=SUB), values).auth_url
    return url, dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query))


# ── Identité du client ──────────────────────────────────────────────────────

def test_document_client_propre_a_posthog(env):
    doc = env.auth.client_document()
    assert doc["client_id"] == _CLIENT == env.auth.client_id()
    assert doc["redirect_uris"] == [_RETOUR]
    assert doc["token_endpoint_auth_method"] == "none"
    assert "posthog" not in doc["client_name"].lower()
    assert doc["client_name"] == "Exemple"
    assert doc["client_uri"] == "https://exemple.test"
    assert all(s.endswith(":read") for s in doc["com.posthog"]["scopes"])
    from oto_mcp.auth import mcp_discovery
    assert mcp_discovery.client_document()["client_id"] != doc["client_id"]


def test_document_servi_sans_auth(env):
    from starlette.testclient import TestClient
    from starlette.applications import Starlette
    from oto_mcp.api import oauth_returns

    app = Starlette(routes=oauth_returns.make_routes())
    r = TestClient(app).get(env.auth.CLIENT_DOCUMENT_PATH)
    assert r.status_code == 200 and r.json()["client_id"] == _CLIENT
    assert "max-age" in r.headers["cache-control"]


def test_flux_declare_pret_sans_reglage_et_alternatif(env):
    from oto_mcp.connectors import flow as connector_flow

    d = connector_flow.describe(CONNECTEUR)
    assert d["alternative"] is True
    assert [o["value"] for o in d["params"][0]["options"]] == ["us", "eu"]
    assert connector_flow.app_ready(CONNECTEUR, SUB) is True
    assert connector_flow.readiness(CONNECTEUR, SUB)[1] == ["member", "org", "group"]
    assert connector_flow.callback_url(CONNECTEUR) == _RETOUR


# ── Départ ──────────────────────────────────────────────────────────────────

def test_depart_vers_la_region_avec_pkce(env):
    url, q = _depart(env, "eu")
    assert url.startswith("https://eu.posthog.com/oauth/authorize/?")
    assert q["client_id"] == _CLIENT and q["redirect_uri"] == _RETOUR
    assert q["code_challenge_method"] == "S256" and q["code_challenge"]
    assert "query:read" in q["scope"].split()
    lu = env.auth.verify_state(q["state"])
    assert (lu["sub"], lu["org"], lu["region"], lu["cid"]) == (SUB, ORG, "eu", _CLIENT)
    assert lu["v"] and lu["v"] not in q["state"], "le verifier voyage scellé"


def test_region_inconnue_refusee(env):
    from oto_mcp.capabilities._types import AuthzDenied

    with pytest.raises(AuthzDenied):
        env.auth._start_flow(types.SimpleNamespace(sub=SUB), {"region": "evil.example"})


# ── Retour ──────────────────────────────────────────────────────────────────

def _terminer(query):
    from _retour_oauth import terminer
    return terminer("/api/posthog/oauth/callback", query)


def test_retour_echange_sans_secret_et_range_les_champs(env):
    _, q = _depart(env, "eu")
    issue, _ = _terminer({"code": "le-code", "state": q["state"]})
    assert issue == "connected"
    url, data, _h = env.serveur.appels[0]
    assert url == "https://eu.posthog.com/oauth/token/"
    assert data["grant_type"] == "authorization_code" and data["client_id"] == _CLIENT
    assert data["code_verifier"] and "client_secret" not in data
    champs = env.coffre.champs()
    assert champs == {"refresh_token": "phr_1", "host": "https://eu.posthog.com",
                      "client_id": _CLIENT, "project_id": "123"}
    ligne = env.coffre.lignes[LIGNE]
    assert ligne["meta"]["auth"] == "oauth" and ligne["meta"]["region"] == "eu"
    assert ligne["conn"] is env.conn
    # le jeton de l'échange sert tout de suite
    assert env.auth.access_token_for(LIGNE, champs) == "pha_1"
    assert len([a for a in env.serveur.appels if a[0].endswith("/token/")]) == 1


def test_plusieurs_projets_consentis_figent_le_courant(env):
    env.serveur.intro = _Reponse(200, {"active": True, "scoped_teams": [1, 2],
                                       "current_team_id": 2})
    _, q = _depart(env, "us")
    assert _terminer({"code": "c", "state": q["state"]})[0] == "connected"
    assert env.coffre.champs()["project_id"] == "2"


def test_projet_par_defaut(env):
    f = env.auth.projet_par_defaut
    assert f([], 5) is None
    assert f([3, 4], 9) == 3 and f([3, 4], 4) == 4


def test_consentement_non_restreint_ne_fige_rien(env):
    env.serveur.intro = _Reponse(200, {"active": True, "scoped_teams": []})
    _, q = _depart(env, "us")
    assert _terminer({"code": "c", "state": q["state"]})[0] == "connected"
    assert "project_id" not in env.coffre.champs()


def test_state_rejoue_refuse(env):
    _, q = _depart(env)
    assert _terminer({"code": "c", "state": q["state"]})[0] == "connected"
    assert _terminer({"code": "c", "state": q["state"]})[0] == "state_used"


def test_droits_retires_entre_depart_et_retour(env):
    _, q = _depart(env)
    env.membres.clear()
    assert _terminer({"code": "c", "state": q["state"]})[0] == "not_allowed"
    assert LIGNE not in env.coffre.lignes


# ── Renouvellement ──────────────────────────────────────────────────────────

_CHAMPS = {"refresh_token": "phr_1", "host": "https://us.posthog.com",
           "client_id": _CLIENT, "project_id": "7"}


def test_renouvelle_sous_le_verrou_et_garde_en_cache(env):
    env.coffre.poser(_CHAMPS)
    assert env.auth.access_token_for(LIGNE, _CHAMPS) == "pha_2"
    url, data, _ = env.serveur.appels[-1]
    assert url == "https://us.posthog.com/oauth/token/"
    assert data == {"grant_type": "refresh_token", "refresh_token": "phr_1",
                    "client_id": _CLIENT}
    assert env.prises == [LIGNE]
    assert env.auth.access_token_for(LIGNE, _CHAMPS) == "pha_2"
    assert len(env.serveur.appels) == 1


def test_rotation_ecrite_en_gardant_les_autres_champs(env):
    env.coffre.poser(_CHAMPS, {"auth": "oauth"})
    env.serveur.renouv = _Reponse(200, {"access_token": "pha_3", "refresh_token": "phr_9",
                                        "expires_in": 3600})
    assert env.auth.access_token_for(LIGNE, _CHAMPS) == "pha_3"
    assert env.coffre.champs() == {**_CHAMPS, "refresh_token": "phr_9"}
    assert env.coffre.lignes[LIGNE]["meta"] == {"auth": "oauth"}


def test_autorisation_morte_marque_sans_purger(env):
    env.coffre.poser(_CHAMPS)
    env.serveur.renouv = _Reponse(400, {"error": "invalid_grant"})
    with pytest.raises(env.auth.PostHogReauthRequired, match="reconnect"):
        env.auth.access_token_for(LIGNE, _CHAMPS)
    assert env.marques and env.coffre.champs()["refresh_token"] == "phr_1"


def test_refus_de_config_ne_marque_rien(env):
    env.coffre.poser(_CHAMPS)
    env.serveur.renouv = _Reponse(400, {"error": "invalid_client"})
    with pytest.raises(env.auth.PostHogRenewalRefused):
        env.auth.access_token_for(LIGNE, _CHAMPS)
    assert not env.marques


def test_refus_apres_reconnexion_n_est_pas_mort(env):
    env.coffre.poser(_CHAMPS)

    def renouv(data):
        if data["refresh_token"] == "phr_1":
            env.coffre.poser({**_CHAMPS, "refresh_token": "phr_new"})
            return _Reponse(400, {"error": "invalid_grant"})
        return _Reponse(200, {"access_token": "pha_new", "expires_in": 3600})
    env.serveur.renouv = renouv
    # Un consentement neuf ne dit pas de quel compte il est : l'appel en cours est
    # refusé, rien n'est marqué, et le suivant se sert de la connexion neuve.
    with pytest.raises(env.auth.PostHogRenewalRefused, match="changed during the call"):
        env.auth.access_token_for(LIGNE, _CHAMPS)
    assert not env.marques
    assert env.auth.access_token_for(
        LIGNE, {**_CHAMPS, "refresh_token": "phr_new"}) == "pha_new"


# ── Outils : jeton OAuth OU clé collée ──────────────────────────────────────

def _outil(monkeypatch, champs):
    from fastmcp import FastMCP
    from oto_mcp.tools import posthog as tools

    monkeypatch.setattr("oto_mcp.access.resolve_credential_fields",
                        lambda provider, account=None: dict(champs))
    m = FastMCP("t")
    with patch("oto.tools.posthog.client.PostHogClient") as cls:
        tools.register(m)
        cls.return_value.query.return_value = {"results": [[1]]}
        fn = asyncio.run(m.get_tool("posthog_query")).fn
        fn(hogql="SELECT 1")
    return cls


def test_cle_collee_inchangee(env, monkeypatch):
    cls = _outil(monkeypatch, {"api_key": "phx_k", "host": "https://eu.posthog.com"})
    assert cls.call_args.args == ("phx_k",)
    assert not env.serveur.appels


def test_connexion_oauth_sert_le_jeton(env, monkeypatch):
    env.coffre.poser(_CHAMPS)
    monkeypatch.setattr(env.auth, "ligne_courante", lambda account=None: LIGNE)
    cls = _outil(monkeypatch, _CHAMPS)
    assert cls.call_args.args == ("pha_2",)
    assert cls.call_args.kwargs == {"host": "https://us.posthog.com", "project_id": "7"}


def test_sonde_teste_une_connexion_oauth_sur_sa_ligne(env):
    from oto_mcp.tools import posthog as tools

    env.coffre.poser(_CHAMPS)
    with patch("oto.tools.posthog.client.PostHogClient") as cls:
        tools._verify(dict(_CHAMPS), {"host": "https://us.posthog.com"}, instance=LIGNE)
    assert cls.call_args.args == ("pha_2",)
    assert cls.call_args.kwargs["project_id"] == "7"


def test_sonde_cle_collee_inchangee(env):
    from oto_mcp.tools import posthog as tools

    with patch("oto.tools.posthog.client.PostHogClient") as cls:
        tools._verify({"api_key": "phx_k"}, {"host": "https://eu.posthog.com"})
    assert cls.call_args.args == ("phx_k",)
    assert not env.serveur.appels


def test_le_catalogue_sert_le_geste_alternatif(monkeypatch):
    from oto_mcp import providers

    monkeypatch.setenv("OTO_POSTHOG_OAUTH_ENABLED", "1")

    carte = next(c for c in providers.public_catalog() if c["name"] == CONNECTEUR)
    assert carte["connect"]["alternative"] is True
    assert carte["connect"]["label"] == "Connect with PostHog"
    autres = [c["connect"] for c in providers.public_catalog()
              if c["connect"] and c["name"] != CONNECTEUR]
    assert autres and not any(c["alternative"] for c in autres)


def test_la_query_du_retour_est_masquee_au_journal_d_acces():
    from oto_mcp import journal_secrets

    ligne = journal_secrets.chemin_pour_journal_acces(
        "/api/posthog/oauth/callback?code=c-secret&state=s-secret")
    assert "c-secret" not in ligne and "s-secret" not in ligne


# ── Paliers équipe / org (comme Stripe) ─────────────────────────────────────

EQUIPE = 7


def test_connexion_org_par_un_admin_ecrit_la_ligne_org(env):
    env.admins.add((SUB, ORG))
    _, q = _depart(env, "eu", scope="org")
    assert env.auth.verify_state(q["state"])["scope"] == "org"
    assert _terminer({"code": "c", "state": q["state"]})[0] == "connected"
    assert ("org", str(ORG), "") in env.coffre.lignes and LIGNE not in env.coffre.lignes


def test_connexion_equipe_par_un_chef_ecrit_la_ligne_equipe(env):
    env.equipe["id"] = EQUIPE
    env.chefs.add((SUB, EQUIPE))
    _, q = _depart(env, "us", scope="group")
    assert _terminer({"code": "c", "state": q["state"]})[0] == "connected"
    assert ("group", str(EQUIPE), "") in env.coffre.lignes


@pytest.mark.parametrize("scope", ["org", "group"])
def test_palier_refuse_sans_droit_d_admin(env, scope):
    from oto_mcp.capabilities._types import AuthzDenied

    env.equipe["id"] = EQUIPE
    with pytest.raises(AuthzDenied) as e:
        _depart(env, scope=scope)
    assert e.value.status == 403


def test_palier_equipe_sans_equipe_active(env):
    from oto_mcp.capabilities._types import AuthzDenied

    with pytest.raises(AuthzDenied):
        _depart(env, scope="group")


def test_palier_inconnu_refuse(env):
    from oto_mcp.capabilities._types import AuthzDenied

    with pytest.raises(AuthzDenied) as e:
        _depart(env, scope="instance")
    assert e.value.status == 400


@pytest.mark.parametrize("scope", ["org", "group"])
def test_droit_d_admin_reverifie_au_retour(env, scope):
    env.equipe["id"] = EQUIPE
    env.admins.add((SUB, ORG))
    env.chefs.add((SUB, EQUIPE))
    _, q = _depart(env, scope=scope)
    env.admins.clear()
    env.chefs.clear()
    assert _terminer({"code": "c", "state": q["state"]})[0] == "not_allowed"
    assert not env.coffre.lignes and not env.serveur.appels


def test_sonde_et_renouvellement_sur_une_ligne_org(env):
    from oto_mcp.tools import posthog as tools

    ligne_org = ("org", str(ORG), "")
    env.coffre.lignes[ligne_org] = {"secret": json.dumps(_CHAMPS), "meta": {},
                                    "set_by": SUB}
    with patch("oto.tools.posthog.client.PostHogClient") as cls:
        tools._verify(dict(_CHAMPS), {"host": "https://us.posthog.com"},
                      instance=ligne_org)
    assert cls.call_args.args == ("pha_2",)
    assert env.prises == [ligne_org] and LIGNE not in env.coffre.lignes


# ── Interrupteur d'instance ─────────────────────────────────────────────────

def _document(env):
    from oto_mcp.api import oauth_returns
    return asyncio.run(oauth_returns.posthog_client_document(None))


def test_interrupteur_ferme_ni_bouton_ni_depart_ni_retour_ni_document(env, monkeypatch):
    from oto_mcp.connectors import flow as connector_flow

    _, q = _depart(env)  # un consentement parti tant que c'était ouvert
    monkeypatch.delenv("OTO_POSTHOG_OAUTH_ENABLED")
    assert connector_flow.describe(CONNECTEUR) is None
    assert connector_flow.supports(CONNECTEUR) is False
    assert env.auth.RETURN.read(q["state"]) is None
    with pytest.raises(RuntimeError, match="not offered"):
        env.auth.build_auth_url(SUB, "eu")
    assert _document(env).status_code == 404
    assert not env.coffre.lignes


def test_interrupteur_ouvert(env):
    from oto_mcp.connectors import flow as connector_flow

    assert connector_flow.describe(CONNECTEUR)["alternative"] is True
    _, q = _depart(env)
    assert env.auth.RETURN.read(q["state"]) is not None
    assert _document(env).status_code == 200


def test_interrupteur_referme_le_compte_connecte_se_renouvelle(env, monkeypatch):
    env.coffre.poser(_CHAMPS)
    monkeypatch.delenv("OTO_POSTHOG_OAUTH_ENABLED")
    assert env.auth.access_token_for(LIGNE, _CHAMPS) == "pha_2"

