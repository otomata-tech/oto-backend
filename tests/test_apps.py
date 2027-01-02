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
    # Personne n'est dit à coup sûr seul à avoir écrit l'app (`db/app_ecrivains.py`).
    monkeypatch.setattr(db.app_ecrivains, "seul", lambda *a: None)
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
    # Les partages de l'app (garde-fou d'une app ouverte sans rôles) : aucun par défaut.
    rec["partages"] = []
    monkeypatch.setattr(ownership, "list_grants", lambda t, rid: rec["partages"])
    # Les périmètres des partages vivants (`set_scope`) et les partages en attente :
    # aucun par défaut.
    rec["vivants"] = []
    monkeypatch.setattr(db.apps, "app_role_grants", lambda rid: rec["vivants"])
    monkeypatch.setattr(db.apps, "expired_app_grants", lambda rid: [])
    rec["en_attente"] = []
    from oto_mcp import partage_en_attente
    monkeypatch.setattr(partage_en_attente, "lister", lambda kind, rid: rec["en_attente"])
    # Le verrou d'app (`apps_verrou`, pris quand le standard est exigé) : sans base ici,
    # on note seulement les apps tenues.
    import contextlib
    from oto_mcp.capabilities import apps_verrou
    rec["verrous"] = []
    monkeypatch.setattr(apps_verrou, "tenir", lambda app_id: rec["verrous"].append(app_id)
                        or contextlib.nullcontext())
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
    # Le guide `brand` de chaque org : aucun par défaut.
    rec["marques"] = {}
    from oto_mcp.capabilities import apps_marque
    # Le préfixe d'outils que le tenant de l'org déclare (le second nom du pont) : aucun.
    rec["prefixe"] = ""
    from oto_mcp import tool_alias
    monkeypatch.setattr(db, "org_tenant_slug", lambda org, conn=None: "acme")
    monkeypatch.setattr(tool_alias, "declared_prefix_of_tenant",
                        lambda slug: rec["prefixe"] if slug == "acme" else "")
    monkeypatch.setattr(apps_marque, "_guide", lambda org: rec["marques"].get(org, ""))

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


def test_manifeste_juste_au_plafond_passe():
    """Le plafond est inclusif : `MAX_MANIFEST` caractères de JSON passent, un de plus
    est refusé."""
    import json
    vide = len(json.dumps({"title": ""}, ensure_ascii=False))
    _, problems = M.forme({"title": "x" * (M.MAX_MANIFEST - vide)})
    assert not [p for p in problems if "characters" in p]
    _, problems = M.forme({"title": "x" * (M.MAX_MANIFEST - vide + 1)})
    assert problems and "characters" in problems[0]


def test_une_app_porte_jusqu_a_300_tableaux_et_100_agents():
    """Une seule app qui couvre tout un ERP migré (un tableau par table métier) :
    300 tableaux et 100 agents passent, le 301ᵉ tableau et le 101ᵉ agent sont refusés."""
    tables = {f"t{i}": {"table": str(i)} for i in range(M.MAX_TABLES)}
    agents = {f"a{i}": i + 1 for i in range(M.MAX_AGENTS)}
    assert M.MAX_TABLES == 300 and M.MAX_AGENTS == 100
    _, problems = M.forme({"tables": tables, "agents": agents})
    assert not [p for p in problems if p.startswith("At most")]
    tables["trop"] = {"table": "999"}
    agents["trop"] = 999
    _, problems = M.forme({"tables": tables, "agents": agents})
    assert f"At most {M.MAX_TABLES} tables." in problems
    assert f"At most {M.MAX_AGENTS} agents." in problems


def _erp(n_tables: int, n_champs: int) -> dict:
    """Un manifeste d'ERP : `n_tables` tableaux de `n_champs` champs aux noms
    réalistes, chacun écrit (`set`, `add`), et six rôles par pôle qui resserrent chacun
    cinquante tableaux à dix champs."""
    mots = ("client fournisseur commande facture ligne article stock entrepot devis "
            "contrat paiement echeance reglement adresse contact salarie planning "
            "chantier livraison reception avoir remise tarif montant quantite").split()
    tables = {}
    for i in range(n_tables):
        champs = [f"{mots[(i + j) % len(mots)]}_{mots[(i * 7 + j) % len(mots)]}_{j}"
                  for j in range(n_champs)]
        tables[f"{mots[i % len(mots)]}_{i:03d}"] = {
            "table": str(10_000 + i), "fields": champs,
            "set": {champs[0]: ["a_faire", "en_cours", "termine"]}, "add": champs[:5]}
    noms = list(tables)
    roles = {f"pole_{r}": {"tables": {a: {"fields": tables[a]["fields"][:10]}
                                      for a in noms[r * 50:(r + 1) * 50]}}
             for r in range(6)}
    return {"title": "ERP", "tables": tables, "roles": roles, "default_role": "pole_0"}


