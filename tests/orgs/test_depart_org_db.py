"""Quitter une org emporte ce qu'on y avait branché (`db.depart_org`,
`capabilities/orgs/_depart`) — contre PostgreSQL, par les vraies capacités.

1. chaque chose part : l'abonnement dans cette org, les clés et leurs prêts, les comptes
   de messagerie et leurs prêts dans les deux sens, les agents (éteints, à reprendre) ;
2. ce qui reste : l'autre org, les clés personnelles, d'org et d'équipe, le prêt voulu
   vers quelqu'un du dehors ;
3. un fournisseur en panne ne retient ni n'annule le départ ;
4. l'aperçu dit exactement ce que le départ coupe, et se lit par qui de droit.
"""
from __future__ import annotations

import asyncio
import uuid
from types import SimpleNamespace

import pytest

_F = "claude_subscription"
LI, WA = "LINKEDIN", "WHATSAPP"


def _sql(requete, *args):
    from oto_mcp.db._conn import _connect
    with _connect() as conn:
        cur = conn.execute(requete, args)
        return [dict(r) for r in cur.fetchall()] if cur.description else None


def _personne(nom, suffixe):
    from oto_mcp import db
    sub = f"dep-{nom}-{suffixe}"
    db.upsert_user(sub, email=f"{sub}@t.invalid", name=nom.title())
    return sub


@pytest.fixture
def fournisseur(monkeypatch):
    """La clé plateforme de messagerie : retient ce qu'on y supprime, en panne sur demande."""
    from oto_mcp.capabilities import unipile_seats

    class Client:
        def __init__(self):
            self.supprimes, self.panne = [], False

        def delete_account(self, account_id):
            if self.panne:
                raise RuntimeError("fournisseur injoignable")
            self.supprimes.append(account_id)
    c = Client()
    monkeypatch.setattr(unipile_seats, "client_for_seat", lambda: (c, None))
    return c


@pytest.fixture
def m(live, fournisseur, monkeypatch):
    """`part` quitte A et reste dans B. `collegue` n'est que dans A, `deux` dans A et B,
    `dehors` dans aucune des deux."""
    from oto_mcp import group_store, org_store
    monkeypatch.setenv("OTO_MCP_MASTER_KEY", "6" * 64)
    u = uuid.uuid4().hex[:8]
    s = SimpleNamespace(u=u, fournisseur=fournisseur)
    for nom in ("admin", "part", "collegue", "deux", "dehors"):
        setattr(s, nom, _personne(nom, u))
    s.a = org_store.create_org(f"A {u}", created_by=s.admin)
    s.b = org_store.create_org(f"B {u}", created_by=s.admin)
    for org in (s.a, s.b):
        org_store.add_org_member(org, s.admin, "org_admin")
        org_store.add_org_member(org, s.part)
        org_store.add_org_member(org, s.deux)
    org_store.add_org_member(s.a, s.collegue)
    s.equipe = group_store.create_group(s.a, f"equipe-{u}", created_by=s.admin)
    for sub in (s.part, s.collegue):
        group_store.add_group_member(s.equipe, sub)
    s.equipe_b = group_store.create_group(s.b, f"equipe-b-{u}", created_by=s.admin)
    group_store.add_group_member(s.equipe_b, s.deux)
    return s


def _partir(m, org=None):
    from oto_mcp.capabilities.orgs import members as om
    return om._leave_org(SimpleNamespace(sub=m.part), om.LeaveOrgInput(org_id=org or m.a))


def _retirer(m):
    from oto_mcp.capabilities.orgs import members as om
    return om._remove_member(SimpleNamespace(sub=m.admin),
                             om.RemoveMemberInput(org_id=m.a, target=m.part))


def _apercu(m):
    from oto_mcp.capabilities.orgs import members as om
    return om._my_departure(SimpleNamespace(sub=m.part), om.LeaveOrgInput(org_id=m.a))


