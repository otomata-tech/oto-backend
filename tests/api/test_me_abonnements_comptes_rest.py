"""PLUSIEURS COMPTES d'abonnement par famille, SUR LA ROUTE (18/12/2026).

Le contrat que l'écran « Modèles » suit :

1. `GET /api/me/model-subscriptions` rend un élément par COMPTE, avec `id` et `label` —
   plusieurs peuvent partager `family` ;
2. `POST …/{family}/login` sans `subscription_id` ouvre un compte NEUF (dans son propre
   bac à sable) et rend son `subscription_id` ; avec, reconnecte CE compte, dans le
   sien ; `PUT …/login/code` connecte le compte nommé ;
3. `PATCH|DELETE …/{family}/{subscription_id}` agissent sur un compte, `label` compris ;
   les routes sans identifiant restent l'alias du PLUS ANCIEN ;
4. un identifiant qui n'est pas à moi est un 404 nommé ;
5. au nombre que l'instance permet (`OTO_ABONNEMENT_COMPTES_PAR_PERSONNE`, dix ici), un
   refus qui dit quoi faire.
"""
from __future__ import annotations

import pytest
from starlette.applications import Starlette
from starlette.testclient import TestClient

ROUTE = "/api/me/model-subscriptions"
_F = "claude_subscription"
_VAR = "OTO_ABONNEMENT_COMPTES_PAR_PERSONNE"


class _Claims:
    def __init__(self, sub: str):
        self.claims = {"sub": sub, "email": f"{sub}@abo.invalid", "name": sub}


class _Verifier:
    async def verify_token(self, token: str):
        return _Claims(token)


def _h(sub: str) -> dict:
    return {"Authorization": f"Bearer {sub}"}


@pytest.fixture(scope="module")
def client(live):
    from oto_mcp.api import routes as api_routes
    return TestClient(Starlette(routes=api_routes.make_routes(_Verifier(),
                                                              mcp_instance=None)))


@pytest.fixture(autouse=True)
def _dix_comptes_permis(monkeypatch):
    monkeypatch.setenv(_VAR, "10")


@pytest.fixture
def ferme(monkeypatch):
    from oto_mcp import ferme as F
    from oto_mcp.capabilities import _abonnement
    appels: list = []
    etat = {"loggedIn": True, "subscriptionType": "max", "authMethod": "claude.ai",
            "email": "secret@fournisseur.invalid"}
    monkeypatch.setattr(F, "configuree", lambda: True)
    monkeypatch.setattr(F, "creer", lambda sandbox: appels.append(("creer", sandbox)))
    monkeypatch.setattr(F, "demarrer_connexion",
                        lambda sandbox, email=None: appels.append(("login", sandbox)) or
                        "https://claude.com/cai/oauth/authorize?x=1")
    monkeypatch.setattr(F, "transmettre_code",
                        lambda sandbox, code: appels.append(("code", sandbox, code)) or etat)
    monkeypatch.setattr(F, "detruire", lambda sandbox: appels.append(("detruire", sandbox)))
    monkeypatch.setattr(_abonnement.access, "has_option", lambda sub, option, **k: True)
    return {"appels": appels, "etat": etat}


def _personne(sub):
    from oto_mcp import db
    db.upsert_user(sub, email=f"{sub}@abo.invalid", name=sub)
    return sub


def _connecter(client, sub, **corps):
    r = client.post(f"{ROUTE}/{_F}/login", json=corps, headers=_h(sub))
    assert r.status_code == 200, r.text
    cid = r.json()["subscription_id"]
    r = client.put(f"{ROUTE}/{_F}/login/code", json={"code": "c", "subscription_id": cid},
                   headers=_h(sub))
    assert r.status_code == 200, r.text
    return r.json()


