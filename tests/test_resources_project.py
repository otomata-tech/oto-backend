"""oto_resource (ADR 0030) généralisé au type `project` : list/get type-aware
(transfer/share/unshare étaient déjà génériques via le seam ownership).
"""
import pytest
from pydantic import ValidationError

from oto_mcp import ownership
from oto_mcp.capabilities import resources as R
from oto_mcp.capabilities import resources_v2 as V2
from oto_mcp.capabilities._types import AuthzDenied, ResolvedCtx

CTX = ResolvedCtx(sub="u1", org_id=None)
PROW = {"id": 7, "name": "Proj", "owner_type": "user", "owner_id": "u1",
        "archived_at": None, "created_at": "2026-06-30"}


def _wire(monkeypatch):
    monkeypatch.setattr(R.access, "is_platform_operator", lambda sub: False)
    monkeypatch.setattr(R.ownership, "accessor_scope", lambda sub: ownership.AccessorScope(sub, [], []))
    monkeypatch.setattr(R.roles, "is_org_admin", lambda sub, oid: False)
    monkeypatch.setattr(R.roles, "is_platform_admin", lambda sub: False)   # garde-fou anti-lockout
    monkeypatch.setattr(R.db, "get_user", lambda sub: {"email": "u1@x.co"})
    # transfert = re-gardé sur can_transfer dans le handler (ADR 0048) — l'acteur possède PROW.
    monkeypatch.setattr(R.ownership, "can_transfer", lambda sub, rt, rid: True)


def test_project_is_supported():
    assert "project" in R._OPS


def test_list_projects(monkeypatch):
    _wire(monkeypatch)
    monkeypatch.setattr(R.db, "list_projects_for_owners", lambda owners: [PROW])
    out = R._resources(CTX, R.ResourceInput(op="list", resource_type="project"))
    assert out["resource_type"] == "project"
    r = out["resources"][0]
    assert r["resource_id"] == "7" and r["name"] == "Proj" and r["owner_label"] == "u1@x.co"


def test_get_project_with_grants(monkeypatch):
    _wire(monkeypatch)
    monkeypatch.setattr(R.db, "get_project_by_id", lambda i: PROW if i == 7 else None)
    monkeypatch.setattr(R.ownership, "list_grants", lambda rt, rid: [])
    monkeypatch.setattr(R.partage_en_attente, "lister", lambda kind, rid: [])  # hors base
    monkeypatch.setattr(R.heritage, "modes_du_projet", lambda pid: {})   # #480, hors base
    out = R._resources(CTX, R.ResourceInput(op="get", resource_type="project", resource_id="7"))
    assert out["name"] == "Proj" and out["grants"] == []


def test_transfer_routes_generically(monkeypatch):
    _wire(monkeypatch)
    monkeypatch.setattr(R.db, "get_users_by_email", lambda e: [{"sub": "u2", "email": e}])
    seen = {}
    monkeypatch.setattr(R.ownership, "transfer",
                        lambda rt, rid, ot, oid: seen.update(rt=rt, rid=rid, ot=ot, oid=oid))
    # Cession à un TIERS (u2) = perte de contrôle → le garde-fou exige confirm_transfer.
    out = R._resources(CTX, R.ResourceInput(op="transfer", resource_type="project",
                                            resource_id="7", new_owner_email="u2@x.co",
                                            confirm_transfer=True))
    assert seen == {"rt": "project", "rid": "7", "ot": "user", "oid": "u2"} and out["ok"]


def test_transfer_to_own_org(monkeypatch):
    _wire(monkeypatch)
    # Transfert vers une org que j'ADMINISTRE → je garde le contrôle, aucune confirmation.
    monkeypatch.setattr(R.roles, "is_org_member", lambda sub, oid: oid == 35)
    monkeypatch.setattr(R.roles, "is_org_admin", lambda sub, oid: oid == 35)
    monkeypatch.setattr(R.org_store, "get_org", lambda oid: {"name": "acme"})
    seen = {}
    monkeypatch.setattr(R.ownership, "transfer",
                        lambda rt, rid, ot, oid: seen.update(rt=rt, rid=rid, ot=ot, oid=oid))
    out = R._resources(CTX, R.ResourceInput(op="transfer", resource_type="project",
                                            resource_id="7", new_owner_org=35))
    assert seen == {"rt": "project", "rid": "7", "ot": "org", "oid": "35"}
    assert out["ok"] and out["new_owner"] == "acme"


