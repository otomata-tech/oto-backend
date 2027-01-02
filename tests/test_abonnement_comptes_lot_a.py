"""Entre le tag et le lot B : la base porte `id`, la clé `(sub, famille)` tient encore.

La production vit dans cet état tant que la bascule de clé n'est pas jouée. Le code sait
servir plusieurs comptes ; la base n'en admet qu'un par personne et par famille. Ce que ces
bancs tiennent :

1. « ajouter un compte » (`POST …/login` sans identifiant) quand un compte existe le
   RECONNECTE, dans son bac à sable — jamais une erreur, jamais une seconde ligne ;
2. la fusion de deux comptes utilisateur qui ont chacun un abonnement de la même famille
   aboutit : celui du survivant reste, et les prêts et ouvertures repris le désignent ;
3. un prêt ou une ouverture restés sans compte prennent celui qu'on ouvre ou prête.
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
def appels(monkeypatch):
    from oto_mcp import ferme as F
    from oto_mcp.capabilities import _abonnement
    vus: list = []
    monkeypatch.setattr(F, "configuree", lambda: True)
    monkeypatch.setattr(F, "creer", lambda sandbox: vus.append(("creer", sandbox)))
    monkeypatch.setattr(F, "demarrer_connexion",
                        lambda sandbox, email=None: vus.append(("login", sandbox)) or
                        "https://claude.com/cai/oauth/authorize?x=1")
    monkeypatch.setattr(F, "transmettre_code",
                        lambda sandbox, code: vus.append(("code", sandbox)) or
                        {"loggedIn": True, "subscriptionType": "max",
                         "authMethod": "claude.ai"})
    monkeypatch.setattr(_abonnement.access, "has_option", lambda sub, option, **k: True)
    return vus


def _personne(sub):
    from oto_mcp import db
    db.upsert_user(sub, email=f"{sub}@abo.invalid", name=sub)
    return sub


def _org(nom, *membres):
    from oto_mcp import org_store
    oid = org_store.create_org(f"Org {nom}", created_by=membres[0])
    for m in membres:
        org_store.add_org_member(oid, m, "org_member")
    return oid


def _abonne(sub):
    from oto_mcp.db import user_subscriptions as US
    US.upsert_sandbox(sub, _F, f"sb-{sub}")
    return US.marquer_statut(sub, _F, US.CONNECTE, ok=True)["id"]


@pytest.mark.parametrize("statut", ["connected", "needs_login", "disconnected"])
def test_ajouter_un_compte_RECONNECTE_celui_qui_existe(client, appels, statut):
    from oto_mcp.db import user_subscriptions as US
    moi = _personne(f"lota-{statut}")
    # Un compte d'AVANT : son bac à sable ne dérive pas de son identifiant, il le garde.
    cid = _abonne(moi)
    US.marquer_statut(moi, _F, statut)
    with pytest.raises(US.UnSeulCompte):
        US.ouvrir_compte(moi, _F)

    r = client.post(f"{ROUTE}/{_F}/login", json={}, headers=_h(moi))
    assert r.status_code == 200, r.text
    assert r.json()["subscription_id"] == cid
    r = client.put(f"{ROUTE}/{_F}/login/code", json={"code": "c"}, headers=_h(moi))
    assert r.status_code == 200, r.text
    assert (r.json()["id"], r.json()["statut"]) == (cid, "connected")
    assert appels == [(g, f"sb-{moi}") for g in ("creer", "login", "code")]
    liste = client.get(ROUTE, headers=_h(moi)).json()["subscriptions"]
    assert [s["id"] for s in liste] == [cid], "aucune seconde ligne"


def test_fusionner_deux_ABONNES_garde_le_survivant_et_ses_prets_le_designent(live):
    from oto_mcp import db
    from oto_mcp.db import org_subscription_pool as P
    from oto_mcp.db import user_subscriptions as US
    ancien, reste = _personne("fus-ancien"), _personne("fus-reste")
    commune, sienne = _org("commune", ancien, reste), _org("sienne", ancien)
    _abonne(ancien)
    cid = _abonne(reste)
    P.poser_prets(ancien, _F, [commune, sienne])
    US.poser_orgs_servies(ancien, _F, [commune, sienne])
    P.poser_prets(reste, _F, [commune])
    US.poser_orgs_servies(reste, _F, [commune])

    assert db.migrate_sub(ancien, reste, operator_source="test") is True
    assert [c["id"] for c in US.comptes(reste, _F)] == [cid]
    assert US.comptes(ancien, _F) == []
    assert P.orgs_pretees(reste, _F) == sorted([commune, sienne])
    assert US.orgs_servies(reste, _F) == sorted([commune, sienne])
    assert [p["subscription_id"] for p in P.preteurs(sienne, _F)] == [cid], \
        "le prêt repris sert encore : il désigne le compte qui reste"


def test_fusionner_un_seul_ABONNE_garde_son_compte(live):
    from oto_mcp import db
    from oto_mcp.db import user_subscriptions as US
    ancien, reste = _personne("fus1-ancien"), _personne("fus1-reste")
    oid = _org("fus1", ancien)
    cid = _abonne(ancien)
    US.poser_orgs_servies(ancien, _F, [oid])
    assert db.migrate_sub(ancien, reste, operator_source="test") is True
    ligne = US.get_subscription(reste, _F)
    assert (ligne["id"], ligne["sandbox_id"]) == (cid, "sb-fus1-ancien")
    assert US.orgs_servies(reste, _F) == [oid]


def test_un_pret_ou_une_ouverture_SANS_compte_prend_celui_qu_on_pose(live):
    from oto_mcp.db import org_subscription_pool as P
    from oto_mcp.db import user_subscriptions as US
    from oto_mcp.db._conn import _connect
    moi = _personne("sans-compte")
    oid = _org("sans-compte", moi)
    with _connect() as conn:
        for t in ("user_model_subscription_loans", "user_model_subscription_orgs"):
            conn.execute(f"INSERT INTO {t} (sub, famille, org_id) VALUES (%s, %s, %s)",
                         (moi, _F, oid))
    _abonne(moi)
    assert P.orgs_pretees(moi, _F) == [] and US.orgs_servies(moi, _F) == []
    P.poser_prets(moi, _F, [oid])
    US.poser_orgs_servies(moi, _F, [oid])
    assert P.orgs_pretees(moi, _F) == [oid] and US.orgs_servies(moi, _F) == [oid]


@pytest.mark.parametrize("avec_prets", [True, False])
def test_fusionner_garde_le_compte_CONNECTE_pas_une_connexion_abandonnee(live, avec_prets):
    """Le survivant a ouvert une connexion sans la finir : une ligne sans bac à sable. Elle
    ne doit pas faire effacer l'abonnement connecté de l'autre."""
    from oto_mcp import db
    from oto_mcp.db import org_subscription_pool as P
    from oto_mcp.db import user_subscriptions as US
    nom = f"fus-aband-{avec_prets}"
    ancien, reste = _personne(f"{nom}-ancien"), _personne(f"{nom}-reste")
    oid = _org(nom, ancien, reste)
    cid = _abonne(ancien)
    if avec_prets:
        P.poser_prets(ancien, _F, [oid])
        US.poser_orgs_servies(ancien, _F, [oid])
    abandonnee = US.ouvrir_compte(reste, _F)
    assert abandonnee["sandbox_id"] is None

    assert db.migrate_sub(ancien, reste, operator_source="test") is True
    (ligne,) = US.comptes(reste, _F)
    assert (ligne["id"], ligne["sandbox_id"], ligne["statut"]) == (
        cid, f"sb-{ancien}", US.CONNECTE)
    assert P.orgs_pretees(reste, _F) == US.orgs_servies(reste, _F) == (
        [oid] if avec_prets else [])


def test_fusionner_deux_noms_identiques_n_echoue_pas(live):
    """Un nom est unique par personne, toutes familles confondues."""
    from oto_mcp import db
    from oto_mcp.db import user_subscriptions as US
    ancien, reste = _personne("fus-nom-ancien"), _personne("fus-nom-reste")
    _abonne(reste)
    US.poser_label(reste, _F, "PRO")
    US.upsert_sandbox(ancien, "autre_subscription", "sb-autre")
    repris = US.poser_label(ancien, "autre_subscription", "pro")
    assert db.migrate_sub(ancien, reste, operator_source="test") is True
    assert {c["famille"]: c["label"] for c in US.list_subscriptions(reste)} == {
        _F: "PRO", "autre_subscription": f"pro ({repris['id']})"}


def test_un_pret_ou_une_ouverture_sur_un_compte_EFFACE_se_repose(live):
    """Désigné par un identifiant qui n'existe plus (une fusion jouée par une version
    d'avant les comptes), il ne sert rien : le reposer doit le faire servir."""
    from oto_mcp.db import org_subscription_pool as P
    from oto_mcp.db import user_subscriptions as US
    from oto_mcp.db._conn import _connect
    moi = _personne("efface")
    oid = _org("efface", moi)
    cid = _abonne(moi)
    with _connect() as conn:
        for t in ("user_model_subscription_loans", "user_model_subscription_orgs"):
            conn.execute(f"INSERT INTO {t} (sub, famille, org_id, subscription_id) "
                         "VALUES (%s, %s, %s, 999999)", (moi, _F, oid))
    assert P.orgs_pretees(moi, _F) == [] and US.orgs_servies(moi, _F) == []
    P.poser_prets(moi, _F, [oid])
    US.poser_orgs_servies(moi, _F, [oid])
    assert [p["subscription_id"] for p in P.preteurs(oid, _F)] == [cid]
    assert US.orgs_servies(moi, _F) == [oid]


def test_une_connexion_jamais_finie_ne_change_RIEN(client, appels, live):
    """Avant les comptes, elle ne laissait aucune ligne : ni abonnement à l'écran, ni
    plafond à poser, ni état à lire."""
    from oto_mcp.capabilities import _abonnement
    from oto_mcp.db import user_subscriptions as US
    moi = _personne("aband")
    assert client.post(f"{ROUTE}/{_F}/login", json={}, headers=_h(moi)).status_code == 200
    assert client.get(ROUTE, headers=_h(moi)).json() == {"subscriptions": []}
    for r in (client.patch(f"{ROUTE}/{_F}", json={"limit_pct": 40}, headers=_h(moi)),
              client.delete(f"{ROUTE}/{_F}", headers=_h(moi))):
        assert (r.status_code, r.json()["error"]) == (404, "not_connected")
    assert _abonnement.servable(moi, _F) == (False, None, None)
    r = client.put(f"{ROUTE}/{_F}/login/code", json={"code": "c"}, headers=_h(moi))
    assert (r.status_code, r.json()["statut"]) == (200, "connected")
    assert len(US.comptes(moi, _F)) == 1
