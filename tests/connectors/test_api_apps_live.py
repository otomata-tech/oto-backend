"""Les applications de Custom API (`connectors/api_apps.py`, `capabilities/connectors/
api_apps.py`), sur une vraie base et par la face REST servie (`make_routes`).

Le parcours qu'une org demande : DEUX applications sur la même API interne — une pour
ses responsables (clé d'ÉQUIPE, droits étendus côté API), une pour ses commerciaux (clé
PERSONNELLE de chacun) —, créées une fois par un admin, sans clé d'org. Ce qui se vérifie :

- l'application se crée sans clé ; un membre ne la crée pas ;
- une clé d'équipe ou personnelle se pose avec ses SEULS secrets : l'adresse et le mode
  viennent de l'application, un champ de connexion différent est refusé, la clé est liée ;
- à l'appel, chacun est servi par SA clé avec la définition de l'application ; qui n'a
  pas de clé n'est servi par aucune autre ; la liste dit le palier de chacun ;
- une clé posée AVANT l'application, du même nom, n'est pas adoptée en silence — ni à
  sa création, ni quand son porteur la repose (partiellement ou entière) ; la liste dit
  qu'elle sert à la place de l'application (`masked_by`) ;
- seul un admin d'org change les actions, même porteur d'une clé ;
- l'application change d'hôte : ses clés refusent (`api_app_key_stale`) jusqu'à repose,
  leur secret ne part jamais vers le nouvel hôte ; retirée, elles refusent
  (`api_app_removed`) ;
- une carte d'org existante devient une application d'un geste (`adopt_org_key`), et
  l'ancienne route de définition renvoie vers l'application.
"""
from __future__ import annotations

import base64
import io
import os

import pytest

from oto_mcp.capabilities.connectors import api_apps as api_apps_cap

ADMIN, LEAD, VENTE, SANS = "usr_app_admin", "usr_app_lead", "usr_app_vente", "usr_app_sans"
_KEY = base64.b64encode(b"\x5a" * 32).decode()
GQL = {"name": "graphql", "description": "Run a GraphQL query.", "method": "POST",
       "path": "/graphql", "input": {"type": "object", "properties": {
           "query": {"type": "string"}, "variables": {"type": "object"}},
           "required": ["query"]}, "in": {"query": "body", "variables": "body"},
       "class": "read"}
HOTES = {"crm.example.test": {"93.184.216.34"}, "crm2.example.test": {"93.184.216.35"},
         "old.example.test": {"93.184.216.36"}}


@pytest.fixture(scope="module")
def cle_maitre():
    avant = os.environ.get("OTO_MCP_MASTER_KEY")
    os.environ["OTO_MCP_MASTER_KEY"] = _KEY
    yield
    if avant is None:
        os.environ.pop("OTO_MCP_MASTER_KEY", None)
    else:
        os.environ["OTO_MCP_MASTER_KEY"] = avant


@pytest.fixture(scope="module")
def monde(live, cle_maitre):
    from oto_mcp import db, group_store, org_store
    from oto_mcp.connectors import activation
    for sub in (ADMIN, LEAD, VENTE, SANS):
        db.upsert_user(sub, email=f"{sub}@t.invalid", name=sub)
    org = org_store.create_org("Org apps", created_by=ADMIN)
    org_store.add_org_member(org, ADMIN, "org_admin")
    for sub in (LEAD, VENTE, SANS):
        org_store.add_org_member(org, sub)
    squad = group_store.create_group(org, "Squad leads", created_by=ADMIN)
    group_store.add_group_member(squad, LEAD, "group_admin")
    group_store.set_active_group(LEAD, squad)
    activation.set_activation("api", True, org_id=None, set_by=ADMIN)
    return {"org": org, "squad": squad}


@pytest.fixture(autouse=True)
def dns(dns_simule):
    dns_simule.update(HOTES)


class _Claims:
    def __init__(self, sub: str):
        self.claims = {"sub": sub, "email": f"{sub}@t.invalid", "name": sub}


class _Verifier:
    async def verify_token(self, token: str):
        return _Claims(token)


@pytest.fixture(scope="module")
def rest(monde):
    from starlette.applications import Starlette
    from starlette.testclient import TestClient
    from oto_mcp.api import routes as api_routes
    app = Starlette(routes=api_routes.make_routes(_Verifier(), mcp_instance=None))
    return TestClient(api_routes.RestCallLogger(app))


def _h(sub: str, org: int) -> dict:
    return {"Authorization": f"Bearer {sub}", "X-Oto-Org": str(org)}


def _apps(monde) -> str:
    return f"/api/orgs/{monde['org']}/connectors/api/apps"


def _creer(rest, monde, account: str, host: str = "crm.example.test", sub: str = ADMIN,
           **extra):
    body = {"account": account, "label": account.replace("_", " ").title(),
            "connection": {"base_url": f"https://{host}", "auth_mode": "bearer"},
            "operations": [GQL], **extra}
    return rest.post(_apps(monde), json=body, headers=_h(sub, monde["org"]))


def _cle_equipe(rest, monde, account: str, fields: dict, sub: str = LEAD):
    return rest.put(f"/api/groups/{monde['squad']}/secrets/api",
                    json={"account": account, "fields": fields},
                    headers=_h(sub, monde["org"]))


def _cle_perso(rest, monde, sub: str, account: str, fields: dict):
    return rest.post("/api/settings/api-keys/api", json={"account": account, **fields},
                     headers=_h(sub, monde["org"]))


def _cle_org(rest, monde, account: str, fields: dict):
    return rest.put(f"/api/orgs/{monde['org']}/secrets/api",
                    json={"account": account, "fields": fields},
                    headers=_h(ADMIN, monde["org"]))


@pytest.fixture
def comme(monde, monkeypatch):
    """Rejoue une résolution d'outil `api*` sous l'identité de `sub` (son org, son équipe
    active) — les coutures d'un appel MCP, comme le banc bout en bout."""
    from oto_mcp import access, group_store
    from oto_mcp.tools import api_ops

    def _comme(sub: str):
        monkeypatch.setattr(api_ops, "current_user_sub_from_token", lambda: sub)
        monkeypatch.setattr(access, "current_user_sub_or_raise", lambda: sub)
        monkeypatch.setattr(access, "current_org", lambda s: monde["org"])
        monkeypatch.setattr(access, "current_group",
                            lambda s: group_store.get_active_group(s))
        monkeypatch.setattr(access, "project_pinned_instance", lambda p: None)
        return api_ops
    return _comme


def _lien(et: str, eid: str, account: str):
    from oto_mcp.db import api_apps
    return api_apps.lien(et, eid, account)


def test_un_admin_cree_l_application_sans_cle_un_membre_non(rest, monde):
    r = _creer(rest, monde, "crm_admin")
    assert r.status_code == 200, r.text
    a = r.json()
    assert (a["account"], a["actions_count"], a["access"], a["keys"]) == \
        ("crm_admin", 1, None, [])
    assert a["connection"] == {"base_url": "https://crm.example.test", "auth_mode": "bearer"}
    assert _creer(rest, monde, "crm_user").status_code == 200
    assert _creer(rest, monde, "pirate", sub=VENTE).status_code == 403
    assert _creer(rest, monde, "crm_admin").json()["error"] == "api_app_exists"
    r = rest.post(_apps(monde), json={"account": "x", "connection": {
        "base_url": "https://crm.example.test", "auth_mode": "header"}},
        headers=_h(ADMIN, monde["org"]))
    assert (r.status_code, r.json()["error"]) == (400, "invalid_app_connection")