def test_un_erp_de_300_tableaux_tient_sous_le_plafond_et_se_juge_vite():
    """300 tableaux × 25 champs, écrits, et six rôles : sous `MAX_MANIFEST`, valide, et
    la forme (sans base) se juge en bien moins d'une seconde."""
    import json
    import time
    m = _erp(M.MAX_TABLES, 25)
    assert len(json.dumps(m, ensure_ascii=False)) <= M.MAX_MANIFEST
    t0 = time.perf_counter()
    clean, problems = M.forme(m)
    assert problems == [] and len(clean["tables"]) == M.MAX_TABLES
    assert time.perf_counter() - t0 < 1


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
    # Seul l'aperçu du standard (app privée qui écrit sans rôles), rien du HTML.
    assert all(w.startswith("Not exposed yet") for w in ok.get("warnings", []))


def test_le_pont_sous_le_nom_que_le_tenant_declare(seams, monkeypatch):
    html = '<script>const T = window.acme; T.rows("leads", {filter: {score: 1}})</script>'
    champs = [{"op": "create", "title": "x", "manifest": GOOD, "html": html},
              {"op": "validate", "manifest": GOOD, "html": html}]

    def tris():
        return [any("on score" in w for w in
                    A._app(CTX, A.AppInput(**c)).get("warnings", [])) for c in champs]
    assert tris() == [False, False]              # aucun nom déclaré
    seams["prefixe"] = "acme"
    assert tris() == [True, True]

    def casse(org, conn=None):
        raise RuntimeError("base en panne")
    monkeypatch.setattr(db, "org_tenant_slug", casse)
    assert tris() == [False, False]              # illisible : `oto` seul, et ça s'écrit


_MARQUE = "accent: #AB12CD\n"


@pytest.mark.parametrize("champs", [
    {"op": "create", "title": "x", "manifest": GOOD, "html": "<p>x</p>"},
    {"op": "update", "app_id": 5, "html": "<p>x</p>"},
    {"op": "patch", "app_id": 5, "edits": [{"find": "x", "replace": "y"}]},
    {"op": "restore", "app_id": 5, "revision_id": 3},
    {"op": "validate", "manifest": GOOD, "html": "<p>x</p>"},
    {"op": "validate", "app_id": 5},
])
def test_chaque_ecriture_dit_une_page_hors_marque(seams, champs):
    def marque():
        out = A._app(CTX, A.AppInput(**champs))
        return [w for w in out.get("warnings", []) if "off brand" in w]
    assert marque() == []                       # l'org n'a pas de marque
    seams["marques"][42] = _MARQUE
    assert len(marque()) == 1


def test_publier_dit_une_page_hors_marque(seams, monkeypatch):
    seams["marques"][42] = _MARQUE
    monkeypatch.setattr(db.app_versions, "draft", lambda i: {
        "manifest": {}, "html": "<p>y</p>", "rev": "d1", "by": "u1"})
    monkeypatch.setattr(db.app_versions, "publish", lambda i, **k: dict(ROW, id=i))
    out = A._app(CTX, A.AppInput(op="publish", app_id=5, expected_rev="d1"))
    assert any("off brand" in w for w in out["warnings"])


def test_la_marque_est_celle_de_l_org_de_l_app(seams):
    """L'org active de qui écrit (7) n'est pas celle de l'app (42)."""
    ailleurs = ResolvedCtx(sub="u1", org_id=7)
    ecrire = A.AppInput(op="update", app_id=5, html="<p>x</p>")
    seams["marques"][7] = _MARQUE
    assert "warnings" not in A._app(ailleurs, ecrire)
    seams["marques"][42] = _MARQUE
    del seams["marques"][7]
    assert "off brand" in A._app(ailleurs, ecrire)["warnings"][0]


def test_la_borne_ne_coupe_pas_la_marque(seams):
    seams["marques"][42] = _MARQUE
    html = "\n".join(f'oto.rows("leads", {{orderBy: "f{i}"}})' for i in range(50))
    # Et des garde-fous qui rempliraient la borne à eux seuls.
    m = {"tables": {f"users{i}": {"table": "12", "fields": ["name"], "add": ["name"]}
                    for i in range(30)} | GOOD["tables"]}
    out = A._avertir(m, html, org=42)["warnings"]
    assert len(out) == A.MAX_WARNINGS and "off brand" in out[1]


def test_un_guide_de_marque_illisible_n_empeche_pas_d_ecrire(seams, monkeypatch):
    from oto_mcp.capabilities import apps_marque

    def casse(org):
        raise RuntimeError("base en panne")
    monkeypatch.setattr(apps_marque, "_guide", casse)
    out = A._app(CTX, A.AppInput(op="update", app_id=5, html="<p>y</p>"))
    assert out["app"] and "warnings" not in out and seams["update"]


def test_un_defaut_du_lecteur_de_html_n_ecrit_rien(seams, monkeypatch):
    """Les avertissements se calculent AVANT l'écriture : un lecteur qui casse refuse
    sans laisser une app créée qu'un agent recréerait en doublon."""
    def casse(manifest, html, ponts=()):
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


# ── Standard de sécurité : refusé dès que l'app est exposée ─────────────────
#
# Un réglage d'instance (`OTO_APPS_STANDARD_SECURITE_EXIGE`), éteint par défaut : les
# tests du refus l'allument (`exige`), ceux de l'avertissement le laissent éteint.


@pytest.fixture(autouse=True)
def _standard_eteint(monkeypatch):
    monkeypatch.delenv(A.ENV_STANDARD_EXIGE, raising=False)


