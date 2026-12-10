"""Capacité `oto_apps` (`me.app`) — des apps à elles, pas des pages.

L'accès est celui de l'APP (son propriétaire, ses partages) ; un projet la range sans
rien ouvrir ; le manifeste se juge à l'écriture contre l'AUTEUR et l'org de l'APP ;
écrire est réservé à la population bêta. On monkeypatche `db.apps`,
`ownership`, l'option bêta et les sources du jugement (store, déclencheurs, org).
Les assertions portent sur le CODE des refus, jamais sur leur phrase.
"""
import pytest

from oto_mcp import access, db, ownership
from oto_mcp.capabilities import apps as A
from oto_mcp.capabilities import apps_manifeste as M
from oto_mcp.capabilities._types import AuthzDenied, ResolvedCtx

CTX = ResolvedCtx(sub="u1", org_id=42)
ROW = {"id": 5, "owner_type": "user", "owner_id": "u1", "context_org_id": 42,
       "title": "Lead review", "manifest": {}, "html": "<p>x</p>",
       "thumbnail": None, "created_by": "u1", "created_at": "t", "updated_by": "u1",
       "updated_at": "t", "archived_at": None, "rev": "abc"}
GOOD = {"title": "Leads", "tables": {"leads": {"table": "12", "fields": ["name", "status"],
                                              "set": {"status": ["ok", "no"]}}},
        "agents": {"enrich": {"id": 9, "run": True, "input": True}, "watch": 10}}


class _Store:
    """Un store qui voit le tableau 12 (champs name, status) et rien d'autre."""

    def _resolve(self, ref, write=False):
        if str(ref) != "12":
            from oto_mcp.datastore.core import DatastoreNotFound
            raise DatastoreNotFound(ref)
        return 12

    def get_schema(self, ref):
        return {"fields": [{"key": "name"}, {"key": "status"}]}


ORG_DU_PROJET = 42


@pytest.fixture
def seams(monkeypatch):
    rec = {"create": [], "update": [], "access": {}, "beta": True, "options": []}
    rights = {"read": True, "write": True}
    # `rights` = sur l'app ; `projet` = sur un projet (ranger demande d'y écrire).
    projet = {"read": True, "write": True}
    monkeypatch.setattr(ownership, "can_access",
                        lambda sub, t, rid, want="read": (projet if t == "project" else rights)[want])
    monkeypatch.setattr(ownership, "can_access_many",
                        lambda sub, t, owners, want="read": {k: k != "8" for k in owners})
    # Le rôle Use (`contributor`) : aucun par défaut ; `can_use` suit alors `can_edit`.
    monkeypatch.setattr(ownership, "has_role_grant", lambda sub, t, rid, roles: False)
    monkeypatch.setattr(db.apps, "get", lambda i: dict(ROW, id=i) if i == 5 else None)
    # Aucun brouillon par défaut : une app d'avant, publiée à chaque écriture.
    monkeypatch.setattr(db.app_versions, "draft", lambda i: None)
    monkeypatch.setattr(db.apps, "create",
                        lambda owner, org, **k: rec["create"].append((owner, org, k)) or dict(
                            ROW, owner_type=owner[0], owner_id=owner[1], context_org_id=org, **{
                                x: k[x] for x in ("title", "manifest", "html", "thumbnail")}))
    rec["filed"] = {5: [7]}
    monkeypatch.setattr(db.apps, "projects_of",
                        lambda ids: {int(i): rec["filed"].get(int(i), []) for i in ids})
    rec["vis"] = {}
    monkeypatch.setattr(db.apps, "visibilites", lambda orgs: {
        int(i): rec["vis"].get(int(i), {"org": None, "people": 0}) for i in orgs})
    monkeypatch.setattr(db.apps, "file", lambda a, p, by: rec["filed"].setdefault(a, []).append(p))
    monkeypatch.setattr(db.apps, "unfile", lambda a, p: rec["filed"].get(a, []).remove(p) or True)
    rec["grants"] = []
    monkeypatch.setattr(ownership, "grant", lambda *a, **k: rec["grants"].append((a, k)))
    rec["defaut"] = None
    from oto_mcp.capabilities.orgs import partage_par_defaut
    monkeypatch.setattr(partage_par_defaut, "role_a_la_naissance", lambda org, t: rec["defaut"])

    def _update(app_id, *, by, edited_by=None, expected_rev=None, **fields):
        if expected_rev not in (None, "abc"):
            raise db.apps.AppConflict("abc")
        rec["update"].append((app_id, by, fields))
        return dict(ROW, **{k: v for k, v in fields.items() if v is not None and v is not ...})

    monkeypatch.setattr(db.apps, "update", _update)
    monkeypatch.setattr(db.apps, "project_owners",
                        lambda ids: {str(i): ("org", "42") for i in ids})
    monkeypatch.setattr(db.apps, "list_for_projects",
                        lambda ids, archived=False: [dict(ROW, id=50 + i) for i in ids])
    monkeypatch.setattr(db, "log_project_activity", lambda *a, **k: None)
    monkeypatch.setattr(db, "get_trigger",
                        lambda tid, org: {"id": tid} if tid in (9, 10) and org == ORG_DU_PROJET else None)
    import oto_mcp.datastore.core as core
    monkeypatch.setattr(core, "make_store", lambda sub: _Store())
    # Le tableau 12 vit dans l'org du projet ; tout autre ailleurs.
    org_des_tableaux = {"12": ORG_DU_PROJET}
    monkeypatch.setattr(M, "tableau_de_l_org",
                        lambda ns, org: org is not None and org_des_tableaux.get(str(ns)) == org)
    monkeypatch.setattr(A, "org_de_l_app", lambda app: ORG_DU_PROJET)

    def has_option(sub, option, *, org=None):
        rec["options"].append((sub, option, org))
        return rec["beta"]
    monkeypatch.setattr(access, "has_option", has_option)
    monkeypatch.setattr(db.apps, "set_archived", lambda i, a: dict(ROW, id=i))
    monkeypatch.setattr(db.apps, "revision", lambda app_id, rid: {
        "id": rid, "title": "old", "manifest": rec.get("old_manifest", {}), "html": "<p>0</p>",
        "thumbnail": None} if rid == 3 else None)
    rec["rights"], rec["orgs"], rec["projet"] = rights, org_des_tableaux, projet
    return rec


