"""Le lecteur d'une app est jugé COMME par le tableau lui-même (`apps_appel.
_le_lecteur_peut`), contre un PostgreSQL réel, sans double des capacités de lignes.

Le défaut : avant le prêt (`op=act_as`), le lecteur n'était jugé que par le store, qui
résout un tableau dans l'org consultée (`DatastorePg._active_scope`) — toutes les
équipes de l'org pour son admin, l'org consultée pour un superadmin. Le prêt l'a jugé
d'abord par `ownership.can_access`, qui ne suit pas cette escalade pour un tableau
reçu en PARTAGE (`_best_grant` : les appartenances réelles seules). Le store ouvrait
toujours le tableau, l'app le refusait (`app_author_not_lending`).

Le monde : l'org O ; le tableau T, PERSONNEL à son auteur, rangé dans O et partagé en
écriture à l'équipe « Ventes » de O ; une app de O, écrite par l'auteur, qui le
déclare. Claire administre O sans être dans Ventes ; un membre de O n'a aucun accès ;
un superadmin consulte O sans en être membre.
"""
from __future__ import annotations

import uuid
from contextlib import contextmanager

import pytest

HOTE = "https://manage.oto.cx"   # une origine que le banc déclare (`conftest.ORIGINES_CORS`)
SCHEMA = {"fields": [{"key": "name", "type": "text"}, {"key": "status", "type": "text"}]}


@pytest.fixture
def monde(live, monkeypatch):
    from oto_mcp import db, group_store, org_store, session_org
    from oto_mcp.datastore.core import make_store
    monkeypatch.delenv("OTO_APPS_ACT_AS_DEFAULT", raising=False)
    u = uuid.uuid4().hex[:8]
    auteur, admin, vendeur, membre, sa = (f"{p}_{u}" for p in
                                          ("auteur", "admin", "vendeur", "membre", "sa"))
    for s in (auteur, admin, vendeur, membre, sa):
        db.upsert_user(s, email=f"{s}@example.test")
    db.set_user_role(sa, "super_admin")
    org = org_store.create_org(f"o_{u}", created_by=auteur)
    org_store.add_org_member(org, admin, "org_admin")
    for s in (auteur, vendeur, membre):
        org_store.add_org_member(org, s, "org_member")
    ventes = group_store.create_group(org, f"ventes_{u}", created_by=admin)
    group_store.add_group_member(ventes, vendeur)
    ns_id = db.create_datastore("user", auteur, f"leads_{u}", context_org_id=org)
    jeton = session_org.set_call_org(org)
    try:
        st = make_store(auteur)
        st.set_schema(str(ns_id), SCHEMA)
        ligne = st.append_row(str(ns_id), {"name": "Acme", "status": "open"})
    finally:
        session_org.reset_call_org(jeton)
    manifest = {"tables": {"leads": {"table": str(ns_id), "fields": ["name", "status"],
                                     "set": {"status": ["won", "lost"]},
                                     "add": ["name", "status"]}}}
    app = db.apps.create(("org", str(org)), org, title=f"Desk {u}", manifest=manifest,
                         html="", thumbnail=None, by=auteur)
    return {"auteur": auteur, "admin": admin, "vendeur": vendeur, "membre": membre,
            "sa": sa, "org": org, "ventes": ventes, "ns_id": ns_id, "app": int(app["id"]),
            "row": ligne["_id"], "rev": ligne["_revision"]}


def _partager_tableau(m, principal_type, principal_id, role="editor"):
    from oto_mcp import db
    db.grant_resource("datastore_namespace", str(m["ns_id"]), principal_type,
                      str(principal_id), role=role, granted_by=m["auteur"])


@contextmanager
def _ecran(sub, org):
    """Ce que l'adaptateur REST pose pour l'écran hôte : session interactive, origine
    déclarée, geste au nom du porteur, org de CONSULTATION = celle de l'écran."""
    from oto_mcp import client_trace, geste, session_org
    trace = client_trace.set_current(ip=None, user_agent=None, origin=HOTE, fetch_dest="empty")
    vue = session_org.set_view_org(org)
    try:
        with geste.portee(geste.CONSOLE, sub, f"g-{uuid.uuid4().hex[:6]}"):
            yield
    finally:
        session_org.reset_view_org(vue)
        client_trace.reset(trace)


