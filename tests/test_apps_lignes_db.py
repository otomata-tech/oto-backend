"""Le PÉRIMÈTRE DE LIGNES d'un lecteur d'app (`docs/apps.md` § Périmètre de lignes), contre
un PostgreSQL réel : deux partenaires sur un même tableau, chacun ne voit, n'écrit et
n'ajoute que SA fiche — par une valeur posée sur son partage (`op=set_scope`, `$share`)
ou par son adresse vérifiée (`$email`). Toutes les portes : lecture, agrégat, lot,
recherche, filtre de l'app, écriture, ajout, consentement, run d'agent ; un périmètre
qui ne se résout pas ne sert rien."""
from __future__ import annotations

import uuid
from contextlib import contextmanager

import pytest

HOTE = "https://manage.oto.cx"

SCHEMA = {"fields": [{"key": "name", "type": "text"}, {"key": "partner_id", "type": "text"},
                     {"key": "contact_email", "type": "email"},
                     {"key": "status", "type": "text"}, {"key": "since", "type": "date"}]}


def _ctx(m, sub):
    from oto_mcp.capabilities._types import ResolvedCtx
    org = m["orgs"].get(sub, m["org"])
    return ResolvedCtx(sub=sub, org_id=org, channel="rest")


def _apps(m, sub, **kw):
    from oto_mcp.capabilities import apps as A
    return A._app(_ctx(m, sub), A.AppInput(app_id=m["app"], **kw))


def _appel(m, sub, **kw):
    from oto_mcp.capabilities import apps_appel as C
    return C._call(_ctx(m, sub), C.AppCallInput(app_id=m["app"], **kw))


def _lire(m, sub, **kw):
    return _appel(m, sub, action="read_rows", table="fiches", **kw)


def _noms(m, sub, **kw):
    return sorted(r["name"] for r in _lire(m, sub, **kw)["rows"])


def _refus(fn, *a, **kw):
    from oto_mcp.capabilities._types import AuthzDenied
    with pytest.raises(AuthzDenied) as e:
        fn(*a, **kw)
    return e.value


@contextmanager
def _verifie(sub):
    """Le jeton de la requête dit l'adresse de `sub` vérifiée (`email_verified`)."""
    from oto_mcp.api import base
    j = base._EMAIL_VERIFIE.set((sub, True))
    try:
        yield
    finally:
        base._EMAIL_VERIFIE.reset(j)


@contextmanager
def _comme(sub):
    from oto_mcp import client_trace, geste
    jeton = client_trace.set_current(ip=None, user_agent=None, origin=HOTE, fetch_dest="empty")
    try:
        with geste.portee(geste.CONSOLE, sub, f"g-{uuid.uuid4().hex[:6]}"):
            yield
    finally:
        client_trace.reset(jeton)


def _consentir(m, sub, **corps):
    from oto_mcp.capabilities import apps_appel as C
    with _comme(sub):
        return C._consent(_ctx(m, sub), C.AppCallInput(app_id=m["app"], **corps))


def _geste(m, sub, **corps):
    from oto_mcp.capabilities import apps_appel as C
    with _comme(sub):
        accord = C._consent(_ctx(m, sub), C.AppCallInput(app_id=m["app"], **corps))
        return C._call(_ctx(m, sub), C.AppCallInput(app_id=m["app"],
                                                     consent=accord["consent"], **corps))


MANIFESTE = {
    # Le tableau ENTIER (sans liste de champs) : la recherche `q` est permise, et un
    # agent en hériterait sans le périmètre.
    "tables": {"fiches": {"table": None, "set": {"status": ["won", "lost"]},
                          "add": ["name", "status"], "remove": True}},
    "roles": {"partner": {"rows": {"fiches": {"partner_id": "$share"}}},
              "contact": {"rows": {"fiches": {"contact_email": "$email"}}},
              "free": {},
              # Lit le tableau sans la colonne `name` : ni la voir, ni la clé qu'elle porte.
              "aveugle": {"tables": {"fiches": {"fields": ["status", "partner_id"]}}}},
    "default_role": "partner"}


@pytest.fixture
def monde(live, monkeypatch):
    from oto_mcp import db, org_store
    from oto_mcp.capabilities import resources as R
    from oto_mcp.capabilities.apps_manifeste import forme
    from oto_mcp.capabilities.resources_v2 import ResourceInputV2
    from oto_mcp.datastore.core import make_store
    monkeypatch.setattr(R.email, "send_resource_shared_email", lambda to, **kw: True)
    u = uuid.uuid4().hex[:8]
    auteur, p1, p2, p3 = (f"{x}_{u}" for x in ("auteur", "p1", "p2", "p3"))
    for s in (auteur, p1, p2, p3):
        db.upsert_user(s, email=f"{s}@example.test")
    org = org_store.create_org(f"o_{u}", created_by=auteur)
    org_store.add_org_member(org, auteur, "org_admin")
    orgs = {}
    for p in (p1, p2, p3):
        # Chaque partenaire vit dans SA propre org : un invité de l'extérieur.
        orgs[p] = org_store.create_org(f"org_{p}", created_by=p)
        org_store.add_org_member(orgs[p], p, "org_admin")
    ns_id = db.create_datastore("user", auteur, f"fiches_{u}", context_org_id=org)
    st = make_store(auteur)
    st.set_schema(str(ns_id), SCHEMA)
    lignes = {}
    for nom, pid, mail in (("Alpha", "P-1", f"{p1}@example.test"),
                           ("Beta", "P-2", f"{p2}@example.test"),
                           ("Gamma", "", "")):
        r = st.append_row(str(ns_id), {"name": nom, "partner_id": pid,
                                       "contact_email": mail, "status": "open"})
        lignes[nom] = r
    clean, problems = forme({**MANIFESTE, "tables": {"fiches": {
        **MANIFESTE["tables"]["fiches"], "table": str(ns_id)}}})
    assert problems == []
    clean["tables"]["fiches"]["table"] = str(ns_id)
    app = db.apps.create(("user", auteur), org, title=f"Desk {u}", manifest=clean,
                         html="", thumbnail=None, by=auteur)
    m = {"auteur": auteur, "p1": p1, "p2": p2, "p3": p3, "org": org, "orgs": orgs,
         "ns_id": ns_id, "app": int(app["id"]), "lignes": lignes}
    for p in (p1, p2, p3):
        R._resources(_ctx(m, auteur), ResourceInputV2(
            op="share", resource_type="app", resource_id=str(m["app"]), audience="person",
            email=f"{p}@example.test", role="contributor"))
        # Le tableau par l'app SEULE : aucun partage ordinaire.
        _apps(m, auteur, op="grant_through_app", principal_type="user", principal_id=p)
    for p, pid in ((p1, "P-1"), (p2, "P-2")):
        _apps(m, auteur, op="set_scope", principal_type="user", principal_id=p,
              scope={"fiches": {"partner_id": pid}})
    return m


# ── Lire : chacun sa fiche ───────────────────────────────────────────────────────

def test_par_le_partage_chacun_ne_lit_que_sa_fiche(monde):
    m = monde
    assert _noms(m, m["p1"]) == ["Alpha"]
    assert _noms(m, m["p2"]) == ["Beta"]
    assert _lire(m, m["p1"])["total"] == 1


