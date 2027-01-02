"""Une adresse de carte n'est pas la place d'un secret que la carte sait garder
(`connectors/secret_dans_adresse`) : ce qui est refusé à la pose, ce qui reste admis.
Toutes les valeurs sont fictives."""
from __future__ import annotations

import pytest

import oto_mcp.server  # noqa: F401 — le montage réel
from oto_mcp import credentials_store as cs
from oto_mcp.connectors import secret_dans_adresse as sda

HOTE = "service.example.test"
FICTIF = "valeur-fictive"
CLE_A_PREFIXE = "sk-" + "FICTIF" * 4
JWT_FICTIF = "eyJFICTIF00.FICTIF0000.FICTIF"
HTTP = {"auth_mode": "none"}
MCP = {"auth_mode": "none", "protocol": "mcp"}


def _api(champs, avant=None):
    return sda.refus("api", champs, avant or {})


@pytest.mark.parametrize("requete", [
    f"api_key={FICTIF}", f"API-Key={FICTIF}", f"access_token={FICTIF}", f"token={FICTIF}",
    f"client_secret={FICTIF}", f"password={FICTIF}", f"ref={CLE_A_PREFIXE}",
    f"ref={JWT_FICTIF}",
])
@pytest.mark.parametrize("mode", ["none", "bearer", "header", "query"])
def test_parametre_de_secret_sur_une_api_http_refuse(mode, requete):
    saisie = {"base_url": f"https://{HOTE}/v1?{requete}", "auth_mode": mode}
    assert sda.a_examiner("api", saisie)
    message = _api(saisie)
    assert "mode `query`" in message and "Rien n'a été enregistré" in message
    assert requete.partition("=")[2] not in message and HOTE not in message


@pytest.mark.parametrize("adresse", [
    f"https://{HOTE}/v1",
    f"https://{HOTE}/v1?version=2024-01-01&locale=fr",
    f"https://{HOTE}/v1?page_token_size=50&monkey=banane",
    f"https://{HOTE}/v1?id=3f2504e0-4f89-11d3-9a0c-0305e82c3301",
    f"https://{HOTE}/v1?ref=abcdef0123456789abcdef0123456789abcdef01",
    f"https://{HOTE}/v1?api_key=",
    f"https://{HOTE}/v1?api_key={{api_key}}",
    f"https://{HOTE}/bot{CLE_A_PREFIXE}",
    f"https://{HOTE}/hooks/{JWT_FICTIF}",
])
def test_adresse_admise(adresse):
    assert _api({"base_url": adresse, **HTTP}) == ""


@pytest.mark.parametrize("carte", [
    MCP, {**MCP, "auth_mode": "query", "query_param": "api_key"},
])
def test_serveur_mcp_un_parametre_que_le_mode_query_sait_porter(carte):
    assert "mode `query`" in _api({"base_url": f"https://{HOTE}/mcp?api_key={FICTIF}", **carte})


@pytest.mark.parametrize("requete,carte", [
    (f"api_key={FICTIF}&client_secret={FICTIF}", MCP),
    (f"api_key={FICTIF}", {**MCP, "auth_mode": "bearer"}),
    (f"api_key={FICTIF}", {**MCP, "auth_mode": "header"}),
    (f"api_key={FICTIF}", {**MCP, "auth_mode": "query", "query_param": "autre"}),
])
def test_serveur_mcp_l_adresse_seule_facon_reste_admise(requete, carte):
    assert _api({"base_url": f"https://{HOTE}/mcp?{requete}", **carte}) == ""


def test_route_de_documentation_et_adresse_de_jeton():
    assert "mode `query`" in _api({"doc_path": f"/openapi.json?token={FICTIF}"}, HTTP)
    assert _api({"doc_path": f"/openapi.json?token={FICTIF}"}, {"auth_mode": "bearer"}) == ""
    assert _api({"token_url": f"https://{HOTE}/token?token={FICTIF}",
                 "auth_mode": "oauth2"}) == ""