def test_une_cle_se_pose_avec_ses_seuls_secrets_et_se_lie(rest, monde):
    from oto_mcp.db import api_apps
    r = _cle_equipe(rest, monde, "crm_admin", {"token": "T-squad"})
    assert r.status_code == 200, r.text
    app = api_apps.vivante(monde["org"], "crm_admin")
    assert _lien("group", str(monde["squad"]), "crm_admin") == app["id"]
    r = _cle_equipe(rest, monde, "crm_admin",
                    {"token": "T", "base_url": "https://old.example.test"})
    assert (r.status_code, r.json()["error"]) == (400, "api_app_field_fixed")
    r = _cle_perso(rest, monde, VENTE, "crm_user", {"token": "T-vente"})
    assert r.status_code == 200, r.text
    from oto_mcp import credentials_store as cs
    assert _lien(cs.MEMBER, cs.member_id(monde["org"], VENTE), "crm_user") is not None


def test_chacun_est_servi_par_sa_cle_avec_la_definition_de_l_application(rest, monde,
                                                                          comme):
    ops = comme(LEAD)
    rc = ops._resolved("crm_admin")
    assert (rc.entity_type, rc.fields["token"], rc.fields["base_url"]) == \
        ("group", "T-squad", "https://crm.example.test")
    assert [o["name"] for o in ops._definition(rc)["operations"]] == ["graphql"]
    ops = comme(VENTE)
    rc = ops._resolved("crm_user")
    assert (rc.entity_type, rc.fields["token"]) == ("member", "T-vente")
    # Le commercial n'a aucune clé de l'application des responsables : aucune autre ne
    # le sert (ni celle de l'équipe, ni une clé d'org absente).
    with pytest.raises(Exception, match="crm_admin"):
        ops._resolved("crm_admin")
    vues = {a["account"]: a["access"] for a in rest.get(
        _apps(monde), headers=_h(VENTE, monde["org"])).json()["apps"]}
    assert vues == {"crm_admin": None, "crm_user": "member"}
    vues = {a["account"]: a["access"] for a in rest.get(
        _apps(monde), headers=_h(LEAD, monde["org"])).json()["apps"]}
    assert vues == {"crm_admin": "group", "crm_user": None}
    # La page dit au responsable QUELLE équipe le sert : la sienne, pour qu'elle
    # s'affiche posée, même quand la page consulte l'org sans désigner d'équipe.
    a = rest.get(_apps(monde) + "/crm_admin", headers=_h(LEAD, monde["org"])).json()
    assert (a["access"], a["access_team"]) == ("group", monde["squad"])
    a = rest.get(_apps(monde) + "/crm_admin", headers=_h(VENTE, monde["org"])).json()
    assert a["access_team"] is None
    assert "keys" not in a and a["definition"]["operations"][0]["name"] == "graphql"
    a = rest.get(_apps(monde) + "/crm_admin", headers=_h(ADMIN, monde["org"])).json()
    assert [(k["level"], k["owner"]) for k in a["keys"]] == \
        [("group", str(monde["squad"]))]


def test_les_actions_d_une_application_restent_aux_admins_de_l_org(rest, monde, comme):
    from oto_mcp.tools import api_calls
    ops = comme(VENTE)
    rc = ops._resolved("crm_user")
    with pytest.raises(Exception) as e:
        ops._require_admin(VENTE, rc)
    assert "admins" in str(e.value)
    ops = comme(ADMIN)
    out = api_calls._set_app_definition(ADMIN, rc, {"description": "The CRM, sales."})
    assert out["actions"] == ["graphql"]
    a = rest.get(_apps(monde) + "/crm_user", headers=_h(VENTE, monde["org"])).json()
    assert a["description"] == "The CRM, sales."


def test_une_cle_d_avant_du_meme_nom_n_est_pas_adoptee(rest, monde, comme):
    from oto_mcp import credentials_store as cs
    r = _cle_perso(rest, monde, SANS, "crm_tard", {
        "base_url": "https://old.example.test", "auth_mode": "bearer", "token": "T-old"})
    assert r.status_code == 200, r.text
    assert _creer(rest, monde, "crm_tard").status_code == 200
    assert _lien(cs.MEMBER, cs.member_id(monde["org"], SANS), "crm_tard") is None
    rc = comme(SANS)._resolved("crm_tard")
    assert (rc.app, rc.fields["base_url"]) == (None, "https://old.example.test")


def _carte_puis_application(rest, monde, account: str):
    """Une carte personnelle `account` vers l'ancien hôte, PUIS une application du même
    nom vers un autre : le membre ne l'a jamais posée pour l'hôte de l'application."""
    r = _cle_perso(rest, monde, SANS, account, {
        "base_url": "https://old.example.test", "auth_mode": "bearer", "token": "T-old"})
    assert r.status_code == 200, r.text
    assert _creer(rest, monde, account).status_code == 200


def test_la_repose_partielle_d_une_carte_ne_la_lie_pas_a_l_application(rest, monde,
                                                                       comme):
    """Le membre fait tourner son jeton en n'envoyant que lui : sa carte reste sa carte,
    son nouveau secret part vers l'hôte pour lequel il l'a posée — jamais vers celui de
    l'application du même nom."""
    from oto_mcp import credentials_store as cs
    _carte_puis_application(rest, monde, "carte_partielle")
    r = _cle_perso(rest, monde, SANS, "carte_partielle", {"token": "T-new"})
    assert r.status_code == 200, r.text
    assert _lien(cs.MEMBER, cs.member_id(monde["org"], SANS), "carte_partielle") is None
    rc = comme(SANS)._resolved("carte_partielle")
    assert (rc.app, rc.fields["base_url"], rc.fields["token"]) == \
        (None, "https://old.example.test", "T-new")


def test_la_repose_complete_d_une_carte_reste_une_carte(rest, monde, comme):
    """Tous les champs renvoyés (le formulaire de la carte) : la repose est acceptée comme
    celle d'une carte — pas refusée parce que l'adresse diffère de l'application, ce qui
    empêcherait le membre de faire tourner sa clé."""
    from oto_mcp import credentials_store as cs
    _carte_puis_application(rest, monde, "carte_complete")
    r = _cle_perso(rest, monde, SANS, "carte_complete", {
        "base_url": "https://old.example.test", "auth_mode": "bearer", "token": "T-new"})
    assert r.status_code == 200, r.text
    assert _lien(cs.MEMBER, cs.member_id(monde["org"], SANS), "carte_complete") is None
    rc = comme(SANS)._resolved("carte_complete")
    assert (rc.app, rc.fields["base_url"], rc.fields["token"]) == \
        (None, "https://old.example.test", "T-new")


def test_la_liste_dit_qu_une_carte_du_meme_nom_sert_a_la_place(rest, monde):
    """L'org a une clé de l'application ; le membre, une carte du même nom posée avant.
    La cascade le sert par SA carte : la liste ne dit pas `access: org`, elle dit
    `masked_by: member`. Les autres membres sont servis par la clé de l'org."""
    _carte_puis_application(rest, monde, "carte_masque")
    assert _cle_org(rest, monde, "carte_masque", {"token": "T-org"}).status_code == 200
    vues = {a["account"]: a for a in rest.get(
        _apps(monde), headers=_h(SANS, monde["org"])).json()["apps"]}
    assert (vues["carte_masque"]["access"], vues["carte_masque"]["masked_by"]) == \
        (None, "member")
    a = rest.get(_apps(monde) + "/carte_masque", headers=_h(SANS, monde["org"])).json()
    assert (a["access"], a["masked_by"]) == (None, "member")
    vues = {a["account"]: a for a in rest.get(
        _apps(monde), headers=_h(VENTE, monde["org"])).json()["apps"]}
    assert (vues["carte_masque"]["access"], vues["carte_masque"]["masked_by"]) == \
        ("org", None)