def test_par_l_adresse_verifiee_chacun_ne_lit_que_sa_fiche(monde):
    m = monde
    for p in ("p1", "p2"):
        _apps(m, m["auteur"], op="set_role", principal_type="user", principal_id=m[p],
              role="contact")
        _apps(m, m["auteur"], op="set_scope", principal_type="user", principal_id=m[p])
    with _verifie(m["p1"]):
        assert _noms(m, m["p1"]) == ["Alpha"]
    with _verifie(m["p2"]):
        assert _noms(m, m["p2"]) == ["Beta"]


def test_sans_adresse_verifiee_rien(monde):
    m = monde
    _apps(m, m["auteur"], op="set_role", principal_type="user", principal_id=m["p1"],
          role="contact")
    _apps(m, m["auteur"], op="set_scope", principal_type="user", principal_id=m["p1"])
    assert _noms(m, m["p1"]) == []
    # Vérifiée pour un AUTRE compte : rien non plus.
    with _verifie(m["p2"]):
        assert _noms(m, m["p1"]) == []


def test_l_agregat_ne_compte_que_ses_lignes(monde):
    m = monde
    groupes = _appel(m, m["p1"], action="read_aggregate", table="fiches")["groups"]
    assert sum(g.get("count", 0) for g in groupes) == 1
    par = _appel(m, m["p1"], action="read_aggregate", table="fiches",
                 options={"group_by": "partner_id"})["groups"]
    assert [g.get("partner_id") or g.get("key") or g.get("group") for g in par] \
        and all("P-2" not in str(g) for g in par)


def test_le_lot_lit_chaque_lecture_dans_le_perimetre(monde):
    m = monde
    out = _appel(m, m["p1"], action="batch", reads=[
        {"id": "a", "action": "read_rows", "table": "fiches"},
        {"id": "b", "action": "read_aggregate", "table": "fiches"},
        {"id": "c", "action": "read_rows", "table": "fiches", "options": {"q": "Beta"}}])
    r = {x["id"]: x for x in out["results"]}
    assert [x["name"] for x in r["a"]["rows"]] == ["Alpha"]
    assert sum(g.get("count", 0) for g in r["b"]["groups"]) == 1
    assert r["c"]["rows"] == []


def test_demander_ses_colonnes_n_elargit_ni_les_lignes_ni_le_role(monde):
    """`options.fields` : le périmètre filtre sur une colonne que la lecture ne demande
    pas, et un champ que le RÔLE cache se refuse, app et lot."""
    m = monde
    out = _lire(m, m["p1"], options={"fields": ["name"]})
    assert [r["name"] for r in out["rows"]] == ["Alpha"] and out["total"] == 1
    assert "partner_id" not in out["rows"][0]
    _apps(m, m["auteur"], op="set_scope", principal_type="user", principal_id=m["p1"])
    _apps(m, m["auteur"], op="set_role", principal_type="user", principal_id=m["p1"],
          role="aveugle")
    assert _refus(_lire, m, m["p1"], options={"fields": ["status", "name"]}).code \
        == "undeclared_field"
    lu = _appel(m, m["p1"], action="batch", reads=[
        {"id": "a", "action": "read_rows", "table": "fiches", "options": {"fields": ["name"]}},
        {"id": "b", "action": "read_rows", "table": "fiches", "options": {"fields": ["status"]}}])
    a, b = lu["results"]
    assert (a["ok"], a["code"]) == (False, "undeclared_field")
    assert b["ok"] and all("status" in r and "partner_id" not in r for r in b["rows"])


def test_la_recherche_reste_dans_le_perimetre(monde):
    m = monde
    assert _noms(m, m["p1"], options={"q": "Beta"}) == []
    assert _noms(m, m["p1"], options={"q": "Alpha"}) == ["Alpha"]


def test_le_filtre_de_l_app_ne_l_elargit_pas(monde):
    m = monde
    assert _noms(m, m["p1"], options={"filter": {"partner_id": "P-2"}}) == []
    assert _noms(m, m["p1"], options={"filter": {"name": "Beta"}}) == []
    assert _noms(m, m["p1"], options={"filter": {"partner_id": "P-1"}}) == ["Alpha"]


def test_un_groupe_ou_de_l_app_ne_sort_pas_du_perimetre(monde):
    """Le groupe OU de l'app est une clause À CÔTÉ du périmètre, en ET : une branche
    qui vaudrait pour la fiche d'un voisin (ou pour toutes) ne la rend pas."""
    m = monde
    ou = [{"any": [{"name": "Beta"}, {"partner_id": "P-2"}, {"status": "open"}]}]
    assert _noms(m, m["p1"], options={"filter": ou}) == ["Alpha"]
    assert _noms(m, m["p1"], options={"filter": [{"any": [{"name": "Beta"}]}]}) == []
    # Plusieurs opérateurs sur un champ, et le tri à plusieurs clés, dans le périmètre.
    assert _noms(m, m["p1"], options={"filter": {"name": {"gte": "A", "lte": "Z"}},
                                      "order_by": ["status", "-name"]}) == ["Alpha"]
    # Sans périmètre (l'auteur), le même groupe sert les lignes de chaque branche.
    _apps(m, m["auteur"], op="set_role", principal_type="user", principal_id=m["p3"],
          role="free")
    assert _noms(m, m["p3"], options={"filter": [{"any": [{"name": "Beta"},
                                                          {"partner_id": "P-1"}]}]}) \
        == ["Alpha", "Beta"]
    groupes = _appel(m, m["p1"], action="read_aggregate", table="fiches",
                     options={"filter": ou})["groups"]
    assert sum(g.get("count", 0) for g in groupes) == 1


# ── Un périmètre qui ne se résout pas : rien ─────────────────────────────────────

def test_share_sans_valeur_posee_rien_et_aucun_ajout(monde):
    m = monde                                   # p3 : rôle partner, aucun périmètre posé
    assert _noms(m, m["p3"]) == []
    groupes = _appel(m, m["p3"], action="read_aggregate", table="fiches")["groups"]
    assert sum(g.get("count", 0) for g in groupes) == 0
    e = _refus(_consentir, m, m["p3"], action="add_row", table="fiches",
               values={"name": "Delta"})
    assert e.code == "row_scope_unresolved"
    # Sans rien voir, il n'écrit pas même la ligne que personne ne tient.
    g = m["lignes"]["Gamma"]
    e = _refus(_consentir, m, m["p3"], action="write_cell", table="fiches",
               row_id=g["_id"], field="status", value="won",
               expected_revision=g["_revision"])
    assert e.code == "row_not_found"


def test_un_role_sans_lignes_et_un_partage_sans_perimetre_voit_tout(monde):
    """Le contrôle positif : ce que le rôle et le partage ne bornent pas reste ouvert."""
    m = monde
    _apps(m, m["auteur"], op="set_role", principal_type="user", principal_id=m["p3"],
          role="free")
    assert _noms(m, m["p3"]) == ["Alpha", "Beta", "Gamma"]
    # Un périmètre posé seul (sans `$share` au rôle) borne aussi.
    _apps(m, m["auteur"], op="set_scope", principal_type="user", principal_id=m["p3"],
          scope={"fiches": {"partner_id": "P-2"}})
    assert _noms(m, m["p3"]) == ["Beta"]


# ── Écrire, ajouter ──────────────────────────────────────────────────────────────