def test_transfer_loss_of_control_requires_confirmation(monkeypatch):
    """Cession à un tiers sans confirm_transfer → 409 confirm_loss_of_control, aucun
    transfert effectué (le garde-fou coupe AVANT ownership.transfer)."""
    _wire(monkeypatch)
    monkeypatch.setattr(R.db, "get_users_by_email", lambda e: [{"sub": "u2", "email": e}])
    called = {"n": 0}
    monkeypatch.setattr(R.db, "get_project_by_id", lambda i: PROW)
    monkeypatch.setattr(R.ownership, "transfer", lambda *a: called.update(n=called["n"] + 1))
    with pytest.raises(AuthzDenied) as e:
        R._resources(CTX, R.ResourceInput(op="transfer", resource_type="project",
                                          resource_id="7", new_owner_email="u2@x.co"))
    assert e.value.code == "confirm_loss_of_control" and e.value.status == 409
    assert called["n"] == 0


def test_transfer_to_unadmined_org_requires_confirmation(monkeypatch):
    """Transfert vers une org dont on est simple membre (pas admin) → perte de contrôle
    (on ne pourra plus re-transférer) → confirmation exigée."""
    _wire(monkeypatch)
    monkeypatch.setattr(R.roles, "is_org_member", lambda sub, oid: oid == 35)  # membre, pas admin
    monkeypatch.setattr(R.org_store, "get_org", lambda oid: {"name": "acme"})
    monkeypatch.setattr(R.db, "get_project_by_id", lambda i: PROW)
    monkeypatch.setattr(R.ownership, "transfer", lambda *a: None)
    with pytest.raises(AuthzDenied) as e:
        R._resources(CTX, R.ResourceInput(op="transfer", resource_type="project",
                                          resource_id="7", new_owner_org=35))
    assert e.value.code == "confirm_loss_of_control"


def test_transfer_to_org_requires_membership(monkeypatch):
    _wire(monkeypatch)
    monkeypatch.setattr(R.roles, "is_org_member", lambda sub, oid: False)
    with pytest.raises(AuthzDenied) as e:
        R._resources(CTX, R.ResourceInput(op="transfer", resource_type="project",
                                          resource_id="7", new_owner_org=99))
    assert e.value.code == "not_org_member"


# ── Transfert vers une ÉQUIPE : elle doit être de l'org du projet ─────────────
# Le seam réel (`ownership.transfer`) tourne ; seuls le store et l'org des équipes
# sont doublés. L'org du projet se lit sur son propriétaire (org_origin.org_of).

_GROUP_ORG = {4: 35, 9: 77}   # équipe 4 ∈ org 35 ; équipe 9 ∈ org 77


def _wire_group_transfer(monkeypatch, row):
    _wire(monkeypatch)
    # L'ancien propriétaire garde un partage nominatif : sa maison (org perso) existe
    # déjà — sans cette doublure, `ownership.maison_du_partage` la lirait en base.
    monkeypatch.setattr(ownership.org_store, "home_org", lambda sub: 1)
    monkeypatch.setattr(R.roles, "can_read_group", lambda sub, gid: True)
    monkeypatch.setattr(R.roles, "can_admin_group", lambda sub, gid: True)  # garde le contrôle
    monkeypatch.setattr(R.group_store, "get_group",
                        lambda gid: {"id": gid, "name": f"g{gid}", "org_id": _GROUP_ORG[gid]})
    monkeypatch.setattr(ownership.group_store, "org_ids_of_groups",
                        lambda gids: {g: _GROUP_ORG[g] for g in gids if g in _GROUP_ORG})
    monkeypatch.setattr(ownership.db, "get_project_by_id", lambda pid: row)
    seen = []
    monkeypatch.setattr(ownership.db, "reparent_project",
                        lambda pid, nt, ni, context_org_id=None: seen.append((pid, nt, ni)))
    monkeypatch.setattr(ownership.db, "revoke_resource_grant", lambda *a: False)
    monkeypatch.setattr(ownership.db, "grant_resource", lambda *a, **k: None)
    return seen


@pytest.mark.parametrize("row", [
    {"id": 7, "owner_type": "org", "owner_id": "35"},
    {"id": 7, "owner_type": "group", "owner_id": "4"},
    {"id": 7, "owner_type": "user", "owner_id": "u1", "context_org_id": 35},
])
def test_transfer_vers_une_equipe_de_la_meme_org(monkeypatch, row):
    seen = _wire_group_transfer(monkeypatch, row)
    out = R._resources(CTX, R.ResourceInput(op="transfer", resource_type="project",
                                            resource_id="7", new_owner_group=4))
    assert out["ok"] and seen == [(7, "group", "4")]


