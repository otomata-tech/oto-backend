"""La reprise d'un partage d'app échu (`capabilities/apps_reprise.py`) : jugée et dite de
la même façon par `oto_resource op=share` et par l'acceptation d'un partage en attente,
contre un PostgreSQL réel."""
from __future__ import annotations

from copy import deepcopy

import pytest

from test_apps_par_l_app_db import (  # noqa: F401 — les fixtures et gestes du banc d'app
    REPRISE, _apps, _ctx, _echoir, _ecrire_le_manifeste, _ligne_du_partage, _partage_liste,
    _partages, _refus, monde)

DIT_AU_BENEFICIAIRE = {"reopened", "app_role", "scoped_tables"}


@pytest.fixture
def courriels(monde, monkeypatch):  # noqa: F811
    """Les courriels de partage (`lien`) et de partage retenu (`retenus`)."""
    from oto_mcp import db
    from oto_mcp import partage_en_attente as P
    from oto_mcp.auth import annuaire
    from oto_mcp.capabilities import resources as R
    partis = {"liens": [], "retenus": []}
    monkeypatch.setattr(annuaire, "magic_url", lambda url, email, **_: url)
    monkeypatch.setattr(P, "_prevenus", {})
    # L'annuaire garantit l'adresse de chaque compte : l'accepter la lit.
    monkeypatch.setattr(annuaire, "logto_user_primary_email",
                        lambda sub, strict=False: (db.get_user(sub) or {}).get("email"))
    monkeypatch.setattr(R.email, "send_resource_shared_email",
                        lambda to, **kw: partis["liens"].append(kw["app_url"]) or True)
    monkeypatch.setattr(R.email, "send_app_share_on_hold_email",
                        lambda to, **kw: partis["retenus"].append({"to": to, **kw}) or True,
                        raising=False)
    return partis


def _partager(m, dest, role):
    from oto_mcp.capabilities import resources as R
    from oto_mcp.capabilities.resources_v2 import ResourceInputV2
    return R._resources(_ctx(m, m["auteur"]), ResourceInputV2(
        op="share", resource_type="app", resource_id=str(m["app"]), role=role, **dest))


def _echu_avec_perimetre(m):
    """Le partage du partenaire (rôle d'app `partner`), borné sur `notes`, puis échu."""
    _apps(m, m["auteur"], op="set_scope", scope={"fiches": {"notes": "secret"}},
          principal_type="user", principal_id=m["partenaire"])
    _echoir(m, "user", m["partenaire"])


def _inviter(m, courriels, role):
    """Un partage en attente vers une adresse sans compte, qui devient ensuite celle du
    partenaire ; rend le jeton du lien."""
    from oto_mcp import db
    adresse = f"nouvelle_{m['partenaire']}@example.test"
    assert _partager(m, {"email": adresse}, role)["pending"] is True
    db.upsert_user(m["partenaire"], email=adresse, email_verified=True)
    return courriels["liens"][-1].rsplit("/", 1)[1]


def _accepter(m, jeton):
    from oto_mcp.capabilities.orgs import invites
    return invites._invite_accept(_ctx(m, m["partenaire"]),
                                  invites.InviteAcceptInput(token=jeton))


def _en_attente(m):
    from oto_mcp import partage_en_attente
    return len(partage_en_attente.lister("app", str(m["app"])))


def _notes_posable(m):
    """La version en ligne laisse `partner` poser `notes` ; rend le manifeste d'avant."""
    from oto_mcp import db
    conforme = db.apps.get(m["app"])["manifest"]
    change = deepcopy(conforme)
    change["tables"]["fiches"]["set"]["notes"] = ["a", "b"]
    change["roles"]["partner"]["tables"]["fiches"]["fields"] = ["name", "status", "notes"]
    _ecrire_le_manifeste(m, change)
    return conforme


def _exiger(monkeypatch):
    from oto_mcp.capabilities import apps as A
    monkeypatch.setenv(A.ENV_STANDARD_EXIGE, "1")