def test_une_cle_liee_reste_dans_la_liste_des_comptes_du_tableau_de_bord(rest, monde):
    """Le tableau de bord liste les comptes `api` d'un palier par
    `/api/connectors/api/identities?scope=` : une clé liée à une application y reste,
    comme toute clé du coffre (seules les listes servies aux agents la rangent sous son
    application)."""
    assert _creer(rest, monde, "carte_vue").status_code == 200
    assert _cle_perso(rest, monde, VENTE, "carte_vue", {"token": "T-v"}).status_code == 200
    r = rest.get("/api/connectors/api/identities", headers=_h(VENTE, monde["org"]))
    assert r.status_code == 200, r.text
    assert "carte_vue" in [i["id"] for i in r.json()["identities"]]


def test_l_application_change_d_hote_ses_cles_refusent_jusqu_a_repose(rest, monde,
                                                                     comme):
    r = rest.patch(_apps(monde) + "/crm_admin", json={"connection": {
        "base_url": "https://crm2.example.test"}}, headers=_h(ADMIN, monde["org"]))
    assert (r.status_code, r.json()["stale_keys"]) == (200, 1), r.text
    ops = comme(LEAD)
    with pytest.raises(Exception) as e:
        ops._resolved("crm_admin")
    assert "crm2.example.test" in str(e.value) and "not sent there" in str(e.value)
    assert _cle_equipe(rest, monde, "crm_admin", {"token": "T-squad-2"}).status_code == 200
    rc = ops._resolved("crm_admin")
    assert (rc.fields["base_url"], rc.fields["token"]) == \
        ("https://crm2.example.test", "T-squad-2")


def test_une_application_retiree_fait_refuser_ses_cles(rest, monde, comme):
    r = rest.delete(_apps(monde) + "/crm_user", headers=_h(ADMIN, monde["org"]))
    assert r.json() == {"ok": True, "keys_left": 1}
    with pytest.raises(Exception) as e:
        comme(VENTE)._resolved("crm_user")
    assert "removed" in str(e.value)
    assert rest.get(_apps(monde) + "/crm_user",
                    headers=_h(ADMIN, monde["org"])).status_code == 404
    # Le nom se réutilise ; les clés de l'ancienne ne sont pas adoptées par la nouvelle.
    assert _creer(rest, monde, "crm_user").status_code == 200
    with pytest.raises(Exception, match="removed"):
        comme(VENTE)._resolved("crm_user")


def test_une_carte_d_org_devient_une_application_d_un_geste(rest, monde, comme):
    """Les cartes d'avant se nomment souvent comme elles s'affichent : le nom porte des
    espaces, et la route de l'application le prend encodé."""
    from oto_mcp.connectors import api_operations as ops_store
    r = _cle_org(rest, monde, "Acme ERP", {"base_url": "https://crm.example.test",
                                      "auth_mode": "bearer", "token": "T-org",
                                      "label": "ERP"})
    assert r.status_code == 200, r.text
    ops_store.save_definition("org", str(monde["org"]), "Acme ERP", {"operations": [GQL]})
    r = _creer(rest, monde, "Acme ERP", operations=None)
    assert (r.status_code, r.json()["error"]) == (409, "api_app_org_key_exists")
    r = rest.post(_apps(monde), json={"account": "Acme ERP", "adopt_org_key": True},
                  headers=_h(ADMIN, monde["org"]))
    assert r.status_code == 200, r.text
    a = r.json()
    assert (a["label"], a["actions_count"], a["connection"]["base_url"]) == \
        ("ERP", 1, "https://crm.example.test")
    assert [k["level"] for k in a["keys"]] == ["org"]
    rc = comme(SANS)._resolved("Acme ERP")
    assert (rc.entity_type, rc.fields["token"], rc.app["account"]) == ("org", "T-org", "Acme ERP")
    r = rest.get(f"/api/orgs/{monde['org']}/connectors/api/definition?account=Acme%20ERP",
                 headers=_h(ADMIN, monde["org"]))
    assert (r.status_code, r.json()["error"]) == (409, "api_app_owns_definition")


def test_la_page_dit_la_cle_de_l_equipe_active_meme_en_consultant_l_org(monde, monkeypatch):
    """Le tableau de bord consulte l'org (`X-Oto-Org`) sans désigner d'équipe : la cascade
    d'un appel REST est alors au niveau org (`current_group` → None). Les agents du
    responsable, eux, appellent depuis son équipe ACTIVE — c'est elle que la page dit,
    jamais une équipe d'une autre org."""
    from oto_mcp import access, org_store
    from oto_mcp.connectors import api_apps
    monkeypatch.setattr(access, "current_group", lambda s: None)
    assert api_apps.equipe_active(LEAD, monde["org"]) == monde["squad"]
    autre = org_store.create_org("Autre org", created_by=ADMIN)
    assert api_apps.equipe_active(LEAD, autre) is None
    assert api_apps.equipe_active(VENTE, monde["org"]) is None


# ── la surface servie aux agents : les vrais outils `api`, `api_act`, `api_get` ────────

@pytest.fixture
def outils(monde, monkeypatch):
    """Les outils montés à nu, appelés sous l'identité de `sub` (son org, son équipe
    active) et, si donné, le compte désigné (`_account`) — les coutures d'un appel MCP,
    comme le banc bout en bout."""
    import asyncio
    from fastmcp import FastMCP
    from oto_mcp import access, group_store, session_org
    from oto_mcp.tools import api as t_http, api_calls, api_ops
    m = FastMCP("apps")
    for mod in (t_http, api_ops, api_calls):
        mod.register(m)

    def _sous(sub: str, account=None):
        for mod in (t_http, api_ops):
            monkeypatch.setattr(mod, "current_user_sub_from_token", lambda: sub)
        monkeypatch.setattr(access, "current_user_sub_or_raise", lambda: sub)
        monkeypatch.setattr(access, "current_org", lambda s: monde["org"])
        monkeypatch.setattr(access, "current_group",
                            lambda s: group_store.get_active_group(s))
        monkeypatch.setattr(access, "project_pinned_instance", lambda p: None)
        monkeypatch.setattr(session_org, "current_call_account", lambda: account)
        return lambda name: asyncio.run(m.get_tool(name)).fn
    return _sous