@pytest.fixture
def exige(monkeypatch):
    monkeypatch.setenv(A.ENV_STANDARD_EXIGE, "1")


UTILISER = {"principal_type": "user", "principal_id": "u2", "role": "contributor",
            "expired": False}
# Au standard : le rôle par défaut lit seulement, `member` (donné par partage) écrit.
CONFORME = {**GOOD, "roles": {"viewer": {"tables": {"leads": {"set": {}, "add": []}}},
                              "member": {"label": "Member"}},
            "default_role": "viewer"}


def _hors_standard(fn) -> AuthzDenied:
    e = _refus(fn)
    assert e.code == "app_security_standard" and e.status == 400
    return e


def test_une_app_partagee_qui_ecrit_sans_roles_est_refusee(seams, exige):
    """Le refus EST l'alerte : code, chaque violation (tableau, geste, rôle) et la
    correction, dans le message (ce qu'un agent lit en MCP) et dans `details`."""
    seams["partages"] = [UTILISER]
    e = _hors_standard(lambda: A._app(CTX, A.AppInput(op="update", app_id=5, manifest=GOOD)))
    (v,) = e.details["violations"]
    assert (v["rule"], v["table"], v["op"], v["role"]) == ("writes_without_roles", "leads",
                                                           "set", None)
    assert "APP_SECURITY_STANDARD" in e.message and "leads" in e.message
    assert v["fix"] in e.message and "roles_example" in v["fix"]
    assert '"default_role": "viewer"' in e.details["roles_example"]
    assert e.details["roles_example"] in e.message
    assert seams["update"] == []  # rien d'écrit


def test_voir_modifier_echu_ou_au_proprietaire_n_expose_pas(seams, monkeypatch):
    """Voir n'écrit rien par l'app (`app_view_only`) ; Modifier / Gérer réécrit le
    manifeste ; un partage échu ou à qui possède l'app n'ouvre rien."""
    for g in ({"role": "viewer", "expired": False}, {"role": "editor", "expired": False},
              {"role": "manager", "expired": False}, {"role": "contributor", "expired": True}):
        seams["partages"] = [{"principal_type": "user", "principal_id": "u2", **g}]
        out = A._app(CTX, A.AppInput(op="update", app_id=5, manifest=GOOD))
        assert out["warnings"][0].startswith("Not exposed yet")
    monkeypatch.setattr(db.apps, "get", lambda i: dict(ROW, id=i, owner_type="org",
                                                       owner_id="42") if i == 5 else None)
    seams["partages"] = [{"principal_type": "org", "principal_id": "42", "role": "contributor",
                          "expired": False}]
    assert A._app(CTX, A.AppInput(op="update", app_id=5, manifest=GOOD))["app"]


def test_un_brouillon_prive_n_est_pas_bloque_il_est_averti_en_tete(seams):
    html = "<script>" + ";".join(f'oto.rows("leads", {{orderBy: "f{i}"}})'
                                 for i in range(40)) + "</script>"
    out = A._app(CTX, A.AppInput(op="update", app_id=5, manifest=GOOD, html=html))
    assert len(out["warnings"]) == A.MAX_WARNINGS
    assert out["warnings"][0].startswith("Not exposed yet") and "writes_without_roles" in \
        out["warnings"][0]
    assert seams["update"]


def test_une_app_d_avant_le_standard_refuse_toute_ecriture_qui_la_laisse_dehors(
        seams, monkeypatch, exige):
    """Exposée et hors standard : un patch du HTML, un titre, une restauration, une
    publication qui ne corrigent rien sont refusés ; rien n'est écrit."""
    monkeypatch.setattr(db.apps, "get", lambda i: dict(ROW, id=i, manifest=GOOD) if i == 5
                        else None)
    seams["partages"] = [UTILISER]
    seams["old_manifest"] = GOOD
    for inp in (A.AppInput(op="patch", app_id=5, edits=[{"find": "x", "replace": "y"}]),
                A.AppInput(op="update", app_id=5, title="Renamed"),
                A.AppInput(op="update", app_id=5, html="<p>y</p>"),
                A.AppInput(op="restore", app_id=5, revision_id=3)):
        _hors_standard(lambda: A._app(CTX, inp))
    assert seams["update"] == []


def test_l_ecriture_qui_corrige_seule_passe(seams, monkeypatch):
    monkeypatch.setattr(db.apps, "get", lambda i: dict(ROW, id=i, manifest=GOOD) if i == 5
                        else None)
    seams["partages"] = [UTILISER]
    out = A._app(CTX, A.AppInput(op="update", app_id=5, manifest=CONFORME))
    assert out["app"] and not any("Not exposed yet" in w for w in out.get("warnings", []))
    (_, _, champs), = seams["update"]
    assert champs["manifest"]["default_role"] == "viewer"