@pytest.mark.parametrize("role", ("viewer", "editor", "manager"))
def test_op_share_juge_le_perimetre_repris_sous_tout_role(monde, monkeypatch, role):  # noqa: F811
    _exiger(monkeypatch)
    m = monde
    _echu_avec_perimetre(m)
    avant = _ligne_du_partage(m)
    conforme = _notes_posable(m)
    dest = {"email": f"{m['partenaire']}@example.test"}
    _partager(m, {"org_id": m["org_p"]}, "contributor")      # l'app est exposée
    e = _refus(_partager, m, dest, role)
    assert (e.status, e.code) == (400, "app_security_standard")
    assert [(v["rule"], v["field"]) for v in e.details["violations"]] == [
        ("scope_field_write", "notes")]
    assert _ligne_du_partage(m) == avant
    _ecrire_le_manifeste(m, conforme)
    out = _partager(m, dest, role)
    assert (out["role"], out["reopened"], out["app_role"], out["scope"]) == (
        role, True, "partner", {"fiches": {"notes": "secret"}})


def test_op_share_en_voir_ne_juge_pas_une_app_que_rien_n_expose(monde, monkeypatch):  # noqa: F811
    _exiger(monkeypatch)
    m = monde
    _echu_avec_perimetre(m)
    _notes_posable(m)
    out = _partager(m, {"email": f"{m['partenaire']}@example.test"}, "viewer")
    assert out["reopened"] is True


def test_op_share_en_voir_ne_refuse_que_ce_que_la_reprise_ajoute(monde, monkeypatch):  # noqa: F811
    """Comme `op=set_scope` : une app exposée déjà hors du standard pour une autre raison
    n'empêche pas de reprendre un périmètre qui n'y ajoute rien."""
    from oto_mcp import db
    from oto_mcp.capabilities import apps_garde_fous as G
    m = monde
    _echu_avec_perimetre(m)
    _partager(m, {"org_id": m["org_p"]}, "contributor")
    sans_roles = {k: v for k, v in db.apps.get(m["app"])["manifest"].items()
                  if k not in ("roles", "default_role", "role_order")}
    _ecrire_le_manifeste(m, sans_roles)
    assert G.violations(sans_roles, [])
    _exiger(monkeypatch)
    out = _partager(m, {"email": f"{m['partenaire']}@example.test"}, "viewer")
    assert out["reopened"] is True


def test_qui_modifie_l_app_n_a_aucun_tableau_borne(monde, courriels):  # noqa: F811
    m = monde
    _echu_avec_perimetre(m)
    out = _accepter(m, _inviter(m, courriels, "editor"))
    assert (out["reopened"], out["app_role"], out["scoped_tables"]) == (True, "partner", None)


@pytest.mark.parametrize("role", ("viewer", "contributor"))
def test_l_acceptation_reprend_le_partage_echu_et_le_dit(monde, courriels, role):  # noqa: F811
    from oto_mcp.capabilities.orgs.invites import InvitationAccepted
    m = monde
    _echu_avec_perimetre(m)
    avant = _ligne_du_partage(m)
    jeton = _inviter(m, courriels, role)
    out = _accepter(m, jeton)
    assert DIT_AU_BENEFICIAIRE <= set(InvitationAccepted.model_fields)
    assert {k: out[k] for k in DIT_AU_BENEFICIAIRE} == {
        "reopened": True, "app_role": "partner", "scoped_tables": ["fiches"]}
    # Ni la colonne ni la valeur du périmètre : son rôle ne lui montre pas `notes`.
    assert "notes" not in repr(out) and "secret" not in repr(out)
    apres = _ligne_du_partage(m)
    assert (apres["role"], apres["app_role"], apres["app_scope"], apres["expires_at"]) == (
        role, "partner", avant["app_scope"], None)
    # Qui gouverne l'app lit la même chose qu'après un partage direct.
    g = _partage_liste(m, m["partenaire"])
    assert (g["app_role"], g["scope"]) == ("partner", {"fiches": {"notes": "secret"}})
    assert _apps(m, m["auteur"], op="roles")["expired_grants"] == []
    # Répétée, l'acceptation ne reprend plus rien.
    assert not DIT_AU_BENEFICIAIRE & set(_accepter(m, jeton))