def test_les_outils_servent_l_application_par_la_cle_de_chacun(rest, monde, outils,
                                                                 monkeypatch):
    """`api(op=list)` dit l'application et le palier de la clé de l'appelant ;
    `api_act(op=call, dry_run)` planifie d'après la définition de l'APPLICATION ;
    `api_get` part vers l'adresse de l'application avec la clé de l'appelant ; un porteur
    de clé qui n'est pas admin ne réécrit pas les actions."""
    from oto_mcp.tools import api as t_http
    assert _creer(rest, monde, "outils_crm").status_code == 200
    assert _cle_perso(rest, monde, VENTE, "outils_crm", {"token": "T-v"}).status_code == 200
    outil = outils(VENTE)
    vue = {c["account"]: c for c in outil("api")(op="list")["connectors"]}
    assert (vue["outils_crm"]["scope"], vue["outils_crm"]["access"],
            vue["outils_crm"]["actions"]) == ("app", "member", ["graphql"])
    plan = outils(VENTE, account="outils_crm")("api_act")(
        op="call", operation="graphql", dry_run=True, args={"query": "{ me { id } }"})
    assert (plan["account"], plan["method"], plan["path"], plan["body"]["query"]) == \
        ("outils_crm", "POST", "/graphql", "{ me { id } }")
    with pytest.raises(Exception, match="admins"):
        outils(VENTE, account="outils_crm")("api_act")(op="set_definition",
                                                      description="Hijacked.")
    vus = []

    class _Client:
        def get(self, path, params=None):
            return {"ok": True}

    def _client_de(fields, headers=None, *, row=None):
        vus.append((fields["base_url"], fields["token"], row))
        return _Client()
    monkeypatch.setattr(t_http, "client_from_fields", _client_de)
    outil = outils(VENTE, account="outils_crm")
    assert outil("api_get")(path="/me") == {"ok": True}
    assert vus == [("https://crm.example.test", "T-v",
                    ("member", f"{monde['org']}:{VENTE}", "outils_crm"))]


@pytest.mark.parametrize("change", [
    {"base_url": "http://crm.example.test"},                 # schéma
    {"base_url": "https://crm.example.test:8443"},           # port
])
def test_le_meme_hote_sur_un_autre_schema_ou_port_fait_refuser(rest, monde, comme,
                                                               change):
    account = "origine_" + str(abs(hash(str(change))) % 10_000)
    assert _creer(rest, monde, account).status_code == 200
    assert _cle_equipe(rest, monde, account, {"token": "T"}).status_code == 200
    r = rest.patch(_apps(monde) + "/" + account, json={"connection": change},
                   headers=_h(ADMIN, monde["org"]))
    assert (r.status_code, r.json()["stale_keys"]) == (200, 1), r.text
    with pytest.raises(Exception, match="not sent there"):
        comme(LEAD)._resolved(account)


def test_oauth2_un_autre_token_url_ne_recoit_pas_le_secret_client(rest, monde, comme):
    """En oauth2, le secret client est POSTÉ au `token_url` : le changer est changer de
    destinataire, même si `base_url` ne bouge pas."""
    body = {"account": "crm_oauth", "connection": {
        "base_url": "https://crm.example.test", "auth_mode": "oauth2",
        "token_url": "https://crm.example.test/oauth/token"}}
    assert rest.post(_apps(monde), json=body,
                     headers=_h(ADMIN, monde["org"])).status_code == 200
    r = _cle_equipe(rest, monde, "crm_oauth", {"client_id": "cid", "client_secret": "S"})
    assert r.status_code == 200, r.text
    assert comme(LEAD)._resolved("crm_oauth").fields["client_secret"] == "S"
    r = rest.patch(_apps(monde) + "/crm_oauth", json={"connection": {
        "token_url": "https://old.example.test/token"}}, headers=_h(ADMIN, monde["org"]))
    assert (r.status_code, r.json()["stale_keys"]) == (200, 1), r.text
    with pytest.raises(Exception, match="not sent there"):
        comme(LEAD)._resolved("crm_oauth")


# --- le mode `oauth2_user` : chaque membre se connecte lui-même -------------------

SSO = {"base_url": "https://crm.example.test", "auth_mode": "oauth2_user",
       "authorize_url": "https://crm.example.test/oauth/authorize",
       "token_url": "https://crm.example.test/oauth/token",
       "oauth_client_id": "client-public", "scope": "openid offline_access"}


def _creer_sso(rest, monde, account: str, connection: dict = SSO):
    r = rest.post(_apps(monde), json={"account": account, "connection": connection},
                  headers=_h(ADMIN, monde["org"]))
    assert r.status_code == 200, r.text
    return r.json()


def test_le_jeton_de_renouvellement_ne_se_pose_qu_au_palier_membre(rest, monde):
    _creer_sso(rest, monde, "crm_sso_cles")
    r = _cle_equipe(rest, monde, "crm_sso_cles", {"refresh_token": "rt-equipe"})
    assert (r.status_code, r.json()["error"]) == (400, "refresh_token_member_only")
    r = _cle_org(rest, monde, "crm_sso_cles", {"refresh_token": "rt-org"})
    assert (r.status_code, r.json()["error"]) == (400, "refresh_token_member_only")
    # Sans application non plus : une carte d'org en `oauth2_user` n'en porte pas.
    r = _cle_org(rest, monde, "carte_sso", {**SSO, "refresh_token": "rt"})
    assert (r.status_code, r.json()["error"]) == (400, "refresh_token_member_only")
    r = _cle_perso(rest, monde, VENTE, "crm_sso_cles", {"refresh_token": "rt-vente"})
    assert r.status_code == 200, r.text


def _connecter(rest, monde, account: str, sub: str = VENTE):
    return rest.post(f"{_apps(monde)}/{account}/connect", json={},
                     headers=_h(sub, monde["org"]))


@pytest.fixture
def etat_secret(monkeypatch):
    monkeypatch.setenv("OTO_MCP_OAUTH_STATE_SECRET", "test-secret")


def test_connecter_rend_la_page_de_connexion_de_l_api_au_membre(rest, monde, etat_secret):
    from urllib.parse import parse_qs, urlsplit
    from oto_mcp.auth import api_oauth
    _creer_sso(rest, monde, "crm_sso")
    r = _connecter(rest, monde, "crm_sso")
    assert r.status_code == 200, r.text
    url = r.json()["auth_url"]
    assert url.startswith(SSO["authorize_url"] + "?")
    q = {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}
    assert q["client_id"] == "client-public" and q["code_challenge_method"] == "S256"
    d = api_oauth.verify_state(q["state"])
    assert (d["sub"], d["org"], d["account"]) == (VENTE, monde["org"], "crm_sso")
    assert r.json()["redirect_uri"] == api_oauth.redirect()
    # What the member is about to trust, shown before they leave for the sign-in page.
    assert (r.json()["sign_in_host"], r.json()["api_host"]) == ("crm.example.test",
                                                                "crm.example.test")


def test_connecter_est_reserve_aux_membres_de_l_org(rest, monde, etat_secret):
    from oto_mcp import db
    db.upsert_user("usr_app_dehors", email="usr_app_dehors@t.invalid", name="dehors")
    _creer_sso(rest, monde, "crm_sso_membres")
    assert _connecter(rest, monde, "crm_sso_membres", sub="usr_app_dehors").status_code \
        == 403


def test_connecter_refuse_par_son_nom(rest, monde, etat_secret):
    r = _connecter(rest, monde, "inexistante")
    assert (r.status_code, r.json()["error"]) == (404, "api_app_not_found")
    assert _creer(rest, monde, "crm_cle_fixe").status_code == 200
    r = _connecter(rest, monde, "crm_cle_fixe")
    assert (r.status_code, r.json()["error"]) == (409, "api_app_not_oauth_user")


def test_connecter_respecte_l_interdiction_de_la_cle_perso(rest, monde, etat_secret):
    from oto_mcp.connectors import cle_perso
    _creer_sso(rest, monde, "crm_sso_interdit")
    cle_perso.poser(monde["org"], "api", True, ADMIN)
    try:
        r = _connecter(rest, monde, "crm_sso_interdit")
        assert (r.status_code, r.json()["error"]) == (403, "personal_key_forbidden")
    finally:
        cle_perso.poser(monde["org"], "api", False, ADMIN)


