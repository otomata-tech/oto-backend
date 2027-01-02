"""`OTO_SIGNUPS_INVITE_ONLY` : un compte ne naît qu'en acceptant une invitation en attente.

Vrai PostgreSQL : la naissance, l'acceptation, leur annulation et la file des invitations
vivent dans le SQL. Chaque refus a son contraire : le même geste, avec l'invitation, passe.
"""
from __future__ import annotations

import asyncio
import json
import threading
import types
import uuid

import pytest
from starlette.requests import Request

from oto_mcp import inscriptions


@pytest.fixture
def monde(live, monkeypatch):
    """Une org et son admin, nés avant la fermeture ; puis les inscriptions fermées."""
    from oto_mcp import db, org_store
    u = uuid.uuid4().hex[:8]
    admin = f"admin_{u}"
    db.upsert_user(admin, email=f"{admin}@example.test", par_jeton=True)
    org = org_store.create_org(f"org_{u}", created_by=admin)
    org_store.add_org_member(org, admin, "org_admin")
    monkeypatch.setenv("OTO_SIGNUPS_INVITE_ONLY", "1")
    return types.SimpleNamespace(admin=admin, org=org, sub=f"neuf_{u}",
                                 email=f"neuf_{u}@example.test")


def _naitre(m, **kw):
    from oto_mcp import db
    db.upsert_user(m.sub, email=m.email, **{"email_verified": True, "par_jeton": True, **kw})


def _inviter(m, email, **kw):
    from oto_mcp import org_store
    return org_store.create_invitation(kw.pop("org", m.org), email, "org_member", m.admin,
                                       **kw)[1]


def _en_attente(jeton):
    from oto_mcp import org_store
    return org_store.get_invitation_by_token(jeton) is not None


def _accepter(jeton, sub):
    from oto_mcp.capabilities._types import ResolvedCtx
    from oto_mcp.capabilities.orgs import invites
    return invites._invite_accept(ResolvedCtx(sub=sub, org_id=None),
                                  invites.InviteAcceptInput(token=jeton))


def _partager(m, kind, rid, role="viewer"):
    from oto_mcp import partage_en_attente
    return partage_en_attente.creer(resource_type=kind, kind=kind, resource_id=str(rid),
                                    email=m.email, role=role, ttl_days=None,
                                    invited_by=m.admin, nom="x")["token"]


def _projet(m):
    from oto_mcp import db
    return db.create_project("org", str(m.org), "p", created_by=m.admin)


def _app(m, manifeste=None):
    from oto_mcp import db
    app = int(db.apps.create(("org", str(m.org)), m.org, title="A", manifest={}, html="",
                             thumbnail=None, by=m.admin)["id"])
    if manifeste:
        with db._connect() as conn:
            conn.execute("UPDATE apps SET manifest = %s::jsonb WHERE id = %s",
                         (json.dumps(manifeste), app))
    return app


def _ensemble(gestes):
    """Joue les gestes au même instant, chacun dans son fil ; rend le nom de ce que
    chacun a levé, ou « ok »."""
    issues, depart = [None] * len(gestes), threading.Barrier(len(gestes) + 1)

    def jouer(i, geste):
        depart.wait()
        try:
            geste()
            issues[i] = "ok"
        except Exception as e:  # noqa: BLE001 — l'issue EST ce qu'on compare
            issues[i] = type(e).__name__
    fils = [threading.Thread(target=jouer, args=x) for x in enumerate(gestes)]
    for f in fils:
        f.start()
    depart.wait()
    return issues, fils


def test_sans_invitation_aucun_compte_ne_reste(monde):
    from oto_mcp import db, org_store
    with pytest.raises(inscriptions.InscriptionsFermees):
        _naitre(monde)
    assert db.get_user(monde.sub) is None and not org_store.list_orgs_for_user(monde.sub)


def test_ouvertes_par_defaut_et_rouvertes_en_retirant_le_reglage(monde, monkeypatch):
    from oto_mcp import db
    monkeypatch.delenv("OTO_SIGNUPS_INVITE_ONLY")
    jeton = _inviter(monde, "autre@example.test")
    _naitre(monde, invitation=jeton)
    assert db.get_user(monde.sub)
    assert _en_attente(jeton)            # inscription libre : la naissance ne l'accepte pas