def test_ecrire_la_fiche_du_voisin_est_refuse_comme_une_ligne_absente(monde):
    m = monde
    b = m["lignes"]["Beta"]
    corps = dict(action="write_cell", table="fiches", row_id=b["_id"], field="status",
                 value="won", expected_revision=b["_revision"])
    e = _refus(_consentir, m, m["p1"], **corps)
    assert (e.status, e.code) == (404, "row_not_found")
    # Une révision fausse ne révèle rien non plus : le même 404, pas un 409.
    e = _refus(_consentir, m, m["p1"], **{**corps, "expected_revision": "x"})
    assert (e.status, e.code) == (404, "row_not_found")
    # Et l'appel, même avec un jeton obtenu sur sa propre fiche, est rejugé.
    a = m["lignes"]["Alpha"]
    accord = _consentir(m, m["p1"], **{**corps, "row_id": a["_id"],
                                       "expected_revision": a["_revision"]})
    e = _refus(_appel, m, m["p1"], consent=accord["consent"], **corps)
    assert e.code == "row_not_found"


def test_ecrire_sa_fiche_passe(monde):
    m = monde
    a = m["lignes"]["Alpha"]
    out = _geste(m, m["p1"], action="write_cell", table="fiches", row_id=a["_id"],
                 field="status", value="won", expected_revision=a["_revision"])
    assert out["row"]["status"] == "won"


def test_supprimer_la_fiche_du_voisin_est_refuse_comme_une_ligne_absente(monde):
    m = monde
    b = m["lignes"]["Beta"]
    corps = dict(action="remove_row", table="fiches", row_id=b["_id"],
                 expected_revision=b["_revision"])
    e = _refus(_consentir, m, m["p1"], **corps)
    assert (e.status, e.code) == (404, "row_not_found")
    # L'appel rejuge, même avec un jeton obtenu sur sa propre fiche.
    a = m["lignes"]["Alpha"]
    accord = _consentir(m, m["p1"], **{**corps, "row_id": a["_id"],
                                       "expected_revision": a["_revision"]})
    e = _refus(_appel, m, m["p1"], consent=accord["consent"], **corps)
    assert e.code == "row_not_found"
    assert _noms(m, m["auteur"]) == ["Alpha", "Beta", "Gamma"]


def test_supprimer_sa_fiche_passe_et_une_revision_perimee_ne_supprime_rien(monde):
    m = monde
    a = m["lignes"]["Alpha"]
    corps = dict(action="remove_row", table="fiches", row_id=a["_id"])
    e = _refus(_geste, m, m["p1"], expected_revision="999", **corps)
    assert e.status == 409
    assert _noms(m, m["auteur"]) == ["Alpha", "Beta", "Gamma"]
    out = _geste(m, m["p1"], expected_revision=a["_revision"], **corps)
    assert out["removed"] == a["_id"]
    # Le tableau par l'app SEULE : servi par elle, l'hôte ne propose rien par les routes.
    assert out["through_app"] is True
    assert _noms(m, m["auteur"]) == ["Beta", "Gamma"]
    assert _noms(m, m["p1"]) == []


def test_un_tableau_qui_ne_fait_que_supprimer_s_ouvre_en_ecriture_par_l_app(monde):
    """Sans `set` ni `add`, `remove: true` suffit : l'accès par l'app reste `write`."""
    from oto_mcp import db
    m = monde
    with db._connect() as conn:
        conn.execute("UPDATE apps SET manifest = jsonb_set(jsonb_set(manifest, "
                     "'{tables,fiches,set}', '{}'::jsonb), '{tables,fiches,add}', "
                     "'[]'::jsonb) WHERE id = %s", (m["app"],))
    a = m["lignes"]["Alpha"]
    out = _geste(m, m["p1"], action="remove_row", table="fiches", row_id=a["_id"],
                 expected_revision=a["_revision"])
    assert out["removed"] == a["_id"]
    assert _noms(m, m["auteur"]) == ["Beta", "Gamma"]


def test_l_ajout_nait_dans_le_perimetre(monde):
    m = monde
    accord = _consentir(m, m["p1"], action="add_row", table="fiches",
                        values={"name": "Delta", "partner_id": "P-2"})
    # Le résumé montre ce qui sera ÉCRIT : la valeur du périmètre, pas celle de l'app.
    assert accord["summary"]["content"]["row"]["partner_id"] == "P-1"
    out = _geste(m, m["p1"], action="add_row", table="fiches",
                 values={"name": "Delta", "partner_id": "P-2"})
    assert out["row"]["partner_id"] == "P-1"
    assert _noms(m, m["p1"]) == ["Alpha", "Delta"]
    assert _noms(m, m["p2"]) == ["Beta"]
    # Sans le champ du périmètre (absent de `add`) : posé quand même.
    out = _geste(m, m["p2"], action="add_row", table="fiches", values={"name": "Eta"})
    assert out["row"]["partner_id"] == "P-2"


def test_l_ajout_par_l_adresse_pose_l_adresse(monde):
    m = monde
    _apps(m, m["auteur"], op="set_role", principal_type="user", principal_id=m["p1"],
          role="contact")
    _apps(m, m["auteur"], op="set_scope", principal_type="user", principal_id=m["p1"])
    with _verifie(m["p1"]):
        out = _geste(m, m["p1"], action="add_row", table="fiches", values={"name": "Zeta"})
        assert out["row"]["contact_email"] == f"{m['p1']}@example.test"
        assert _noms(m, m["p1"]) == ["Alpha", "Zeta"]


# ── L'éditeur, l'essai d'un rôle, le run d'un agent ──────────────────────────────

def test_l_editeur_n_est_pas_borne_et_essaie_un_role(monde):
    m = monde
    assert _noms(m, m["auteur"]) == ["Alpha", "Beta", "Gamma"]
    # `as_role` partner : aucun partage retenu, `$share` ne trouve rien.
    assert _noms(m, m["auteur"], as_role="partner") == []
    # `as_role` contact : SA propre adresse vérifiée — aucune fiche ne la porte.
    with _verifie(m["auteur"]):
        assert _noms(m, m["auteur"], as_role="contact") == []
        assert _noms(m, m["auteur"], as_role="free") == ["Alpha", "Beta", "Gamma"]


def test_l_agent_n_herite_pas_d_un_tableau_au_perimetre_de_lignes(monde, monkeypatch):
    from types import SimpleNamespace

    from oto_mcp import db, verrou_org
    from oto_mcp.capabilities import apps_appel as C
    m = monde
    monkeypatch.setattr(db.apps, "app_of_run", lambda job_id, sub: m["app"])
    for p in ("p1", "p3"):
        monkeypatch.setattr(verrou_org, "travail_de_la_requete",
                            lambda p=p: SimpleNamespace(job_id=1, sub=m[p]))
        assert C._droit_du_run(m[p], str(m["ns_id"])) is None
    # Le contrôle positif : un rôle sans lignes, un partage sans périmètre → hérité.
    _apps(m, m["auteur"], op="set_role", principal_type="user", principal_id=m["p3"],
          role="free")
    assert C._droit_du_run(m["p3"], str(m["ns_id"])) == "read"


# ── Poser un périmètre ───────────────────────────────────────────────────────────

def test_op_roles_rend_le_perimetre_par_nom_de_tableau(monde):
    m = monde
    grants = {g["principal_id"]: g for g in _apps(m, m["auteur"], op="roles")["grants"]}
    assert grants[m["p1"]]["scope"] == {"fiches": {"partner_id": "P-1"}}
    assert grants[m["p3"]]["scope"] is None