class _Reponse:
    def __init__(self, status: int, headers: dict | None = None):
        self.status_code, self.headers = status, headers or {}

    def iter_content(self, n):
        return iter(())

    def close(self):
        pass


MCP_SSO = {"base_url": "https://crm2.example.test/mcp", "protocol": "mcp",
           "auth_mode": "oauth2_user"}


def _sessions(monkeypatch, *, post, get=None):
    """Discovery's pinned sessions (`mcp_discovery._session`) answer with these."""
    from oto_mcp.auth import mcp_discovery

    class _Session:
        def __init__(self, what, *, annonce):
            self.post, self.get = post, get
    monkeypatch.setattr(mcp_discovery, "_session", _Session)


def test_connecter_un_serveur_mcp_qui_annonce_une_adresse_interne_est_refuse(
        rest, monde, etat_secret, monkeypatch, dns_simule):
    from oto_mcp.auth import mcp_discovery
    dns_simule.update({"interne.example.test": {"10.0.0.5"}})
    _creer_sso(rest, monde, "mcp_interne", MCP_SSO)
    def lire(*a, **k):
        raise AssertionError("an address refused by the egress policy is never read")
    _sessions(monkeypatch, post=lambda *a, **k: _Reponse(
        401, {"WWW-Authenticate": 'Bearer resource_metadata="https://interne.example.test'
                                  '/.well-known/oauth-protected-resource"'}), get=lire)
    r = _connecter(rest, monde, "mcp_interne")
    assert (r.status_code, r.json()["error"]) == (400, "egress_refused"), r.text


def test_connecter_un_serveur_mcp_injoignable_le_dit(rest, monde, etat_secret,
                                                     monkeypatch):
    from oto_mcp.auth import mcp_discovery
    _creer_sso(rest, monde, "mcp_muet", MCP_SSO)

    def post(*a, **k):
        raise mcp_discovery.requests.ConnectionError("x")
    _sessions(monkeypatch, post=post)
    r = _connecter(rest, monde, "mcp_muet")
    assert (r.status_code, r.json()["error"]) == (409, "mcp_unreachable"), r.text


# --- the client secret of a CONFIDENTIAL client ----------------------------------------

def _app_vue(rest, monde, account: str, sub: str = ADMIN):
    r = rest.get(f"{_apps(monde)}/{account}", headers=_h(sub, monde["org"]))
    assert r.status_code == 200, r.text
    return r.json()


def _patch(rest, monde, account: str, body: dict):
    return rest.patch(f"{_apps(monde)}/{account}", json=body,
                      headers=_h(ADMIN, monde["org"]))


def test_le_secret_client_se_pose_sans_jamais_ressortir(rest, monde):
    from oto_mcp.connectors import api_apps
    from oto_mcp.db import api_apps as store
    app = _creer_sso(rest, monde, "crm_conf")
    assert app["client_secret_set"] is False
    r = _patch(rest, monde, "crm_conf", {"oauth_client_secret": "s3cret-conf"})
    assert r.status_code == 200, r.text
    assert r.json()["client_secret_set"] is True and "s3cret-conf" not in r.text
    for sub in (ADMIN, VENTE):
        vue = rest.get(f"{_apps(monde)}/crm_conf", headers=_h(sub, monde["org"]))
        assert "s3cret-conf" not in vue.text
    assert "s3cret-conf" not in rest.get(_apps(monde), headers=_h(VENTE, monde["org"])).text
    # Read back for the token endpoint it was set for — never served by the cascade.
    vivante = store.vivante(monde["org"], "crm_conf")
    assert api_apps.secret_client(vivante) == "s3cret-conf"
    # An empty string removes it.
    r = _patch(rest, monde, "crm_conf", {"oauth_client_secret": ""})
    assert r.json()["client_secret_set"] is False
    assert api_apps.secret_client(vivante) is None


def test_le_secret_client_se_pose_a_la_creation(rest, monde):
    app = rest.post(_apps(monde), json={"account": "crm_conf_crea", "connection": SSO,
                                        "oauth_client_secret": "s3cret-crea"},
                    headers=_h(ADMIN, monde["org"]))
    assert app.status_code == 200, app.text
    assert app.json()["client_secret_set"] is True and "s3cret-crea" not in app.text


def test_un_membre_ne_pose_pas_le_secret_client(rest, monde):
    _creer_sso(rest, monde, "crm_conf_membre")
    r = rest.patch(f"{_apps(monde)}/crm_conf_membre",
                   json={"oauth_client_secret": "x"}, headers=_h(VENTE, monde["org"]))
    assert r.status_code == 403
    assert _app_vue(rest, monde, "crm_conf_membre")["client_secret_set"] is False


def test_le_secret_client_est_refuse_hors_du_mode_oauth2_user(rest, monde):
    r = _creer(rest, monde, "crm_conf_bearer", oauth_client_secret="x")
    assert (r.status_code, r.json()["error"]) == (400, "invalid_app_connection")


@pytest.mark.parametrize("change", [
    {"oauth_client_id": "another-client"},
    {"token_url": "https://crm2.example.test/oauth/token",
     "authorize_url": "https://crm2.example.test/oauth/authorize"},
    {"token_url": "https://crm.example.test/other/oauth/token"},
])
def test_changer_le_client_ou_le_serveur_retire_le_secret(rest, monde, change):
    account = "crm_conf_" + str(abs(hash(str(sorted(change.items())))) % 100_000)
    _creer_sso(rest, monde, account)
    assert _patch(rest, monde, account, {"oauth_client_secret": "s"}).status_code == 200
    r = _patch(rest, monde, account, {"connection": change})
    assert r.status_code == 200, r.text
    assert r.json()["client_secret_set"] is False
    assert r.json()["client_secret_removed"] is True


def test_changer_autre_chose_garde_le_secret(rest, monde):
    _creer_sso(rest, monde, "crm_conf_scope")
    assert _patch(rest, monde, "crm_conf_scope", {"oauth_client_secret": "s"}).status_code \
        == 200
    r = _patch(rest, monde, "crm_conf_scope", {"connection": {"scope": "openid"}})
    assert (r.json()["client_secret_set"], r.json()["client_secret_removed"]) == \
        (True, False)


def test_changer_le_client_perime_la_connexion_des_membres_et_ils_le_voient(rest, monde,
                                                                          comme):
    """Un autre client : le jeton de renouvellement du membre a été émis pour l'ancien.
    Sa clé est comptée, marquée, sa vue le dit, et l'appel refuse sans rien envoyer."""
    _creer_sso(rest, monde, "crm_sso_client")
    assert _cle_perso(rest, monde, VENTE, "crm_sso_client",
                      {"refresh_token": "rt-vente"}).status_code == 200
    vue = _app_vue(rest, monde, "crm_sso_client", sub=VENTE)
    assert (vue["access"], vue["access_health"], vue["access_issue"]) == \
        ("member", "ok", None)
    # Faire tourner le secret client ne périme aucune connexion.
    r = _patch(rest, monde, "crm_sso_client", {"oauth_client_secret": "s"})
    assert (r.status_code, r.json()["stale_keys"]) == (200, 0), r.text
    r = _patch(rest, monde, "crm_sso_client",
               {"connection": {"oauth_client_id": "client-neuf"}})
    assert (r.status_code, r.json()["stale_keys"]) == (200, 1), r.text
    vue = _app_vue(rest, monde, "crm_sso_client", sub=VENTE)
    assert (vue["access"], vue["access_health"]) == ("member", "rejected")
    assert "Connect" in vue["access_issue"]
    listee = {a["account"]: a for a in rest.get(
        _apps(monde), headers=_h(VENTE, monde["org"])).json()["apps"]}["crm_sso_client"]
    assert listee["access_health"] == "rejected"
    with pytest.raises(Exception) as e:
        comme(VENTE)._resolved("crm_sso_client")
    assert "Connect" in str(e.value) and "another client" in str(e.value)
    # Se reconnecter (une clé reposée pour le client actuel) lève la marque.
    assert _cle_perso(rest, monde, VENTE, "crm_sso_client",
                      {"refresh_token": "rt-neuf"}).status_code == 200
    assert _app_vue(rest, monde, "crm_sso_client", sub=VENTE)["access_health"] == "ok"