def _vide(m):
    return {"org_id": m.a, "sub": m.part, "claude": {"shared": False, "used": False},
            "connections": [], "messaging": [], "borrowed_accounts": [], "agents": []}


def _compte(sub, org, account_id, provider=LI, siege=True, slot=""):
    from oto_mcp import db
    db.set_unipile_account(sub, account_id, f"nom {account_id}", org_id=org,
                           provider=provider, platform_seat=siege, slot=slot)


def _operables(sub, provider=LI):
    from oto_mcp import db
    return set(db.granted_accounts_for(sub, provider))


def _vivants(sub, org):
    return {r["account_id"] for r in _sql(
        "SELECT account_id FROM unipile_accounts WHERE sub = %s AND org_id = %s "
        "AND disconnected_at IS NULL", sub, org)}


# ── l'abonnement ─────────────────────────────────────────────────────────────

def test_l_abonnement_quitte_CETTE_org_et_reste_connecte_ailleurs(m):
    from oto_mcp.db import org_subscription_pool as P
    from oto_mcp.db import user_subscriptions as US
    US.upsert_sandbox(m.part, _F, f"sandbox-{m.u}")
    US.marquer_statut(m.part, _F, "connected", ok=True)
    P.poser_prets(m.part, _F, [m.a, m.b])
    US.poser_orgs_servies(m.part, _F, [m.a, m.b])
    assert _apercu(m)["claude"] == {"shared": True, "used": True}
    _partir(m)
    for table in ("user_model_subscription_loans", "user_model_subscription_orgs"):
        assert _sql(f"SELECT org_id FROM {table} WHERE sub = %s", m.part) == [
            {"org_id": m.b}], table
    assert _sql("SELECT statut, sandbox_id FROM user_model_subscriptions WHERE sub = %s",
                m.part) == [{"statut": "connected", "sandbox_id": f"sandbox-{m.u}"}]


# ── les clés ─────────────────────────────────────────────────────────────────

def test_les_cles_de_cette_org_partent_et_seulement_elles(m):
    from oto_mcp import credentials_store as cs
    ici, ailleurs = cs.member_id(m.a, m.part), cs.member_id(m.b, m.part)
    autres = [("member", ailleurs), ("user", m.part), ("org", str(m.a)),
              ("group", str(m.equipe)), ("member", cs.member_id(m.a, m.collegue))]
    for et, eid in [("member", ici), *autres]:
        cs.set_credential(et, eid, "hunter", "k-secret", set_by=m.part)
    cs.set_credential("member", ici, "attio", "k-secret", set_by=m.part)
    cs.set_instance_sharing("member", ici, "hunter", share_side=[f"user:{m.collegue}",
                                                               f"group:{m.equipe}"])
    assert _apercu(m)["connections"] == [{"connector": "attio", "lent": False},
                                         {"connector": "hunter", "lent": True}]
    _retirer(m)
    assert cs.list_credentials("member", ici) == []
    for et, eid in autres:
        assert cs.has_credential(et, eid, "hunter"), (et, eid)
    # L'instance s'archive avec sa clé, et chaque prêt laisse sa reprise au journal.
    assert _sql("SELECT 1 AS un FROM connector_instances WHERE owner_type = 'member' "
                "AND owner_id = %s AND revoked_at IS NULL", ici) == []
    assert _sql("SELECT actor_sub, target, action FROM connector_loan_events "
                "WHERE entity_id = %s ORDER BY target", ici) == [
        {"actor_sub": m.admin, "target": f"group:{m.equipe}", "action": "revoke"},
        {"actor_sub": m.admin, "target": f"user:{m.collegue}", "action": "revoke"}]