@pytest.mark.parametrize("scope, code", [
    ({"fiches": {"nope": "x"}}, "invalid_scope"),
    ({"fiches": {"since": "2026-01-01"}}, "invalid_scope"),
    ({"fiches": {"partner_id": ""}}, "invalid_scope"),
    ({"fiches": {"partner_id": None}}, "invalid_scope"),
    ({"autre": {"partner_id": "P-9"}}, "invalid_scope"),
])
def test_un_perimetre_mal_forme_est_refuse(monde, scope, code):
    m = monde
    e = _refus(_apps, m, m["auteur"], op="set_scope", principal_type="user",
               principal_id=m["p3"], scope=scope)
    assert e.code == code
    assert _noms(m, m["p3"]) == []


def test_seul_qui_partage_le_tableau_pose_un_perimetre(monde):
    from oto_mcp import db
    from oto_mcp.capabilities import resources as R
    from oto_mcp.capabilities.resources_v2 import ResourceInputV2
    m = monde
    g = f"g_{uuid.uuid4().hex[:6]}"
    db.upsert_user(g, email=f"{g}@example.test")
    m["orgs"][g] = m["orgs"][m["p3"]]
    R._resources(_ctx(m, m["auteur"]), ResourceInputV2(
        op="share", resource_type="app", resource_id=str(m["app"]), audience="person",
        email=f"{g}@example.test", role="manager"))
    # Gérant de l'APP, sans droit de partage sur le tableau : ni poser, ni retirer.
    for scope in ({"fiches": {"partner_id": "P-2"}}, None):
        e = _refus(_apps, m, g, op="set_scope", principal_type="user", principal_id=m["p1"],
                   scope=scope)
        assert e.code == "forbidden"
    assert _noms(m, m["p1"]) == ["Alpha"]


def test_un_perimetre_se_pose_sur_un_partage(monde):
    from oto_mcp import db
    m = monde
    x = f"x_{uuid.uuid4().hex[:6]}"
    db.upsert_user(x, email=f"{x}@example.test")
    e = _refus(_apps, m, m["auteur"], op="set_scope", principal_type="user", principal_id=x,
               scope={"fiches": {"partner_id": "P-1"}})
    assert e.code == "not_shared"


def test_le_perimetre_part_avec_le_partage(monde):
    from oto_mcp import ownership
    m = monde
    ownership.revoke("app", str(m["app"]), "user", m["p1"])
    _refus(_lire, m, m["p1"])


# ── Le manifeste ─────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("rows, attendu", [
    ({"autre": {"partner_id": "$share"}}, "declares no such table"),
    ({"fiches": {"partner_id": "P-1"}}, "$email"),
    ({"fiches": {"status": "$share"}}, "may set this field"),
    ({"fiches": "x"}, "must map"),
    ({"fiches": {"_id": "$share"}}, "isn't a column"),
])
def test_un_perimetre_de_role_mal_forme_est_refuse(rows, attendu):
    from oto_mcp.capabilities.apps_manifeste import forme
    _, problems = forme({**MANIFESTE, "tables": {"fiches": {
        **MANIFESTE["tables"]["fiches"], "table": "1"}},
        "roles": {"partner": {"rows": rows}}})
    assert any(attendu in p for p in problems), problems


def test_un_role_ne_borne_que_les_tableaux_qu_il_ouvre():
    from oto_mcp.capabilities.apps_manifeste import forme
    _, problems = forme({
        "tables": {"fiches": {"table": "1"}, "autres": {"table": "2"}},
        "roles": {"partner": {"tables": {"autres": True},
                              "rows": {"fiches": {"partner_id": "$share"}}}},
        "default_role": "partner"})
    assert any("doesn't open this table" in p for p in problems), problems


def test_le_champ_du_perimetre_se_juge_contre_le_schema(monde):
    from oto_mcp.capabilities.apps_manifeste import auteur, forme
    m = monde
    for champ, attendu in (("nope", "doesn't declare"), ("since", "type date")):
        clean, problems = forme({**MANIFESTE, "tables": {"fiches": {
            **MANIFESTE["tables"]["fiches"], "table": str(m["ns_id"])}},
            "roles": {"partner": {"rows": {"fiches": {champ: "$share"}}}}})
        assert problems == []
        problems = auteur(m["auteur"], m["org"], clean)
        assert any(attendu in p for p in problems), problems


# ── La clé métier : unique sur tout le tableau, elle ne se choisit pas d'un périmètre ──

def _cle(m, champ):
    """La clé métier posée APRÈS l'écriture du manifeste : jugée sur le schéma vivant."""
    from oto_mcp.datastore.core import make_store
    make_store(m["auteur"]).set_schema(str(m["ns_id"]), {**SCHEMA, "key": champ})


def test_un_perimetre_ne_choisit_pas_la_cle_meme_libre(monde):
    """La clé du voisin ET une clé libre reçoivent le MÊME refus : rien ne dit laquelle
    est prise."""
    m = monde
    _cle(m, "name")
    for nom in ("Beta", "Inconnu-42"):
        e = _refus(_consentir, m, m["p1"], action="add_row", table="fiches",
                   values={"name": nom, "status": "open"})
        assert (e.status, e.code) == (403, "row_scope_key")
    # Sans la clé, l'ajout passe : la ligne naît sans clé, dans son périmètre.
    out = _geste(m, m["p1"], action="add_row", table="fiches", values={"status": "open"})
    assert out["row"]["partner_id"] == "P-1"


def test_un_perimetre_ne_reecrit_pas_la_cle(monde, monkeypatch):
    """`status` ne peut pas être une clé ici (trois lignes `open`) : le schéma vivant est
    remplacé par sa lecture, seule source que le garde consulte."""
    from oto_mcp.capabilities import apps_appel as C
    m = monde
    monkeypatch.setattr(C, "_cle_du_tableau", lambda ns: "status")
    r = m["lignes"]["Alpha"]
    e = _refus(_consentir, m, m["p1"], action="write_cell", table="fiches", row_id=r["_id"],
               field="status", value="won", expected_revision=r["_revision"])
    assert (e.status, e.code) == (403, "row_scope_key")


def _neutre(e, m, nom):
    """Le 409 neutre : ni l'identifiant ni rien de la ligne en place."""
    assert (e.status, e.code) == (409, "row_conflict")
    assert m["lignes"][nom]["_id"] not in (e.message or "")
    assert not e.details


def _nomme(e, m, nom):
    """Le 409 d'avant les rôles : il nomme la ligne en place, que l'app peut désigner."""
    assert (e.status, e.code) == (409, "business_key_exists")
    assert e.details["id"] == m["lignes"][nom]["_id"]


def test_qui_lit_la_ligne_par_l_app_recoit_le_refus_qui_la_nomme(monde):
    """Un lecteur SANS rôle qui le borne (`free` : le tableau entier, aucun périmètre) lit
    Beta par l'app : le 409 qui la nomme ne lui livre rien qu'il ne voie déjà."""
    m = monde
    _cle(m, "name")
    _apps(m, m["auteur"], op="set_role", principal_type="user", principal_id=m["p3"],
          role="free")
    assert "Beta" in _noms(m, m["p3"])
    _nomme(_refus(_geste, m, m["p3"], action="add_row", table="fiches",
                  values={"name": "Beta", "status": "open"}), m, "Beta")


def test_l_auteur_recoit_le_refus_qui_nomme_la_ligne(monde):
    m = monde
    _cle(m, "name")
    _nomme(_refus(_geste, m, m["auteur"], action="add_row", table="fiches",
                  values={"name": "Beta", "status": "open"}), m, "Beta")


