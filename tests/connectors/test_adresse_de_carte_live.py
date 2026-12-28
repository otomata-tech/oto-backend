"""Les identifiants d'une adresse de carte, sur une vraie base et par la face REST servie :
une adresse DÉJÀ en base n'est rendue par aucune lecture, à aucun lecteur, sans migration ;
une pose ne les écrit qu'au coffre et dans la connexion de l'application."""
from __future__ import annotations

import base64
import re

import pytest

ADMIN, MEMBRE, DEHORS, OPERATEUR = "usr_adr_admin", "usr_adr_membre", "usr_adr_dehors", \
    "usr_adr_operateur"
MOT = "mot-de-test"
CARTE = f"https://compte:{MOT}@carte.example.test/v1"
LUE = "https://***@carte.example.test/v1"
JETONS = f"https://compte:{MOT}@jetons.example.test/token"


@pytest.fixture(scope="module")
def monde(live):
    from oto_mcp import credentials_store as cs, db, group_store, org_store
    from oto_mcp.connectors import activation
    from oto_mcp.db import api_apps
    with pytest.MonkeyPatch.context() as env:
        env.setenv("OTO_MCP_MASTER_KEY", base64.b64encode(b"\x5a" * 32).decode())
        for sub in (ADMIN, MEMBRE, DEHORS, OPERATEUR):
            db.upsert_user(sub, email=f"{sub}@t.invalid", name=sub)
        db.set_user_role(OPERATEUR, "super_admin")
        org = org_store.create_org("Org adresses", created_by=ADMIN)
        autre = org_store.create_org("Org voisine", created_by=DEHORS)
        org_store.add_org_member(org, ADMIN, "org_admin")
        org_store.add_org_member(org, MEMBRE)
        org_store.add_org_member(autre, DEHORS, "org_admin")
        equipe = group_store.create_group(org, "Equipe", created_by=ADMIN)
        group_store.add_group_member(equipe, MEMBRE, "group_admin")
        group_store.set_active_group(MEMBRE, equipe)
        for c in ("api", "n8n"):
            activation.set_activation(c, True, org_id=None, set_by=ADMIN)
        # Posé comme avant : directement au coffre, l'adresse entière.
        api = {"base_url": CARTE, "auth_mode": "none"}
        for ligne in (("org", str(org)), ("group", str(equipe)),
                      (cs.MEMBER, cs.member_id(org, MEMBRE))):
            cs.set_credential(*ligne, "n8n", cs.pack_secret(
                "n8n", {"api_key": "K", "base_url": CARTE}), set_by=ADMIN)
            cs.set_credential(*ligne, "api", cs.pack_secret("api", api), set_by=ADMIN,
                              account="carte")
        cs.set_credential("org", str(org), "pont", "k", set_by=ADMIN, meta={"base_url": CARTE})
        app = api_apps.creer(org, "paie", {
            "base_url": "https://carte.example.test", "auth_mode": "oauth2",
            "token_url": JETONS}, {}, ADMIN)
        yield {"org": org, "autre": autre, "equipe": equipe, "app": app}


@pytest.fixture(scope="module")
def rest(monde):
    from starlette.applications import Starlette
    from starlette.testclient import TestClient

    from oto_mcp.api import routes

    class Verifieur:
        async def verify_token(self, jeton):
            return type("C", (), {"claims": {"sub": jeton, "email": f"{jeton}@t.invalid",
                                             "name": jeton}})()
    app = Starlette(routes=routes.make_routes(Verifieur(), mcp_instance=None))
    return TestClient(routes.RestCallLogger(app), raise_server_exceptions=False)


def _tete(sub, org):
    return {"Authorization": f"Bearer {sub}", "X-Oto-Org": str(org)}


def _lectures(monde):
    """`(chemin, paramètres)` de chaque route GET des capacités, sur ce qui existe ici."""
    from oto_mcp.capabilities.registry import CAPABILITIES
    vues = set()
    for c in CAPABILITIES:
        for b in c.rest if isinstance(c.rest, (list, tuple)) else [c.rest]:
            if b is None or b.verb != "GET":
                continue
            acceptes = c.Input.model_fields
            for connecteur, compte in (("api", "carte"), ("api", "paie"), ("n8n", "")):
                valeurs = {"id": monde["equipe" if "/groups/" in b.path else "org"],
                           "provider": connecteur, "connector": connecteur,
                           "name": connecteur, "account": compte, "slug": "otomata",
                           "sub": MEMBRE}
                chemin = re.sub(r"\{(\w+)(:\w+)?\}",
                                lambda m: str(valeurs.get(m[1], "1")), b.path)
                for scope in ("member", "org"):
                    params = {k: v for k, v in (("account", compte), ("scope", scope))
                              if k in acceptes and "{" + k + "}" not in b.path}
                    if (chemin, str(params)) not in vues:
                        vues.add((chemin, str(params)))
                        yield chemin, params