def test_une_app_qui_prete_est_exposee(seams, exige, monkeypatch):
    monkeypatch.setattr(db.apps, "get", lambda i: dict(ROW, id=i, acts_as="u1") if i == 5
                        else None)
    e = _hors_standard(lambda: A._app(CTX, A.AppInput(op="update", app_id=5, manifest=GOOD)))
    assert "act_as" in e.message and e.details["exposure"] == ["lends access (act_as)"]
    out = A._app(CTX, A.AppInput(op="validate", app_id=5, manifest=GOOD))
    assert out["ok"] is False and out["security_violations"][0]["table"] == "leads"
    assert A._app(CTX, A.AppInput(op="validate", app_id=5, manifest=CONFORME))["ok"]


def test_preter_une_app_hors_standard_est_refuse(seams, exige, monkeypatch):
    from oto_mcp import roles
    from oto_mcp.capabilities import apps_appel
    monkeypatch.setattr(db.apps, "get", lambda i: dict(ROW, id=i, manifest=GOOD) if i == 5
                        else None)
    monkeypatch.setattr(ownership, "can_govern", lambda *a: True)
    monkeypatch.setattr(roles, "is_org_member", lambda sub, org: True)
    monkeypatch.setattr(apps_appel, "prets_permis", lambda org: True)
    prete = []
    monkeypatch.setattr(db.apps, "set_acts_as", lambda *a, **k: prete.append(a))
    e = _hors_standard(lambda: A._app(CTX, A.AppInput(op="act_as", app_id=5, enabled=True,
                                                      expected_rev="abc")))
    assert "would lend access" in e.message and prete == []
    # Cesser de prêter ne se bloque jamais.
    monkeypatch.setattr(db.apps, "set_acts_as", lambda *a, **k: dict(ROW, id=5, acts_as=None))
    A._app(CTX, A.AppInput(op="act_as", app_id=5, enabled=False))


def test_partage_par_defaut_en_utiliser_a_la_naissance_refuse_la_creation(seams, exige):
    seams["defaut"] = "contributor"
    e = _hors_standard(lambda: A._app(CTX, A.AppInput(op="create", title="x", manifest=GOOD)))
    assert "default sharing" in e.message
    assert seams["create"] == [] and seams["grants"] == []
    assert A._app(CTX, A.AppInput(op="validate", manifest=GOOD))["ok"] is False
    assert A._app(CTX, A.AppInput(op="create", title="x", manifest=CONFORME))["app"]
    for role in ("viewer", "editor"):  # Voir n'écrit pas ; Modifier réécrit le manifeste
        seams["defaut"] = role
        assert A._app(CTX, A.AppInput(op="create", title="x", manifest=GOOD))["app"]


def test_poser_un_role_sur_une_app_hors_standard_est_refuse(seams, exige, monkeypatch):
    monkeypatch.setattr(db.apps, "get", lambda i: dict(ROW, id=i, manifest={
        **GOOD, "roles": {"viewer": {}}, "default_role": "viewer"}) if i == 5 else None)
    monkeypatch.setattr(ownership, "can_govern", lambda *a: True)
    seams["partages"] = [UTILISER]
    e = _hors_standard(lambda: A._app(CTX, A.AppInput(
        op="set_role", app_id=5, principal_type="user", principal_id="u2", role="viewer")))
    assert e.details["violations"][0]["rule"] == "default_role_writes"


def test_poser_un_role_que_le_brouillon_corrige_passe(seams, monkeypatch):
    """Une app d'avant le standard prépare ses rôles au brouillon : `set_role` se juge
    sur lui, puis la publication la corrige."""
    monkeypatch.setattr(db.apps, "get", lambda i: dict(ROW, id=i, manifest=GOOD) if i == 5
                        else None)
    monkeypatch.setattr(db.app_versions, "draft", lambda i: {"manifest": CONFORME})
    monkeypatch.setattr(ownership, "can_govern", lambda *a: True)
    monkeypatch.setattr(db.apps, "through_app_of", lambda i: [])
    monkeypatch.setattr(db.apps, "set_app_role", lambda *a: True)
    monkeypatch.setattr(db.apps, "app_role_grants", lambda rid: [])
    seams["partages"] = [UTILISER]
    A._app(CTX, A.AppInput(op="set_role", app_id=5, principal_type="user",
                           principal_id="u2", role="member"))


def test_partager_en_utiliser_une_app_hors_standard_est_refuse(seams, exige, monkeypatch):
    from oto_mcp.capabilities import apps_reprise
    monkeypatch.setattr(db.apps, "get", lambda i: dict(ROW, id=i, manifest=GOOD) if i == 5
                        else None)
    e = _hors_standard(lambda: apps_reprise.juger("app", "5", "contributor", ("user", "u2"),
                                                  None))
    assert "would be shared as Use" in e.message
    _hors_standard(lambda: apps_reprise.juger("app", "5", "contributor", None, None))
    apps_reprise.juger("app", "5", "viewer", ("user", "u2"), None)  # Voir : n'écrit rien
    apps_reprise.juger("app", "5", "editor", ("user", "u2"), None)  # Modifier : réécrit
    apps_reprise.juger("app", "5", "contributor", ("user", "u1"), None)  # à qui la possède
    monkeypatch.setattr(db.apps, "get", lambda i: dict(ROW, id=i, manifest=CONFORME))
    apps_reprise.juger("app", "5", "contributor", ("user", "u2"), None)



