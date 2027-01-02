"""Une invitation au rang d'admin (d'org ou d'équipe) s'accepte avec l'adresse invitée.

Vrai PostgreSQL ; l'annuaire, service réseau, est doublé. Une invitation de membre reste
acceptée par qui tient le lien.
"""
from __future__ import annotations

import types
import uuid

import pytest

from oto_mcp import inscriptions, tenancy
from oto_mcp.api import base
from oto_mcp.auth import annuaire
from oto_mcp.capabilities import registry
from oto_mcp.capabilities._types import AuthzDenied, ResolvedCtx
from oto_mcp.capabilities.orgs import invites


@pytest.fixture
def monde(live, monkeypatch):
    """Une org, son équipe, et un compte dont l'annuaire garantit `m.annuaire`."""
    from oto_mcp import db, group_store, org_store
    u = uuid.uuid4().hex[:8]
    admin = f"admin_{u}"
    db.upsert_user(admin, email=f"{admin}@example.test")
    org = org_store.create_org(f"org_{u}", created_by=admin)
    org_store.add_org_member(org, admin, "org_admin")
    m = types.SimpleNamespace(admin=admin, org=org, sub=f"compte_{u}",
                              email=f"compte_{u}@example.test",
                              equipe=group_store.create_group(org, f"eq_{u}", created_by=admin))
    m.annuaire = m.email
    db.upsert_user(m.sub, email=m.email)

    def primaire(sub, *, strict=False):
        if isinstance(m.annuaire, Exception):
            raise m.annuaire
        return m.annuaire
    monkeypatch.setattr(annuaire, "logto_user_primary_email", primaire)
    monkeypatch.setattr(base, "email_verifie_de", lambda sub: None)
    return m


def _inviter(m, email, *, equipe=False, role=None):
    from oto_mcp import org_store
    kw = {"group_id": m.equipe, "group_role": role or "group_admin"} if equipe else {}
    return org_store.create_invitation(
        m.org, email, "org_member" if equipe else role or "org_admin", m.admin, **kw)[1]


def _accepter(m, jeton):
    return invites._invite_accept(ResolvedCtx(sub=m.sub, org_id=None),
                                  invites.InviteAcceptInput(token=jeton))


def _refusee(m, jeton, code):
    from oto_mcp import org_store
    with pytest.raises(AuthzDenied) as e:
        _accepter(m, jeton)
    assert (e.value.status, e.value.code) == (403, code)
    assert org_store.get_org_role(m.org, m.sub) is None
    assert org_store.get_invitation_by_token(jeton) is not None     # elle reste en attente


RANGS = pytest.mark.parametrize("equipe", [False, True], ids=["org", "equipe"])


@RANGS
def test_l_adresse_invitee_verifiee_l_accepte(monde, equipe):
    from oto_mcp import group_store, org_store
    out = _accepter(monde, _inviter(monde, monde.email.upper(), equipe=equipe))
    assert out["ok"]
    if equipe:
        assert group_store.get_group_role(monde.equipe, monde.sub) == "group_admin"
    else:
        assert org_store.get_org_role(monde.org, monde.sub) == "org_admin"


@RANGS
def test_une_autre_adresse_est_refusee(monde, equipe):
    _refusee(monde, _inviter(monde, "autre@example.test", equipe=equipe), "not_the_invitee")


@RANGS
def test_une_invitation_sans_adresse_est_refusee(monde, equipe):
    _refusee(monde, _inviter(monde, None, equipe=equipe), "not_the_invitee")


def test_une_adresse_non_verifiee_est_refusee(monde):
    """L'adresse inscrite du compte est la bonne : c'est sa vérification qui manque."""
    monde.annuaire = None
    _refusee(monde, _inviter(monde, monde.email), "email_not_verified")


def test_l_adresse_jugee_est_celle_de_l_annuaire(monde):
    monde.annuaire = "autre@example.test"
    _refusee(monde, _inviter(monde, monde.email), "not_the_invitee")