@pytest.mark.parametrize("panne", [False, True])
def test_hubspot_se_desinstalle_AVANT_que_la_cle_parte(m, monkeypatch, panne):
    from oto_mcp import credentials_store as cs
    from oto_mcp.auth import hubspot
    ici = cs.member_id(m.a, m.part)
    cs.set_credential("member", ici, "hubspot", "k-secret", set_by=m.part)
    vus = []

    def _desinstalle(et, eid, account=""):
        vus.append((et, eid, cs.has_credential(et, eid, "hubspot")))
        if panne:
            raise hubspot.HubSpotUninstallFailed("injoignable")
    monkeypatch.setattr(hubspot, "uninstall_before_clear", _desinstalle)
    assert _partir(m)["left"] is True
    assert vus == [("member", ici, True)]
    assert not cs.has_credential("member", ici, "hubspot")


# ── les comptes de messagerie ────────────────────────────────────────────────

def test_les_comptes_de_cette_org_se_deconnectent_et_les_sieges_se_rendent(m):
    u = m.u
    _compte(m.part, m.a, f"li-{u}")
    _compte(m.part, m.a, f"li2-{u}", slot=f"li2-{u}")     # un compte ajouté
    _compte(m.part, m.a, f"wa-{u}", provider=WA, siege=False)   # la clé de l'org
    _compte(m.part, m.a, f"commun-{u}", provider="TELEGRAM")
    _compte(m.part, m.b, f"commun-{u}", provider="TELEGRAM")    # adopté dans B
    _compte(m.collegue, m.a, f"col-{u}")
    ap = {x["account_name"]: x["deleted_at_provider"] for x in _apercu(m)["messaging"]}
    assert ap == {f"nom li-{u}": True, f"nom li2-{u}": True, f"nom wa-{u}": False,
                  f"nom commun-{u}": False}
    _partir(m)
    assert _vivants(m.part, m.a) == set()
    assert _vivants(m.part, m.b) == {f"commun-{u}"}
    assert _vivants(m.collegue, m.a) == {f"col-{u}"}
    assert sorted(m.fournisseur.supprimes) == sorted([f"li-{u}", f"li2-{u}"])
    # Déconnexion douce : la preuve de propriété reste.
    assert len(_sql("SELECT 1 AS un FROM unipile_accounts WHERE sub = %s AND org_id = %s",
                    m.part, m.a)) == 4


def test_une_ligne_deja_deconnectee_garde_sa_date(m):
    _compte(m.part, m.a, f"li-{m.u}")
    _sql("UPDATE unipile_accounts SET disconnected_at = '2026-01-01T12:00:00Z' "
         "WHERE sub = %s", m.part)
    assert _apercu(m)["messaging"] == []
    _partir(m)
    (r,) = _sql("SELECT disconnected_at FROM unipile_accounts WHERE sub = %s", m.part)
    assert str(r["disconnected_at"]).startswith("2026-01-01")
    assert m.fournisseur.supprimes == []


def test_un_fournisseur_en_panne_ne_retient_pas_le_depart(m):
    from oto_mcp import org_store
    _compte(m.part, m.a, f"li-{m.u}")
    m.fournisseur.panne = True
    assert _partir(m)["left"] is True
    assert org_store.get_org_role(m.a, m.part) is None
    assert _vivants(m.part, m.a) == set()
    assert _sql("SELECT kind FROM usage_signals WHERE target = %s",
                f"unipile_seat:li-{m.u}") == [{"kind": "billing"}]


def test_une_panne_imprevue_du_siege_ne_fait_pas_echouer_le_depart(m, monkeypatch):
    from oto_mcp.capabilities import unipile_me
    _compte(m.part, m.a, f"li-{m.u}")

    def _casse(*a):
        raise RuntimeError("imprévu")
    monkeypatch.setattr(unipile_me, "_free_platform_seat", _casse)
    assert _retirer(m)["removed"] is True