def test_un_role_qui_cache_la_colonne_cle_recoit_le_refus_neutre(monde):
    """`aveugle` lit Beta, mais pas sa colonne `name` : nommer la ligne qui porte « Beta »
    lui dirait la valeur d'un champ que son rôle lui cache."""
    m = monde
    _cle(m, "name")
    _apps(m, m["auteur"], op="set_role", principal_type="user", principal_id=m["p3"],
          role="aveugle")
    _neutre(_refus(_geste, m, m["p3"], action="add_row", table="fiches",
                   values={"name": "Beta", "status": "open"}), m, "Beta")


def test_un_perimetre_qui_cache_la_ligne_recoit_le_refus_neutre(monde):
    """La clé est une colonne que le périmètre IMPOSE (`partner_id`) : l'ajout la porte
    sans la choisir. Le périmètre de p1 tient aussi `contact_email`, que Alpha n'a pas :
    la ligne en place lui est cachée, le refus ne la nomme pas. Avec le seul
    `partner_id`, Alpha est dans son périmètre : le refus la nomme."""
    m = monde
    _cle(m, "partner_id")
    _apps(m, m["auteur"], op="set_scope", principal_type="user", principal_id=m["p1"],
          scope={"fiches": {"partner_id": "P-1", "contact_email": "autre@example.test"}})
    assert _noms(m, m["p1"]) == []
    _neutre(_refus(_geste, m, m["p1"], action="add_row", table="fiches",
                   values={"status": "open"}), m, "Alpha")
    _apps(m, m["auteur"], op="set_scope", principal_type="user", principal_id=m["p1"],
          scope={"fiches": {"partner_id": "P-1"}})
    assert _noms(m, m["p1"]) == ["Alpha"]
    _nomme(_refus(_geste, m, m["p1"], action="add_row", table="fiches",
                  values={"status": "open"}), m, "Alpha")


def test_le_manifeste_refuse_un_role_a_perimetre_qui_ajoute_la_cle(monde):
    m = monde
    _cle(m, "name")
    vu = _apps(m, m["auteur"], op="get")["app"]
    e = _refus(_apps, m, m["auteur"], op="update", manifest=vu["manifest"],
               expected_rev=vu["rev"])
    assert e.code == "invalid_manifest" and "unique key" in e.message


def test_op_roles_dit_a_l_ecran_ce_que_chaque_role_borne(monde):
    m = monde
    out = _apps(m, m["auteur"], op="roles")
    par_role = {r["key"]: r for r in out["roles"]}
    assert par_role["partner"]["rows"] == {"fiches": {"partner_id": "$share"}}
    assert par_role["contact"]["rows"] == {"fiches": {"contact_email": "$email"}}
    assert par_role["free"]["rows"] is None
    assert out["tables"] == {"fiches": str(m["ns_id"])}


# ── Plusieurs partages : rôle, périmètre et accès par l'app sur le même ensemble ─

def _membre_d_un_partage(m, principal_type):
    """Un nouveau lecteur `p4`, dans SA propre org, qui tient l'app par un partage
    d'ORG (son org) ou d'ÉQUIPE : accès par l'app et périmètre (P-2) posés sur CE
    partage-là, aucun sur lui en personne."""
    from oto_mcp import db, group_store, org_store
    p4 = f"p4_{uuid.uuid4().hex[:6]}"
    db.upsert_user(p4, email=f"{p4}@example.test")
    org4 = org_store.create_org(f"org_{p4}", created_by=p4)
    org_store.add_org_member(org4, p4, "org_member")
    m["orgs"][p4] = org4
    if principal_type == "org":
        pid = str(org4)
    else:
        pid = str(group_store.create_group(org4, f"eq_{p4}", created_by=p4))
        group_store.add_group_member(int(pid), p4)
    db.grant_resource("app", str(m["app"]), principal_type, pid, role="contributor",
                      granted_by=m["auteur"])
    _apps(m, m["auteur"], op="grant_through_app", principal_type=principal_type,
          principal_id=pid)
    _apps(m, m["auteur"], op="set_scope", principal_type=principal_type, principal_id=pid,
          scope={"fiches": {"partner_id": "P-2"}})
    return p4


@pytest.mark.parametrize("principal_type", ["org", "group"])
def test_un_partage_nominatif_sans_perimetre_n_ouvre_pas_l_acces_du_partage_large(
        monde, principal_type):
    """L'accès par l'app ouvert sur le partage d'org (ou d'équipe) qui porte le
    périmètre ne sert pas le partage nominatif retenu, qui n'en porte aucun : sans quoi
    le lecteur lirait toutes les lignes."""
    from oto_mcp import db
    m = monde
    p4 = _membre_d_un_partage(m, principal_type)
    assert _noms(m, p4) == ["Beta"]
    db.grant_resource("app", str(m["app"]), "user", p4, role="contributor",
                      granted_by=m["auteur"])
    e = _refus(_lire, m, p4)
    assert e.status == 403
    # Le partage nominatif ouvert à son tour, sans périmètre : c'est lui qui dit ce
    # qu'il voit — rôle partner, `$share` sans valeur sur ce partage : rien.
    _apps(m, m["auteur"], op="grant_through_app", principal_type="user", principal_id=p4)
    assert _noms(m, p4) == []
    _apps(m, m["auteur"], op="set_scope", principal_type="user", principal_id=p4,
          scope={"fiches": {"partner_id": "P-1"}})
    assert _noms(m, p4) == ["Alpha"]


# ── Un partage Edit ou Manage ne prend ni périmètre ni accès par l'app ───────────

def test_un_perimetre_ne_se_pose_pas_sur_un_partage_editeur(monde):
    from oto_mcp import db
    m = monde
    db.grant_resource("app", str(m["app"]), "user", m["p3"], role="editor",
                      granted_by=m["auteur"])
    e = _refus(_apps, m, m["auteur"], op="set_scope", principal_type="user",
               principal_id=m["p3"], scope={"fiches": {"partner_id": "P-1"}})
    assert (e.status, e.code) == (400, "editor_share")
    # Le retirer reste permis (rien ne s'ouvre).
    _apps(m, m["auteur"], op="set_scope", principal_type="user", principal_id=m["p3"])


# ── Gardes nommées ───────────────────────────────────────────────────────────────

def test_un_champ_du_perimetre_ne_se_change_pas(monde):
    m = monde
    _apps(m, m["auteur"], op="set_role", principal_type="user", principal_id=m["p3"],
          role="free")
    _apps(m, m["auteur"], op="set_scope", principal_type="user", principal_id=m["p3"],
          scope={"fiches": {"status": "open"}})
    g = m["lignes"]["Gamma"]
    e = _refus(_consentir, m, m["p3"], action="write_cell", table="fiches", row_id=g["_id"],
               field="status", value="won", expected_revision=g["_revision"])
    assert (e.status, e.code) == (403, "row_scope_field")


@pytest.mark.parametrize("op", ["set_role", "set_scope", "grant_through_app",
                                "revoke_through_app"])
def test_sans_principal_refuse(monde, op):
    m = monde
    e = _refus(_apps, m, m["auteur"], op=op)
    assert (e.status, e.code) == (400, "missing_principal")
    e = _refus(_apps, m, m["auteur"], op=op, principal_type="user")
    assert e.code == "missing_principal"