def test_l_adresse_verifiee_d_une_invitation_ouvre_le_compte_et_rejoint_l_org(monde):
    from oto_mcp import org_store
    _inviter(monde, monde.email.upper())
    _naitre(monde)
    assert org_store.get_org_role(monde.org, monde.sub) == "org_member"


def test_une_adresse_non_verifiee_ne_designe_pas_l_invitation(monde):
    _inviter(monde, monde.email)
    with pytest.raises(inscriptions.InscriptionsFermees):
        _naitre(monde, email_verified=False)


def test_le_lien_recu_ouvre_le_compte_sous_une_autre_adresse_et_rejoint_l_org(monde):
    from oto_mcp import org_store
    jeton = _inviter(monde, "autre@example.test")
    _naitre(monde, email_verified=False, invitation=jeton)
    assert [o["org_id"] for o in org_store.list_orgs_for_user(monde.sub)] == [monde.org]
    assert not _en_attente(jeton)
    # La page accepte ensuite explicitement, deux fois si on la recharge : le même succès.
    for _ in range(2):
        r = _accepter(jeton, monde.sub)
        assert (r["org_id"], r["active_org"]) == (monde.org, monde.org)
    _naitre(monde, email_verified=False, invitation=jeton)       # et le compte existe


def test_un_lien_n_ouvre_qu_un_compte(monde):
    from oto_mcp import db
    jeton = _inviter(monde, None)
    _naitre(monde, invitation=jeton)
    with pytest.raises(inscriptions.InscriptionsFermees):
        db.upsert_user(monde.sub + "b", email="b@example.test", email_verified=True,
                       par_jeton=True, invitation=jeton)
    assert db.get_user(monde.sub + "b") is None


def test_une_invitation_d_equipe_et_une_de_plateforme(monde):
    from oto_mcp import db, group_store, org_store
    equipe = group_store.create_group(monde.org, "g")
    _naitre(monde, invitation=_inviter(monde, None, group_id=equipe, group_role="group_member"))
    assert group_store.get_group_role(equipe, monde.sub) == "group_member"
    jeton = _inviter(monde, None, org=None, source="platform_admin")
    autre = monde.sub + "p"
    db.upsert_user(autre, email="p@example.test", par_jeton=True, invitation=jeton)
    assert not _en_attente(jeton) and org_store.home_org(autre)      # une maison à elle


@pytest.mark.parametrize("par_lien", [True, False])
def test_un_partage_ouvre_le_compte_et_l_objet_seul(monde, par_lien):
    from oto_mcp import org_store, ownership
    pid = _projet(monde)
    jeton = _partager(monde, "project", pid)
    if par_lien:
        _naitre(monde, email_verified=False, invitation=jeton)
    else:
        _naitre(monde)
    assert ownership.can_access(monde.sub, "project", str(pid))
    assert org_store.get_org_role(monde.org, monde.sub) is None
    assert org_store.home_org(monde.sub) and not _en_attente(jeton)
    assert _accepter(jeton, monde.sub)["resource_id"] == str(pid)


def test_tous_les_partages_de_l_adresse_arrivent_avec_l_invitation_de_l_org(monde):
    from oto_mcp import org_store, ownership
    pids = [_projet(monde), _projet(monde)]
    for pid in pids:
        _partager(monde, "project", pid)
    _inviter(monde, monde.email)
    _naitre(monde)
    assert org_store.get_org_role(monde.org, monde.sub) == "org_member"
    assert all(ownership.can_access(monde.sub, "project", str(p)) for p in pids)


def test_un_partage_d_app_demande_l_adresse_invitee(monde):
    from oto_mcp import db
    jeton = _partager(monde, "app", _app(monde))
    with pytest.raises(inscriptions.InscriptionsFermees):
        db.upsert_user(monde.sub, email="autre-" + monde.email, email_verified=True,
                       par_jeton=True, invitation=jeton)
    assert _en_attente(jeton)
    _naitre(monde, invitation=jeton)
    assert not _en_attente(jeton)