def test_les_prets_FAITS_par_qui_part_tombent_sauf_vers_le_dehors(m):
    """Le trou d'avant : le compte prêté restait opérable après le départ."""
    from oto_mcp import db
    acc = f"li-{m.u}"
    _compte(m.part, m.a, acc)
    for qui in (m.collegue, m.deux, m.dehors):
        db.set_account_grant(m.part, LI, acc, qui, m.part)
    db.set_account_group_grant(m.part, LI, acc, m.equipe, m.part)
    db.set_operated_account(m.collegue, LI, acc, m.part)
    assert _apercu(m)["messaging"][0]["lent"] is True
    assert _operables(m.collegue) == {acc}
    _partir(m)
    assert _operables(m.collegue) == _operables(m.deux) == set()
    # `deux` partage B avec elle, mais le compte n'y est pas branché : prêt de A, coupé.
    assert _sql("SELECT grantee_sub FROM connector_account_grants WHERE owner_sub = %s",
                m.part) == [{"grantee_sub": m.dehors}]
    assert _sql("SELECT 1 AS un FROM connector_account_group_grants WHERE owner_sub = %s",
                m.part) == []
    assert db.get_operated_account(m.collegue, LI) is None
    # Rebranché ailleurs, le compte ne revient pas à ses anciens collègues.
    _compte(m.part, m.b, f"neuf-{m.u}")
    assert _operables(m.collegue) == _operables(m.deux) == set()


def test_un_pret_tenu_par_une_AUTRE_org_commune_reste(m):
    from oto_mcp import db
    acc = f"li-{m.u}"
    _compte(m.part, m.a, acc)
    _compte(m.part, m.b, acc)
    db.set_account_grant(m.part, LI, acc, m.deux, m.part)
    db.set_account_grant(m.part, LI, acc, m.collegue, m.part)
    db.set_account_group_grant(m.part, LI, acc, m.equipe_b, m.part)
    db.set_operated_account(m.deux, LI, acc, m.part)
    _partir(m)
    assert _operables(m.deux) == {acc}
    assert db.get_operated_account(m.deux, LI)["account_id"] == acc
    assert _operables(m.collegue) == set()
    assert m.fournisseur.supprimes == []


def test_un_compte_branche_dans_une_org_NON_commune_ne_tient_pas_le_pret(m):
    """`deux` partage B avec elle, mais le compte ne vit plus que dans C, où `deux` n'est
    pas : le prêt venait de A, il tombe."""
    from oto_mcp import db, org_store
    acc = f"li-{m.u}"
    c = org_store.create_org(f"C {m.u}", created_by=m.part)
    org_store.add_org_member(c, m.part, "org_admin")
    _compte(m.part, m.a, acc)
    _compte(m.part, c, acc)
    db.set_account_grant(m.part, LI, acc, m.deux, m.part)
    _partir(m)
    assert _operables(m.deux) == set()
    assert _vivants(m.part, c) == {acc} and m.fournisseur.supprimes == []


def test_une_org_commune_ARCHIVEE_ne_tient_pas_le_pret(m):
    from oto_mcp import db, org_store
    acc = f"li-{m.u}"
    _compte(m.part, m.a, acc)
    _compte(m.part, m.b, acc)
    db.set_account_grant(m.part, LI, acc, m.deux, m.part)
    _sql("UPDATE orgs SET archived_at = NOW() WHERE id = %s", m.b)
    assert org_store.remove_org_member(m.a, m.part, actor=m.admin)
    assert _operables(m.deux) == set()


def test_les_prets_RECUS_de_l_org_tombent_et_ceux_du_dehors_restent(m):
    from oto_mcp import db, org_store
    for qui in (m.collegue, m.admin):
        _compte(qui, m.a, f"li-{qui}")
    _compte(m.deux, m.b, f"wa-{m.deux}", provider=WA)       # branché dans B, commune
    c = org_store.create_org(f"C {m.u}", created_by=m.dehors)
    org_store.add_org_member(c, m.dehors, "org_admin")
    _compte(m.dehors, c, f"li-{m.dehors}")
    db.set_account_grant(m.collegue, LI, "x", m.part, m.collegue)
    db.set_account_grant(m.dehors, LI, "x", m.part, m.dehors)
    db.set_account_grant(m.deux, WA, "x", m.part, m.deux)
    db.set_account_group_grant(m.admin, LI, "x", m.equipe, m.admin)   # par l'équipe
    db.set_operated_account(m.part, LI, f"li-{m.collegue}", m.collegue)
    ap = _apercu(m)["borrowed_accounts"]
    assert sorted(x["owner_name"] for x in ap) == ["Admin", "Collegue"]
    _partir(m)
    assert _operables(m.part) == {f"li-{m.dehors}"}
    assert _operables(m.part, WA) == {f"wa-{m.deux}"}
    assert db.get_operated_account(m.part, LI) is None
    # Le prêt à l'équipe est à l'équipe : ceux qui restent le gardent.
    assert f"li-{m.admin}" in _operables(m.collegue)
    assert _vivants(m.collegue, m.a) == {f"li-{m.collegue}"}