# ── Rôle + périmètre + prêt (`op=act_as`) : le prêt ne lit jamais plus de lignes ──

def test_le_pret_ne_lit_jamais_plus_de_lignes_que_le_perimetre(monde):
    """Le lecteur n'a ni partage du tableau ni accès par l'app : seul le prêt de
    l'auteur le sert. Son rôle et son périmètre bornent pourtant tout ce que le prêt
    lit, écrit et ajoute — le prêt change QUI lit, jamais QUELLES lignes."""
    from oto_mcp import db
    m = monde
    # Un tableau se prête déclaré AVEC sa liste de champs.
    with db._connect() as conn:
        conn.execute("UPDATE apps SET manifest = jsonb_set(manifest, '{tables,fiches,fields}', "
                     "'[\"name\", \"partner_id\", \"status\"]'::jsonb) WHERE id = %s",
                     (m["app"],))
    for p in ("p1", "p2", "p3"):
        _apps(m, m["auteur"], op="revoke_through_app", principal_type="user",
              principal_id=m[p])
    e = _refus(_lire, m, m["p1"])
    assert e.code == "app_author_not_lending"
    db.apps.poser_apps_act_as(m["org"], True)
    rev = _apps(m, m["auteur"], op="get")["app"]["rev"]
    vu = _apps(m, m["auteur"], op="act_as", enabled=True, expected_rev=rev,
               lend_to_all=True)["app"]
    assert vu["acts_as"]["tables"] == {"fiches": None}
    # Lire : sa fiche seule, partout (lignes, agrégat, lot, filtre de l'app).
    assert _noms(m, m["p1"]) == ["Alpha"]
    assert _noms(m, m["p2"]) == ["Beta"]
    assert _noms(m, m["p3"]) == []                     # `$share` sans valeur : rien
    assert _noms(m, m["p1"], options={"filter": {"partner_id": "P-2"}}) == []
    groupes = _appel(m, m["p1"], action="read_aggregate", table="fiches")["groups"]
    assert sum(g.get("count", 0) for g in groupes) == 1
    lot = _appel(m, m["p1"], action="batch", reads=[
        {"id": "a", "action": "read_rows", "table": "fiches"}])["results"][0]
    assert [x["name"] for x in lot["rows"]] == ["Alpha"]
    # Écrire la fiche du voisin : la ligne absente, comme sans prêt.
    b = m["lignes"]["Beta"]
    e = _refus(_consentir, m, m["p1"], action="write_cell", table="fiches", row_id=b["_id"],
               field="status", value="won", expected_revision=b["_revision"])
    assert (e.status, e.code) == (404, "row_not_found")
    # La sienne : écrite avec les droits prêtés.
    a = m["lignes"]["Alpha"]
    out = _geste(m, m["p1"], action="write_cell", table="fiches", row_id=a["_id"],
                 field="status", value="won", expected_revision=a["_revision"])
    assert out["row"]["status"] == "won" and out["through_app"] is True
    # Ajouter : la ligne naît dans son périmètre, quoi que l'app envoie.
    out = _geste(m, m["p1"], action="add_row", table="fiches",
                 values={"name": "Delta", "partner_id": "P-2"})
    assert out["row"]["partner_id"] == "P-1"
    assert _noms(m, m["p1"]) == ["Alpha", "Delta"]
    assert _noms(m, m["p2"]) == ["Beta"]
    # Un rôle sans `rows` ni périmètre posé, par le même prêt : tout ce que l'app déclare.
    _apps(m, m["auteur"], op="set_role", principal_type="user", principal_id=m["p3"],
          role="free")
    assert _noms(m, m["p3"]) == ["Alpha", "Beta", "Delta", "Gamma"]


# ── Plusieurs champs typés (`update_row`) et clé métier (`upsert_row`) ──────────

def _manifeste_type(m):
    """`since` (date) et `name` (texte libre) en plus de `status` (liste) dans `set`."""
    from oto_mcp import db
    with db._connect() as conn:
        conn.execute("UPDATE apps SET manifest = jsonb_set(manifest, '{tables,fiches,set}', "
                     "'{\"status\": [\"won\", \"lost\"], \"since\": \"date\", "
                     "\"name\": \"text\"}'::jsonb) WHERE id = %s", (m["app"],))


def test_modifier_la_fiche_du_voisin_est_refuse_comme_une_ligne_absente(monde):
    m = monde
    _manifeste_type(m)
    b = m["lignes"]["Beta"]
    corps = dict(action="update_row", table="fiches", row_id=b["_id"],
                 expected_revision=b["_revision"], values={"status": "won", "since": "2026-12"})
    e = _refus(_consentir, m, m["p1"], **corps)
    assert (e.status, e.code) == (404, "row_not_found")
    a = m["lignes"]["Alpha"]
    accord = _consentir(m, m["p1"], **{**corps, "row_id": a["_id"],
                                       "expected_revision": a["_revision"]})
    e = _refus(_appel, m, m["p1"], consent=accord["consent"], **corps)
    assert e.code == "row_not_found"
    assert _lire(m, m["auteur"], options={"filter": {"name": "Beta"}})["rows"][0]["status"] == "open"


def test_modifier_sa_fiche_ecrit_tous_les_champs_a_la_revision_montree(monde):
    m = monde
    _manifeste_type(m)
    a = m["lignes"]["Alpha"]
    corps = dict(action="update_row", table="fiches", row_id=a["_id"],
                 values={"status": "won", "since": "2026-12-01", "name": "Alpha SA"})
    e = _refus(_geste, m, m["p1"], expected_revision="999", **corps)
    assert e.status == 409
    out = _geste(m, m["p1"], expected_revision=a["_revision"], **corps)
    assert (out["row"]["status"], out["row"]["name"]) == ("won", "Alpha SA")
    assert str(out["row"]["since"]).startswith("2026-12-01")
    assert out["through_app"] is True
    assert _noms(m, m["p1"]) == ["Alpha SA"]


def test_upsert_d_un_lecteur_a_perimetre_ne_choisit_pas_la_cle(monde):
    """Un lecteur au périmètre de lignes ne choisit pas la clé métier : ni celle du
    voisin, ni une libre — le même refus, Beta reste intacte."""
    m = monde
    _cle(m, "name")
    for nom in ("Beta", "Libre-7"):
        e = _refus(_consentir, m, m["p1"], action="upsert_row", table="fiches",
                   values={"name": nom, "status": "won"})
        assert (e.status, e.code) == (403, "row_scope_key")
    assert _lire(m, m["auteur"], options={"filter": {"name": "Beta"}})["rows"][0]["status"] == "open"


def test_upsert_ajoute_puis_modifie_la_ligne_de_la_cle(monde):
    m = monde
    _cle(m, "name")
    _apps(m, m["auteur"], op="set_role", principal_type="user", principal_id=m["p3"],
          role="free")
    corps = dict(action="upsert_row", table="fiches", values={"name": "Delta", "status": "won"})
    accord = _consentir(m, m["p3"], **corps)
    assert accord["summary"]["target"]["row_id"] is None
    out = _geste(m, m["p3"], **corps)
    assert out["created"] is True and out["row"]["status"] == "won"
    delta = out["row"]["_id"]
    accord = _consentir(m, m["p3"], **{**corps, "values": {"name": "Delta", "status": "lost"}})
    assert accord["summary"]["target"]["row_id"] == delta
    out = _geste(m, m["p3"], **{**corps, "values": {"name": "Delta", "status": "lost"}})
    assert (out["created"], out["row"]["_id"], out["row"]["status"]) == (False, delta, "lost")
    assert _noms(m, m["auteur"]) == ["Alpha", "Beta", "Delta", "Gamma"]