def _refus(fn) -> AuthzDenied:
    with pytest.raises(AuthzDenied) as e:
        fn()
    return e.value


# ── La forme ────────────────────────────────────────────────────────────────

def test_forme_normalise_agents_et_bornes():
    clean, problems = M.forme(GOOD)
    assert problems == []
    assert clean["agents"] == {"enrich": {"id": 9, "run": True, "input": True},
                               "watch": {"id": 10, "run": False, "input": False}}
    assert clean["tables"]["leads"]["set"] == {"status": ["ok", "no"]}
    assert clean["height"] == M.DEFAULT_HEIGHT


def test_forme_input_sans_run_ne_vaut_rien():
    clean, _ = M.forme({"agents": {"a": {"id": 3, "input": True}}})
    assert clean["agents"]["a"] == {"id": 3, "run": False, "input": False}


@pytest.mark.parametrize("raw", [
    [], {"tables": {"bad name": {"table": "1"}}}, {"tables": {"t": {}}},
    {"tables": {"t": {"table": "1", "fields": "name"}}}, {"agents": {"a": 0}},
])
def test_forme_refuse(raw):
    _, problems = M.forme(raw)
    assert problems


# ── L'auteur ────────────────────────────────────────────────────────────────

def test_auteur_voit_tout(seams):
    clean, _ = M.forme(GOOD)
    assert M.auteur("u1", ORG_DU_PROJET, clean) == []
    assert clean["tables"]["leads"]["table"] == "12"


def test_auteur_tableau_invisible_champ_inconnu_agent_absent(seams):
    clean, _ = M.forme({"tables": {"a": {"table": "99"}, "b": {"table": "12", "fields": ["secret"]}},
                        "agents": {"x": 77}})
    problems = M.auteur("u1", ORG_DU_PROJET, clean)
    assert len(problems) == 3


def test_auteur_borne_a_l_org_du_projet_pas_a_l_org_active(seams):
    """Le tableau et l'agent existent pour l'auteur, mais dans une AUTRE org que
    celle du projet : refusés (l'org active de l'appel n'y change rien)."""
    seams["orgs"]["12"] = 99
    clean, _ = M.forme(GOOD)
    problems = M.auteur("u1", ORG_DU_PROJET, clean)
    assert any("organization" in p and "tables.leads" in p for p in problems)
    clean, _ = M.forme(GOOD)
    seams["orgs"]["12"] = ORG_DU_PROJET
    problems = M.auteur("u1", 7, clean)  # agents 9 et 10 vivent dans l'org 42
    assert sorted(p.split(":")[0] for p in problems) == ["agents.enrich", "agents.watch",
                                                         "tables.leads"]


def test_projet_sans_org_ne_declare_rien(seams):
    clean, _ = M.forme(GOOD)
    assert len(M.auteur("u1", None, clean)) == 3


def test_manifeste_trop_lourd():
    _, problems = M.forme({"title": "x" * (M.MAX_MANIFEST + 1)})
    assert problems and "characters" in problems[0]


def test_une_app_porte_jusqu_a_100_tableaux_et_100_agents():
    """Une seule app qui couvre tous les cas d'usage d'une org : 100 tableaux et
    100 agents passent, le 101ᵉ est refusé."""
    tables = {f"t{i}": {"table": str(i)} for i in range(M.MAX_TABLES)}
    agents = {f"a{i}": i + 1 for i in range(M.MAX_AGENTS)}
    assert M.MAX_TABLES == 100 and M.MAX_AGENTS == 100
    _, problems = M.forme({"tables": tables, "agents": agents})
    assert not [p for p in problems if p.startswith("At most")]
    tables["trop"] = {"table": "999"}
    agents["trop"] = 999
    _, problems = M.forme({"tables": tables, "agents": agents})
    assert f"At most {M.MAX_TABLES} tables." in problems
    assert f"At most {M.MAX_AGENTS} agents." in problems


# ── La capacité ─────────────────────────────────────────────────────────────

def test_create_a_qui_la_cree_dans_l_org_active_et_privee(seams):
    out = A._app(CTX, A.AppInput(op="create", title=" Leads ", manifest=GOOD, html="<p>hi</p>"))
    (owner, org, k), = seams["create"]
    assert owner == ("user", "u1") and org == 42 and k["project_id"] is None
    assert k["title"] == "Leads" and k["by"] == "u1"
    assert k["manifest"]["agents"]["watch"]["run"] is False
    assert seams["grants"] == []  # privée : l'org n'a rien réglé
    assert out["app"]["owner_type"] == "user" and out["app"]["can_edit"] is True


def test_create_suit_le_partage_par_defaut_de_l_org(seams):
    seams["defaut"] = "viewer"
    A._app(CTX, A.AppInput(op="create", title="x", manifest={}))
    (args, kw), = seams["grants"]
    assert args[0] == "app" and args[2:] == ("org", "42") and kw["role"] == "viewer"


def test_create_rangee_dans_un_projet_exige_d_y_ecrire(seams):
    A._app(CTX, A.AppInput(op="create", project_id=7, title="x", manifest={}))
    assert seams["create"][0][2]["project_id"] == 7
    seams["projet"]["write"] = False
    e = _refus(lambda: A._app(CTX, A.AppInput(op="create", project_id=7, title="x", manifest={})))
    assert (e.status, e.code) == (403, "forbidden") and len(seams["create"]) == 1


def test_create_sans_org_active(seams):
    e = _refus(lambda: A._app(ResolvedCtx(sub="u1", org_id=None),
                              A.AppInput(op="create", title="x", manifest={})))
    assert e.code == "no_active_org"


