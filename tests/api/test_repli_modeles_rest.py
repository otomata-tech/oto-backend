"""VERS QUEL MODÈLE chaque modèle d'abonnement se replie, SUR LES ROUTES et une vraie base
(22/12/2026, `docs/repli-cle-plateforme.md` §Vers quel modèle).

Sous le même interrupteur d'instance que `fallback-when` : éteint, route absente (404) et
absente de l'OpenAPI, rien n'est écrit ; allumé, `GET` (membre) et `PUT` (org_admin)
`…/{family}/fallback-models` lisent et règlent le choix, et lui seul.
"""
from __future__ import annotations

import pytest
from starlette.applications import Starlette
from starlette.testclient import TestClient

from oto_mcp import runner_models
from oto_mcp.db.modeles_eteints import D_AVANT

_F = "claude_subscription"
_ENV = "OTO_REPLI_CLE_PLATEFORME_PERMIS"


class _Claims:
    def __init__(self, sub: str):
        self.claims = {"sub": sub, "email": f"{sub}@repli.invalid", "name": sub}


class _Verifier:
    async def verify_token(self, token: str):
        return _Claims(token)


def _h(sub: str) -> dict:
    return {"Authorization": f"Bearer {sub}"}


@pytest.fixture
def permis(monkeypatch):
    monkeypatch.delenv("OTO_REPLI_API_PAR_DEFAUT", raising=False)

    def poser(valeur):
        if valeur is None:
            monkeypatch.delenv(_ENV, raising=False)
        else:
            monkeypatch.setenv(_ENV, valeur)
    poser(None)
    return poser


@pytest.fixture
def monter(live, permis):
    """Monte les routes SOUS l'interrupteur donné : le `gate` se lit au montage."""
    from oto_mcp.api import routes as api_routes

    def monte(valeur):
        permis(valeur)
        return TestClient(Starlette(routes=api_routes.make_routes(_Verifier(),
                                                                  mcp_instance=None)))
    return monte


@pytest.fixture
def org(live):
    import uuid

    from oto_mcp import db, org_store
    n = uuid.uuid4().hex[:6]
    admin, membre = f"usr_rf_admin_{n}", f"usr_rf_membre_{n}"
    for sub in (admin, membre):
        db.upsert_user(sub, email=f"{sub}@repli.invalid", name=sub)
    oid = org_store.create_org(f"Org des modèles de repli {n}", created_by=admin)
    org_store.add_org_member(oid, admin, "org_admin")
    org_store.add_org_member(oid, membre, "org_member")
    return {"id": oid, "admin": admin, "membre": membre,
            "route": f"/api/orgs/{oid}/model-subscriptions/{_F}",
            "choix": f"/api/orgs/{oid}/model-subscriptions/{_F}/fallback-models"}


@pytest.mark.parametrize("valeur", [None, "0"])
def test_eteint_la_route_est_absente_et_rien_ne_s_ecrit(monter, org, valeur):
    from oto_mcp.db import org_subscription_pool as P
    client = monter(valeur)
    for qui in (org["admin"], org["membre"]):
        assert client.get(org["choix"], headers=_h(qui)).status_code == 404
        r = client.put(org["choix"], json={"models": _CHOIX}, headers=_h(qui))
        assert r.status_code == 404, r.text
    assert P.get_mode(org["id"], _F) is None, "aucune ligne écrite"


def test_eteint_apres_le_montage_les_routes_repondent_absentes(monter, permis, org):
    from oto_mcp.db import org_subscription_pool as P
    client = monter("1")
    permis(None)
    assert client.get(org["choix"], headers=_h(org["membre"])).status_code == 404
    r = client.put(org["choix"], json={"models": _CHOIX}, headers=_h(org["admin"]))
    assert r.status_code == 404, r.text
    assert P.get_mode(org["id"], _F) is None


def test_eteint_ni_schema_ni_chemin_dans_l_openapi(permis):
    import json

    from oto_mcp import openapi
    permis(None)
    doc = json.dumps(openapi.build())
    assert "fallback_models" not in doc and "fallback-models" not in doc
    permis("1")
    allume = openapi.build()
    (chemin,) = [p for p in allume["paths"] if p.endswith("/fallback-models")]
    assert "`invalid_fallback_model`" in allume["paths"][chemin]["put"]["responses"][
        "400"]["description"]