def test_ecrire_les_fichiers_d_une_app_en_arbre_juge_ses_partages(seams, monkeypatch):
    """Une app en arbre (brouillon comme vivante) : l'écriture de ses fichiers lit ses
    partages, comme un `patch` — partagée en Utiliser, elle est exposée : averti
    réglage éteint, refusé réglage allumé."""
    monkeypatch.setattr(A.V, "ecrire", lambda ctx, row, **k: {"rev": "r2"})
    monkeypatch.setattr(A, "_devenir_auteur_ou_refus", lambda ctx, row: "u1")
    monkeypatch.setattr(A, "_update", lambda *a, **k: {**ROW, "rev": "r2"})
    seams["partages"] = [UTILISER]
    clean, _ = M.forme(GOOD)
    row = dict(ROW, manifest=clean)
    for draft in (True, False):
        out = A._ecrire_l_arbre(CTX, row, {"draft": draft, "manifest": clean, "rev": "abc"},
                                None, "<p>y</p>", None)
        assert out["warnings"][0].startswith("This app is shared as Use"), draft
        assert "writes_without_roles" in out["warnings"][0]
    monkeypatch.setenv(A.ENV_STANDARD_EXIGE, "1")
    for draft in (True, False):
        _hors_standard(lambda: A._ecrire_l_arbre(
            CTX, row, {"draft": draft, "manifest": clean, "rev": "abc"}, None, "<p>y</p>",
            None))


def test_un_partage_utiliser_en_attente_expose_l_app(seams, exige):
    """Un partage Utiliser vers une adresse sans compte deviendra vivant à l'inscription
    sans repasser par le standard : il expose l'app dès qu'il est posé."""
    seams["en_attente"] = [{"resource_role": "contributor"}]
    e = _hors_standard(lambda: A._app(CTX, A.AppInput(op="update", app_id=5, manifest=GOOD)))
    assert "pending Use share" in e.message
    seams["en_attente"] = [{"resource_role": "viewer"}]
    assert A._app(CTX, A.AppInput(op="update", app_id=5, manifest=GOOD))["app"]


def test_set_role_se_juge_sur_la_version_en_ligne_qui_declare_le_role(seams, monkeypatch,
                                                                      exige):
    """La version en ligne déclare le rôle : c'est elle qui sert, elle qui se juge — un
    brouillon conforme n'y change rien."""
    en_ligne = {**GOOD, "roles": {"viewer": {}, "member": {}}, "default_role": "viewer"}
    monkeypatch.setattr(db.apps, "get", lambda i: dict(ROW, id=i, manifest=en_ligne)
                        if i == 5 else None)
    monkeypatch.setattr(db.app_versions, "draft", lambda i: {"manifest": CONFORME})
    monkeypatch.setattr(ownership, "can_govern", lambda *a: True)
    seams["partages"] = [UTILISER]
    _hors_standard(lambda: A._app(CTX, A.AppInput(
        op="set_role", app_id=5, principal_type="user", principal_id="u2", role="member")))


def test_rendre_un_partage_au_role_par_defaut_se_juge_comme_ce_role(seams, monkeypatch,
                                                                    exige):
    """`set_role` sans rôle rend le partage au rôle par défaut, qui peut écrire PLUS que
    le rôle quitté : jugé comme `set_role role=<default_role>` — refusé sur une app
    exposée hors standard, permis sur une app au standard."""
    hors = {**GOOD, "roles": {"viewer": {}}, "default_role": "viewer"}
    app = {"manifest": hors}
    monkeypatch.setattr(db.apps, "get", lambda i: dict(ROW, id=i, manifest=app["manifest"])
                        if i == 5 else None)
    monkeypatch.setattr(ownership, "can_govern", lambda *a: True)
    monkeypatch.setattr(db.apps, "through_app_of", lambda i: [])
    poses = []
    monkeypatch.setattr(db.apps, "set_app_role", lambda *a: poses.append(a) or True)
    seams["partages"] = [UTILISER]
    _hors_standard(lambda: A._app(CTX, A.AppInput(
        op="set_role", app_id=5, principal_type="user", principal_id="u2", role=None)))
    assert poses == []
    app["manifest"] = CONFORME
    A._app(CTX, A.AppInput(op="set_role", app_id=5, principal_type="user",
                           principal_id="u2", role=None))
    assert poses


