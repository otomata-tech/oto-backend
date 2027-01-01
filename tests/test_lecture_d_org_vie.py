"""La vie du jeton qui ne fait que lire une org : qui le crée, ce qu'on en voit, ce qui le
coupe, ce que le journal garde, et ce que `transfer-scope` compte."""
from __future__ import annotations

import time
import uuid

import pytest

import _banc_lecture_d_org as banc
from _banc_lecture_d_org import http, monde  # noqa: F401
from oto_mcp import db, org_store, org_suspension
from oto_mcp.auth import token_scopes

ADMIN_EN_SESSION = f"session~{banc.ADMIN}"


def _creer(http, bearer, org, *, chemin="/api/me/tokens", ttl=1, scopes=None, **k):  # noqa: F811
    corps = {"label": "transfert", "scopes": scopes or {"orgs": {str(org): "read"}}, **k}
    if ttl is not None:
        corps["ttl_days"] = ttl
    return banc.appeler(http, bearer, "POST", chemin, corps=corps)


def _lire(http, bearer, org):  # noqa: F811
    return banc.appeler(http, bearer, "GET", "/api/datastores", org=org)


def _raison(r):
    return r.status_code, r.json()["error"]


# ── Création ────────────────────────────────────────────────────────────────

def test_un_admin_cree_le_jeton_et_il_lit(monde, http):  # noqa: F811
    r = _creer(http, ADMIN_EN_SESSION, monde.a)
    assert r.status_code == 201, r.text
    assert _lire(http, r.json()["token"], monde.a).status_code == 200
    ligne = db.verify_api_token(r.json()["token"])
    assert (ligne["sub"], ligne["verrou_org_id"]) == (banc.ADMIN, monde.a)


@pytest.mark.parametrize("ttl", [None, 0, 2, 90, "abc"])
def test_la_duree_est_exigee_et_jamais_rabotee(monde, http, ttl):  # noqa: F811
    assert _raison(_creer(http, ADMIN_EN_SESSION, monde.a, ttl=ttl)) == (
        400, "org_read_token_ttl")


@pytest.mark.parametrize("scopes", [
    {"orgs": {}}, {"orgs": {"{a}": "write"}}, {"orgs": {"{a}": "read", "{b}": "read"}},
    {"orgs": {"Org lue": "read"}}, {"orgs": {"{a}": "read"}, "projects": {"{projet}": "read"}},
    {"orgs": {"{a}": "read"}, "runner": True}, {"orgs": None}, {"orgs": ["{a}"]}])
def test_la_forme_de_la_portee(monde, http, scopes):  # noqa: F811
    import json
    texte = json.dumps(scopes)
    for cle in ("a", "b", "projet"):
        texte = texte.replace("{%s}" % cle, str(getattr(monde, cle)))
    r = _creer(http, ADMIN_EN_SESSION, monde.a, scopes=json.loads(texte))
    assert _raison(r) == (400, "invalid_scopes"), r.text


def test_seul_un_administrateur_par_son_role_cree(monde, http):  # noqa: F811
    """Ni un membre, ni un opérateur de plateforme : le rôle lu est celui de l'org."""
    db.set_user_role(banc.DEHORS, "super_admin")
    try:
        for sub in (banc.MEMBRE, banc.DEHORS):
            assert _raison(_creer(http, f"session~{sub}", monde.a)) == (
                403, "org_admin_required")
    finally:
        db.set_user_role(banc.DEHORS, "member")


def test_une_org_archivee_ne_se_lit_pas(monde, http):  # noqa: F811
    org = org_store.create_org("Org archivée", created_by=banc.ADMIN)
    org_store.add_org_member(org, banc.ADMIN, "org_admin")
    bearer = _creer(http, ADMIN_EN_SESSION, org).json()["token"]
    org_store.archive_org(org)
    assert _raison(_creer(http, ADMIN_EN_SESSION, org)) == (403, "org_admin_required")
    assert _lire(http, bearer, org).json()["details"]["reason"] == "org_scope_role_lost"


