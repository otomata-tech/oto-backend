"""Un COMPTE d'abonnement désigné par son identifiant, SUR LA ROUTE (18/12/2026).

Le contrat que l'écran « Modèles » suit, avec UN compte par personne et par famille (la clé
`(sub, famille)` n'en admet pas d'autre avant le lot B, la bascule de clé) :

1. `GET /api/me/model-subscriptions` rend un élément par COMPTE, avec `id` et `label` ;
2. `POST …/{family}/login` rend le `subscription_id` connecté ; avec, reconnecte CE compte,
   dans son bac à sable ; `PUT …/login/code` connecte le compte nommé ;
3. `PATCH|DELETE …/{family}/{subscription_id}` agissent sur ce compte, `label` compris ;
4. un identifiant qui n'est pas à moi est un 404 nommé.
"""
from __future__ import annotations

import pytest
from starlette.applications import Starlette
from starlette.testclient import TestClient

ROUTE = "/api/me/model-subscriptions"
_F = "claude_subscription"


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
    assert US.get_subscription(moi, _F, cid) is None