def test_poser_un_perimetre_se_juge_sur_les_perimetres_qu_il_laisse(seams, monkeypatch,
                                                                     exige):
    """`set_scope` qui POSE un périmètre fait de sa colonne une colonne de périmètre : si
    un rôle sans périmètre l'écrit, refusé avant d'écrire ; un périmètre sur une colonne
    que personne n'écrit passe."""
    from oto_mcp.datastore import core
    manifeste = {"tables": {"leads": {"table": "12", "fields": ["name", "status"],
                                      "set": {"status": ["ok", "no"]}}},
                 "roles": {"viewer": {"tables": {"leads": {"set": {}, "add": []}}},
                           "member": {}},
                 "default_role": "viewer"}
    clean, _ = M.forme(manifeste)
    monkeypatch.setattr(db.apps, "get", lambda i: dict(ROW, id=i, manifest=clean)
                        if i == 5 else None)
    monkeypatch.setattr(ownership, "can_govern", lambda *a: True)
    monkeypatch.setattr(db.apps, "through_app_of", lambda i: [])

    class _S:
        def get_schema(self, ns):
            return {"fields": [{"key": "name", "type": "text"},
                               {"key": "status", "type": "text"}]}
    monkeypatch.setattr(core, "make_store", lambda sub: _S())
    seams["partages"] = [UTILISER]
    seams["vivants"] = [{"principal_type": "user", "principal_id": "u2", "role": "contributor",
                         "app_role": None, "app_scope": None, "expires_at": None}]
    poses = []
    monkeypatch.setattr(db.apps, "set_app_scope", lambda *a: poses.append(a) or True)
    e = _hors_standard(lambda: A._app(CTX, A.AppInput(
        op="set_scope", app_id=5, principal_type="user", principal_id="u2",
        scope={"leads": {"status": "ok"}})))
    assert e.details["violations"][0]["rule"] == "scope_field_write" and poses == []
    A._app(CTX, A.AppInput(op="set_scope", app_id=5, principal_type="user",
                           principal_id="u2", scope={"leads": {"name": "Acme"}}))
    assert poses



def _app_hors_standard_ailleurs(seams, monkeypatch, scope_en_place):
    """Une app exposée, déjà hors standard sur un autre tableau (« notes »), dont le
    partage de u2 porte `scope_en_place` ; rend la liste des périmètres écrits."""
    from oto_mcp.datastore import core
    manifeste = {"tables": {"leads": {"table": "12", "fields": ["name", "status", "city"],
                                      "set": {"status": ["ok", "no"]}},
                            "notes": {"table": "13", "fields": ["body"],
                                      "set": {"body": ["a", "b"]}}},
                 "roles": {"viewer": {"tables": {"leads": {"set": {}, "add": []},
                                                 "notes": True}},
                           "member": {}},
                 "default_role": "viewer"}
    clean, _ = M.forme(manifeste)
    monkeypatch.setattr(db.apps, "get", lambda i: dict(ROW, id=i, manifest=clean)
                        if i == 5 else None)
    monkeypatch.setattr(ownership, "can_govern", lambda *a: True)
    monkeypatch.setattr(db.apps, "through_app_of", lambda i: [])

    class _S:
        def get_schema(self, ns):
            return {"fields": [{"key": k, "type": "text"}
                               for k in ("name", "status", "city", "body")]}
    monkeypatch.setattr(core, "make_store", lambda sub: _S())
    seams["partages"] = [UTILISER]
    seams["vivants"] = [{"principal_type": "user", "principal_id": "u2", "role": "contributor",
                         "app_role": None, "app_scope": scope_en_place, "expires_at": None}]
    from oto_mcp.capabilities import apps_garde_fous as G
    assert "default_role_writes" in [v["rule"] for v in G.violations(clean)]
    poses = []
    monkeypatch.setattr(db.apps, "set_app_scope", lambda *a: poses.append(a) or True)
    return poses


def _scope(scope):
    return A.AppInput(op="set_scope", app_id=5, principal_type="user", principal_id="u2",
                      scope=scope)


def test_sur_une_app_hors_standard_seul_un_perimetre_qui_restreint_passe(seams, monkeypatch,
                                                                         exige):
    """App exposée déjà hors standard ailleurs : restreindre (garder chaque contrainte en
    place et en ajouter) passe s'il n'ajoute rien ; lever, changer une valeur ou retirer
    un champ élargit et se refuse ; restreindre sur une colonne qu'un rôle non borné
    écrit AJOUTE une violation, seule nommée."""
    poses = _app_hors_standard_ailleurs(seams, monkeypatch, {"12": {"name": "Acme"}})
    A._app(CTX, _scope({"leads": {"name": "Acme", "city": "Paris"}}))
    assert len(poses) == 1
    for elargit in (None, {"leads": {"name": "Beta"}}, {"leads": {"city": "Paris"}}):
        _hors_standard(lambda: A._app(CTX, _scope(elargit)))
    assert len(poses) == 1
    e = _hors_standard(lambda: A._app(CTX, _scope({"leads": {"name": "Acme",
                                                              "status": "ok"}})))
    assert [v["rule"] for v in e.details["violations"]] == ["scope_field_write"]
    assert len(poses) == 1


def test_un_perimetre_se_juge_aussi_seul(seams, monkeypatch, exige):
    """Le périmètre posé se juge aussi contre l'app sans périmètre : qu'un autre partage
    borne déjà la même colonne ne l'excuse pas."""
    poses = _app_hors_standard_ailleurs(seams, monkeypatch, None)
    seams["vivants"].append({"principal_type": "user", "principal_id": "u3",
                             "role": "contributor", "app_role": None,
                             "app_scope": {"12": {"status": "no"}}, "expires_at": None})
    e = _hors_standard(lambda: A._app(CTX, _scope({"leads": {"status": "ok"}})))
    assert [v["rule"] for v in e.details["violations"]] == ["scope_field_write"]
    assert poses == []