def test_upsert_sans_cle_declaree_est_refuse(monde):
    m = monde
    e = _refus(_consentir, m, m["auteur"], action="upsert_row", table="fiches",
               values={"name": "Delta", "status": "won"})
    assert (e.status, e.code) == (400, "no_unique_key")


# ── Les fichiers joints à une ligne : la même frontière que la ligne ─────────────

PDF = b"%PDF-1.7\n" + b"x" * 200
ANNONCE = {"name": "mandat.pdf", "size": len(PDF), "media_type": "application/pdf"}


@pytest.fixture
def dossiers(monde, monkeypatch):
    """Le même monde, où l'app garde des fichiers sur `fiches` et n'y écrit rien d'autre,
    sauf les rôles `partner` et `contact`, qui disent les joindre (`files: true`) : l'accès par l'app se rouvre (il vaut `write` par `files` seul). Stockage remplacé."""
    from oto_mcp import db, media_store
    m = monde
    objets = {}

    def upload_object(prefix, owner, data, ct, name, *, max_bytes=None, propre_au_depot=False,
                      avant=None):
        cle = f"{prefix}/{owner}/{uuid.uuid4().hex}/{name}"
        if avant is not None:
            avant(cle)
        objets[cle] = data
        return cle
    monkeypatch.setattr(media_store, "upload_object", upload_object)
    monkeypatch.setattr(media_store, "supprimer_toutes_versions",
                        lambda cle: int(objets.pop(cle, None) is not None))
    monkeypatch.setattr(media_store, "presign_get",
                        lambda cle, expiry, download_as: f"https://objets.test/{cle}")
    manifeste = db.apps.get_for_call(m["app"])["manifest"]
    manifeste["tables"]["fiches"].update(set={}, add=[], files=True)
    manifeste["tables"]["fiches"].pop("remove")
    for r in ("partner", "contact"):
        manifeste["roles"][r]["tables"] = {"fiches": {"files": True}}
    manifeste["roles"]["lit"] = {"rows": {"fiches": {"partner_id": "$share"}}}
    manifeste["roles"]["sans"] = {"tables": {"fiches": {"files": False}},
                                  "rows": {"fiches": {"partner_id": "$share"}}}
    _manifeste(m, manifeste)
    for p in ("p1", "p2", "p3"):
        for op in ("revoke_through_app", "grant_through_app"):
            _apps(m, m["auteur"], op=op, principal_type="user", principal_id=m[p])
    m["objets"], m["a"], m["b"] = objets, m["lignes"]["Alpha"]["_id"], m["lignes"]["Beta"]["_id"]
    return m


def _manifeste(m, manifeste):
    import json

    from oto_mcp import db
    with db._connect() as conn:
        conn.execute("UPDATE apps SET manifest = %s::jsonb WHERE id = %s",
                     (json.dumps(manifeste), m["app"]))


def _joindre(m, sub, row, table="fiches", **kw):
    from oto_mcp.capabilities import apps_appel as C
    with _comme(sub):
        jeton = C._consent(_ctx(m, sub), C.AppCallInput(
            app_id=m["app"], action="upload_file", table=table, row_id=row, file=ANNONCE,
            **kw))["consent"]
        return C.deposer(_ctx(m, sub), m["app"], jeton, ANNONCE["name"], "application/pdf",
                         PDF, table=table, row_id=row, **kw)["file"]


def _fichiers(m, sub, row, **kw):
    return [f["id"] for f in _appel(m, sub, action="list_files", table="fiches", row_id=row,
                                    **kw)["files"]]


def _ferme(m, sub, row, fid, code="row_not_found", **kw):
    """Aucune des quatre portes ne s'ouvre à `sub` sur cette ligne — même avec le numéro
    d'un fichier qui y est ; rien n'est parti."""
    vus = [_refus(_appel, m, sub, action="list_files", table="fiches", row_id=row, **kw),
           _refus(_appel, m, sub, action="file_url", table="fiches", row_id=row, file_id=fid, **kw),
           _refus(_consentir, m, sub, action="upload_file", table="fiches", row_id=row,
                  file=ANNONCE, **kw),
           _refus(_consentir, m, sub, action="delete_file", table="fiches", row_id=row,
                  file_id=fid, **kw)]
    assert {e.code for e in vus} == {code}
    assert len(m["objets"]) >= 1


def test_fichiers_chacun_sur_sa_ligne_par_l_app_seule(dossiers):
    """Sans partage du tableau, l'accès par l'app et `files: true` seul suffisent à
    joindre, lire et retirer sur SA ligne ; celle du voisin répond comme une absente."""
    m = dossiers
    a = _joindre(m, m["p1"], m["a"])
    b = _joindre(m, m["p2"], m["b"])
    assert (a["table"], a["row_id"], a["mine"]) == ("fiches", m["a"], True)
    assert _fichiers(m, m["p1"], m["a"]) == [a["id"]]
    _ferme(m, m["p1"], m["b"], b["id"])
    # Le refus d'une ligne qui n'existe pas : le même.
    _ferme(m, m["p1"], "absente", b["id"])
    # Le numéro du voisin, sur sa propre ligne : inconnu.
    for action, appel in (("file_url", _appel), ("delete_file", _consentir)):
        e = _refus(appel, m, m["p1"], action=action, table="fiches", row_id=m["a"], file_id=b["id"])
        assert (e.status, e.code) == (404, "unknown_file")
    # Ni par les fichiers d'APP : ceux-là ne sont pas les siens.
    e = _refus(_appel, m, m["p1"], action="file_url", file_id=a["id"])
    assert (e.status, e.code) == (404, "unknown_file")
    out = _geste(m, m["p1"], action="delete_file", table="fiches", row_id=m["a"], file_id=a["id"])
    assert out["through_app"] is True and _fichiers(m, m["p1"], m["a"]) == []
    # La trace est à l'org du tableau, pas à celle de l'invité qui a retiré.
    from oto_mcp import db
    (t,) = db.apps.row_file_deletions(m["org"], None, 10)
    assert (t["file_id"], t["by_email"]) == (a["id"], f"{m['p1']}@example.test")
    assert db.apps.row_file_deletions(m["orgs"][m["p1"]], None, 10) == []
    # L'auteur, non borné, voit celui du voisin sans savoir qui l'a déposé.
    vu = _appel(m, m["auteur"], action="list_files", table="fiches", row_id=m["b"])["files"]
    assert [f["id"] for f in vu] == [b["id"]] and vu[0]["mine"] is False
    assert not {"uploaded_by", "sub", "s3_key"} & set(vu[0])


def test_fichiers_un_perimetre_non_resolu_n_ouvre_rien(dossiers):
    """`$share` sans valeur, `$email` sans adresse vérifiée : aucune ligne, donc aucun
    fichier — et l'adresse vérifiée rouvre la sienne seulement."""
    m = dossiers
    f = _joindre(m, m["p1"], m["a"])
    _ferme(m, m["p3"], m["a"], f["id"])
    _apps(m, m["auteur"], op="set_role", principal_type="user", principal_id=m["p1"], role="contact")
    _apps(m, m["auteur"], op="set_scope", principal_type="user", principal_id=m["p1"])
    _ferme(m, m["p1"], m["a"], f["id"])
    with _verifie(m["p1"]):
        assert _fichiers(m, m["p1"], m["a"]) == [f["id"]]
        _ferme(m, m["p1"], m["b"], f["id"])