def test_create_tableau_hors_de_portee_de_l_auteur(seams):
    e = _refus(lambda: A._app(CTX, A.AppInput(op="create", title="x",
                                              manifest={"tables": {"t": {"table": "99"}}})))
    assert (e.status, e.code) == (400, "invalid_manifest")
    assert seams["create"] == []


def test_validate_n_ecrit_rien(seams):
    out = A._app(CTX, A.AppInput(op="validate", manifest={"tables": {"t": {"table": "99"}}}))
    assert out["ok"] is False and out["problems"]
    assert seams["create"] == [] and seams["update"] == []
    assert A._app(CTX, A.AppInput(op="validate", app_id=5, manifest=GOOD))["ok"] is True
    assert A._app(CTX, A.AppInput(op="validate", manifest=GOOD))["ok"] is True


def test_ranger_et_deranger(seams):
    A._app(CTX, A.AppInput(op="file", app_id=5, project_id=9))
    assert seams["filed"][5] == [7, 9]
    out = A._app(CTX, A.AppInput(op="unfile", app_id=5, project_id=7))
    assert out["app"]["project_ids"] == [9]
    seams["projet"]["write"] = False
    assert _refus(lambda: A._app(CTX, A.AppInput(op="file", app_id=5, project_id=8))).code == "forbidden"
    seams["projet"]["write"] = True
    seams["rights"]["write"] = False
    assert _refus(lambda: A._app(CTX, A.AppInput(op="file", app_id=5, project_id=8))).code == "forbidden"


def test_une_carte_ne_nomme_que_les_projets_que_le_lecteur_lit(seams):
    """Ranger n'ouvre rien, et ne RÉVÈLE rien : le projet 8 (illisible pour l'appelant,
    `can_access_many`) n'apparaît pas dans `project_ids`."""
    seams["filed"][5] = [7, 8]
    assert A._app(CTX, A.AppInput(op="get", app_id=5))["app"]["project_ids"] == [7]


def test_ranger_et_lire_un_fichier_sont_classes_pour_la_lecture_seule():
    """`file`/`unfile`/`put_file` sont des écritures (refusées en consultation),
    `read_file` une lecture — la garde par nom d'op (`api/routes._READ_OPS`)."""
    from oto_mcp.api.routes import _READ_OPS
    assert "read_file" in _READ_OPS
    assert not {"file", "unfile", "put_file"} & _READ_OPS
    assert {"file", "unfile", "patch"} <= A._ECRITURES
    assert "patch" not in _READ_OPS


# ── Écrire une app : toute org, sans l'option `beta` ────────────────────────

_ECRITURES = [
    dict(op="create", title="x", manifest={}),
    dict(op="update", app_id=5, title="y"),
    dict(op="patch", app_id=5, edits=[{"find": "x", "replace": "y"}]),
    dict(op="archive", app_id=5),
    dict(op="unarchive", app_id=5),
    dict(op="restore", app_id=5, revision_id=3),
    dict(op="file", app_id=5, project_id=9),
    dict(op="unfile", app_id=5, project_id=7),
]


@pytest.mark.parametrize("inp", _ECRITURES, ids=lambda d: d["op"])
def test_ecrire_une_app_sans_la_beta(seams, inp):
    """Un compte SANS l'option écrit : la porte est tombée, et l'option n'est même
    plus lue (rouge sur le commit d'avant : 403 `apps_beta_only`)."""
    seams["beta"] = False
    A._app(CTX, A.AppInput(**inp))
    assert seams["options"] == []


def test_ecrire_ne_depend_pas_du_seam_des_options(seams, monkeypatch):
    def panne(*a, **k):
        raise RuntimeError("options en panne")
    monkeypatch.setattr(access, "has_option", panne)
    A._app(CTX, A.AppInput(op="create", title="x", manifest={}))
    assert len(seams["create"]) == 1


def test_oto_apps_hors_de_la_beta():
    from oto_mcp.tool_visibility import BETA_TOOLS
    assert "oto_apps" not in BETA_TOOLS


@pytest.mark.parametrize("inp", [dict(op="get", app_id=5), dict(op="revisions", app_id=5),
                                 dict(op="list", project_ids=[7]),
                                 dict(op="validate", manifest={})],
                         ids=lambda d: d["op"])
def test_lire_ne_demande_pas_la_beta(seams, monkeypatch, inp):
    seams["beta"] = False
    monkeypatch.setattr(db.apps, "revisions", lambda i: [])
    A._app(CTX, A.AppInput(**inp))
    assert seams["options"] == []


def test_plus_de_refus_beta_et_route_sans_jeton_api():
    from oto_mcp.capabilities import registry
    cap = next(c for c in registry.CAPABILITIES if c.key == "me.app")
    assert "apps_beta_only" not in {e.code for e in cap.errors}
    (b,) = cap.rest_bindings()
    assert b.allow_api_token is False and b.allow_issuer_token is False


# ── La restauration rejuge ──────────────────────────────────────────────────

def test_restore_rejuge_le_manifeste(seams):
    """Une révision d'hier peut nommer un tableau que celui qui restaure ne lit pas, ou
    qui a quitté l'org de l'app : restaurer, c'est réécrire — refusé pareil."""
    seams["old_manifest"] = {"tables": {"t": {"table": "99"}}}
    e = _refus(lambda: A._app(CTX, A.AppInput(op="restore", app_id=5, revision_id=3)))
    assert (e.status, e.code) == (400, "invalid_manifest")
    assert seams["update"] == []
    seams["old_manifest"] = GOOD
    A._app(CTX, A.AppInput(op="restore", app_id=5, revision_id=3))
    (_, by, fields), = seams["update"]
    assert by == "u1" and fields["manifest"]["tables"]["leads"]["table"] == "12"
    assert fields["manifest"]["agents"]["watch"] == {"id": 10, "run": False, "input": False}


def test_get_inconnue_et_illisible_meme_404(seams):
    e1 = _refus(lambda: A._app(CTX, A.AppInput(op="get", app_id=404)))
    seams["rights"]["read"] = False
    e2 = _refus(lambda: A._app(CTX, A.AppInput(op="get", app_id=5)))
    assert (e1.status, e1.code) == (e2.status, e2.code) == (404, "unknown_app")