def test_l_acceptation_sans_partage_echu_ne_dit_aucune_reprise(monde, courriels):  # noqa: F811
    from oto_mcp import ownership
    m = monde
    jeton = _inviter(m, courriels, "viewer")                 # partage vivant
    assert not DIT_AU_BENEFICIAIRE & set(_accepter(m, jeton))
    ownership.revoke("app", str(m["app"]), "user", m["partenaire"])
    _echoir(m, "user", m["gerant"])                          # l'échu d'un autre
    from oto_mcp import db
    db.upsert_user(m["partenaire"], email=f"{m['partenaire']}@example.test",
                   email_verified=True)
    jeton = _inviter(m, courriels, "viewer")
    out = _accepter(m, jeton)
    assert out["resource_role"] == "viewer" and not DIT_AU_BENEFICIAIRE & set(out)


def test_les_tableaux_que_l_app_ne_montre_pas_ne_se_disent_pas(monde, courriels):  # noqa: F811
    from oto_mcp import db
    m = monde
    _echu_avec_perimetre(m)
    manifest = deepcopy(db.apps.get(m["app"])["manifest"])
    manifest["roles"]["partner"]["tables"] = {}
    _ecrire_le_manifeste(m, manifest)
    out = _accepter(m, _inviter(m, courriels, "viewer"))
    assert out["reopened"] is True and out["scoped_tables"] is None


@pytest.mark.parametrize("role", ("viewer", "contributor"))
def test_l_acceptation_que_le_standard_refuse_reste_en_attente(monde, courriels,  # noqa: F811
                                                               monkeypatch, role):
    """Le même jugement que le partage direct : rien d'écrit, invitation gardée, un code
    sans détail pour la personne invitée, le motif pour l'émetteur."""
    _exiger(monkeypatch)
    m = monde
    _echu_avec_perimetre(m)
    avant = _ligne_du_partage(m)
    _partager(m, {"org_id": m["org_p"]}, "contributor")
    jeton = _inviter(m, courriels, role)
    conforme = _notes_posable(m)
    for _ in range(2):
        e = _refus(_accepter, m, jeton)
        assert (e.status, e.code) == (409, "app_pending_security_fix")
        assert e.message == ("Ce partage d'app n'est pas encore disponible : réessaie "
                             "plus tard.") and not e.details
    assert _ligne_du_partage(m) == avant and _en_attente(m) == 1
    [courriel] = courriels["retenus"]
    assert courriel["to"] == f"{m['auteur']}@example.test" and courriel["reopens"] is True
    _ecrire_le_manifeste(m, conforme)
    assert _accepter(m, jeton)["reopened"] is True and _en_attente(m) == 0


def test_une_app_hors_standard_sans_reprise_garde_son_motif(monde, courriels,  # noqa: F811
                                                            monkeypatch):
    from oto_mcp import db, ownership
    m = monde
    ownership.revoke("app", str(m["app"]), "user", m["partenaire"])
    jeton = _inviter(m, courriels, "contributor")
    _ecrire_le_manifeste(m, {k: v for k, v in db.apps.get(m["app"])["manifest"].items()
                             if k not in ("roles", "default_role", "role_order")})
    _exiger(monkeypatch)
    assert _refus(_accepter, m, jeton).code == "app_pending_security_fix"
    assert [c["reopens"] for c in courriels["retenus"]] == [False]


def test_les_deux_chemins_ecrivent_le_meme_partage(monde, courriels):  # noqa: F811
    m = monde
    lignes = []
    for chemin in ("direct", "acceptation"):
        _echu_avec_perimetre(m) if chemin == "direct" else _echoir(m, "user", m["partenaire"])
        if chemin == "direct":
            out = _partager(m, {"email": f"{m['partenaire']}@example.test"}, "viewer")
            assert REPRISE <= set(out)
        else:
            _accepter(m, _inviter(m, courriels, "viewer"))
        ligne = _ligne_du_partage(m)
        lignes.append({k: ligne[k] for k in ("role", "app_role", "app_scope", "expires_at")})
    assert lignes[0] == lignes[1]