def test_fichiers_une_ligne_sortie_du_perimetre_les_ferme_avec_le_jeton_en_main(dossiers):
    """Le dépôt et le retrait rejugent la ligne : un jeton émis avant qu'elle change de
    mains ne sert plus."""
    from oto_mcp.capabilities import apps_appel as C
    from oto_mcp.datastore.core import make_store
    m = dossiers
    f = _joindre(m, m["p1"], m["a"])
    corps = dict(action="delete_file", table="fiches", row_id=m["a"], file_id=f["id"])
    retrait = _consentir(m, m["p1"], **corps)["consent"]
    depot = _consentir(m, m["p1"], action="upload_file", table="fiches", row_id=m["a"],
                       file=ANNONCE)["consent"]
    make_store(m["auteur"]).update_row(str(m["ns_id"]), m["a"], {"partner_id": "P-2"})
    with _comme(m["p1"]):
        assert _refus(_appel, m, m["p1"], consent=retrait, **corps).code == "row_not_found"
        assert _refus(C.deposer, _ctx(m, m["p1"]), m["app"], depot, "mandat.pdf",
                      "application/pdf", PDF, table="fiches", row_id=m["a"]).code == "row_not_found"
    assert len(m["objets"]) == 1
    assert _fichiers(m, m["p2"], m["a"]) == [f["id"]]


def test_fichiers_un_role_les_ferme_et_l_editeur_l_essaie(dossiers):
    """`roles.<r>.tables.<t>.files: false` : aucune porte, sur sa propre ligne même — et
    l'accès par l'app retombe à la lecture."""
    m = dossiers
    f = _joindre(m, m["p1"], m["a"])
    _apps(m, m["auteur"], op="set_role", principal_type="user", principal_id=m["p1"], role="sans")
    assert _noms(m, m["p1"]) == ["Alpha"]
    _ferme(m, m["p1"], m["a"], f["id"], code="files_not_allowed")
    _ferme(m, m["auteur"], m["a"], f["id"], code="files_not_allowed", as_role="sans")
    # Sous un rôle essayé à périmètre `$share` : l'éditeur n'a pas de valeur, aucune ligne.
    _ferme(m, m["auteur"], m["a"], f["id"], as_role="partner")
    # Le manifeste servi au lecteur dit la même chose à la page.
    vu = _apps(m, m["p1"], op="get")["app"]["manifest"]["tables"]["fiches"]
    assert not vu.get("files")
    assert _apps(m, m["p2"], op="get")["app"]["manifest"]["tables"]["fiches"]["files"] is True


def test_fichiers_un_role_qui_n_ecrit_pas_le_tableau_les_lit_seulement(dossiers):
    """Hérités, les fichiers se lisent ; joindre et retirer sont refusés dès la demande de
    consentement, et ce que l'API rend le dit d'avance à la page."""
    m = dossiers
    f = _joindre(m, m["p1"], m["a"])
    ouvert = _appel(m, m["p1"], action="list_files", table="fiches", row_id=m["a"])
    assert (ouvert["can_attach"], ouvert["can_delete"]) == (True, True)
    _apps(m, m["auteur"], op="set_role", principal_type="user", principal_id=m["p1"], role="lit")
    vu = _appel(m, m["p1"], action="list_files", table="fiches", row_id=m["a"])
    assert [x["id"] for x in vu["files"]] == [f["id"]]
    assert (vu["can_attach"], vu["can_delete"]) == (False, False)
    assert _appel(m, m["p1"], action="file_url", table="fiches", row_id=m["a"],
                  file_id=f["id"])["url"]
    for corps in ({"action": "upload_file", "file": ANNONCE},
                  {"action": "delete_file", "file_id": f["id"]}):
        e = _refus(_consentir, m, m["p1"], table="fiches", row_id=m["a"], **corps)
        assert (e.status, e.code) == (403, "files_read_only")
    fiches = _apps(m, m["p1"], op="get")["app"]["manifest"]["tables"]["fiches"]
    assert fiches["files"] is True and fiches["attach"] is False
    assert "attach" not in _apps(m, m["p2"], op="get")["app"]["manifest"]["tables"]["fiches"]
    # La ligne du voisin reste fermée, en lecture comme en écriture.
    assert _refus(_appel, m, m["p1"], action="list_files", table="fiches",
                  row_id=m["b"]).code == "row_not_found"


def test_fichiers_un_partage_voir_les_lit_sans_en_joindre(dossiers):
    from oto_mcp import db
    m = dossiers
    f = _joindre(m, m["p1"], m["a"])
    db.grant_resource("app", str(m["app"]), "user", m["p1"], role="viewer", granted_by=m["auteur"])
    assert _fichiers(m, m["p1"], m["a"]) == [f["id"]]
    assert _appel(m, m["p1"], action="file_url", table="fiches", row_id=m["a"],
                  file_id=f["id"])["url"].startswith("https://objets.test/")
    assert _appel(m, m["p1"], action="list_files", table="fiches",
                  row_id=m["a"])["can_attach"] is False
    e = _refus(_consentir, m, m["p1"], action="delete_file", table="fiches", row_id=m["a"],
               file_id=f["id"])
    assert e.code == "app_view_only"


def test_fichiers_par_le_pret_restent_dans_le_perimetre(dossiers):
    """Le prêt (`op=act_as`) change qui lit, jamais quelles lignes : ni leurs fichiers."""
    from oto_mcp import db
    m = dossiers
    manifeste = db.apps.get_for_call(m["app"])["manifest"]
    manifeste["tables"]["fiches"]["fields"] = ["name", "partner_id", "status"]
    _manifeste(m, manifeste)
    f = _joindre(m, m["p2"], m["b"])
    for p in ("p1", "p2", "p3"):
        _apps(m, m["auteur"], op="revoke_through_app", principal_type="user", principal_id=m[p])
    _ferme(m, m["p2"], m["b"], f["id"], code="app_author_not_lending")
    db.apps.poser_apps_act_as(m["org"], True)
    rev = _apps(m, m["auteur"], op="get")["app"]["rev"]
    _apps(m, m["auteur"], op="act_as", enabled=True, expected_rev=rev,
               lend_to_all=True)
    assert _fichiers(m, m["p2"], m["b"]) == [f["id"]]
    a = _joindre(m, m["p1"], m["a"])
    assert db.apps.row_file_of(m["ns_id"], m["a"], a["id"])["uploaded_by"] == m["p1"]
    _ferme(m, m["p1"], m["b"], f["id"])


def test_fichiers_sans_partage_vivant_ni_auteur_qui_partage_rien(dossiers):
    """L'accès part avec le partage de l'app ; et une app dont l'auteur n'atteint plus le
    tableau n'ouvre plus ses fichiers."""
    from oto_mcp import db
    m = dossiers
    f = _joindre(m, m["p1"], m["a"])
    db.revoke_resource_grant("app", str(m["app"]), "user", m["p1"])
    _ferme(m, m["p1"], m["a"], f["id"], code="unknown_app")
    with db._connect() as conn:
        conn.execute("UPDATE apps SET updated_by = %s WHERE id = %s", (m["p3"], m["app"]))
    _ferme(m, m["p2"], m["b"], f["id"], code="app_author_lost_access")