def test_une_adresse_deja_en_base_n_est_rendue_a_personne(rest, monde, dns_simule):
    for scope in ("member", "group", "org"):
        r = rest.get("/api/settings/api-keys/n8n", params={"scope": scope},
                     headers=_tete(MEMBRE if scope != "org" else ADMIN, monde["org"]))
        assert (r.status_code, r.json().get("base_url")) == (200, LUE), r.text
    app = f"/api/orgs/{monde['org']}/connectors/api/apps/paie"
    r = rest.get(app, headers=_tete(MEMBRE, monde["org"]))
    assert r.json()["connection"]["token_url"] == "https://***@jetons.example.test/token"
    assert rest.get(app, headers=_tete(DEHORS, monde["autre"])).status_code == 403


def test_aucune_liste_du_coffre_ne_les_rend(monde):
    from oto_mcp import credentials_store as cs
    org = str(monde["org"])
    lues = (cs.list_accounts("org", org, "pont"), cs.credential_status("org", org, "pont"),
            cs.list_credentials("org", org), cs.list_credentials_many("org", [org]))
    for lue in lues:
        assert LUE in str(lue) and MOT not in str(lue)


@pytest.mark.parametrize("sub", [ADMIN, MEMBRE, DEHORS, OPERATEUR])
def test_aucune_route_de_lecture_ne_les_rend(rest, monde, dns_simule, sub):
    org = monde["autre" if sub == DEHORS else "org"]
    servies, vues = 0, set()
    for chemin, params in _lectures(monde):
        r = rest.get(chemin, params=params, headers=_tete(sub, org))
        assert MOT not in r.text, (sub, chemin)
        servies += r.status_code == 200
        if "carte.example.test" in r.text or "jetons.example.test" in r.text:
            vues.add(chemin)
    assert servies > 20                       # la passe a bien lu quelque chose
    assert bool(vues) == (sub != DEHORS), vues


def _tables_qui_les_portent():
    from oto_mcp.db._conn import _connect
    with _connect() as c:
        tables = [r["t"] for r in c.execute(
            "SELECT quote_ident(tablename) AS t FROM pg_tables WHERE schemaname = "
            "current_schema()").fetchall()]
        return {t for t in tables if c.execute(
            f"SELECT 1 FROM {t} x WHERE x::text LIKE %s LIMIT 1", (f"%{MOT}%",)).fetchone()}


def test_une_pose_repond_sans_eux_et_ne_laisse_aucune_trace(rest, monde, dns_simule):
    dns_simule.update({"carte.example.test": {"93.184.216.34"},
                       "jetons.example.test": {"93.184.216.35"}})
    org, admin = monde["org"], _tete(ADMIN, monde["org"])
    basic = {"base_url": CARTE, "auth_mode": "basic", "username": "a", "password": "b"}
    reponses = [
        rest.put(f"/api/orgs/{org}/secrets/api", headers=admin,
                 json={"account": "neuve", "fields": basic}),
        rest.put(f"/api/groups/{monde['equipe']}/secrets/api",
                 headers=_tete(MEMBRE, org), json={"account": "neuve", "fields": basic}),
        rest.post("/api/settings/api-keys/api", headers=_tete(MEMBRE, org),
                  json={"account": "neuve", **basic}),
        rest.patch(f"/api/orgs/{org}/connectors/api/apps/paie", headers=admin,
                   json={"connection": {"token_url": JETONS + "2"}})]
    for r in reponses:
        assert r.status_code == 200 and MOT not in r.text, r.text
    assert all("basic" in r.json()["notice"] for r in reponses[:3])
    r = rest.patch(f"/api/orgs/{org}/connectors/api/apps/paie", headers=admin, json={
        "connection": {"token_url": "http://***@jetons.example.test/token"}})
    assert r.status_code == 400 and MOT not in r.text
    # Le chiffré du coffre ne se lit pas ; reste la connexion de l'application, et la
    # ligne `pont` semée en clair plus haut. Ni journal, ni historique.
    assert _tables_qui_les_portent() == {"api_apps", "connector_credentials"}


def test_un_jeton_d_api_n_en_pose_pas(rest, monde, dns_simule):
    from oto_mcp import db
    jeton = db.create_api_token(ADMIN, "banc")
    jeton = jeton if isinstance(jeton, str) else jeton["token"]
    r = rest.put(f"/api/orgs/{monde['org']}/secrets/n8n", headers=_tete(jeton, monde["org"]),
                 json={"fields": {"api_key": "K", "base_url": CARTE + "/neuf"}})
    assert (r.status_code, r.json()["error"]) == (400, "invalid_field_value"), r.text
    assert MOT not in r.text