def test_un_partage_d_app_retenu_laisse_entrer_l_adresse_garantie(monde, monkeypatch):
    from oto_mcp import db, partage_en_attente
    from oto_mcp.capabilities import apps
    monkeypatch.setenv(apps.ENV_STANDARD_EXIGE, "1")
    prevenus = []
    monkeypatch.setattr(partage_en_attente, "prevenir_l_emetteur",
                        lambda inv, **_: prevenus.append(db.get_user(monde.sub) is not None))
    app = _app(monde, {"tables": {"t": {"table": "1", "fields": ["x"], "add": ["x"]}}})
    jeton = _partager(monde, "app", app, role="contributor")
    with pytest.raises(inscriptions.InscriptionsFermees):
        _naitre(monde, email_verified=False, invitation=jeton)
    assert prevenus == []
    _naitre(monde, invitation=jeton)
    assert db.get_user(monde.sub) and _en_attente(jeton)
    assert prevenus == [True]                     # une fois, le compte né


@pytest.mark.parametrize("etat", ["archivee", "suspendue"])
def test_une_organisation_fermee_n_ouvre_rien_une_autre_invitation_si(monde, etat):
    from oto_mcp import org_store
    jeton = _inviter(monde, monde.email)
    pid = _projet(monde)
    partage = _partager(monde, "project", pid)
    if etat == "archivee":
        assert org_store.archive_org(monde.org)
    else:
        org_store.suspend_org(monde.org, by=monde.admin, reason="essai")
    for presente in (jeton, partage, None):
        with pytest.raises(inscriptions.InscriptionsFermees):
            _naitre(monde, invitation=presente)
    assert _en_attente(jeton) and _en_attente(partage)
    ouverte = org_store.create_org("ouverte", created_by=monde.admin)
    _inviter(monde, monde.email, org=ouverte)
    _naitre(monde, invitation=jeton)
    assert org_store.get_org_role(ouverte, monde.sub) == "org_member"


def test_une_invitation_retiree_ou_refusee_n_ouvre_rien(monde):
    from oto_mcp import org_store
    i, retire = org_store.create_invitation(monde.org, monde.email, "org_member", monde.admin)
    org_store.revoke_invitation(monde.org, i)
    i, refuse = org_store.create_invitation(monde.org, monde.email, "org_member", monde.admin)
    org_store.mark_invitation_declined(i, monde.admin)
    for presente in (retire, refuse):
        with pytest.raises(inscriptions.InscriptionsFermees):
            _naitre(monde, invitation=presente)


def test_l_acceptation_et_le_compte_restent_ensemble_ou_pas_du_tout(monde, monkeypatch):
    from oto_mcp import db, group_store
    equipe = group_store.create_group(monde.org, "g")
    jeton = _inviter(monde, None, group_id=equipe, group_role="group_member")

    def _casse(*a, **k):
        raise RuntimeError("panne")
    with monkeypatch.context() as c:
        c.setattr(group_store, "set_active_group", _casse)
        with pytest.raises(RuntimeError, match="panne"):
            _naitre(monde, invitation=jeton)
    assert db.get_user(monde.sub) is None and _en_attente(jeton)
    _naitre(monde, invitation=jeton)
    assert db.get_user(monde.sub)


def test_le_second_facteur_d_une_org_se_synchronise_apres_le_commit(monde, monkeypatch):
    """L'annuaire apprend le membre une fois l'adhésion validée, connexion rendue."""
    from oto_mcp import mfa_mirror
    from oto_mcp.db import _conn
    vus = []

    def _sync(org):
        with _conn._get_pool().connection() as autre:      # une AUTRE connexion le voit
            vus.append((org, _conn._transaction_partagee.get(), autre.execute(
                "SELECT 1 AS un FROM org_members WHERE org_id = %s AND sub = %s",
                (org, monde.sub)).fetchone() is not None))
    monkeypatch.setattr(mfa_mirror, "on_membership_changed", _sync)
    _naitre(monde, invitation=_inviter(monde, None))
    assert vus == [(monde.org, None, True)]