def test_desarchiver_une_app_exposee_se_juge_archiver_jamais(seams, monkeypatch, exige):
    """Désarchiver rend l'app à ses partages Utiliser : jugée comme l'app en ligne
    qu'elle redevient. Archiver retire une exposition : jamais bloqué, et sans verrou ;
    désarchiver tient le verrou de l'app."""
    archives = []
    monkeypatch.setattr(db.apps, "set_archived",
                        lambda i, a: archives.append(a) or dict(ROW, id=i))
    seams["partages"] = [UTILISER]
    clean, _ = M.forme(GOOD)
    monkeypatch.setattr(db.apps, "get", lambda i: dict(ROW, id=i, manifest=clean))
    A._app(CTX, A.AppInput(op="archive", app_id=5))
    _hors_standard(lambda: A._app(CTX, A.AppInput(op="unarchive", app_id=5)))
    assert archives == [True] and seams["verrous"] == [5]
    monkeypatch.setattr(db.apps, "get", lambda i: dict(ROW, id=i, manifest=CONFORME))
    A._app(CTX, A.AppInput(op="unarchive", app_id=5))
    assert archives == [True, False]

# ── Standard de sécurité, réglage éteint (le défaut) : il avertit, ne refuse pas ──

def test_eteint_une_app_exposee_hors_standard_s_ecrit_avertie_en_tete(seams, monkeypatch):
    """Réglage éteint : l'écriture d'une app partagée en Utiliser, ou qui prête, passe ;
    ses violations partent en UN avertissement en tête, qui nomme l'exposition."""
    seams["partages"] = [UTILISER]
    out = A._app(CTX, A.AppInput(op="update", app_id=5, manifest=GOOD))
    assert out["app"] and seams["update"]
    w = out["warnings"][0]
    assert w.startswith("This app is shared as Use") and "warned, not refused" in w
    assert "writes_without_roles" in w
    monkeypatch.setattr(db.apps, "get", lambda i: dict(ROW, id=i, acts_as="u1") if i == 5
                        else None)
    seams["partages"] = []
    out = A._app(CTX, A.AppInput(op="update", app_id=5, manifest=GOOD))
    assert "lends access (act_as)" in out["warnings"][0]


def test_eteint_validate_rend_chaque_violation_sans_refuser(seams, monkeypatch):
    monkeypatch.setattr(db.apps, "get", lambda i: dict(ROW, id=i, acts_as="u1") if i == 5
                        else None)
    out = A._app(CTX, A.AppInput(op="validate", app_id=5, manifest=GOOD))
    assert out["ok"] is True and out["security_violations"][0]["table"] == "leads"
    assert '"default_role": "viewer"' in out["roles_example"]
    assert out["warnings"][0].startswith("This app lends access")
    out = A._app(CTX, A.AppInput(op="validate", app_id=5, manifest=CONFORME))
    assert out["ok"] is True and "security_violations" not in out


def test_eteint_la_creation_partagee_par_defaut_passe_avertie(seams):
    seams["defaut"] = "contributor"
    out = A._app(CTX, A.AppInput(op="create", title="x", manifest=GOOD))
    assert out["app"] and seams["create"] and seams["grants"]
    assert out["warnings"][0].startswith("This app will be shared as Use")


def test_eteint_preter_poser_un_role_et_partager_passent(seams, monkeypatch):
    from oto_mcp import roles
    from oto_mcp.capabilities import apps_appel, apps_reprise
    monkeypatch.setattr(db.apps, "get", lambda i: dict(ROW, id=i, manifest=GOOD) if i == 5
                        else None)
    monkeypatch.setattr(ownership, "can_govern", lambda *a: True)
    monkeypatch.setattr(roles, "is_org_member", lambda sub, org: True)
    monkeypatch.setattr(apps_appel, "prets_permis", lambda org: True)
    class Prete(Exception):
        """Le prêt est écrit : le standard n'a rien refusé avant."""

    def preter(*a, **k):
        raise Prete()
    monkeypatch.setattr(db.apps, "set_acts_as", preter)
    with pytest.raises(Prete):
        A._app(CTX, A.AppInput(op="act_as", app_id=5, enabled=True, expected_rev="abc"))
    apps_reprise.juger("app", "5", "contributor", ("user", "u2"), None)


def test_un_brouillon_prive_reglage_eteint_ne_dit_pas_qu_il_serait_refuse_ici(seams):
    out = A._app(CTX, A.AppInput(op="update", app_id=5, manifest=GOOD))
    assert "on an instance that enforces" in out["warnings"][0]


def test_le_reglage_du_standard_se_lit_en_interrupteur(monkeypatch):
    from oto_mcp import interrupteurs
    assert A.standard_exige() is False
    for brut, attendu in (("", False), ("0", False), ("off", False), ("1", True),
                          ("on", True)):
        monkeypatch.setenv(A.ENV_STANDARD_EXIGE, brut)
        assert A.standard_exige() is attendu
    monkeypatch.setenv(A.ENV_STANDARD_EXIGE, "peut-etre")
    with pytest.raises(interrupteurs.InterrupteurIllisible):
        A.standard_exige()


def test_la_description_dit_si_le_standard_refuse():
    exige = A.description_app(False, True, False)
    eteint = A.description_app(False, False, False)
    assert "SECURITY STANDARD (a prerequisite, refused otherwise)" in exige
    assert "SECURITY STANDARD (warned, not refused, on this instance)" in eteint
    assert "refused otherwise" not in eteint
    # Les règles sont les mêmes des deux côtés.
    assert A._REGLES_DU_STANDARD in exige and A._REGLES_DU_STANDARD in eteint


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