def test_changer_la_vignette_sans_lire_ce_que_l_app_declare_est_refuse(seams, monkeypatch):
    """Un éditeur qui ne lit pas le tableau déclaré, sur une app dont l'auteur ne le lit
    plus non plus : personne n'en serait l'auteur, l'écriture casserait l'app."""
    monkeypatch.setattr(db.apps, "get", lambda i: dict(
        ROW, id=i, updated_by="autre", manifest={"tables": {"t": {"table": "99"}}}))
    e = _refus(lambda: A._app(CTX, A.AppInput(op="update", app_id=5, title="y")))
    assert (e.status, e.code) == (403, "would_break_app") and seams["update"] == []
    # Déjà l'auteur : rien ne change de mains, rien à rejuger.
    monkeypatch.setattr(db.apps, "get", lambda i: dict(
        ROW, id=i, updated_by="u1", manifest={"tables": {"t": {"table": "99"}}}))
    A._app(CTX, A.AppInput(op="update", app_id=5, title="y"))
    assert len(seams["update"]) == 1


def test_update_lecteur_seul_refuse(seams):
    seams["rights"]["write"] = False
    e = _refus(lambda: A._app(CTX, A.AppInput(op="update", app_id=5, title="y")))
    assert (e.status, e.code) == (403, "forbidden")


def test_update_conflit(seams):
    e = _refus(lambda: A._app(CTX, A.AppInput(op="update", app_id=5, title="y", expected_rev="old")))
    assert (e.status, e.code) == (409, "conflict")


def test_update_vignette_effacee_ou_gardee(seams):
    A._app(CTX, A.AppInput(op="update", app_id=5, title="y"))
    A._app(CTX, A.AppInput(op="update", app_id=5, clear_thumbnail=True))
    assert seams["update"][0][2]["thumbnail"] is ...
    assert seams["update"][1][2]["thumbnail"] is None


def test_vignette_cles_inconnues_refusees(seams):
    e = _refus(lambda: A._app(CTX, A.AppInput(op="update", app_id=5, thumbnail={"script": "x"})))
    assert e.code == "invalid_thumbnail"


def test_html_trop_lourd(seams):
    e = _refus(lambda: A._app(CTX, A.AppInput(op="update", app_id=5, html="x" * (A.MAX_HTML + 1))))
    assert e.code == "html_too_large"


def test_list_par_projet_ne_rend_que_les_apps_lisibles_des_projets_lisibles(seams, monkeypatch):
    """Ranger n'ouvre rien : une app rangée dans un projet que je lis reste invisible
    si elle ne m'est pas partagée."""
    monkeypatch.setattr(ownership, "can_access",
                        lambda sub, t, rid, want="read": t == "app" and rid != "57")
    out = A._app(CTX, A.AppInput(op="list", project_ids=[7, 8, 9]))
    # projet 8 illisible (can_access_many) ; app 57 (projet 7) illisible.
    assert [a["id"] for a in out["apps"]] == [59]


def test_list_sans_projet_rend_les_apps_de_l_org(seams, monkeypatch):
    vus = {}
    monkeypatch.setattr(ownership, "project_list_owners", lambda sub, org: [("org", str(org))])
    monkeypatch.setattr(ownership, "mes_objets_ici", lambda sub, org: (sub, org, False))
    monkeypatch.setattr(ownership, "proprietaires_collectifs_de_liste",
                        lambda sub, org: [("org", str(org))])
    # Partages nominatifs (06/11/2026) : lus à part, puis rangés par org — aucun ici.
    monkeypatch.setattr(ownership, "partages_a_moi_ici", lambda sub, org, rows, **k: [])

    def possedees(owners, archived=False, createur=None):
        vus["owners"], vus["createur"] = owners, createur
        return [dict(ROW, id=1, updated_at="2"), dict(ROW, id=2, updated_at="1")]
    monkeypatch.setattr(db.apps, "list_for_owners", possedees)
    monkeypatch.setattr(db.apps, "list_granted_to", lambda pr, archived=False: [
        dict(ROW, id=2, updated_at="1", permission="read"),
        dict(ROW, id=3, updated_at="3", permission="read"),
        dict(ROW, id=4, updated_at="0", permission="write")])
    # La liste sait qui modifie quoi : aucune lecture par carte.
    monkeypatch.setattr(ownership, "can_access", lambda *a, **k: pytest.fail("per-card check"))
    out = A._app(CTX, A.AppInput(op="list"))
    assert [a["id"] for a in out["apps"]] == [3, 1, 2, 4]
    assert {a["id"]: a["can_edit"] for a in out["apps"]} == {3: False, 1: True, 2: True, 4: True}
    assert all("permission" not in a for a in out["apps"])
    assert vus == {"owners": [("org", "42")], "createur": ("u1", 42, False)}


def test_chaque_carte_dit_qui_la_voit_en_une_lecture(seams, monkeypatch):
    """L'écran des apps dit « Vous seul » d'une app que personne d'autre ne voit, comme
    les tableaux et les agents : chaque carte porte `visibility`, lue UNE fois pour
    toute la liste."""
    lus = []
    seams["vis"] = {59: {"org": "viewer", "people": 0}}
    monkeypatch.setattr(db.apps, "visibilites", lambda ids: lus.append(sorted(ids)) or {
        int(i): seams["vis"].get(int(i), {"org": None, "people": 0}) for i in ids})
    monkeypatch.setattr(ownership, "can_access", lambda sub, t, rid, want="read": True)
    out = A._app(CTX, A.AppInput(op="list", project_ids=[7, 8, 9]))
    assert {a["id"]: a["visibility"] for a in out["apps"]} == {
        57: {"org": None, "people": 0}, 59: {"org": "viewer", "people": 0}}
    assert lus == [[57, 59]]
    # Et l'app ouverte le dit aussi (`op=get`, la même carte).
    assert A._app(CTX, A.AppInput(op="get", app_id=5))["app"]["visibility"] == {"org": None, "people": 0}