def test_des_premieres_requetes_simultanees_recoivent_chacune_leur_refus(monde):
    """D'un même compte ou de plusieurs ; un compte existant reste servi."""
    from oto_mcp import db
    from oto_mcp.db import _conn
    n = _conn.taille_du_pool() + 16
    for subs in ([monde.sub] * n, [f"{monde.sub}_{i}" for i in range(n)]):
        issues, fils = _ensemble([lambda s=s: db.upsert_user(
            s, email=monde.email, email_verified=True, par_jeton=True) for s in subs])
        assert db.get_user(monde.admin)
        for f in fils:
            f.join()
        assert issues == ["InscriptionsFermees"] * n


def test_les_premieres_requetes_simultanees_d_un_invite_passent_toutes(monde):
    """L'écran en envoie plusieurs d'un coup : une fait naître le compte, les autres le
    trouvent né."""
    from oto_mcp import org_store
    jeton = _inviter(monde, "autre@example.test")
    issues, fils = _ensemble([lambda: _naitre(monde, invitation=jeton)] * 12)
    for f in fils:
        f.join()
    assert issues == ["ok"] * 12
    assert org_store.get_org_role(monde.org, monde.sub) == "org_member"


def test_un_meme_lien_presente_ensemble_par_plusieurs_n_en_ouvre_qu_un(monde):
    from oto_mcp import db
    jeton = _inviter(monde, None)
    issues, fils = _ensemble([lambda i=i: db.upsert_user(
        f"{monde.sub}_{i}", par_jeton=True, invitation=jeton) for i in range(12)])
    for f in fils:
        f.join()
    assert sorted(issues) == ["InscriptionsFermees"] * 11 + ["ok"]


def test_un_lien_inconnu_ou_expire_n_ouvre_rien(monde):
    from oto_mcp import db
    jeton = _inviter(monde, monde.email)
    with db._connect() as conn:
        conn.execute("UPDATE org_invitations SET expires_at = NOW() - INTERVAL '1 day' "
                     "WHERE org_id = %s", (monde.org,))
    for presente in (jeton, "inconnu", None):
        with pytest.raises(inscriptions.InscriptionsFermees):
            _naitre(monde, invitation=presente)


def test_un_compte_existant_et_un_geste_interne_ne_sont_pas_concernes(monde):
    from oto_mcp import db
    db.upsert_user(monde.admin, email="nouvelle@example.test", email_verified=True,
                   par_jeton=True)
    assert db.get_user(monde.admin)["email"] == "nouvelle@example.test"
    db.upsert_user(monde.sub)                      # un ajout de membre, pas un jeton présenté
    assert db.get_user(monde.sub)


def test_le_compte_d_un_annuaire_tiers_n_est_pas_concerne(monkeypatch):
    monkeypatch.setenv("OTO_SIGNUPS_INVITE_ONLY", "1")
    assert not inscriptions.fermees_pour("tiers:u1") and inscriptions.fermees_pour("u1")


def _rest(m, **entetes):
    from oto_mcp.api import base

    class _Verifier:
        async def verify_token(self, token):
            return types.SimpleNamespace(claims={"sub": m.sub, "email": m.email,
                                                 "email_verified": True, "iat": 4102444800})
    requete = Request({
        "type": "http", "method": "GET", "path": "/api/me", "query_string": b"",
        "root_path": "", "scheme": "http", "server": ("test", 80), "http_version": "1.1",
        "headers": [(b"authorization", b"Bearer jwt"),
                    *((k.lower().encode(), v.encode()) for k, v in entetes.items())]})
    return asyncio.run(base._authenticate(requete, _Verifier()))


def test_face_rest_403_nomme_puis_le_lien_en_en_tete_ouvre(monde):
    sub, refus = _rest(monde)
    assert sub is None and refus.status_code == 403
    assert json.loads(bytes(refus.body))["error"] == "signups_closed"
    jeton = _inviter(monde, "autre@example.test")
    assert _rest(monde, **{inscriptions.EN_TETE: jeton}) == (monde.sub, None)


