"""Une connexion de membre `oauth2_user` qui ne vaut plus, et ce que le membre en voit
(`connectors/api_apps.py`) — sans base : le coffre et les applications sont des doubles.

- changer le client (ou le point de jeton) d'une application périme la connexion de ses
  membres : la clé refuse (`api_app_key_stale`), est marquée, et le membre est invité à
  se reconnecter ; faire tourner le secret client ne périme rien ;
- la vue du membre dit l'état CONNU de la clé qui le sert (sa marque de santé), pas
  seulement qu'une clé existe.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from oto_mcp.connectors import api_apps

SSO = {"base_url": "https://api.example.test", "auth_mode": "oauth2_user",
       "authorize_url": "https://auth.example.test/oauth/authorize",
       "token_url": "https://auth.example.test/oauth/token",
       "oauth_client_id": "client-a", "scope": "openid offline_access"}
APP = {"id": 7, "org_id": 42, "account": "crm", "archived_at": None,
       "connection": dict(SSO), "definition": {}}


# --- la destination ---------------------------------------------------------------

@pytest.mark.parametrize("change", [{"oauth_client_id": "client-b"},
                                    {"token_url": "https://auth.example.test/t2/token"}])
def test_en_oauth2_user_le_client_et_le_point_de_jeton_sont_de_la_destination(change):
    assert api_apps.destination(SSO) != api_apps.destination({**SSO, **change})


@pytest.mark.parametrize("change", [{"scope": "openid"}, {"oauth_client_id": " client-a "},
                                    {"token_url": SSO["token_url"] + "/"}])
def test_ni_le_scope_ni_la_forme_ne_perime_une_connexion(change):
    assert api_apps.destination(SSO) == api_apps.destination({**SSO, **change})


def test_hors_oauth2_user_la_destination_ne_change_pas():
    cle = {"base_url": "https://api.example.test", "auth_mode": "oauth2",
           "token_url": "https://auth.example.test/token", "oauth_client_id": "x"}
    assert api_apps.destination(cle) == api_apps.destination(
        {**cle, "oauth_client_id": "y", "token_url": "https://auth.example.test/autre"})


# --- à l'appel ----------------------------------------------------------------------

@pytest.fixture
def marques(monkeypatch):
    out = []
    monkeypatch.setattr(api_apps.store, "lien", lambda et, eid, account: 7)
    monkeypatch.setattr(api_apps.store, "get", lambda i: APP_COURANTE["app"])
    monkeypatch.setattr(api_apps.connector_health, "mark_rejected",
                        lambda *a, **k: out.append(a))
    return out


APP_COURANTE: dict = {"app": APP}


def _rc(fields: dict):
    return SimpleNamespace(entity_type="member", entity_id="42:sub-1", account="crm",
                           fields={**fields, "refresh_token": "rt"})


def test_un_autre_client_perime_la_connexion_du_membre_et_le_dit(marques):
    APP_COURANTE["app"] = {**APP, "connection": {**SSO, "oauth_client_id": "client-b"}}
    with pytest.raises(api_apps.AppRefused) as e:
        api_apps.servie(_rc(SSO))
    assert e.value.code == "api_app_key_stale"
    assert "Connect" in e.value.message and "client" in e.value.message
    (m,) = marques
    assert m[:4] == ("member", "42:sub-1", "api", "crm") and "Connect" in m[4]


def test_la_meme_connexion_sert_sans_marque(marques):
    APP_COURANTE["app"] = APP
    cle = api_apps.servie(_rc(SSO))
    assert cle.fields["oauth_client_id"] == "client-a" and not marques


def test_un_autre_hote_hors_oauth2_user_garde_son_refus(marques):
    bearer = {"base_url": "https://api.example.test", "auth_mode": "bearer"}
    APP_COURANTE["app"] = {**APP, "connection": {**bearer,
                                                 "base_url": "https://api2.example.test"}}
    with pytest.raises(api_apps.AppRefused) as e:
        api_apps.servie(_rc(bearer))
    assert e.value.code == "api_app_key_stale" and "Set the key again" in e.value.message
    assert marques and "set the key again" in marques[0][4]


# --- ce que voit le membre ----------------------------------------------------------

def _cles(monkeypatch, **meta):
    ligne = {"entity_type": "member", "entity_id": "42:sub-1", "account": "crm",
             "app_id": 7, "health_ko": None, "health_reason": None,
             "health_verdict": None, **meta}
    monkeypatch.setattr(api_apps.store, "cles_de", lambda cands: [ligne])


@pytest.mark.parametrize("meta, sante, raison", [
    ({}, "ok", None),
    ({"health_ko": "false"}, "ok", None),
    ({"health_ko": "true", "health_reason": "Reconnect."}, "rejected", "Reconnect."),
    ({"health_ko": "true"}, "rejected", "Rejected at the last check (reason not kept)."),
    ({"health_ko": "true", "health_reason": "dry", "health_verdict": "no_quota"},
     "no_quota", "dry"),
])
def test_la_vue_du_membre_dit_l_etat_connu_de_sa_cle(monkeypatch, meta, sante, raison):
    _cles(monkeypatch, **meta)
    servi = api_apps.acces(APP, 42, "sub-1", None)
    assert (servi.access, servi.health, servi.issue) == ("member", sante, raison)
    assert api_apps.sante_d_acces(servi) == {"access_health": sante,
                                             "access_issue": raison}


def test_sans_cle_ou_masquee_aucun_etat(monkeypatch):
    monkeypatch.setattr(api_apps.store, "cles_de", lambda cands: [])
    assert api_apps.acces(APP, 42, "sub-1", None).health is None
    _cles(monkeypatch, app_id=None, health_ko="true")
    servi = api_apps.acces(APP, 42, "sub-1", None)
    assert (servi.masked_by, servi.health) == ("member", None)


def test_la_liste_du_membre_porte_l_etat(monkeypatch):
    _cles(monkeypatch, health_ko="true", health_reason="Reconnect.")
    monkeypatch.setattr(api_apps.store, "lister", lambda org: [APP])
    (vue,) = api_apps.pour_membre(42, "sub-1", group_id=0)
    assert (vue["access"], vue["access_health"], vue["access_issue"]) == \
        ("member", "rejected", "Reconnect.")