def test_une_org_suspendue_refuse_sous_son_propre_code(monde, http):  # noqa: F811
    org = org_store.create_org("Org suspendue", created_by=banc.ADMIN)
    org_store.add_org_member(org, banc.ADMIN, "org_admin")
    bearer = _creer(http, ADMIN_EN_SESSION, org).json()["token"]
    org_store.suspend_org(org, by=banc.ADMIN, reason="essai")
    org_suspension.invalider()
    try:
        r = _lire(http, bearer, org)
        assert (r.status_code, r.json()["error"]) == (403, org_suspension.CODE)
    finally:
        org_store.resume_org(org)
        org_suspension.invalider()


def test_seule_la_session_du_tableau_de_bord_cree(monde, http):  # noqa: F811
    db.upsert_user("u-lit-operateur", email=f"op{banc.DOMAINE}", name="op")
    db.set_user_role("u-lit-operateur", "super_admin")
    emetteur = db.create_api_token(banc.ADMIN, label="émetteur", ttl_days=1, scopes={
        "issue": {"orgs": {str(monde.a): "write"}}})
    for bearer in (f"{ADMIN_EN_SESSION}~autre-application", emetteur):
        r = _creer(http, bearer, monde.a)
        assert r.status_code in (400, 403) and "token" not in r.json(), r.text
    assert _raison(_creer(http, f"{ADMIN_EN_SESSION}~autre-application", monde.a)) == (
        403, "org_read_token_session_required")
    for ordinaire in (db.create_api_token(banc.ADMIN), banc.jeton(monde)):
        assert _creer(http, ordinaire, monde.a).status_code == 403
    vue = banc.appeler(http, "session~u-lit-operateur", "POST", "/api/me/tokens", corps={
        "scopes": {"orgs": {str(monde.a): "read"}}, "ttl_days": 1}, **{
            "x-oto-view-as": banc.ADMIN, "x-oto-view-as-write": "1"})
    assert vue.status_code == 403, vue.text


def test_ni_pour_autrui_ni_en_cle_d_org(monde, http):  # noqa: F811
    db.set_user_role(banc.ADMIN, "super_admin")
    try:
        r = _creer(http, ADMIN_EN_SESSION, monde.a,
                   chemin=f"/api/admin/users/{banc.COLLEGUE}/tokens")
        assert _raison(r) == (400, "invalid_scopes"), r.text
    finally:
        db.set_user_role(banc.ADMIN, "member")
    r = _creer(http, ADMIN_EN_SESSION, monde.a, chemin=f"/api/orgs/{monde.a}/api-keys")
    assert r.status_code == 400 and "token" not in r.json(), r.text


# ── Ce qui le coupe ─────────────────────────────────────────────────────────

def test_ce_qui_le_coupe_vaut_des_la_requete_suivante(monde, http):  # noqa: F811
    echu = banc.jeton(monde, ttl_days=None, ttl_seconds=1)
    time.sleep(1.2)
    assert _lire(http, echu, monde.a).status_code == 401

    revoque = _creer(http, ADMIN_EN_SESSION, monde.a).json()["token"]
    ident = db.verify_api_token(revoque)["token_id"]
    assert banc.appeler(http, ADMIN_EN_SESSION, "DELETE",
                        f"/api/me/tokens/{ident}").status_code == 200
    assert _lire(http, revoque, monde.a).status_code == 401

    db.upsert_user("u-lit-partant", email=f"partant{banc.DOMAINE}", name="partant")
    org_store.add_org_member(monde.a, "u-lit-partant", "org_admin")
    partant = banc.jeton(monde, "u-lit-partant")
    assert _lire(http, partant, monde.a).status_code == 200
    db.suspend_account("u-lit-partant", by=banc.ADMIN, reason="banc")
    assert _lire(http, partant, monde.a).status_code in (401, 403)
    db.resume_account("u-lit-partant")
    assert _lire(http, partant, monde.a).status_code == 200
    org_store.remove_org_member(monde.a, "u-lit-partant")
    assert _lire(http, partant, monde.a).status_code in (401, 403)


# ── Les autres administrateurs ──────────────────────────────────────────────