def test_deux_connexions_font_DEUX_comptes_dans_deux_bacs(client, ferme):
    from oto_mcp import ferme as F
    moi = _personne("cpt-deux")
    un = _connecter(client, moi, email="perso@exemple.invalid")
    deux = _connecter(client, moi)
    assert un["id"] != deux["id"]
    assert un["label"] is None and deux["label"] is None, \
        "ni l'adresse tapée ni rien de lu chez le fournisseur ne nomme un compte"
    liste = client.get(ROUTE, headers=_h(moi)).json()["subscriptions"]
    assert [(s["id"], s["family"], s["statut"]) for s in liste] == [
        (un["id"], _F, "connected"), (deux["id"], _F, "connected")]
    bacs = {a[1] for a in ferme["appels"] if a[0] == "creer"}
    assert bacs == {F.sandbox_de(moi, un["id"]), F.sandbox_de(moi, deux["id"])}
    assert all(len(b) <= 24 for b in bacs), "`sandbox-<nom>` tient dans 32 caractères"
    assert "secret@" not in client.get(ROUTE, headers=_h(moi)).text


def test_reconnecter_par_identifiant_reprend_CE_compte_dans_SON_bac(client, ferme):
    from oto_mcp.db import user_subscriptions as US
    moi = _personne("cpt-rec")
    un = _connecter(client, moi)
    _connecter(client, moi)
    US.marquer_statut(moi, _F, US.A_RECONNECTER, compte_id=un["id"])
    ferme["appels"].clear()
    r = client.post(f"{ROUTE}/{_F}/login", json={"subscription_id": un["id"]},
                    headers=_h(moi))
    assert r.status_code == 200 and r.json()["subscription_id"] == un["id"]
    r = client.put(f"{ROUTE}/{_F}/login/code",
                   json={"code": "c", "subscription_id": un["id"]}, headers=_h(moi))
    assert r.status_code == 200 and r.json()["statut"] == "connected"
    bac = US.get_subscription(moi, _F, un["id"])["sandbox_id"]
    assert {a[1] for a in ferme["appels"]} == {bac}, "le bac du compte, rien d'autre"
    assert len(client.get(ROUTE, headers=_h(moi)).json()["subscriptions"]) == 2, \
        "reconnecter n'ouvre pas de compte"


def test_le_code_sans_identifiant_va_au_compte_EN_ATTENTE(client, ferme):
    """L'écran d'avant : `POST …/login` puis `PUT …/login/code`, sans identifiant."""
    from oto_mcp import ferme as F
    moi = _personne("cpt-legacy")
    _connecter(client, moi)
    r = client.post(f"{ROUTE}/{_F}/login", json={}, headers=_h(moi))
    nouveau = r.json()["subscription_id"]
    r = client.put(f"{ROUTE}/{_F}/login/code", json={"code": "c"}, headers=_h(moi))
    assert r.status_code == 200 and r.json()["id"] == nouveau
    assert ferme["appels"][-1] == ("code", F.sandbox_de(moi, nouveau), "c")


def test_patch_et_delete_par_compte_et_l_ALIAS_sur_le_plus_ancien(client, ferme):
    from oto_mcp.db import user_subscriptions as US
    moi = _personne("cpt-patch")
    un, deux = _connecter(client, moi), _connecter(client, moi)
    r = client.patch(f"{ROUTE}/{_F}/{deux['id']}", json={"limit_pct": 40, "label": "pro"},
                     headers=_h(moi))
    assert r.status_code == 200, r.text
    assert (r.json()["id"], r.json()["limit_pct"], r.json()["label"]) == (deux["id"], 40, "pro")
    assert US.get_subscription(moi, _F, un["id"])["limite_pct"] is None, "l'autre intact"

    # L'alias sans identifiant vise le PLUS ANCIEN.
    r = client.patch(f"{ROUTE}/{_F}", json={"limit_pct": 70}, headers=_h(moi))
    assert r.status_code == 200 and r.json()["id"] == un["id"]
    r = client.delete(f"{ROUTE}/{_F}", headers=_h(moi))
    assert r.json() == {"ok": True, "family": _F, "subscription_id": un["id"],
                        "sandbox_destroyed": False}
    assert US.get_subscription(moi, _F, deux["id"])["statut"] == US.CONNECTE

    r = client.delete(f"{ROUTE}/{_F}/{deux['id']}?destroy=true", headers=_h(moi))
    assert r.status_code == 200 and r.json()["sandbox_destroyed"] is True
    assert US.get_subscription(moi, _F, deux["id"]) is None
    assert [s["id"] for s in client.get(ROUTE, headers=_h(moi)).json()["subscriptions"]] \
        == [un["id"]]