def test_changer_le_client_avec_son_secret_le_garde(rest, monde):
    from oto_mcp.connectors import api_apps
    from oto_mcp.db import api_apps as store
    _creer_sso(rest, monde, "crm_conf_rote")
    _patch(rest, monde, "crm_conf_rote", {"oauth_client_secret": "old"})
    r = _patch(rest, monde, "crm_conf_rote", {"connection": {"oauth_client_id": "c2"},
                                              "oauth_client_secret": "new"})
    assert r.json()["client_secret_set"] is True
    assert api_apps.secret_client(store.vivante(monde["org"], "crm_conf_rote")) == "new"


def test_retirer_l_application_retire_son_secret(rest, monde):
    from oto_mcp import credentials_store
    from oto_mcp.db import api_apps as store
    _creer_sso(rest, monde, "crm_conf_retrait")
    _patch(rest, monde, "crm_conf_retrait", {"oauth_client_secret": "s"})
    app_id = store.vivante(monde["org"], "crm_conf_retrait")["id"]
    r = rest.delete(f"{_apps(monde)}/crm_conf_retrait", headers=_h(ADMIN, monde["org"]))
    assert r.status_code == 200
    assert not credentials_store.api_app_client_set(monde["org"], app_id)


def test_le_secret_client_n_est_pas_une_cle_de_la_cascade(rest, monde, outils):
    """Set, the secret serves no one as a call credential: no key resolves for a
    member, and no listing names its vault row."""
    _creer_sso(rest, monde, "crm_conf_cascade")
    statut = "/api/me/connectors?verbose=true&name=api"
    avant = {sub: rest.get(statut, headers=_h(sub, monde["org"])).json()
             for sub in (ADMIN, VENTE)}
    assert _patch(rest, monde, "crm_conf_cascade",
                  {"oauth_client_secret": "s3cret-cascade"}).status_code == 200
    # The connector's state seen by anyone is unchanged: no "platform key" appears.
    for sub in (ADMIN, VENTE):
        assert rest.get(statut, headers=_h(sub, monde["org"])).json() == avant[sub]
    vue = {c["account"]: c for c in outils(VENTE)("api")(op="list")["connectors"]}
    assert vue["crm_conf_cascade"]["access"] is None
    for sub in (ADMIN, VENTE):
        h = _h(sub, monde["org"])
        for path in ("/api/me/connector-instances?connector=api",
                     "/api/me/connectors?verbose=true&name=api",
                     f"/api/orgs/{monde['org']}/secrets"):
            r = rest.get(path, headers=h)
            assert "api_app:" not in r.text and "s3cret-cascade" not in r.text, path


# --- `/test`: a member tries their OWN connection to an MCP server app -----------------

def _tester(rest, monde, account: str, sub: str = VENTE):
    return rest.post(f"{_apps(monde)}/{account}/test", json={},
                     headers=_h(sub, monde["org"]))


def _connecte(monde, sub: str, account: str, rt: str):
    """The member's key as the sign-in return stores it (`api_oauth.exchange_and_persist`):
    an MCP app has no token URL before discovery, so the settings route refuses it."""
    from oto_mcp import credentials_store
    from oto_mcp.auth import api_oauth
    from oto_mcp.connectors import api_apps
    eid = credentials_store.member_id(monde["org"], sub)
    _, given, lien = api_apps.completer_la_pose(credentials_store.MEMBER, eid, "api",
                                                account, None, {"refresh_token": rt})
    credentials_store.set_credential(credentials_store.MEMBER, eid, "api",
                                     api_oauth._pack(given), set_by=sub,
                                     meta={**lien}, account=account)


class _ClientMcp:
    """Answers `tools/list` in two pages, like a server with a cursor."""

    def __init__(self, pages):
        self.pages, self.vus = list(pages), []

    def request(self, method, params=None):
        self.vus.append((method, params))
        return self.pages.pop(0)


def test_tester_sans_connexion_le_dit_sans_appeler_le_serveur(rest, monde, monkeypatch):
    from oto_mcp.connectors import api_mcp

    def jamais(*a, **k):
        raise AssertionError("no key: the server is never called")
    monkeypatch.setattr(api_mcp, "_une_fois", jamais)
    _creer_sso(rest, monde, "mcp_test_vide", MCP_SSO)
    r = _tester(rest, monde, "mcp_test_vide")
    assert r.status_code == 200, r.text
    assert (r.json()["ok"], r.json()["code"]) == (False, "not_connected")


def test_tester_liste_les_outils_avec_la_cle_du_membre(rest, monde, monkeypatch):
    from oto_mcp.connectors import api_mcp
    _creer_sso(rest, monde, "mcp_test_ok", MCP_SSO)
    assert _patch(rest, monde, "mcp_test_ok",
                  {"mcp_tools": ["search"]}).status_code == 200
    _connecte(monde, VENTE, "mcp_test_ok", "rt-vente")
    client = _ClientMcp([
        {"tools": [{"name": "search", "description": "Find  things\n" + "x" * 500},
                   {"name": "bad name!"}, "not a tool"], "nextCursor": "p2"},
        {"tools": [{"name": "write"}]}])
    appels = []

    def une_fois(fields, row, fn):
        appels.append((fields, row))
        return fn(client)
    monkeypatch.setattr(api_mcp, "_une_fois", une_fois)
    r = _tester(rest, monde, "mcp_test_ok")
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["ok"] is True and out["truncated"] is False
    assert [t["name"] for t in out["tools"]] == ["search", "write"]
    # Every tool, the allowlist apart (the admin chooses from the full list).
    assert out["allowlist"] == ["search"]
    assert out["tools"][0]["description"].startswith("Find things x")
    assert len(out["tools"][0]["description"]) <= api_apps_cap._TEST_DESC + 1
    assert out["tools"][1]["description"] is None
    assert client.vus == [("tools/list", {}), ("tools/list", {"cursor": "p2"})]
    # The member's OWN row, with the app's address.
    (fields, row), = appels
    assert row[0] == "member" and row[2] == "mcp_test_ok"
    assert fields["base_url"] == MCP_SSO["base_url"] and fields["protocol"] == "mcp"
    assert "rt-vente" not in r.text


def test_tester_ne_prend_jamais_la_cle_d_un_autre(rest, monde, monkeypatch):
    from oto_mcp.connectors import api_mcp
    _creer_sso(rest, monde, "mcp_test_autre", MCP_SSO)
    _connecte(monde, VENTE, "mcp_test_autre", "rt-vente")
    monkeypatch.setattr(api_mcp, "_une_fois", lambda *a, **k: (_ for _ in ()).throw(
        AssertionError("another member's key is never used")))
    r = _tester(rest, monde, "mcp_test_autre", sub=SANS)
    assert (r.json()["ok"], r.json()["code"]) == (False, "not_connected")