def _ctx(m, sub):
    from oto_mcp.capabilities._types import ResolvedCtx
    return ResolvedCtx(sub=sub, org_id=m["org"], channel="rest")


def _lire(m, sub, action="read_rows"):
    from oto_mcp.capabilities import apps_appel as C
    with _ecran(sub, m["org"]):
        return C._call(_ctx(m, sub), C.AppCallInput(app_id=m["app"], action=action,
                                                    table="leads"))


def _noms(m, sub):
    return [r["name"] for r in _lire(m, sub)["rows"]]


def _refus(fn, *a, **kw):
    from oto_mcp.capabilities._types import AuthzDenied
    with pytest.raises(AuthzDenied) as e:
        fn(*a, **kw)
    return e.value


def _store_lit(m, sub) -> bool:
    """Ce que le tableau lui-même sert à `sub`, hors de toute app, dans l'org O."""
    from oto_mcp.datastore.core import make_store
    with _ecran(sub, m["org"]):
        return make_store(sub).peut_lire(str(m["ns_id"]))


# ── Cas 1 : l'admin de l'org, hors de l'équipe destinataire ─────────────────

def test_admin_d_org_hors_de_l_equipe_lit_par_l_app_comme_par_le_tableau(monde):
    m = monde
    _partager_tableau(m, "group", m["ventes"])
    assert _store_lit(m, m["admin"])
    assert _noms(m, m["admin"]) == ["Acme"]
    groupes = _lire(m, m["admin"], "read_aggregate")["groups"]
    assert groupes and groupes[0]["count"] == 1
    # Le destinataire réel du partage lit, comme avant.
    assert _noms(m, m["vendeur"]) == ["Acme"]


def test_l_escalade_ne_vaut_pas_pour_ecrire(monde):
    """Le partage à Ventes est en ÉCRITURE ; l'admin de O hors de Ventes le lit, mais ni
    le tableau ni l'app ne le lui font écrire : l'app refuse comme avant, à l'accord
    comme à l'appel, et le store lui-même refuse."""
    from oto_mcp.capabilities import apps_appel as C
    from oto_mcp.datastore.core import make_store
    from oto_mcp.datastore.errors import DatastoreReadOnly
    m = monde
    _partager_tableau(m, "group", m["ventes"], role="editor")
    ecrire = dict(action="write_cell", table="leads", row_id=m["row"], field="status",
                  value="won", expected_revision=m["rev"])
    ajouter = dict(action="add_row", table="leads", values={"name": "B", "status": "won"})
    with _ecran(m["admin"], m["org"]):
        for corps in (ecrire, ajouter):
            e = _refus(C._consent, _ctx(m, m["admin"]),
                       C.AppCallInput(app_id=m["app"], **corps))
            assert (e.status, e.code) == (403, "app_author_not_lending")
            e = _refus(C._call, _ctx(m, m["admin"]),
                       C.AppCallInput(app_id=m["app"], consent="x", **corps))
            assert (e.status, e.code) == (403, "app_author_not_lending")
        with pytest.raises(DatastoreReadOnly):
            make_store(m["admin"]).resolve_ns_id_for_write(str(m["ns_id"]))
    (ligne,) = make_store(m["auteur"]).list_rows(str(m["ns_id"]))
    assert ligne["status"] == "open"


# ── Cas 2 : le superadmin qui consulte l'org sans en être membre ────────────

@pytest.mark.parametrize("destinataire", ["group", "org"])
def test_superadmin_qui_consulte_l_org_lit_par_l_app_comme_par_le_tableau(monde, destinataire):
    m = monde
    _partager_tableau(m, destinataire, m["ventes"] if destinataire == "group" else m["org"],
                      role="viewer")
    assert _store_lit(m, m["sa"])
    assert _noms(m, m["sa"]) == ["Acme"]


# ── Témoins : rien de plus que le tableau ───────────────────────────────────

def test_un_membre_sans_acces_reste_refuse(monde):
    m = monde
    _partager_tableau(m, "group", m["ventes"], role="viewer")
    assert not _store_lit(m, m["membre"])
    e = _refus(_lire, m, m["membre"])
    assert (e.status, e.code) == (403, "app_author_not_lending")
    assert "nobody lends their access" in e.message