@pytest.fixture
def autre_admin(monde):  # noqa: F811
    sub = f"u-lit-second-{uuid.uuid4().hex[:6]}"
    db.upsert_user(sub, email=f"{sub}{banc.DOMAINE}", name="Second")
    org_store.add_org_member(monde.a, sub, "org_admin")
    yield sub
    org_store.remove_org_member(monde.a, sub)


def test_un_autre_admin_voit_et_revoque_ce_genre_de_jeton_seulement(  # noqa: F811
        monde, http, autre_admin):
    bearer = _creer(http, ADMIN_EN_SESSION, monde.a).json()["token"]
    ident = db.verify_api_token(bearer)["token_id"]
    ordinaires = [db.verify_api_token(t)["token_id"] for t in (
        db.create_api_token(banc.ADMIN),
        db.create_api_token(banc.ADMIN, scopes={"projects": {str(monde.projet): "read"}}),
        db.create_api_token(banc.ADMIN, verrou_org=True, verrou_org_id=monde.a),
        banc.jeton(monde, org=monde.b))]
    liste = f"/api/orgs/{monde.a}/read-tokens"
    r = banc.appeler(http, f"session~{autre_admin}", "GET", liste)
    vus = {t["id"]: t for t in r.json()["tokens"]}
    assert ident in vus and not set(vus) & set(ordinaires)
    assert vus[ident]["created_by"] == banc.ADMIN and vus[ident]["expires_at"]
    assert bearer not in r.text and bearer[:12] not in r.text
    for autre in ordinaires:
        assert _raison(banc.appeler(http, f"session~{autre_admin}", "DELETE",
                                    f"{liste}/{autre}")) == (404, "unknown_token")
    assert banc.appeler(http, f"session~{autre_admin}", "DELETE",
                        f"{liste}/{ident}").status_code == 200
    assert _lire(http, bearer, monde.a).status_code == 401
    assert _raison(banc.appeler(http, f"session~{autre_admin}", "DELETE",
                                f"{liste}/{ident}")) == (404, "unknown_token")


def test_la_liste_est_fermee_aux_autres(monde, http):  # noqa: F811
    liste = f"/api/orgs/{monde.a}/read-tokens"
    db.set_user_role(banc.DEHORS, "super_admin")
    try:
        for bearer in (f"session~{banc.MEMBRE}", f"session~{banc.DEHORS}",
                       db.create_api_token(banc.ADMIN), banc.jeton(monde)):
            assert banc.appeler(http, bearer, "GET", liste).status_code == 403
    finally:
        db.set_user_role(banc.DEHORS, "member")


# ── Journal ─────────────────────────────────────────────────────────────────

def _journal(**ou) -> list[dict]:
    clauses = " AND ".join(f"{c} = %s" for c in ou)
    with db._connect() as conn:
        return [dict(r) for r in conn.execute(
            f"SELECT tool, sub, org_id, args, ok, token_id FROM tool_calls WHERE {clauses} "
            "ORDER BY id", list(ou.values())).fetchall()]


def _attendre(n: int, **ou) -> list[dict]:
    for _ in range(100):
        if len(lignes := _journal(**ou)) >= n:
            return lignes
        time.sleep(0.05)
    return _journal(**ou)


def test_chaque_requete_s_ecrit_avec_son_op_et_son_jeton(monde, http):  # noqa: F811
    bearer = banc.jeton(monde)
    ident = db.verify_api_token(bearer)["token_id"]
    appels = [("GET", f"/api/orgs/{monde.a}/usage/tools", None),
              ("POST", "/api/me/projects", {"op": "list"}),
              ("POST", "/api/me/projects", {"op": "create", "name": "x"}),
              ("GET", "/api/me", None)]
    for verbe, chemin, corps in appels:
        banc.appeler(http, bearer, verbe, chemin, org=monde.a, corps=corps)
    lignes = _attendre(len(appels), token_id=ident)
    assert sorted((l["tool"], (l["args"] or {}).get("op"), l["ok"]) for l in lignes) == sorted([
        ("GET /api/orgs/:id/usage/tools", None, True), ("POST /api/me/projects", "list", True),
        ("POST /api/me/projects", "create", False), ("GET /api/me", None, False)],
        key=lambda x: (x[0], x[1] or ""))
    assert {(l["sub"], l["org_id"]) for l in lignes} == {(banc.ADMIN, monde.a)}