@pytest.mark.parametrize("drain", [True, False])
@pytest.mark.parametrize("prealable", [True, False])
def test_face_mcp_juge_la_naissance_drain_arme_ou_non(monde, monkeypatch, drain, prealable):
    import fastmcp.server.dependencies as deps

    from oto_mcp import db
    from oto_mcp.auth import hooks
    monkeypatch.setattr(hooks, "alias_drain_armed", lambda: drain)
    monkeypatch.setattr(deps, "get_access_token", lambda: types.SimpleNamespace(
        claims={"sub": monde.sub, "email": monde.email, "email_verified": True},
        client_id="x"))

    def _identite():
        with hooks.identity_scope():
            if prealable:
                hooks.prime_identity()
            return hooks.current_user_sub_from_token()
    with pytest.raises(inscriptions.InscriptionsFermees):
        _identite()
    assert db.get_user(monde.sub) is None
    _inviter(monde, monde.email)
    assert _identite() == monde.sub and db.get_user(monde.sub)
    if not drain:                       # réglage absent : la face MCP n'écrit rien, comme avant
        monkeypatch.delenv("OTO_SIGNUPS_INVITE_ONLY")
        monkeypatch.setattr(db, "upsert_user", None)
        assert _identite() == monde.sub


def test_face_mcp_chaque_demandeur_recoit_le_meme_refus(monde, monkeypatch):
    import fastmcp.server.dependencies as deps

    from oto_mcp import db
    from oto_mcp.auth import hooks
    monkeypatch.setattr(deps, "get_access_token", lambda: types.SimpleNamespace(
        claims={"sub": monde.sub, "email": monde.email, "email_verified": True},
        client_id="x"))
    vrai, appels = db.upsert_user, []
    monkeypatch.setattr(db, "upsert_user", lambda *a, **k: appels.append(a) or vrai(*a, **k))
    with hooks.identity_scope():
        for demandeur in (hooks.prime_identity, *[hooks.current_user_sub_from_token] * 2):
            with pytest.raises(inscriptions.InscriptionsFermees):
                demandeur()
    assert len(appels) == 1
    _inviter(monde, monde.email)
    with hooks.identity_scope():             # le message suivant rejuge
        assert [hooks.current_user_sub_from_token() for _ in range(2)] == [monde.sub] * 2
    assert len(appels) == 2


def test_la_version_servie_dit_les_inscriptions_fermees_seulement(monkeypatch):
    from starlette.applications import Starlette
    from starlette.routing import Route
    from starlette.testclient import TestClient

    from oto_mcp import version
    from oto_mcp.api import public
    client = TestClient(Starlette(routes=[Route("/v", public.version)]))
    monkeypatch.delenv("OTO_SIGNUPS_INVITE_ONLY", raising=False)
    assert client.get("/v").json() == version.instantane()
    monkeypatch.setenv("OTO_SIGNUPS_INVITE_ONLY", "1")
    assert client.get("/v").json() == {**version.instantane(), "signups": "invite_only"}


def test_face_mcp_refus_du_protocole_sans_nouvelle_tentative(monkeypatch):
    from oto_mcp.mcp_errors import McpError
    from oto_mcp.middleware import account_suspended

    def _refuse():
        raise inscriptions.InscriptionsFermees("u1")

    async def _suite(_):
        raise AssertionError("aucun outil ne doit être atteint")

    monkeypatch.setattr(account_suspended, "current_user_sub_from_token", _refuse)
    with pytest.raises(McpError) as e:
        asyncio.run(account_suspended.AccountSuspendedMiddleware().on_request(None, _suite))
    assert e.value.error.data == {"code": "signups_closed", "retryable": False}


@pytest.mark.parametrize("valeur", ["", "oui", "2"])
def test_un_reglage_illisible_refuse_de_demarrer(monkeypatch, valeur):
    monkeypatch.setenv("OTO_SIGNUPS_INVITE_ONLY", valeur)
    with pytest.raises(RuntimeError, match="OTO_SIGNUPS_INVITE_ONLY"):
        inscriptions.verifier_reglages()