def test_le_compte_d_un_autre_est_un_404_nomme(client, ferme):
    moi, autre = _personne("cpt-moi"), _personne("cpt-autre")
    sien = _connecter(client, autre)
    for r in (client.patch(f"{ROUTE}/{_F}/{sien['id']}", json={"label": "x"},
                           headers=_h(moi)),
              client.delete(f"{ROUTE}/{_F}/{sien['id']}", headers=_h(moi)),
              client.post(f"{ROUTE}/{_F}/login", json={"subscription_id": sien["id"]},
                          headers=_h(moi))):
        assert r.status_code == 404 and r.json()["error"] == "subscription_not_found"


def test_un_compte_jamais_connecte_se_retire_sans_pause(client, ferme):
    from oto_mcp.db import user_subscriptions as US
    moi = _personne("cpt-attente")
    cid = client.post(f"{ROUTE}/{_F}/login", json={}, headers=_h(moi)).json()["subscription_id"]
    r = client.delete(f"{ROUTE}/{_F}/{cid}", headers=_h(moi))
    assert r.status_code == 200, r.text
    assert ferme["appels"][-1][0] == "detruire" and r.json()["sandbox_destroyed"] is True
    assert US.get_subscription(moi, _F, cid) is None


def test_au_dela_de_dix_comptes_409(client, ferme):
    from oto_mcp.db import user_subscriptions as US
    moi = _personne("cpt-dix")
    for _ in range(US.COMPTES_MAX):
        _connecter(client, moi)
    r = client.post(f"{ROUTE}/{_F}/login", json={}, headers=_h(moi))
    assert r.status_code == 409 and r.json()["error"] == "too_many_subscriptions"


def test_reconnecter_par_identifiant_garde_SON_bac(client, ferme):
    from oto_mcp import ferme as F
    from oto_mcp.db import user_subscriptions as US
    moi = _personne("cpt-un-rec")
    un = _connecter(client, moi, email="perso@exemple.invalid")
    assert un["label"] is None, "l'adresse tapée ne nomme pas le compte"
    US.marquer_statut(moi, _F, US.A_RECONNECTER, compte_id=un["id"])
    ferme["appels"].clear()
    r = client.post(f"{ROUTE}/{_F}/login", json={"subscription_id": un["id"]},
                    headers=_h(moi))
    assert r.status_code == 200 and r.json()["subscription_id"] == un["id"]
    r = client.put(f"{ROUTE}/{_F}/login/code",
                   json={"code": "c", "subscription_id": un["id"]}, headers=_h(moi))
    assert r.status_code == 200 and r.json()["statut"] == "connected"
    assert {a[1] for a in ferme["appels"]} == {F.sandbox_de(moi, un["id"])}
    assert "secret@" not in client.get(ROUTE, headers=_h(moi)).text


def test_patch_et_delete_du_compte_nomme(client, ferme):
    from oto_mcp.db import user_subscriptions as US
    moi = _personne("cpt-un-patch")
    un = _connecter(client, moi)
    r = client.patch(f"{ROUTE}/{_F}/{un['id']}", json={"limit_pct": 40, "label": "pro"},
                     headers=_h(moi))
    assert r.status_code == 200, r.text
    assert (r.json()["id"], r.json()["limit_pct"], r.json()["label"]) == (un["id"], 40, "pro")
    r = client.delete(f"{ROUTE}/{_F}/{un['id']}?destroy=true", headers=_h(moi))
    assert r.status_code == 200 and r.json()["sandbox_destroyed"] is True
    assert US.get_subscription(moi, _F, un["id"]) is None