def test_vignette_image_seulement_sur_notre_stockage(seams, monkeypatch):
    from oto_mcp import media_store
    monkeypatch.setattr(media_store, "public_base", lambda: "https://media.example")
    A._app(CTX, A.AppInput(op="update", app_id=5, thumbnail={"image": "https://media.example/a.png"}))
    e = _refus(lambda: A._app(CTX, A.AppInput(op="update", app_id=5,
                                              thumbnail={"image": "https://tiers.example/a.png"})))
    assert e.code == "invalid_thumbnail"
    e = _refus(lambda: A._app(CTX, A.AppInput(op="update", app_id=5,
                                              thumbnail={"image": "https://media.example.tiers.example/a.png"})))
    assert e.code == "invalid_thumbnail"


def test_vignette_image_refusee_sans_stockage_declare(seams, monkeypatch):
    from oto_mcp import media_store

    def _absente():
        raise RuntimeError("OTO_MCP_S3_ENDPOINT")
    monkeypatch.setattr(media_store, "public_base", _absente)
    e = _refus(lambda: A._app(CTX, A.AppInput(op="update", app_id=5,
                                              thumbnail={"image": "https://media.example/a.png"})))
    assert e.code == "invalid_thumbnail"


# ── L'org du projet, et l'org d'un tableau ──────────────────────────────────

def test_org_ou_vit_suit_le_proprietaire_et_le_rangement(monkeypatch):
    from oto_mcp import org_origin
    kinds = {
        "x-org": ownership.ResourceKind(owner_getter=lambda r: ("org", "5"), reparent=None),
        "x-perso": ownership.ResourceKind(owner_getter=lambda r: ("user", "u"), reparent=None,
                                          context_org=lambda r: 8 if r == "1" else None),
        "x-groupe": ownership.ResourceKind(owner_getter=lambda r: ("group", "3"), reparent=None),
        "x-absent": ownership.ResourceKind(owner_getter=lambda r: None, reparent=None),
    }
    monkeypatch.setattr(ownership, "RESOURCE_KINDS", kinds)
    monkeypatch.setattr(org_origin, "group_orgs",
                        lambda owners: {3: 6} if any(o[0] == "group" for o in owners) else {})
    assert ownership.org_ou_vit("x-org", "1") == (5, True)
    assert ownership.org_ou_vit("x-perso", "1") == (8, True)
    assert ownership.org_ou_vit("x-perso", "2") == (None, False)
    assert ownership.org_ou_vit("x-groupe", "1") == (6, True)
    assert ownership.org_ou_vit("x-absent", "1") == (None, False)


def test_org_du_projet_perso_sans_rangement_est_son_org_perso(monkeypatch):
    from oto_mcp import org_store
    monkeypatch.setattr(ownership, "org_ou_vit", lambda t, r: (None, False))
    monkeypatch.setattr(ownership, "owner_of", lambda t, r: ("user", "u9"))
    monkeypatch.setattr(org_store, "home_org", lambda sub: 77 if sub == "u9" else None)
    assert M.org_du_projet(7) == 77
    monkeypatch.setattr(ownership, "owner_of", lambda t, r: None)
    assert M.org_du_projet(7) is None
    monkeypatch.setattr(ownership, "org_ou_vit", lambda t, r: (12, True))
    assert M.org_du_projet(7) == 12


def test_org_de_l_app_suit_son_proprietaire(monkeypatch):
    from oto_mcp import group_store, org_store
    monkeypatch.setattr(group_store, "get_group", lambda g: {"org_id": 6} if g == 3 else None)
    monkeypatch.setattr(org_store, "home_org", lambda sub: 77 if sub == "u9" else None)
    assert M.org_de_l_app({"owner_type": "org", "owner_id": "5"}) == 5
    assert M.org_de_l_app({"owner_type": "group", "owner_id": "3"}) == 6
    assert M.org_de_l_app({"owner_type": "group", "owner_id": "4"}) is None
    assert M.org_de_l_app({"owner_type": "user", "owner_id": "u9", "context_org_id": 8}) == 8
    assert M.org_de_l_app({"owner_type": "user", "owner_id": "u9", "context_org_id": None}) == 77
    assert M.org_de_l_app({"owner_type": None, "owner_id": None}) is None


def test_le_kind_app_est_enregistre_et_gouvernable():
    from oto_mcp.capabilities import resources_contract as RC
    assert "app" in ownership.RESOURCE_KINDS and RC.KIND_OF["app"] == "app"


def test_tableau_de_l_org(monkeypatch):
    monkeypatch.setattr(ownership, "org_ou_vit", lambda t, r: {"1": (4, True), "2": (None, False),
                                                               "3": (None, True)}[r])
    assert M.tableau_de_l_org("1", 4) is True
    assert M.tableau_de_l_org("1", 5) is False
    assert M.tableau_de_l_org("1", None) is False
    assert M.tableau_de_l_org("2", 4) is False
    assert M.tableau_de_l_org("3", 4) is False


def test_donner_l_app_a_une_personne_la_range_dans_une_org_ou_elle_est(monkeypatch):
    from oto_mcp import org_store, roles
    vus = []
    monkeypatch.setattr(db.apps, "owner", lambda i: {"owner_type": "org", "owner_id": "42"})
    monkeypatch.setattr(db.apps, "reparent", lambda i, t, o, context_org_id=None: vus.append((t, o, context_org_id)))
    monkeypatch.setattr(org_store, "ensure_home_org", lambda sub: 900)
    monkeypatch.setattr(roles, "is_org_member", lambda sub, org: sub == "membre" and org == 42)
    A._reparenter("5", "user", "membre")
    A._reparenter("5", "user", "dehors")
    A._reparenter("5", "org", "7")
    assert vus == [("user", "membre", 42), ("user", "dehors", 900), ("org", "7", None)]


# ── Ce que le HTML demande hors du manifeste ────────────────────────────────

_TRI = '<script>oto.rows("leads", {orderBy: "score"})</script>'