@pytest.mark.parametrize("valeur", [None, "1"])
def test_ni_le_plafond_ni_la_console_ne_portent_le_reglage(monter, org, valeur):
    from oto_mcp.capabilities import org_console as oc
    lu = monter(valeur).get(org["route"], headers=_h(org["membre"]))
    assert lu.status_code == 200, lu.text
    assert not [c for c in lu.json() if c.startswith("fallback")]
    assert "fallback_models" not in oc.OrgSettingsInput.model_fields


#: Le Claude courant du palier : une cible refusée, il se dit `null`.
_CLAUDE = runner_models.repli_api("sub:opus")
_CHOIX = {"sub:opus": "deepseek/deepseek-v4-pro", "sub:haiku": None}
_VIDE = {"sub:opus": None, "sub:sonnet": None, "sub:haiku": None}


def test_allume_une_org_sans_ligne_lit_le_meme_palier_et_ce_qui_se_propose(monter, org):
    from oto_mcp.db import org_subscription_pool as P
    lu = monter("1").get(org["choix"], headers=_h(org["membre"]))
    assert lu.status_code == 200, lu.text
    assert lu.json() == {
        "org_id": org["id"], "family": _F, "fallback_models": _VIDE,
        "fallback_models_set_by": None, "fallback_models_set_at": None,
        # Opus 5.6 attend le choix d'un admin : d'ici là, le modèle d'avant.
        "same_tier_models": {**{m: runner_models.repli_api(m) for m in _VIDE},
                             "sub:opus": D_AVANT},
        "suggested_models": {"sub:opus": "deepseek/deepseek-v4-pro",
                             "sub:sonnet": "deepseek/deepseek-v4.1-flash-1017",
                             "sub:haiku": "deepseek/deepseek-v4.1-flash-1017"},
        "allowed_models": [m.id for m in runner_models.MODELES
                           if m.family == "openrouter"],
        "unavailable_models": {},
        "china_hosting": {
            "models": {m.id: [h["name"] for h in runner_models.hebergement(m.id)["hosts"]
                              if h["region"] == "cn"]
                       for m in runner_models.MODELES if m.family == "openrouter"
                       and m.id in runner_models.MODELES_EN_CHINE},
            "allowed": True,
            "setting": f'PUT /api/orgs/{org["id"]}/model-regions {{"allow_cn": false}}'}}
    assert P.get_mode(org["id"], _F) is None, "lire n'écrit rien"


def test_la_reponse_dit_la_chine_et_le_reglage_annonce_l_interdit(monter, org):
    """Au choix (`PUT`) comme à la lecture ; le réglage nommé, joué tel quel, la coupe."""
    import json
    client = monter("1")
    r = client.put(org["choix"], json={"models": _CHOIX}, headers=_h(org["admin"]))
    chine = r.json()["china_hosting"]
    assert chine["allowed"] is True
    assert all(chine["models"].values()) and _CHOIX["sub:opus"] in chine["models"]
    assert set(chine["models"]) <= set(r.json()["allowed_models"])
    methode, chemin, corps = chine["setting"].split(" ", 2)
    fait = client.request(methode, chemin, json=json.loads(corps), headers=_h(org["admin"]))
    assert fait.status_code == 200, fait.text
    lu = client.get(org["choix"], headers=_h(org["membre"])).json()
    assert lu["china_hosting"]["allowed"] is False
    assert lu["china_hosting"]["models"] == chine["models"]
    assert {m: "region_blocked" for m in chine["models"]}.items() <= (
        lu["unavailable_models"].items())


def test_allume_un_admin_remplace_toute_la_correspondance(monter, org):
    from oto_mcp.db import org_subscription_pool as P
    P.set_repli_quand(org["id"], _F, "plafond_ou_deconnexion", org["admin"])
    client = monter("1")
    r = client.put(org["choix"], json={"models": _CHOIX}, headers=_h(org["admin"]))
    assert r.status_code == 200, r.text
    assert r.json()["fallback_models"] == {**_VIDE, "sub:opus": "deepseek/deepseek-v4-pro"}
    assert r.json()["fallback_models_set_by"] == org["admin"]
    assert r.json()["fallback_models_set_at"]
    assert client.get(org["choix"], headers=_h(org["membre"])).json() == r.json()
    ligne = P.get_mode(org["id"], _F)
    assert (ligne["repli_quand"], bool(ligne["repli_cle_plateforme"])) == (
        "plafond_ou_deconnexion", False), "un geste par réglage"

    autre = {"sub:sonnet": "deepseek/deepseek-v4-pro"}
    r = client.put(org["choix"], json={"models": autre}, headers=_h(org["admin"]))
    assert r.json()["fallback_models"] == {**_VIDE, **autre}, "remplacée, pas fusionnée"
    r = client.put(org["choix"], json={"models": {}}, headers=_h(org["admin"]))
    assert r.status_code == 200 and r.json()["fallback_models"] == _VIDE