def test_forme_me_range_seulement_quand_vrai():
    clean, problems = M.forme({"me": True})
    assert problems == [] and clean["me"] is True
    clean, problems = M.forme({"me": False})
    assert problems == [] and "me" not in clean
    clean, _ = M.forme({})
    assert "me" not in clean
    _, problems = M.forme({"me": "yes"})
    assert problems == ["`me` must be true or false."]


def test_forme_set_texte_libre():
    clean, problems = M.forme({"tables": {"c": {"table": "7", "set": {"email": "text", "etat": ["a"]}}}})
    assert problems == []
    assert clean["tables"]["c"]["set"] == {"email": "text", "etat": ["a"]}
    _, problems = M.forme({"tables": {"c": {"table": "7", "set": {"email": "texte"}}}})
    assert problems and "free text" in problems[0]


def test_forme_set_types():
    """`number`, `boolean`, `date` : un champ typé, posé par `update_row` / `upsert_row`."""
    raw = {"tables": {"c": {"table": "7", "set": {"n": "number", "b": "boolean",
                                                  "d": "date", "t": "text"}}}}
    clean, problems = M.forme(raw)
    assert problems == [] and clean["tables"]["c"]["set"] == raw["tables"]["c"]["set"]
    _, problems = M.forme({"tables": {"c": {"table": "7", "set": {"n": "money"}}}})
    assert problems and "\"number\", \"boolean\", \"date\"" in problems[0]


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
    # L'identité du lecteur ouverte à l'app (`oto.me()`).
    {**SANS, "me": True},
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


@pytest.mark.parametrize("inp", [
    dict(op="set_role", principal_type="user", principal_id="u2", role="viewer"),
    dict(op="set_scope", principal_type="user", principal_id="u2", scope={}),
    dict(op="grant_through_app", principal_type="user", principal_id="u2", role="viewer"),
    dict(op="act_as", enabled=True, expected_rev="abc")])
def test_gouverner_l_app_se_juge_avant_son_verrou(seams, exige, monkeypatch, inp):
    """Qui lit l'app sans la gouverner est refusé sans la tenir."""
    monkeypatch.setattr(ownership, "can_govern", lambda *a: False)
    e = _refus(lambda: A._app(CTX, A.AppInput(app_id=5, **inp)))
    assert (e.status, e.code) == (403, "forbidden") and seams["verrous"] == []


def test_le_partage_par_defaut_se_pose_sous_le_verrou_et_rejuge(seams, exige, monkeypatch):
    seams["defaut"] = "contributor"
    assert A._app(CTX, A.AppInput(op="create", title="x", manifest=CONFORME))["app"]
    # Repris par le prêt que ce partage pose (réentrant) : la même app, elle seule.
    assert set(seams["verrous"]) == {5} and len(seams["grants"]) == 1
    # L'app relue sous le verrou ne respecte plus le standard : le partage n'est pas
    # posé, l'app reste privée et l'avertissement le dit — la création reste faite.
    clean, _ = M.forme(GOOD)
    monkeypatch.setattr(db.apps, "get", lambda i: dict(ROW, id=i, manifest=clean))
    out = A._app(CTX, A.AppInput(op="create", title="x", manifest=CONFORME))
    assert out["app"] and len(seams["grants"]) == 1
    assert out["warnings"][0].startswith("The organization's default sharing was NOT")


def test_transferer_une_app_se_juge_sur_le_standard(seams, monkeypatch):
    from oto_mcp.capabilities import resources as R
    clean, _ = M.forme(GOOD)
    monkeypatch.setattr(db.apps, "get", lambda i: dict(ROW, id=i, manifest=clean))
    inp = R.ResourceInput(op="transfer", resource_type="app", resource_id="5")
    R._standard_du_transfert(inp, "5")                  # éteint : rien ne se refuse
    monkeypatch.setenv(A.ENV_STANDARD_EXIGE, "1")
    e = _hors_standard(lambda: R._standard_du_transfert(inp, "5"))
    assert "op=transfer" in e.message
    monkeypatch.setattr(db.apps, "get", lambda i: dict(ROW, id=i, manifest=CONFORME))
    R._standard_du_transfert(inp, "5")
    R._standard_du_transfert(R.ResourceInput(op="transfer", resource_type="project",
                                             resource_id="5"), "5")


def test_l_app_occupee_a_la_naissance_le_partage_par_defaut_n_est_pas_pose(seams, exige,
                                                                          monkeypatch):
    from oto_mcp.capabilities import apps_verrou

    def occupee(app_id):
        raise AuthzDenied(409, "conflict", apps_verrou._OCCUPEE)
    monkeypatch.setattr(apps_verrou, "tenir", occupee)
    seams["defaut"] = "contributor"
    out = A._app(CTX, A.AppInput(op="create", title="x", manifest=CONFORME))
    assert out["app"] and seams["create"] and seams["grants"] == []
    assert out["warnings"][0].startswith("The organization's default sharing was NOT")
    assert "nothing was written" not in " ".join(out["warnings"])