def test_le_nom_d_un_compte_est_borne_et_sans_bords(client, ferme):
    moi = _personne("cpt-nom")
    un = _connecter(client, moi)
    chemin = f"{ROUTE}/{_F}/{un['id']}"
    poser = lambda v: client.patch(chemin, json={"label": v}, headers=_h(moi))
    r = poser(f"  {'x' * 80}  ")
    assert r.status_code == 200 and r.json()["label"] == "x" * 80
    assert poser("x" * 81).status_code in (400, 422)
    for vide in ("   ", None):
        poser("pro")
        r = poser(vide)
        assert r.status_code == 200 and r.json()["label"] is None


@pytest.mark.parametrize("par_id", [True, False])
def test_un_nom_deja_pris_est_un_409_et_ne_pose_RIEN(client, ferme, par_id):
    from oto_mcp.db import user_subscriptions as US
    moi = _personne(f"cpt-pris-{par_id}")
    un = _connecter(client, moi)
    # Un second compte à elle, d'une autre famille : le nom est unique toutes familles
    # confondues.
    US.upsert_sandbox(moi, "autre_subscription", "sb-autre")
    US.poser_label(moi, "autre_subscription", "Pro")
    chemin = f"{ROUTE}/{_F}/{un['id']}" if par_id else f"{ROUTE}/{_F}"
    r = client.patch(chemin, json={"label": "pRO", "limit_pct": 40}, headers=_h(moi))
    assert (r.status_code, r.json()["error"]) == (409, "label_taken")
    ligne = US.get_subscription(moi, _F, un["id"])
    assert (ligne["label"], ligne["limite_pct"]) == (None, None)


@pytest.mark.parametrize("permis", ["1", "2"])
def test_au_nombre_permis_un_compte_se_RECONNECTE_et_aucun_ne_s_ajoute(
        client, ferme, monkeypatch, permis):
    """Trois connexions d'avant la baisse du réglage, dont une jamais finie."""
    from oto_mcp.db import user_subscriptions as US
    moi = _personne(f"cpt-permis-{permis}")
    un, deux = _connecter(client, moi), _connecter(client, moi)
    en_cours = client.post(f"{ROUTE}/{_F}/login", json={},
                           headers=_h(moi)).json()["subscription_id"]
    monkeypatch.setenv(_VAR, permis)
    login = lambda **c: client.post(f"{ROUTE}/{_F}/login", json=c, headers=_h(moi))

    r = login()
    if permis == "1":
        assert (r.status_code, r.json()["subscription_id"]) == (200, un["id"])
        r = client.put(f"{ROUTE}/{_F}/login/code", json={"code": "c"}, headers=_h(moi))
        assert (r.status_code, r.json()["id"]) == (200, un["id"]), \
            "le code va au compte reconnecté, pas à la connexion en cours"
    else:
        assert (r.status_code, r.json()["error"]) == (409, "too_many_subscriptions")
        assert "subscription_id" in r.text and "destroy=true" in r.text, "quoi faire"
    assert login(subscription_id=deux["id"]).status_code == 200, "reconnecter reste ouvert"

    r = login(subscription_id=en_cours)
    assert (r.status_code, r.json()["error"]) == (409, "too_many_subscriptions")
    ferme["appels"].clear()
    r = client.put(f"{ROUTE}/{_F}/login/code",
                   json={"code": "c", "subscription_id": en_cours}, headers=_h(moi))
    assert (r.status_code, r.json()["error"]) == (409, "login_failed")
    assert ferme["appels"] == [], "refusé avant la ferme"
    assert [s["id"] for s in client.get(ROUTE, headers=_h(moi)).json()["subscriptions"]] \
        == [un["id"], deux["id"]]
    assert US.get_subscription(moi, _F, en_cours)["sandbox_id"] is None