@pytest.mark.parametrize("mode", ["bearer", "oauth2", "oauth2_user"])
def test_identifiants_refuses_la_ou_l_appel_les_refuse(mode):
    message = _api({"base_url": f"https://compte:{FICTIF}@{HOTE}", "auth_mode": mode})
    assert "mode `basic`" in message and FICTIF not in message


@pytest.mark.parametrize("mode", ["none", "header", "query", "basic", "session", "visitor"])
def test_identifiants_admis_la_ou_ils_servent(mode):
    assert _api({"base_url": f"https://compte:{FICTIF}@{HOTE}", "auth_mode": mode}) == ""


@pytest.mark.parametrize("connecteur,champ", [
    ("make", "base_url"), ("github", "base_url"), ("wordpress", "site_url"),
    ("threecx", "base_url"), ("lighton", "base_url"), ("posthog", "host"),
])
def test_autres_connecteurs(connecteur, champ):
    for adresse in (f"https://{HOTE}?api_key={FICTIF}", f"https://compte:{FICTIF}@{HOTE}"):
        message = sda.refus(connecteur, {champ: adresse}, {})
        assert "Rien n'a été enregistré" in message and FICTIF not in message
    assert sda.refus(connecteur, {champ: f"https://{HOTE}"}, {}) == ""


def test_n8n_garde_ses_identifiants_et_refuse_le_parametre():
    assert sda.refus("n8n", {"base_url": f"https://compte:{FICTIF}@{HOTE}"}, {}) == ""
    assert sda.refus("n8n", {"base_url": f"https://{HOTE}?token={FICTIF}"}, {})


def test_une_adresse_deja_enregistree_se_repose_et_se_modifie():
    avant = {"base_url": f"https://{HOTE}/v1?api_key={FICTIF}", **HTTP}
    assert _api({"base_url": avant["base_url"]}, avant) == ""
    assert _api({"base_url": f"https://{HOTE}/v2?api_key={FICTIF}"}, avant) == ""
    assert _api({"base_url": f"https://{HOTE}/v1?api_key={FICTIF}-2"}, avant)


# ── Par la pose : la carte en place est relue ────────────────────────────────

@pytest.fixture
def carte(monkeypatch):
    lignes = {}

    def lire(etype, eid, connector, account="", **k):
        champs = lignes.get(connector)
        return champs and {"secret": cs.pack_secret(connector, champs), "meta": {}}
    monkeypatch.setattr(cs, "get_credential_with_meta", lire)
    return lignes


def _poser(champs):
    return cs.merge_with_existing(cs.ORG, "7", "api", "", champs)


def test_pose_neuve_refusee(carte):
    with pytest.raises(cs.CredentialFieldsInvalid) as e:
        _poser({"base_url": f"https://{HOTE}?api_key={FICTIF}", "auth_mode": "none"})
    assert e.value.code == "invalid_field_value"


def test_pose_partielle_juge_avec_le_mode_en_place(carte):
    carte["api"] = {"base_url": f"https://{HOTE}", "auth_mode": "bearer", "token": FICTIF}
    with pytest.raises(cs.CredentialFieldsInvalid):
        _poser({"base_url": f"https://compte:{FICTIF}@{HOTE}"})


def test_repose_d_une_carte_qui_le_portait_deja(carte):
    carte["api"] = {"base_url": f"https://{HOTE}?api_key={FICTIF}", "auth_mode": "none"}
    assert _poser({"base_url": carte["api"]["base_url"], "label": "Autre nom"})[
        "base_url"] == carte["api"]["base_url"]


def test_pose_complete_jugee_aussi(carte):
    with pytest.raises(cs.CredentialFieldsInvalid):
        cs.merge_with_existing(cs.ORG, "7", "wordpress", "", {
            "site_url": f"https://{HOTE}?token={FICTIF}", "username": "compte",
            "application_password": FICTIF})


def test_un_mot_de_passe_n_est_pas_lu_comme_un_parametre():
    adresse = f"https://compte:a?token={FICTIF}@{HOTE}"
    assert _api({"base_url": adresse, "auth_mode": "header"}) == ""