def test_sans_partage_l_admin_d_org_ne_lit_pas_le_tableau_perso_d_un_membre(monde):
    """L'escalade de l'admin ne couvre que ce que l'org ou ses équipes ont reçu : le
    tableau perso d'un membre, partagé à personne, ne s'ouvre ni par le store ni par
    l'app."""
    m = monde
    assert not _store_lit(m, m["admin"])
    assert _refus(_lire, m, m["admin"]).code == "app_author_not_lending"


# ── Avec des rôles : le store ouvre le tableau, le rôle et le périmètre le bornent ─

def test_admin_hors_de_l_equipe_ne_lit_que_son_role_et_son_perimetre(monde, monkeypatch):
    """Le store sert à Claire (admin de O hors de Ventes) le tableau ENTIER ; l'app qui
    déclare des rôles ne lui en montre que ce que son rôle (`name` seul) et le périmètre
    de lignes de son partage (`partner_id = P-1`) ouvrent — en lignes, en agrégat et
    dans un lot. Le jugement du lecteur par le store ne contourne ni l'un ni l'autre."""
    from oto_mcp import db, ownership
    from oto_mcp.capabilities import apps as A
    from oto_mcp.capabilities import apps_appel as C
    from oto_mcp.capabilities import resources as R
    from oto_mcp.capabilities.apps_manifeste import forme
    from oto_mcp.capabilities.resources_v2 import ResourceInputV2
    from oto_mcp.datastore.core import make_store
    m = monde
    monkeypatch.setattr(R.email, "send_resource_shared_email", lambda to, **kw: True)
    _partager_tableau(m, "group", m["ventes"])
    ns = str(m["ns_id"])
    st = make_store(m["auteur"])
    st.set_schema(ns, {"fields": SCHEMA["fields"] + [{"key": "partner_id", "type": "text"}]})
    for nom, pid in (("Alpha", "P-1"), ("Beta", "P-2")):
        st.append_row(ns, {"name": nom, "status": "open", "partner_id": pid})
    clean, problems = forme({
        "tables": {"leads": {"table": ns, "fields": ["name", "status", "partner_id"]}},
        "roles": {"partenaire": {"tables": {"leads": {"fields": ["name"]}},
                                 "rows": {"leads": {"partner_id": "$share"}}}},
        "default_role": "partenaire"})
    assert problems == []
    clean["tables"]["leads"]["table"] = ns
    app = db.apps.create(("user", m["auteur"]), m["org"], title="Desk roles",
                         manifest=clean, html="", thumbnail=None, by=m["auteur"])
    m = {**m, "app": int(app["id"])}
    R._resources(_ctx(m, m["auteur"]), ResourceInputV2(
        op="share", resource_type="app", resource_id=str(m["app"]), audience="person",
        email=f"{m['admin']}@example.test", role="contributor"))
    A._app(_ctx(m, m["auteur"]), A.AppInput(
        app_id=m["app"], op="set_scope", principal_type="user", principal_id=m["admin"],
        scope={"leads": {"partner_id": "P-1"}}))

    # Le chemin éprouvé : ni partage propre du tableau, ni éditeur de l'app — c'est le
    # store qui ouvre le tableau, et à lui seul il le servirait entier.
    assert not ownership.can_access(m["admin"], ownership.TYPE_RESSOURCE_DATASTORE, ns, "read")
    assert not ownership.can_access(m["admin"], C.APP_RTYPE, str(m["app"]), "write")
    assert _store_lit(m, m["admin"])

    rows = _lire(m, m["admin"])["rows"]
    assert [r["name"] for r in rows] == ["Alpha"]
    assert all("status" not in r and "partner_id" not in r for r in rows)
    groupes = _lire(m, m["admin"], "read_aggregate")["groups"]
    assert sum(g.get("count", 0) for g in groupes) == 1
    with _ecran(m["admin"], m["org"]):
        out = C._call(_ctx(m, m["admin"]), C.AppCallInput(
            app_id=m["app"], action="batch",
            reads=[{"id": "a", "action": "read_rows", "table": "leads"},
                   {"id": "b", "action": "read_rows", "table": "leads",
                    "options": {"filter": {"partner_id": "P-2"}}}]))
    r = {x["id"]: x for x in out["results"]}
    assert [x["name"] for x in r["a"]["rows"]] == ["Alpha"]
    # Filtrer sur un champ que le rôle ne lit pas : refusé, jamais élargi.
    assert (r["b"]["ok"], r["b"]["status"], r["b"]["code"]) == (False, 403, "undeclared_field")