def test_ecrire_rend_les_avertissements_du_html(seams):
    """L'app s'écrit quand même ; qui l'écrit apprend tout de suite qu'elle sera
    refusée à l'ouverture."""
    out = A._app(CTX, A.AppInput(op="create", title="x", manifest=GOOD, html=_TRI))
    assert out["app"] and any('"score"' in w for w in out["warnings"])
    assert seams["create"]
    ok = A._app(CTX, A.AppInput(op="create", title="x", manifest=GOOD,
                                html='<script>oto.rows("leads", {orderBy: "_created_at"})</script>'))
    assert "warnings" not in ok


def test_un_defaut_du_lecteur_de_html_n_ecrit_rien(seams, monkeypatch):
    """Les avertissements se calculent AVANT l'écriture : un lecteur qui casse refuse
    sans laisser une app créée qu'un agent recréerait en doublon."""
    def casse(manifest, html):
        raise RuntimeError("lecteur en panne")
    monkeypatch.setattr(A, "avertissements", casse)
    with pytest.raises(RuntimeError):
        A._app(CTX, A.AppInput(op="create", title="x", manifest=GOOD, html=_TRI))
    with pytest.raises(RuntimeError):
        A._app(CTX, A.AppInput(op="patch", app_id=5, edits=[{"find": "x", "replace": "y"}]))
    assert seams["create"] == [] and seams["update"] == []


def test_validate_juge_le_html(seams):
    out = A._app(CTX, A.AppInput(op="validate", manifest=GOOD, html=_TRI))
    assert out["ok"] is True and out["warnings"]


def test_validate_ne_juge_pas_le_html_d_un_manifeste_a_corriger(seams):
    out = A._app(CTX, A.AppInput(op="validate", manifest={"tables": "leads"}, html=_TRI))
    assert out["ok"] is False and "warnings" not in out


# ── op=patch : changer une ligne sans renvoyer le HTML ──────────────────────

def test_patch_remplace_et_rend_un_recu_sans_html(seams):
    out = A._app(CTX, A.AppInput(op="patch", app_id=5, expected_rev="abc",
                                 edits=[{"find": "<p>x</p>", "replace": "<p>y</p>"}]))
    # `target` : l'app ne passe pas par un brouillon, l'écriture est vivante.
    assert out == {"rev": "abc", "replaced": 1, "target": "live"}
    (app_id, by, fields), = seams["update"]
    assert (app_id, by, fields["html"]) == (5, "u1", "<p>y</p>")
    assert set(fields) == {"html"}


def test_patch_refuse_tout_et_n_ecrit_rien(seams):
    e = _refus(lambda: A._app(CTX, A.AppInput(op="patch", app_id=5, edits=[
        {"find": "<p>", "replace": "<div>"}, {"find": "absent", "replace": "z"}])))
    assert (e.status, e.code) == (400, "invalid_edits")
    assert seams["update"] == []


def test_patch_trop_long_refuse_sans_ecrire(seams):
    e = _refus(lambda: A._app(CTX, A.AppInput(op="patch", app_id=5, edits=[
        {"find": "x", "replace": "y" * (A.MAX_HTML + 1)}])))
    assert (e.status, e.code) == (400, "invalid_edits") and seams["update"] == []


def test_patch_rend_les_avertissements(seams, monkeypatch):
    monkeypatch.setattr(A.db.apps, "get", lambda i: dict(ROW, id=i, manifest=GOOD, html=_TRI))
    out = A._app(CTX, A.AppInput(op="patch", app_id=5, edits=[
        {"find": "<script>", "replace": "<script>/* v2 */"}]))
    assert out["replaced"] == 1 and any('"score"' in w for w in out["warnings"])


def test_patch_conflit(seams):
    e = _refus(lambda: A._app(CTX, A.AppInput(op="patch", app_id=5, expected_rev="old",
                                              edits=[{"find": "x", "replace": "y"}])))
    assert (e.status, e.code) == (409, "conflict")


def test_patch_sans_expected_rev_ecrit_contre_la_revision_lue(seams, monkeypatch):
    """Le HTML remplacé est calculé sur la révision LUE : l'écrire sans elle écraserait
    sans un mot une écriture passée entre la lecture et l'écriture."""
    vus = []

    def update(app_id, *, by, expected_rev=None, **fields):
        vus.append(expected_rev)
        return dict(ROW, **fields)
    monkeypatch.setattr(db.apps, "update", update)
    A._app(CTX, A.AppInput(op="patch", app_id=5, edits=[{"find": "x", "replace": "y"}]))
    assert vus == ["abc"]


def test_patch_sans_lire_ce_que_l_app_declare_est_refuse(seams, monkeypatch):
    """Comme update : ni l'éditeur ni l'auteur d'avant n'atteignent le tableau déclaré."""
    monkeypatch.setattr(db.apps, "get", lambda i: dict(
        ROW, id=i, updated_by="autre", manifest={"tables": {"t": {"table": "99"}}}))
    e = _refus(lambda: A._app(CTX, A.AppInput(op="patch", app_id=5,
                                              edits=[{"find": "x", "replace": "y"}])))
    assert (e.status, e.code) == (403, "would_break_app") and seams["update"] == []


# ── Un éditeur sans les tableaux de l'app : il écrit, l'auteur reste ─────────

class _StoreAuteur(_Store):
    """L'auteur voit aussi le tableau 99 (champ `score`), que l'éditeur ne voit pas."""

    def _resolve(self, ref, write=False):
        return 99 if str(ref) == "99" else super()._resolve(ref, write)

    def get_schema(self, ref):
        if str(ref) == "99":
            return {"fields": [{"key": "score"}]}
        return super().get_schema(ref)


SANS = {"tables": {"t": {"table": "99", "fields": ["score"]}}}