# ── les agents ───────────────────────────────────────────────────────────────

def _agent(org, sub, label, **kw):
    from oto_mcp import db
    if kw.get("kind") != "webhook":
        kw.setdefault("cron", "0 8 * * *")
        kw.setdefault("next_due", "2030-01-01T08:00:00Z")
    return db.create_trigger(org, sub, procedure="p", tools=["oto_whoami"], tz="Europe/Paris",
                             label=label, **kw)["id"]


def _agent_lu(i):
    (r,) = _sql("SELECT enabled, sub, updated_by FROM runner_triggers WHERE id = %s", i)
    return r


def test_ses_agents_s_eteignent_et_un_admin_les_reprend(m):
    from oto_mcp import db
    from oto_mcp.capabilities import runner_triggers as rt
    from oto_mcp.capabilities._types import ResolvedCtx
    actif, hook = _agent(m.a, m.part, "actif"), _agent(m.a, m.part, "hook", kind="webhook")
    eteint = _agent(m.a, m.part, "eteint", enabled=False)
    ailleurs, voisin = _agent(m.b, m.part, "ailleurs"), _agent(m.a, m.collegue, "voisin")
    jobs = {t: db.enqueue_job(m.a, "start", sub=m.part,
                              payload={"procedure": "p", "trigger_id": t})["id"]
            for t in (actif, hook)}
    assert _apercu(m)["agents"] == [{"id": actif, "name": "actif"},
                                    {"id": hook, "name": "hook"}]
    _retirer(m)
    for i in (actif, hook):
        assert _agent_lu(i) == {"enabled": False, "sub": m.part, "updated_by": m.admin}
    assert _agent_lu(eteint)["updated_by"] is None, "déjà éteint : pas touché"
    assert _agent_lu(ailleurs)["enabled"] and _agent_lu(voisin)["enabled"]
    # Une occurrence manquée périme, un événement reçu attend le repreneur.
    etats = {t: _sql("SELECT status FROM runner_jobs WHERE id = %s", j)[0]["status"]
             for t, j in jobs.items()}
    assert etats == {actif: "expired", hook: "held"}

    out = asyncio.run(rt._triggers(ResolvedCtx(sub=m.admin, org_id=m.a),
                                   rt.TriggerInput(op="take_over", trigger_id=actif)))
    assert out["previous_owner"] == m.part
    assert _agent_lu(actif)["sub"] == m.admin


# ── tout ou rien, et l'aperçu ────────────────────────────────────────────────