def test_tester_rend_le_refus_du_serveur_par_son_nom(rest, monde, monkeypatch):
    from oto_mcp.connectors import api_mcp
    _creer_sso(rest, monde, "mcp_test_refus", MCP_SSO)
    _connecte(monde, VENTE, "mcp_test_refus", "rt")

    def refuse(*a, **k):
        raise api_mcp.McpRefused("mcp_unauthorized", "The server refused the token.")
    monkeypatch.setattr(api_mcp, "_une_fois", refuse)
    out = _tester(rest, monde, "mcp_test_refus").json()
    assert (out["ok"], out["code"], out["message"]) == (
        False, "mcp_unauthorized", "The server refused the token.")
    assert not out.get("tools")

    def casse(*a, **k):
        raise RuntimeError("boom")
    monkeypatch.setattr(api_mcp, "_une_fois", casse)
    r = _tester(rest, monde, "mcp_test_refus")
    assert r.status_code == 200 and r.json()["code"] == "test_failed"
    assert "boom" not in r.text


def test_tester_une_cle_perimee_le_dit(rest, monde, monkeypatch):
    from oto_mcp.connectors import api_mcp
    _creer_sso(rest, monde, "mcp_test_perime", MCP_SSO)
    _connecte(monde, VENTE, "mcp_test_perime", "rt")
    assert _patch(rest, monde, "mcp_test_perime", {"connection": {
        **MCP_SSO, "base_url": "https://crm.example.test/mcp"}}).status_code == 200
    monkeypatch.setattr(api_mcp, "_une_fois", lambda *a, **k: (_ for _ in ()).throw(
        AssertionError("a stale key is never sent")))
    out = _tester(rest, monde, "mcp_test_perime").json()
    assert (out["ok"], out["code"]) == (False, "api_app_key_stale")


def test_tester_est_refuse_hors_mcp_et_hors_org(rest, monde):
    from oto_mcp import db
    _creer_sso(rest, monde, "crm_sso_test")
    r = _tester(rest, monde, "crm_sso_test")
    assert (r.status_code, r.json()["error"]) == (409, "api_app_test_unavailable")
    r = _tester(rest, monde, "inexistante")
    assert (r.status_code, r.json()["error"]) == (404, "api_app_not_found")
    db.upsert_user("usr_app_dehors", email="usr_app_dehors@t.invalid", name="dehors")
    _creer_sso(rest, monde, "mcp_test_dehors", MCP_SSO)
    assert _tester(rest, monde, "mcp_test_dehors", sub="usr_app_dehors").status_code == 403


MCP_DECOUVERT = {**MCP_SSO, "authorize_url": "https://crm2.example.test/oauth/authorize",
                 "token_url": "https://crm2.example.test/oauth/token",
                 "oauth_client_id": "client-public", "scope": "openid offline_access"}


class _ServeurMcp:
    """A Streamable HTTP MCP server, through the REAL session (`api_mcp._session`)."""

    def __init__(self):
        self.auth: list[str] = []

    def post(self, url, data=None, headers=None, _session=None, **_):
        import json
        assert url == MCP_DECOUVERT["base_url"]
        self.auth.append({**_session.headers, **(headers or {})}.get("Authorization") or "")
        msg = json.loads(data)
        if "id" not in msg:
            return _RepJson(202, None)
        if msg["method"] == "initialize":
            return _RepJson(200, {"jsonrpc": "2.0", "id": msg["id"],
                                  "result": {"protocolVersion": "2025-06-18"}})
        return _RepJson(200, {"jsonrpc": "2.0", "id": msg["id"], "result": {"tools": [
            {"name": "search", "description": "Find records."}]}})

    def delete(self, *a, **k):
        return _RepJson(200, None)


class _RepJson:
    def __init__(self, status, body):
        import json
        self.status_code = status
        self.headers = {"Content-Type": "application/json"}
        self._raw = json.dumps(body).encode() if body is not None else b""

    def iter_content(self, n):
        yield self._raw


@pytest.fixture
def serveur_mcp(monkeypatch):
    import requests
    from oto_mcp.connectors import api_mcp
    srv = _ServeurMcp()
    monkeypatch.setattr("oto_mcp.egress.check_url", lambda *a, **k: None)
    vraie = requests.Session

    def session():
        s = vraie()
        s.post = lambda *a, **k: srv.post(*a, _session=s, **k)
        s.delete = srv.delete
        return s
    monkeypatch.setattr(api_mcp.requests, "Session", session)
    return srv


def test_tester_de_bout_en_bout_renouvelle_le_jeton_du_membre(rest, monde, monkeypatch,
                                                              serveur_mcp):
    """No stub between the route and the token request: the member's stored key, served
    with the app's discovered coordinates, renews its access and reaches the server."""
    from oto_mcp.auth import api_oauth
    _creer_sso(rest, monde, "mcp_test_bout", MCP_DECOUVERT)
    _connecte(monde, VENTE, "mcp_test_bout", "rt-bout")
    demandes = []

    def jeton(url, data, **k):
        demandes.append((url, dict(data)))
        return {"access_token": "at-bout", "expires_in": 3600}
    monkeypatch.setattr(api_oauth, "_token_request", jeton)
    r = _tester(rest, monde, "mcp_test_bout")
    assert r.status_code == 200, r.text
    assert r.json()["ok"] is True, r.json()
    assert [t["name"] for t in r.json()["tools"]] == ["search"]
    (url, data), = demandes
    assert url == MCP_DECOUVERT["token_url"]
    assert (data["grant_type"], data["refresh_token"], data["client_id"]) == (
        "refresh_token", "rt-bout", "client-public")
    assert serveur_mcp.auth and set(serveur_mcp.auth) == {"Bearer at-bout"}


def test_tester_dit_le_refus_du_serveur_de_connexion_en_clair(rest, monde, monkeypatch,
                                                              serveur_mcp):
    from oto_mcp.auth import api_oauth
    from oto_mcp.auth import flow as oauth_flow
    _creer_sso(rest, monde, "mcp_test_client", MCP_DECOUVERT)
    _connecte(monde, VENTE, "mcp_test_client", "rt-client")

    def refuse(url, data, **k):
        e = oauth_flow.OAuthExchangeRefused(
            "The sign-in server (crm2.example.test) refused:<fenced>")
        e.status_code, e.body_text = 400, '{"error": "unauthorized_client"}'
        e.ecran = ("The sign-in server (crm2.example.test) refused: unauthorized_client : "
                   "grant type not allowed")
        raise e
    monkeypatch.setattr(api_oauth, "_token_request", refuse)
    out = _tester(rest, monde, "mcp_test_client").json()
    assert out["ok"] is False and out["code"] == "api_oauth_renewal_refused", out
    assert "unauthorized_client : grant type not allowed. The access" in out["message"]
    assert "<fenced>" not in out["message"] and "rt-client" not in str(out)
    assert not serveur_mcp.auth