@pytest.fixture
def editeur(seams, monkeypatch):
    """u1 édite une app dont `auteur` est l'auteur, qui déclare le tableau 99 (que u1
    ne lit pas) ; `seams["auteur_voit"]` coupe l'accès de l'auteur."""
    import oto_mcp.datastore.core as core
    seams["auteur_voit"] = True
    monkeypatch.setattr(core, "make_store", lambda sub: _StoreAuteur()
                        if sub == "auteur" and seams["auteur_voit"] else _Store())
    seams["orgs"]["99"] = ORG_DU_PROJET
    row = dict(ROW, updated_by="auteur", manifest={
        "title": None, "height": 480, "files": False, "agents": {},
        "tables": {"t": {"table": "99", "fields": ["score"], "set": {}, "add": []}}})
    monkeypatch.setattr(db.apps, "get", lambda i: dict(row, id=i) if i == 5 else None)
    vus = []

    def update(app_id, *, by, edited_by=None, expected_rev=None, **fields):
        vus.append((by, edited_by, fields))
        return dict(row, **{k: v for k, v in fields.items() if v is not None and v is not ...},
                    updated_by=by, edited_by=edited_by)
    monkeypatch.setattr(db.apps, "update", update)
    from oto_mcp.capabilities import apps_auteur_prevenu
    monkeypatch.setattr(apps_auteur_prevenu, "prevenir", lambda avant, apres: False)
    seams["ecrit"] = vus
    return seams


@pytest.mark.parametrize("inp", [
    dict(op="patch", edits=[{"find": "x", "replace": "y"}]),
    dict(op="update", html="<p>neuf</p>"),
    dict(op="update", title="Renommée"),
    # Le même manifeste, renvoyé tel quel, avec seulement une autre hauteur.
    dict(op="update", manifest={"height": 900, **SANS}),
])
def test_un_editeur_sans_les_tableaux_ecrit_et_l_auteur_reste(editeur, inp):
    A._app(CTX, A.AppInput(app_id=5, **inp))
    ((by, edited_by, _),) = editeur["ecrit"]
    assert (by, edited_by) == ("auteur", "u1")


def test_le_manifeste_resolu_par_l_auteur_est_celui_ecrit(editeur):
    A._app(CTX, A.AppInput(op="update", app_id=5, manifest={"height": 900, **SANS}))
    ((_, _, fields),) = editeur["ecrit"]
    assert fields["manifest"]["tables"]["t"]["table"] == "99"
    assert fields["manifest"]["height"] == 900


@pytest.mark.parametrize("manifest", [
    # Un champ de plus sur le tableau qu'il ne lit pas.
    {"tables": {"t": {"table": "99", "fields": ["score", "autre"]}}},
    # Le même tableau, plus de liste de champs : tout lire.
    {"tables": {"t": {"table": "99"}}},
    # Un geste d'écriture en plus.
    {"tables": {"t": {"table": "99", "fields": ["score"], "set": {"score": ["1"]}}}},
    # Un tableau en plus, qu'il ne lit pas non plus.
    {"tables": {"t": {"table": "99", "fields": ["score"]}, "u": {"table": "99"}}},
    # Un agent en plus.
    {**SANS, "agents": {"a": 9}},
    # Le dépôt de fichiers ouvert.
    {**SANS, "files": True},
])
def test_un_editeur_sans_les_tableaux_ne_change_pas_ce_que_l_app_declare(editeur, manifest):
    e = _refus(lambda: A._app(CTX, A.AppInput(op="update", app_id=5, manifest=manifest)))
    assert (e.status, e.code) == (400, "invalid_manifest") and editeur["ecrit"] == []


def test_un_auteur_qui_ne_lit_plus_ses_tableaux_ne_couvre_personne(editeur):
    editeur["auteur_voit"] = False
    e = _refus(lambda: A._app(CTX, A.AppInput(op="patch", app_id=5,
                                              edits=[{"find": "x", "replace": "y"}])))
    assert (e.status, e.code) == (403, "would_break_app") and editeur["ecrit"] == []


def test_un_editeur_qui_atteint_tout_en_devient_l_auteur(editeur, monkeypatch):
    import oto_mcp.datastore.core as core
    monkeypatch.setattr(core, "make_store", lambda sub: _StoreAuteur())
    A._app(CTX, A.AppInput(op="update", app_id=5, title="Renommée"))
    ((by, edited_by, _),) = editeur["ecrit"]
    assert (by, edited_by) == ("u1", "u1")


def test_validate_dit_bon_un_manifeste_qui_garde_l_auteur(editeur):
    ok = A._app(CTX, A.AppInput(op="validate", app_id=5, manifest={"height": 900, **SANS}))
    assert ok["ok"] is True
    ko = A._app(CTX, A.AppInput(op="validate", app_id=5,
                                manifest={"tables": {"t": {"table": "99"}}}))
    assert ko["ok"] is False and ko["problems"]


def test_publier_un_brouillon_sans_ses_tableaux_garde_son_auteur(editeur, monkeypatch):
    brouillon = {"manifest": dict(SANS), "html": "<p>d</p>", "by": "auteur",
                 "edited_by": "auteur", "at": "t", "rev": "d1"}
    monkeypatch.setattr(db.app_versions, "draft", lambda i: brouillon)
    vus = []

    def publish(app_id, *, by, expected_rev, manifest, note=None, edited_by=None):
        vus.append((by, edited_by, manifest["tables"]["t"]["table"]))
        return dict(ROW, updated_by=by)
    monkeypatch.setattr(db.app_versions, "publish", publish)
    A._app(CTX, A.AppInput(op="publish", app_id=5, expected_rev="d1"))
    assert vus == [("auteur", "u1", "99")]


def test_publier_un_brouillon_qui_declare_autre_chose_qu_en_ligne_est_refuse(
        editeur, monkeypatch):
    """Un éditeur qui n'est pas l'auteur ne publie que ce que la version en ligne déclare
    déjà : un brouillon de l'auteur qui ouvre le dépôt de fichiers lui est refusé."""
    brouillon = {"manifest": {**SANS, "files": True}, "html": "<p>d</p>", "by": "auteur",
                 "edited_by": "auteur", "at": "t", "rev": "d1"}
    monkeypatch.setattr(db.app_versions, "draft", lambda i: brouillon)
    monkeypatch.setattr(db.app_versions, "publish",
                        lambda *a, **k: pytest.fail("publié"))
    with pytest.raises(AuthzDenied) as e:
        A._app(CTX, A.AppInput(op="publish", app_id=5, expected_rev="d1"))
    assert e.value.code == "invalid_manifest"