def test_un_nettoyage_qui_echoue_annule_TOUT(m, monkeypatch):
    """Le nettoyage entier se joue, puis casse : la clé (et son instance), l'agent et le
    journal des prêts passent par d'autres modules, et reviennent avec le reste."""
    from oto_mcp import credentials_store as cs, db, org_store
    from oto_mcp.db import org_subscription_pool as P
    from oto_mcp.db import user_subscriptions as US
    ici = cs.member_id(m.a, m.part)
    cs.set_credential("member", ici, "hunter", "k-secret", set_by=m.part)
    cs.set_instance_sharing("member", ici, "hunter", share_side=[f"user:{m.collegue}"])
    US.upsert_sandbox(m.part, _F, f"sandbox-{m.u}")
    P.poser_prets(m.part, _F, [m.a])
    US.poser_orgs_servies(m.part, _F, [m.a])
    _compte(m.part, m.a, f"li-{m.u}")
    db.set_account_grant(m.part, LI, "x", m.collegue, m.part)
    agent = _agent(m.a, m.part, "a")
    avant = _apercu(m)
    vrai, joue = db.depart_org.nettoyer, []

    def _casse(*a, **k):
        vrai(*a, **k)
        joue.append(1)
        raise RuntimeError("base")
    monkeypatch.setattr(db.depart_org, "nettoyer", _casse)
    with pytest.raises(RuntimeError):
        _partir(m)
    assert joue and org_store.get_org_role(m.a, m.part) == "org_member"
    assert _apercu(m) == avant and avant["claude"] == {"shared": True, "used": True}
    assert _sql("SELECT connector FROM connector_instances WHERE owner_type = 'member' "
                "AND owner_id = %s AND connector = 'hunter' AND revoked_at IS NULL",
                ici) == [{"connector": "hunter"}]
    assert _sql("SELECT 1 AS un FROM connector_loan_events WHERE entity_id = %s "
                "AND action = 'revoke'", ici) == []
    assert _agent_lu(agent) == {"enabled": True, "sub": m.part, "updated_by": None}
    assert _operables(m.collegue) == {f"li-{m.u}"}
    assert m.fournisseur.supprimes == [], "rien n'est rendu avant que le départ soit écrit"


def test_l_apercu_VIDE_porte_ses_cinq_parties(m):
    """Le front lit une partie absente comme une lecture ratée : elles y sont toutes."""
    assert _apercu(m) == _vide(m)
    assert _partir(m) == {"ok": True, "org_id": m.a, "left": True}


def test_qui_revient_ne_retrouve_rien(m):
    from oto_mcp import credentials_store as cs, org_store
    cs.set_credential("member", cs.member_id(m.a, m.part), "hunter", "k", set_by=m.part)
    _compte(m.part, m.a, f"li-{m.u}")
    _agent(m.a, m.part, "a")
    _partir(m)
    org_store.add_org_member(m.a, m.part)
    assert _apercu(m) == _vide(m)


class _Verifier:
    async def verify_token(self, token):
        return SimpleNamespace(claims={"sub": token, "email": f"{token}@t.invalid",
                                       "name": token})


def test_l_apercu_servi_par_les_deux_routes(m):
    from starlette.applications import Starlette
    from starlette.testclient import TestClient
    from oto_mcp import credentials_store as cs
    from oto_mcp.api import routes
    client = TestClient(Starlette(routes=routes.make_routes(_Verifier(), mcp_instance=None)))

    def lire(sub, url):
        return client.get(url, headers={"Authorization": f"Bearer {sub}"})
    vide = lire(m.part, f"/api/me/orgs/{m.a}/departure")
    assert (vide.status_code, vide.json()) == (200, _vide(m)), vide.text

    cs.set_credential("member", cs.member_id(m.a, m.part), "hunter", "k-tres-secret",
                      set_by=m.part)
    moi = lire(m.part, f"/api/me/orgs/{m.a}/departure")
    admin = lire(m.admin, f"/api/orgs/{m.a}/members/{m.part}/departure")
    assert moi.status_code == admin.status_code == 200, (moi.text, admin.text)
    assert moi.json() == admin.json()
    assert moi.json()["connections"] == [{"connector": "hunter", "lent": False}]
    assert "k-tres-secret" not in moi.text
    # Un collègue ne lit pas ce que porte un autre ; un non-membre n'a rien à quitter.
    assert lire(m.collegue, f"/api/orgs/{m.a}/members/{m.part}/departure").status_code == 403
    r = lire(m.dehors, f"/api/me/orgs/{m.a}/departure")
    assert (r.status_code, r.json()["error"]) == (404, "not_a_member")
    r = lire(m.admin, f"/api/orgs/{m.a}/members/{m.dehors}/departure")
    assert (r.status_code, r.json()["error"]) == (404, "not_a_member")