def test_un_modele_eteint_ou_une_region_ecartee_ne_refuse_pas_l_ecriture(monter, org):
    from oto_mcp.db import modeles_eteints, regions_de_modeles
    modeles_eteints.poser(org["id"], "deepseek/deepseek-v4-pro", allume=False)
    regions_de_modeles.poser_chine_permise(org["id"], False)
    r = monter("1").put(org["choix"], json={"models": _CHOIX},
                        headers=_h(org["admin"]))
    assert r.status_code == 200, r.text


def test_allume_un_MEMBRE_ne_le_regle_pas(monter, org):
    from oto_mcp.db import org_subscription_pool as P
    r = monter("1").put(org["choix"], json={"models": _CHOIX},
                        headers=_h(org["membre"]))
    assert r.status_code == 403, r.text
    assert P.get_mode(org["id"], _F) is None


def test_les_modeles_que_l_org_ne_peut_pas_faire_tourner_sont_dits(monter, org):
    """Éteint ou d'une région écartée : la cible reste permise à l'écriture, et l'écran
    sait que ses travaux attendraient. La région d'abord, comme au refus."""
    from oto_mcp.db import modeles_eteints, regions_de_modeles
    client = monter("1")
    pro, sonnet = "deepseek/deepseek-v4-pro", runner_models.repli_api("sub:sonnet")
    modeles_eteints.poser(org["id"], pro, allume=False)
    modeles_eteints.poser(org["id"], sonnet, allume=False)
    lu = client.get(org["choix"], headers=_h(org["membre"])).json()
    assert lu["unavailable_models"] == {pro: "disabled", sonnet: "disabled"}
    regions_de_modeles.poser_chine_permise(org["id"], False)
    r = client.put(org["choix"], json={"models": {}}, headers=_h(org["admin"])).json()
    assert r["unavailable_models"] == {
        **dict.fromkeys(runner_models.MODELES_EN_CHINE, "region_blocked"),
        sonnet: "disabled"}
    assert r["allowed_models"] == lu["allowed_models"]


@pytest.mark.parametrize("models", [
    {"sub:opus": _CLAUDE}, {"sub:opus": "deepseek/inconnu"}, {"sub:opus": ""},
    {"sub:inconnu": "deepseek/deepseek-v4-pro"}, {"sub:inconnu": None},
    {_CLAUDE: "deepseek/deepseek-v4-pro"},
    {"sub:opus": "deepseek/deepseek-v4-pro", "sub:haiku": "openrouter"}])
def test_un_modele_hors_contrat_est_refuse_par_son_code(monter, org, models):
    from oto_mcp.db import org_subscription_pool as P
    r = monter("1").put(org["choix"], json={"models": models}, headers=_h(org["admin"]))
    assert r.status_code == 400 and r.json()["error"] == "invalid_fallback_model", r.text
    assert P.get_mode(org["id"], _F) is None, "rien d'écrit, même en partie"


@pytest.mark.parametrize("corps", [{}, {"models": None}, {"models": ["sub:opus"]},
                                   {"models": {"sub:opus": 1}}])
def test_un_corps_mal_forme_est_refuse(monter, org, corps):
    from oto_mcp.db import org_subscription_pool as P
    r = monter("1").put(org["choix"], json=corps, headers=_h(org["admin"]))
    assert r.status_code in (400, 422), r.text
    assert P.get_mode(org["id"], _F) is None


def test_allume_famille_inconnue_400(monter, org):
    r = monter("1").put(
        f"/api/orgs/{org['id']}/model-subscriptions/anthropic/fallback-models",
        json={"models": _CHOIX}, headers=_h(org["admin"]))
    assert r.status_code == 400 and r.json()["error"] == "unknown_family"