@pytest.mark.parametrize("row", [
    {"id": 7, "owner_type": "org", "owner_id": "35"},
    {"id": 7, "owner_type": "group", "owner_id": "4"},
    {"id": 7, "owner_type": "user", "owner_id": "u1", "context_org_id": 35},
])
def test_transfer_vers_une_equipe_d_une_autre_org_refuse(monkeypatch, row):
    """Un acteur membre des deux orgs rangeait un projet de l'org 35 dans une équipe
    de l'org 77. Refus nommé, rien n'est re-parenté."""
    seen = _wire_group_transfer(monkeypatch, row)
    with pytest.raises(AuthzDenied) as e:
        R._resources(CTX, R.ResourceInput(op="transfer", resource_type="project",
                                          resource_id="7", new_owner_group=9))
    assert (e.value.status, e.value.code) == (403, "group_outside_resource_org")
    assert seen == []


def test_unknown_type():
    """Surface HÉRITÉE : le refus reste dans le handler, et garde son code nommé.

    #659 l'avait déplacé sur l'entrée (`Literal`), ce qui suppose de retirer le défaut
    du champ — donc de casser les appelants qui l'omettent. Le lot a été reverté
    (#774) : ici, `resource_type` est un `str` libre, la famille inconnue atteint
    `_check_type`, et le client reçoit toujours la liste des types acceptés.
    """
    with pytest.raises(AuthzDenied) as e:
        R._resources(CTX, R.ResourceInput(op="list", resource_type="nope"))
    assert e.value.code == "unsupported_resource_type"


def test_unknown_type_sur_la_surface_stricte_est_refuse_a_la_validation():
    """Surface STRICTE : le même refus, une couche plus tôt. `resource_type` y est un
    `Literal`, donc l'entrée est rejetée avant le handler — mêmes égards que `op`. Ce
    que le client perd en message nommé, le contrat le lui rend : l'énuméré est publié
    dans le schéma, donc lisible AVANT d'appeler."""
    with pytest.raises(ValidationError):
        V2.ResourceInputV2(op="list", resource_type="nope")


# ── ADR 0048 : « Partager » unifié (audience × rôle) ──────────────────────────

def test_share_role_manager_grants_manager(monkeypatch):
    _wire(monkeypatch)
    monkeypatch.setattr(R.db, "get_users_by_email", lambda e: [{"sub": "u2", "email": e}])
    monkeypatch.setattr(R.db, "get_user", lambda sub: {"email": "u2@x.co"})
    monkeypatch.setattr(R.email, "send_resource_shared_email", lambda *a, **k: True)
    seen = {}
    monkeypatch.setattr(R.ownership, "grant",
                        lambda rt, rid, pt, pid, perm=None, granted_by=None, role=None, ttl_days=None,
                        clear_expiry=False:
                        seen.update(rt=rt, pid=pid, role=role, perm=perm))
    out = R._resources(CTX, R.ResourceInput(op="share", resource_type="project",
                                            resource_id="7", email="u2@x.co", role="manager"))
    assert seen["role"] == "manager" and out["role"] == "manager"
    assert out["permission"] == "write"   # manager ⇒ write (plan contenu)


def test_share_legacy_permission_maps_to_role(monkeypatch):
    _wire(monkeypatch)
    monkeypatch.setattr(R.db, "get_users_by_email", lambda e: [{"sub": "u2", "email": e}])
    monkeypatch.setattr(R.db, "get_user", lambda sub: {"email": "u2@x.co"})
    monkeypatch.setattr(R.email, "send_resource_shared_email", lambda *a, **k: True)
    seen = {}
    monkeypatch.setattr(R.ownership, "grant",
                        lambda rt, rid, pt, pid, perm=None, granted_by=None, role=None, ttl_days=None,
                        clear_expiry=False:
                        seen.update(role=role))
    R._resources(CTX, R.ResourceInput(op="share", resource_type="project",
                                      resource_id="7", email="u2@x.co", permission="read"))
    assert seen["role"] == "viewer"   # read → viewer (rétro-compat)