def test_creation_et_revocation_laissent_une_ligne_sans_secret(monde, http):  # noqa: F811
    from oto_mcp.capabilities import org_read_tokens as jetons
    bearer = _creer(http, ADMIN_EN_SESSION, monde.a).json()["token"]
    ident = db.verify_api_token(bearer)["token_id"]
    banc.appeler(http, ADMIN_EN_SESSION, "DELETE", f"/api/me/tokens/{ident}")
    for fait in (jetons.FAIT_CREATION, jetons.FAIT_REVOCATION):
        ligne, = [l for l in _journal(tool=fait) if l["args"]["token_id"] == ident]
        assert (ligne["sub"], ligne["org_id"]) == (banc.ADMIN, monde.a)
        assert ligne["args"]["expires_at"] and bearer not in str(ligne)
    ordinaire = db.verify_api_token(db.create_api_token(banc.ADMIN))["token_id"]
    banc.appeler(http, ADMIN_EN_SESSION, "DELETE", f"/api/me/tokens/{ordinaire}")
    assert ordinaire not in [l["args"]["token_id"] for l in _journal(tool=jetons.FAIT_REVOCATION)]


# ── Ce que le jeton laisse ──────────────────────────────────────────────────

def _portee(http, bearer, org):  # noqa: F811
    r = banc.appeler(http, bearer, "GET", f"/api/orgs/{org}/transfer-scope", org=org)
    assert r.status_code == 200, r.text
    return r.json()


def test_une_petite_org_ne_dit_que_s_il_en_reste(monde, http):  # noqa: F811
    """Trois membres : un nombre d'objets personnels désignerait quelqu'un."""
    lu = _portee(http, banc.jeton(monde), monde.a)
    assert lu["personal"] == {g: {"any": True, "count": None} for g in lu["personal"]}
    assert lu["scopes"] == {"orgs": {str(monde.a): "read"}} and lu["sub"] == banc.ADMIN
    assert lu["received"] == {"projects": 1, "datastores": 1, "procedures": 0, "apps": 0,
                              "pages": 0}
    assert lu["native_nodes"] == 1
    assert {(c["level"], c["count"]) for c in lu["connections"]} == {("org", 1), ("group", 1)}


def test_une_org_plus_grande_les_compte_un_admin_aussi(monde, http, autre_admin):  # noqa: F811
    for bearer in (banc.jeton(monde), ADMIN_EN_SESSION):
        lu = _portee(http, bearer, monde.a)
        assert {g: v["count"] for g, v in lu["personal"].items()} == {
            "projects": 2, "datastores": 2, "procedures": 1, "apps": 2, "agents": 2,
            "connections": 1}
    assert lu["scopes"] is None and lu["expires_at"] is None


def test_aucun_se_dit_aucun(monde, http):  # noqa: F811
    org = org_store.create_org("Org vide", created_by=banc.ADMIN)
    org_store.add_org_member(org, banc.ADMIN, "org_admin")
    lu = _portee(http, banc.jeton(monde, org=org), org)
    assert all(v == {"any": False, "count": None} for v in lu["personal"].values())


def test_les_autres_jetons_ne_changent_pas(monde, http):  # noqa: F811
    """Sans portée, à portée de tableau, de projet : mêmes ouvertures et mêmes refus."""
    plein = db.create_api_token(banc.ADMIN)
    assert banc.appeler(http, plein, "GET", "/api/me").status_code == 200
    projet = banc.appeler(http, ADMIN_EN_SESSION, "POST", "/api/me/projects", corps={
        "op": "get", "project_id": monde.projet}, org=monde.a)
    assert banc.OUVRE in projet.text and "open_by_link" not in projet.text, projet.text
    tableau = db.create_api_token(banc.ADMIN, scopes={
        token_scopes.NAMESPACES: {str(monde.tableau): "read"}})
    lus = banc.appeler(http, tableau, "GET", "/api/datastores", org=monde.a).json()
    assert [t["id"] for t in lus["datastores"]] == [monde.tableau]
    assert banc.appeler(http, tableau, "GET", f"/api/orgs/{monde.a}").status_code == 403