@pytest.mark.parametrize("ecrit, attendu", [
    ({"updated_by": "a", "edited_by": None}, False),
    ({"updated_by": "a", "edited_by": "a"}, False),
    ({"updated_by": "a", "edited_by": "e"}, True),
])
def test_un_geste_demande_l_accord_si_un_autre_que_l_auteur_a_ecrit(ecrit, attendu):
    from oto_mcp.capabilities import apps_appel as C
    assert C.accord_exige(ecrit) is attendu


@pytest.mark.parametrize("avant, apres, attendu", [
    # L'auteur écrit lui-même : personne à prévenir.
    ({"updated_by": "a", "edited_by": "a"}, {"updated_by": "a", "edited_by": "a"}, None),
    # Un autre écrit après l'auteur : l'auteur est prévenu.
    ({"updated_by": "a", "edited_by": None}, {"updated_by": "a", "edited_by": "e"}, "a"),
    # Le même continue sa série : une fois suffit.
    ({"updated_by": "a", "edited_by": "e"}, {"updated_by": "a", "edited_by": "e"}, None),
    # Un deuxième éditeur prend la suite : prévenu de nouveau.
    ({"updated_by": "a", "edited_by": "e"}, {"updated_by": "a", "edited_by": "f"}, "a"),
])
def test_l_auteur_est_prevenu_au_debut_d_une_serie(avant, apres, attendu):
    from oto_mcp.capabilities import apps_auteur_prevenu as P
    assert P.a_prevenir(avant, apres) == attendu


def test_ecrire_le_brouillon_sans_ses_tableaux_garde_son_auteur(editeur, monkeypatch):
    brouillon = {"manifest": dict(SANS), "html": "<p>x</p>", "by": "auteur",
                 "edited_by": "auteur", "at": "t", "rev": "d1"}
    monkeypatch.setattr(db.app_versions, "draft", lambda i: brouillon)
    monkeypatch.setattr(db.apps, "get", lambda i: dict(
        ROW, id=i, updated_by="auteur", drafts_enabled=True, manifest=dict(SANS)))
    vus = []

    def write_draft(app_id, *, by, edited_by=None, expected_rev=None, manifest=None, html=None):
        vus.append((by, edited_by))
        return {**brouillon, "by": by, "edited_by": edited_by}
    monkeypatch.setattr(db.app_versions, "write_draft", write_draft)
    A._app(CTX, A.AppInput(op="patch", app_id=5, edits=[{"find": "x", "replace": "y"}]))
    A._app(CTX, A.AppInput(op="update", app_id=5, manifest={"height": 700, **SANS}))
    assert vus == [("auteur", "u1"), ("auteur", "u1")]


def test_restaurer_sans_les_tableaux_garde_l_auteur_si_les_declarations_restent(editeur):
    editeur["old_manifest"] = {"height": 300, **SANS}
    A._app(CTX, A.AppInput(op="restore", app_id=5, revision_id=3))
    ((by, edited_by, fields),) = editeur["ecrit"]
    assert (by, edited_by, fields["manifest"]["height"]) == ("auteur", "u1", 300)


def test_restaurer_sans_les_tableaux_d_autres_declarations_est_refuse(editeur):
    editeur["old_manifest"] = {"tables": {"t": {"table": "99"}}}
    e = _refus(lambda: A._app(CTX, A.AppInput(op="restore", app_id=5, revision_id=3)))
    assert (e.status, e.code) == (400, "invalid_manifest") and editeur["ecrit"] == []


# ── op=source : le HTML par morceaux, le texte qu'un patch écrirait ──────────

def _brouillon(monkeypatch, html="<p>draft</p>"):
    monkeypatch.setattr(db.apps, "get", lambda i: dict(ROW, id=i, drafts_enabled=True)
                        if i == 5 else None)
    monkeypatch.setattr(db.app_versions, "draft", lambda i: {
        "manifest": {}, "html": html, "rev": "d1", "by": "u1", "at": "t"})


def test_source_lit_le_vivant_sans_brouillon(seams):
    out = A._app(CTX, A.AppInput(op="source", app_id=5, search="<p>"))
    assert out["target"] == "live" and out["rev"] == "abc"
    assert out["source"]["matches"] == 1


def test_source_lit_le_brouillon_qu_un_patch_ecrirait(seams, monkeypatch):
    _brouillon(monkeypatch)
    out = A._app(CTX, A.AppInput(op="source", app_id=5, lines=[1]))
    assert out["target"] == "draft" and out["rev"] == "d1"
    assert "draft" in out["source"]["text"]
    # `draft: false` : le vivant, explicitement.
    out = A._app(CTX, A.AppInput(op="source", app_id=5, lines=[1], draft=False))
    assert out["target"] == "live" and "<p>x</p>" in out["source"]["text"]


def test_un_lecteur_ne_lit_jamais_le_brouillon(seams, monkeypatch):
    _brouillon(monkeypatch)
    seams["rights"]["write"] = False
    out = A._app(CTX, A.AppInput(op="source", app_id=5, lines=[1]))
    assert out["target"] == "live" and "draft" not in out["source"]["text"]
    assert _refus(lambda: A._app(CTX, A.AppInput(op="source", app_id=5, draft=True))).code \
        == "draft_editors_only"


def test_source_sans_ecriture_ni_beta(seams):
    seams["rights"]["write"] = False
    seams["beta"] = False
    A._app(CTX, A.AppInput(op="source", app_id=5))
    assert seams["options"] == []


def test_source_draft_true_sans_brouillon_est_refuse(seams):
    assert _refus(lambda: A._app(CTX, A.AppInput(op="source", app_id=5, draft=True))).code \
        == "no_draft"


def test_source_refus_nomme(seams):
    assert _refus(lambda: A._app(CTX, A.AppInput(op="source", app_id=5, lines=[0]))).code \
        == "invalid_source"