def test_tester_un_client_refuse_invite_a_se_reconnecter(rest, monde, monkeypatch,
                                                         serveur_mcp):
    """`invalid_client` au renouvellement : le jeton du membre a été émis pour un client
    que le serveur n'accepte plus pour lui — sa clé est marquée, il se reconnecte."""
    from oto_mcp.auth import api_oauth
    from oto_mcp.auth import flow as oauth_flow
    _creer_sso(rest, monde, "mcp_test_client_ko", MCP_DECOUVERT)
    _connecte(monde, VENTE, "mcp_test_client_ko", "rt-client-ko")

    def refuse(url, data, **k):
        e = oauth_flow.OAuthExchangeRefused(
            "The sign-in server (crm2.example.test) refused:<fenced>")
        e.status_code, e.body_text = 401, '{"error": "invalid_client"}'
        raise e
    monkeypatch.setattr(api_oauth, "_token_request", refuse)
    out = _tester(rest, monde, "mcp_test_client_ko").json()
    assert out["ok"] is False and out["code"] == "api_oauth_reconnect", out
    assert "Connect" in out["message"] and "rt-client-ko" not in str(out)
    assert not serveur_mcp.auth
    vue = _app_vue(rest, monde, "mcp_test_client_ko", sub=VENTE)
    assert vue["access_health"] == "rejected" and "Connect" in vue["access_issue"]


def test_tester_un_connecteur_coupe_pour_l_org_est_refuse(rest, monde, serveur_mcp):
    """La même garde que « Connect » : coupé pour l'org, rien n'est appelé."""
    from oto_mcp.connectors import activation
    _creer_sso(rest, monde, "mcp_test_coupe", MCP_DECOUVERT)
    _connecte(monde, VENTE, "mcp_test_coupe", "rt-coupe")
    activation.set_activation("api", False, org_id=monde["org"], set_by=ADMIN)
    try:
        r = _tester(rest, monde, "mcp_test_coupe")
        assert (r.status_code, r.json()["error"]) == (403, "connector_disabled"), r.text
        assert not serveur_mcp.auth
    finally:
        activation.clear_activation("api", monde["org"])


def test_la_liste_et_la_fiche_disent_connexion_par_membre_et_test(rest, monde):
    _creer_sso(rest, monde, "mcp_traits", MCP_SSO)
    _creer_sso(rest, monde, "crm_traits")
    assert _creer(rest, monde, "crm_traits_cle").status_code == 200
    vus = {a["account"]: a for a in rest.get(_apps(monde),
                                             headers=_h(VENTE, monde["org"])).json()["apps"]}
    assert (vus["mcp_traits"]["per_member"], vus["mcp_traits"]["testable"]) == (True, True)
    assert (vus["crm_traits"]["per_member"], vus["crm_traits"]["testable"]) == (True, False)
    assert (vus["crm_traits_cle"]["per_member"], vus["crm_traits_cle"]["testable"]) == (
        False, False)
    fiche = _app_vue(rest, monde, "mcp_traits", sub=VENTE)
    assert (fiche["per_member"], fiche["testable"]) == (True, True)


# --- `caller_header` while viewing oto as someone else ---------------------------------
# Through the served routes AND the real `ViewAsMiddleware`: a super admin who accepted to
# write as the member. The wire is cut below oto's transport: what would leave is recorded.

OPERATEUR = "usr_app_operateur"


@pytest.fixture
def rest_vue(monde, monkeypatch):
    from starlette.applications import Starlette
    from starlette.testclient import TestClient
    from oto_mcp import access, db
    from oto_mcp.api import routes as api_routes
    db.upsert_user(OPERATEUR, email=f"{OPERATEUR}@t.invalid", name=OPERATEUR)
    for nom in ("is_super_admin", "is_platform_operator"):
        monkeypatch.setattr(access, nom, lambda sub: sub == OPERATEUR)
    app = Starlette(routes=api_routes.make_routes(_Verifier(), mcp_instance=None))
    return TestClient(api_routes.ViewAsMiddleware(app, verifier=_Verifier()),
                      raise_server_exceptions=False)


@pytest.fixture
def fil(monkeypatch):
    """`[(path, X-Oto-Sub or None)]` of every request that reaches the wire."""
    import json as _json
    import requests
    partis = []

    def send(self, demande, **k):
        chemin = demande.path_url
        partis.append((chemin, demande.headers.get("X-Oto-Sub")))
        corps = {"openapi": "3.0.0", "paths": {}}
        if chemin == "/mcp" and demande.body:
            corps = {"jsonrpc": "2.0", "id": _json.loads(demande.body).get("id"),
                     "result": {"tools": [{"name": "search"}]}}
        r = requests.Response()
        r.status_code, r.request, r.url = 200, demande, demande.url
        r.raw = io.BytesIO(_json.dumps(corps).encode())
        r.headers["Content-Type"] = "application/json"
        return r
    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", send)
    return partis


def _en_tant_que(sub: str, org: int) -> dict:
    return {**_h(OPERATEUR, org), "X-Oto-View-As": sub, "X-Oto-View-As-Write": "1"}


def _lisible(message: str) -> None:
    assert "viewing oto as someone else" in message and "Nothing was sent" in message
    assert all(sub not in message for sub in (OPERATEUR, ADMIN, VENTE))


@pytest.mark.parametrize("reglage", ["on", "off"])
def test_en_tant_que_tester_une_connexion(rest, rest_vue, monde, fil, reglage):
    account = f"mcp_vue_{reglage}"
    r = rest.post(_apps(monde), headers=_h(ADMIN, monde["org"]), json={
        "account": account, "connection": {
            "base_url": "https://crm2.example.test/mcp", "protocol": "mcp",
            "auth_mode": "bearer", "caller_header": reglage}})
    assert r.status_code == 200, r.text
    assert _cle_perso(rest, monde, VENTE, account, {"token": "t"}).status_code == 200
    fil.clear()
    r = rest_vue.post(f"{_apps(monde)}/{account}/test", json={},
                      headers=_en_tant_que(VENTE, monde["org"]))
    assert r.status_code == 200, r.text
    if reglage == "off":
        assert r.json()["ok"] is True and fil and {sub for _, sub in fil} == {None}
        return
    assert (r.json()["ok"], r.json()["code"]) == (False, "mcp_caller_refused")
    _lisible(r.json()["message"])
    assert fil == []
    # The member themself is served, and named.
    assert _tester(rest, monde, account).json()["ok"] is True
    assert {sub for _, sub in fil} == {VENTE}


@pytest.mark.parametrize("scope,sub", [("org", ADMIN), ("member", VENTE)])
@pytest.mark.parametrize("reglage", ["on", "off"])
def test_en_tant_que_importer_un_document(rest, rest_vue, monde, fil, scope, sub, reglage):
    account = f"doc_vue_{scope}_{reglage}"
    fields = {"base_url": "https://crm.example.test", "auth_mode": "bearer", "token": "t",
              "doc_path": "/openapi.json", "caller_header": reglage}
    pose = (_cle_org(rest, monde, account, fields) if scope == "org"
            else _cle_perso(rest, monde, sub, account, fields))
    assert pose.status_code == 200, pose.text
    fil.clear()
    route = f"/api/orgs/{monde['org']}/connectors/api/operations/import"
    corps = {"account": account, "scope": scope, "source": "doc_path"}
    r = rest_vue.post(route, json=corps, headers=_en_tant_que(sub, monde["org"]))
    if reglage == "off":
        assert r.status_code == 200, r.text
        assert fil == [("/openapi.json", None)]
        return
    assert (r.status_code, r.json()["error"]) == (400, "import_failed"), r.text
    _lisible(r.text)
    assert fil == []
    assert rest.post(route, json=corps, headers=_h(sub, monde["org"])).status_code == 200
    assert fil == [("/openapi.json", sub)]