@pytest.mark.parametrize("email", [None, "autre@example.test"])
@RANGS
def test_une_invitation_de_membre_reste_a_qui_tient_le_lien(monde, equipe, email):
    from oto_mcp import org_store
    monde.annuaire = None
    role = "group_member" if equipe else "org_member"
    assert _accepter(monde, _inviter(monde, email, equipe=equipe, role=role))["ok"]
    assert org_store.get_org_role(monde.org, monde.sub) == "org_member"


def test_rouvrir_le_lien_apres_acceptation_reste_un_succes(monde):
    jeton = _inviter(monde, monde.email)
    _accepter(monde, jeton)
    monde.annuaire = None
    assert _accepter(monde, jeton)["ok"]


# ── D'où vient la vérification quand notre annuaire ne la dit pas ────────────

@pytest.mark.parametrize("panne", [annuaire.AnnuaireIndisponible("x"),
                                   tenancy.ForeignTenantDirectory("x")])
@pytest.mark.parametrize("claim,passe", [(True, True), (False, False), (None, False)])
def test_a_defaut_le_jeton_de_la_requete_la_dit(monde, monkeypatch, panne, claim, passe):
    monde.annuaire = panne
    monkeypatch.setattr(base, "email_verifie_de", lambda sub: claim)
    jeton = _inviter(monde, monde.email)
    if passe:
        assert _accepter(monde, jeton)["ok"]
    else:
        _refusee(monde, jeton, "email_not_verified")


def test_l_annuaire_d_un_autre_tenant_ne_garantit_rien(monde, monkeypatch):
    monde.annuaire = tenancy.ForeignTenantDirectory("x")
    monkeypatch.setattr(base, "email_verifie_de", lambda sub: True)
    monkeypatch.setattr(invites.db, "org_tenant_slug", lambda org: "un-autre")
    _refusee(monde, _inviter(monde, monde.email), "email_not_verified")


# ── La naissance d'un compte par une invitation ──────────────────────────────

@pytest.mark.parametrize("adresse,verifiee,nait", [
    ("la_sienne", True, True), ("la_sienne", False, False), ("autre@example.test", True, False)])
def test_un_compte_ne_nait_admin_qu_avec_l_adresse_invitee(monde, monkeypatch, adresse,
                                                           verifiee, nait):
    from oto_mcp import db, org_store
    monkeypatch.setenv("OTO_SIGNUPS_INVITE_ONLY", "1")
    neuf, email = f"neuf_{monde.sub}", f"neuf_{monde.email}"
    jeton = _inviter(monde, email if adresse == "la_sienne" else adresse)

    def naitre():
        db.upsert_user(neuf, email=email, email_verified=verifiee, par_jeton=True,
                       invitation=jeton)
    if nait:
        naitre()
        assert org_store.get_org_role(monde.org, neuf) == "org_admin"
    else:
        with pytest.raises(inscriptions.InscriptionsFermees):
            naitre()
        assert db.get_user(neuf) is None


# ── L'émission ───────────────────────────────────────────────────────────────

@pytest.mark.parametrize("kw", [{"role": "org_admin"},
                                {"role": "org_member", "group_id": 3,
                                 "group_role": "group_admin"}])
def test_une_invitation_d_admin_se_fait_a_une_adresse(monkeypatch, kw):
    monkeypatch.setattr(invites, "exiger_session", lambda geste: None)
    monkeypatch.setattr(invites.org_store, "create_invitation",
                        lambda *a, **k: pytest.fail("écrite"))
    with pytest.raises(AuthzDenied) as e:
        invites.emit_invitation(ResolvedCtx(sub="s"), org_id=7, email=None, send_email=False,
                                source="org_admin", target_name="x", **kw)
    assert e.value.code == "invalid_email"


@pytest.mark.parametrize("code", ["not_the_invitee", "email_not_verified"])
def test_l_acceptation_declare_ses_refus(code):
    assert (403, code) in {(e.status, e.code) for e in registry.by_key("org.invite.accept").errors}
