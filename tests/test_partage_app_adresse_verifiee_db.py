"""Le partage en attente d'une app s'accepte avec l'adresse VÉRIFIÉE invitée.

Vrai PostgreSQL ; l'annuaire, service réseau, est doublé. Un essai par cas : bonne adresse
vérifiée, autre adresse, adresse non vérifiée, annuaire en panne.
"""
from __future__ import annotations

import pytest
from test_partage_app_lien_db import _partager, monde  # noqa: F401 — le banc du partage

from oto_mcp import tenancy
from oto_mcp.api import base
from oto_mcp.auth import annuaire
from oto_mcp.capabilities._types import AuthzDenied, ResolvedCtx
from oto_mcp.capabilities.orgs import invites


@pytest.fixture
def invitee(monde, monkeypatch):  # noqa: F811
    """Un compte dont l'adresse ENREGISTRÉE est l'adresse invitée ; l'annuaire et le jeton
    se règlent par essai."""
    from oto_mcp import db
    m = monde
    _partager(m, email=m["invitee"], role="viewer")
    m["jeton"] = m["envois"][0]["app_url"].rsplit("/", 1)[1]
    m["sub"] = f"compte_{m['u']}"
    db.upsert_user(m["sub"], email=m["invitee"])
    m["annuaire"], m["claim"] = m["invitee"], None

    def primaire(sub, *, strict=False):
        if isinstance(m["annuaire"], Exception):
            raise m["annuaire"]
        return m["annuaire"]
    monkeypatch.setattr(annuaire, "logto_user_primary_email", primaire)
    monkeypatch.setattr(base, "email_verifie_de", lambda sub: m["claim"])
    return m


def _accepter(m):
    return invites._invite_accept(ResolvedCtx(sub=m["sub"], org_id=None),
                                  invites.InviteAcceptInput(token=m["jeton"]))


def _acceptee(m):
    from oto_mcp import ownership
    assert _accepter(m)["resource_type"] == "app"
    assert ownership.can_access(m["sub"], "app", str(m["app"]))


def _refusee(m, code):
    from oto_mcp import org_store, ownership
    with pytest.raises(AuthzDenied) as e:
        _accepter(m)
    assert (e.value.status, e.value.code) == (403, code)
    assert not ownership.can_access(m["sub"], "app", str(m["app"]))
    assert org_store.get_invitation_by_token(m["jeton"]) is not None   # reste en attente
    return e.value.message


def test_la_bonne_adresse_verifiee_l_accepte(invitee):
    invitee["annuaire"] = invitee["invitee"].upper()
    _acceptee(invitee)


def test_une_autre_adresse_verifiee_est_refusee(invitee):
    """L'adresse enregistrée est la bonne : c'est l'adresse vérifiée qui juge."""
    invitee["annuaire"] = "autre@example.test"
    assert "connecte-toi avec l'adresse invitée" in _refusee(invitee, "not_the_invitee")


def test_une_adresse_non_verifiee_est_refusee(invitee):
    invitee["annuaire"] = None
    assert "Vérifie-la puis reconnecte-toi" in _refusee(invitee, "email_not_verified")


@pytest.mark.parametrize("claim,passe", [(True, True), (False, False), (None, False)])
def test_annuaire_en_panne_le_jeton_de_la_requete_la_dit(invitee, claim, passe):
    invitee["annuaire"], invitee["claim"] = annuaire.AnnuaireIndisponible("x"), claim
    if passe:
        _acceptee(invitee)
    else:
        _refusee(invitee, "email_not_verified")


def test_l_annuaire_d_un_autre_tenant_ne_garantit_rien(invitee, monkeypatch):
    invitee["annuaire"], invitee["claim"] = tenancy.ForeignTenantDirectory("x"), True
    monkeypatch.setattr(invites.db, "org_tenant_slug", lambda org: "un-autre")
    _refusee(invitee, "email_not_verified")


@pytest.mark.parametrize("verifiee", [True, False])
def test_un_compte_ne_nait_par_un_partage_d_app_qu_avec_l_adresse_verifiee(
        invitee, monkeypatch, verifiee):
    from oto_mcp import db, inscriptions, ownership
    monkeypatch.setenv("OTO_SIGNUPS_INVITE_ONLY", "1")
    neuf = f"neuf_{invitee['u']}"

    def naitre():
        db.upsert_user(neuf, email=invitee["invitee"], email_verified=verifiee,
                       par_jeton=True, invitation=invitee["jeton"])
    if verifiee:
        naitre()
        assert ownership.can_access(neuf, "app", str(invitee["app"]))
    else:
        with pytest.raises(inscriptions.InscriptionsFermees):
            naitre()
        assert db.get_user(neuf) is None


def test_l_acceptation_declare_ses_refus():
    from oto_mcp.capabilities import registry
    refus = {(e.status, e.code) for e in registry.by_key("org.invite.accept").errors}
    assert {(403, "not_the_invitee"), (403, "email_not_verified")} <= refus