def test_share_audience_public_publishes(monkeypatch, session_de_personne):
    _wire(monkeypatch)
    row = {"id": 7, "name": "Proj", "owner_type": "org", "owner_id": "42",
           "mcp_tools": ["fr_search"], "mcp_access": "off"}
    monkeypatch.setattr(R.db, "get_project_by_id", lambda i: row)
    # L'acteur est membre de l'org propriétaire (#1176, banc sur base réelle :
    # `test_publication_exige_appartenance_1176.py`).
    monkeypatch.setattr(R.ownership, "can_publish", lambda sub, t, rid: True)
    from oto_mcp.capabilities import projects as P
    seen = {}
    monkeypatch.setattr(P, "publish_project_mcp",
                        lambda ctx, r, **kw: seen.update(ctx=ctx, **kw) or {"ok": True})
    personne = ResolvedCtx(sub="u1", org_id=None, channel="rest")
    out = R._resources(personne, R.ResourceInput(op="share", resource_type="project",
                                            resource_id="7", audience="public"))
    assert seen["ctx"] is personne
    assert seen["access_mode"] == "anonymous" and seen["mcp_tools"] == ["fr_search"]
    assert out["ok"]


def test_share_audience_private_unpublishes(monkeypatch):
    _wire(monkeypatch)
    monkeypatch.setattr(R.db, "get_project_by_id", lambda i: {"id": 7})
    from oto_mcp.capabilities import projects as P
    seen = {}
    monkeypatch.setattr(P, "unpublish_project_mcp",
                        lambda sub, pid: seen.update(sub=sub, pid=pid) or {"ok": True})
    R._resources(CTX, R.ResourceInput(op="share", resource_type="project",
                                      resource_id="7", audience="private"))
    assert seen["pid"] == 7


def test_share_audience_public_rejected_for_datastore(monkeypatch):
    _wire(monkeypatch)
    with pytest.raises(AuthzDenied) as e:
        R._resources(CTX, R.ResourceInput(op="share", resource_type="datastore_namespace",
                                          resource_id="7", audience="secret"))
    assert e.value.code == "publication_unsupported"


# ── ADR 0068 §4 : le partage laisse une trace d'observation ───────────────────

def test_un_partage_par_un_AGENT_est_observe(monkeypatch):
    """⚠️ Ce banc existe parce que celui du seam isolé ne suffisait pas. Le premier
    branchement de `_portee.observer` ici passait `rtype`, une variable qui n'existe
    pas dans ce scope — huit bancs de partage sont tombés sur un `NameError` que neuf
    bancs verts sur le seam n'avaient pas vu. Un seam testé seul prouve qu'il marche,
    jamais qu'on l'a appelé correctement."""
    _wire(monkeypatch)
    monkeypatch.setattr(R.db, "get_users_by_email", lambda e: [{"sub": "u2", "email": e}])
    monkeypatch.setattr(R.db, "get_user", lambda sub: {"email": "u2@x.co"})
    monkeypatch.setattr(R.email, "send_resource_shared_email", lambda *a, **k: True)
    monkeypatch.setattr(R.ownership, "grant", lambda *a, **k: None)
    vues: list[dict] = []
    monkeypatch.setattr(R._portee.db_portee, "enregistrer_elargissement",
                        lambda **kw: vues.append(kw) or 1)
    from oto_mcp.capabilities._types import ResolvedCtx
    agent = ResolvedCtx(sub=CTX.sub, org_id=CTX.org_id, channel="mcp")
    R._resources(agent, R.ResourceInput(op="share", resource_type="project",
                                        resource_id="7", email="u2@x.co"))
    assert len(vues) == 1, "un partage fait par un agent doit laisser une trace"
    l = vues[0]
    assert l["ressource_type"] == "project" and l["ressource_id"] == "7"
    assert l["vers"] == "person" and l["immediat"] is False
    assert "u2@x.co" in str(l["cible"])


def test_le_MEME_partage_depuis_le_dashboard_n_observe_rien(monkeypatch):
    """La face REST est celle où un humain clique : il vient de faire le geste."""
    _wire(monkeypatch)
    monkeypatch.setattr(R.db, "get_users_by_email", lambda e: [{"sub": "u2", "email": e}])
    monkeypatch.setattr(R.db, "get_user", lambda sub: {"email": "u2@x.co"})
    monkeypatch.setattr(R.email, "send_resource_shared_email", lambda *a, **k: True)
    monkeypatch.setattr(R.ownership, "grant", lambda *a, **k: None)
    vues: list[dict] = []
    monkeypatch.setattr(R._portee.db_portee, "enregistrer_elargissement",
                        lambda **kw: vues.append(kw) or 1)
    from oto_mcp.capabilities._types import ResolvedCtx
    humain = ResolvedCtx(sub=CTX.sub, org_id=CTX.org_id, channel="rest")
    R._resources(humain, R.ResourceInput(op="share", resource_type="project",
                                         resource_id="7", email="u2@x.co"))
    assert vues == []
