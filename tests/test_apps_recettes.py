"""`me.app.call` — une app LANCE une recette publiée qu'elle déclare (`start_recipe`).

Le manifeste déclare `recipes: {nom: {slug, version?, params?, table?}}` ; la version est
ÉPINGLÉE à l'écriture de l'app. À l'appel : le consentement du lecteur (comme
`start_agent`), les seuls paramètres listés, le lecteur et l'auteur membres de l'org, le
tableau d'écriture écrivable par l'un ET l'autre, un worker `recette`, un seul lancement
en vol. Le travail a la forme exacte d'un agent-recette (`_declencheur_recette.charge`),
au nom du lecteur ; `run_result` sert son reçu, borné, au seul lanceur.
"""
from types import SimpleNamespace

import pytest

from oto_mcp import client_trace, db, geste, org_store, ownership
from oto_mcp.capabilities import _declencheur_recette as DR
from oto_mcp.capabilities import apps_appel as C
from oto_mcp.capabilities import apps_manifeste as M
from oto_mcp.capabilities import apps_roles
from oto_mcp.capabilities import recipes as REC
from oto_mcp.capabilities._types import AuthzDenied, ResolvedCtx

LECTEUR = "lecteur"
AUTRE = "collegue"
AUTEUR = "auteur"
ORG = 42
CTX = ResolvedCtx(sub=LECTEUR, org_id=43, channel="rest")
HOTE = "https://manage.oto.cx"
MANIFEST = {
    "tables": {"factures": {"table": "12", "fields": None, "set": {}, "add": []}},
    "agents": {},
    "recipes": {"brouillons": {"slug": "brouillons-factures", "version": 3,
                               "params": ["mois"], "table": "factures"},
                "export": {"slug": "export-csv", "version": 1, "params": [], "table": None}},
}
APP = {"id": 5, "owner_type": "org", "owner_id": ORG, "context_org_id": ORG,
       "title": "ERP", "manifest": MANIFEST, "thumbnail": None, "updated_by": AUTEUR,
       "archived_at": None}
CORPS_DECLARATIF = {"params": {"mois": {"required": True}, "devise": {"default": "EUR"}}}
CORPS_CODE = {"kind": "code", "sources": {"recette.py": "async def run(oto, params): ..."},
              "params": {}, "writes": ["slack_act:send"], "allow_sending": False}


@pytest.fixture(autouse=True)
def hote():
    jeton = client_trace.set_current(ip=None, user_agent=None, origin=HOTE, fetch_dest="empty")
    with geste.portee(geste.CONSOLE, LECTEUR):
        yield
    client_trace.reset(jeton)


@pytest.fixture
def s(monkeypatch):
    rec = {"membres": {LECTEUR, AUTEUR}, "ecrivent": {(LECTEUR, "12"), (AUTEUR, "12")},
           "versions": {("brouillons-factures", 3): CORPS_DECLARATIF,
                        ("export-csv", 1): CORPS_CODE},
           "worker": True, "en_vol": 0, "jobs": [], "consents": {}, "results": {},
           "enfiles": []}

    monkeypatch.setattr(ownership, "can_access", lambda sub, rtype, rid, want="read":
                        rtype == "app" and sub in (LECTEUR, AUTRE))
    monkeypatch.setattr(ownership, "has_role_grant", lambda *a: False)
    monkeypatch.setattr(db.apps, "get_for_call", lambda i: dict(APP) if i == 5 else None)
    monkeypatch.setattr(db.apps, "app_shares_of", lambda rid, principaux: [])
    monkeypatch.setattr(ownership, "accessor_scope", lambda sub: SimpleNamespace(
        principal_pairs=lambda: [("user", sub)]))
    monkeypatch.setattr(C, "org_de_l_app", lambda app: ORG)
    monkeypatch.setattr(C, "tableau_de_l_org", lambda ns, org: org == ORG)
    monkeypatch.setattr(org_store, "get_org_role",
                        lambda org, sub: "member" if org == ORG and sub in rec["membres"] else None)

    def fiche_et_version(org, slug, version):
        corps = rec["versions"].get((slug, version))
        if org != ORG or corps is None:
            raise AuthzDenied(409, "recipe_version_unknown", f"`{slug}` has no published version {version}.")
        return {"slug": slug, "title": f"Titre {slug}"}, {"version": version, "body": corps,
                                                          "status": "publiee"}
    monkeypatch.setattr(DR, "_fiche_et_version", fiche_et_version)

    def ecrivable(ns, sub, org):
        if (sub, str(ns)) not in rec["ecrivent"]:
            raise AuthzDenied(403, "datastore_read_only", f"table {ns} is read-only for you")
    monkeypatch.setattr(DR, "_tableau_ecrivable", ecrivable)

    def worker(org):
        if not rec["worker"]:
            raise AuthzDenied(409, "recipe_worker_unavailable", "no worker")
    monkeypatch.setattr(DR, "exiger_un_worker", worker)
    monkeypatch.setattr(DR, "outils", lambda org, r: ["oto_recipe", "data_write"])
    monkeypatch.setattr(db.apps, "recipe_jobs_in_flight", lambda org, app, alias, sub: rec["en_vol"])

    def enfiler(org, kind, payload=None, sub=None, **kw):
        rec["enfiles"].append((org, kind, payload, sub))
        return {"id": 88, "status": "pending"}
    monkeypatch.setattr(db, "enqueue_job", enfiler)

    def issue(app_id, sub, action, fp, h, ttl):
        rec["consents"][h] = {"app_id": app_id, "sub": sub, "action": action, "fp": fp,
                              "used": False, "job": None}

    def burn(app_id, sub, action, fp, h, geste_id):
        c = rec["consents"].get(h)
        if not c or c["used"] or (c["app_id"], c["sub"], c["action"], c["fp"]) != (app_id, sub, action, fp):
            return None
        c["used"] = True
        return list(rec["consents"]).index(h) + 1
    monkeypatch.setattr(db.apps, "consent_issue", issue)
    monkeypatch.setattr(db.apps, "consent_burn", burn)
    monkeypatch.setattr(db.apps, "consent_job",
                        lambda cid, jid: list(rec["consents"].values())[cid - 1].update(job=jid))
    monkeypatch.setattr(db.apps, "app_recipe_job",
                        lambda org, jid: next((j for j in rec["jobs"] if j["id"] == jid), None))
    monkeypatch.setattr(db.apps, "job_of_org", lambda org, jid: None)
    monkeypatch.setattr(db.apps, "run_results",
                        lambda ids: {i: rec["results"][i] for i in ids if i in rec["results"]})
    return rec


def consent(ctx=CTX, **kw) -> dict:
    return C._consent(ctx, C.AppCallInput(app_id=5, **kw))


def call(ctx=CTX, **kw):
    return C._call(ctx, C.AppCallInput(app_id=5, **kw))


def refus(fn, *a, **kw) -> AuthzDenied:
    with pytest.raises(AuthzDenied) as e:
        fn(*a, **kw)
    return e.value


LANCER = dict(action="start_recipe", recipe="brouillons", params={"mois": "2026-12"})


# ── Le lancement ───────────────────────────────────────────────────────────

def test_sans_consentement_rien_ne_part(s):
    assert refus(call, **LANCER).code == "consent_required"
    assert s["enfiles"] == []


def test_lancer_au_nom_du_lecteur_a_la_version_epinglee(s):
    out = call(consent=consent(**LANCER)["consent"], **LANCER)
    assert out == {"job_id": 88}
    (org, kind, charge, sub), = s["enfiles"]
    assert (org, kind, sub) == (ORG, "start", LECTEUR)
    assert charge["recipe"] == {"slug": "brouillons-factures", "version": 3, "scope": "org",
                                "params": {"mois": "2026-12"}, "datastore": 12}
    assert charge["model_family"] == DR.FAMILLE == "recette"
    assert (charge["app_id"], charge["app_recipe"]) == (5, "brouillons")
    assert "trigger_id" not in charge
    assert next(iter(s["consents"].values()))["job"] == 88


def test_le_resume_montre_les_parametres_et_les_credits(s):
    r = consent(**LANCER)["summary"]
    assert r["action"] == "start_recipe"
    assert r["target"] == {"recipe": "brouillons", "slug": "brouillons-factures", "version": 3,
                           "recipe_title": "Titre brouillons-factures", "table": "factures",
                           "table_id": "12"}
    assert r["content"] == {"params": {"mois": "2026-12"}, "writes": [], "sends": False}
    assert "mois = 2026-12" in r["text"] and "as you" in r["text"] and "credits" in r["text"]


def test_une_recette_code_dit_ce_qu_elle_peut_appeler(s):
    args = dict(action="start_recipe", recipe="export")
    r = consent(**args)["summary"]
    assert r["content"]["writes"] == ["slack_act:send"] and "slack_act:send" in r["text"]
    call(consent=consent(**args)["consent"], **args)
    assert "datastore" not in s["enfiles"][0][2]["recipe"]


def test_le_jeton_ne_vaut_que_pour_ces_parametres(s):
    jeton = consent(**LANCER)["consent"]
    autre = {**LANCER, "params": {"mois": "2027-01"}}
    assert refus(call, consent=jeton, **autre).code == "consent_invalid"
    assert s["enfiles"] == []


def test_seuls_les_parametres_listes_passent(s):
    assert refus(consent, **{**LANCER, "params": {"mois": "x", "devise": "USD"}}).code == "undeclared_param"
    assert refus(consent, **{**LANCER, "params": {"mois": {"a": 1}}}).code == "invalid_params"
    assert refus(consent, **{**LANCER, "params": {"mois": "x" * 2001}}).code == "invalid_params"
    # Requis par la recette, non passé : le contrat de la recette refuse.
    assert refus(consent, action="start_recipe", recipe="brouillons").code == "recipe_missing_params"
    assert refus(consent, action="start_recipe", recipe="nope").code == "undeclared_recipe"
    assert s["consents"] == {}


def test_membres_de_l_org_seulement(s):
    s["membres"].discard(LECTEUR)
    assert refus(consent, **LANCER).code == "recipe_members_only"
    s["membres"].add(LECTEUR)
    s["membres"].discard(AUTEUR)
    assert refus(consent, **LANCER).code == "app_author_lost_access"


def test_le_tableau_s_ecrit_par_le_lecteur_et_l_auteur(s):
    s["ecrivent"].discard((LECTEUR, "12"))
    assert refus(consent, **LANCER).code == "datastore_read_only"
    s["ecrivent"].add((LECTEUR, "12"))
    s["ecrivent"].discard((AUTEUR, "12"))
    assert refus(consent, **LANCER).code == "app_author_lost_access"


def test_version_epinglee_disparue_worker_absent_run_en_vol(s):
    s["versions"].pop(("brouillons-factures", 3))
    assert refus(consent, **LANCER).code == "recipe_unavailable"
    s["versions"][("brouillons-factures", 3)] = CORPS_DECLARATIF
    s["worker"] = False
    assert refus(consent, **LANCER).code == "recipe_worker_unavailable"
    s["worker"] = True
    jeton = consent(**LANCER)["consent"]
    s["en_vol"] = 1
    e = refus(call, consent=jeton, **LANCER)
    assert (e.status, e.code) == (409, "run_already_queued")
    assert s["enfiles"] == []


def test_le_worker_rejoue_exactement_la_charge(s, monkeypatch):
    """La garde REST d'un jeton délégué compare le corps du worker à la charge du travail :
    celle qu'enfile `start_recipe` passe, une autre non."""
    call(consent=consent(**LANCER)["consent"], **LANCER)
    charge = s["enfiles"][0][2]
    monkeypatch.setattr(db, "charge_du_travail", lambda job_id: charge, raising=False)
    r = charge["recipe"]
    REC._exiger_la_recette_du_travail(
        REC.RecipeInput(op="run", slug=r["slug"], scope="org", version=r["version"],
                        params=r["params"], datastore=r["datastore"]), 88)
    with pytest.raises(AuthzDenied):
        REC._exiger_la_recette_du_travail(
            REC.RecipeInput(op="run", slug=r["slug"], scope="org", version=r["version"],
                            params={"mois": "autre"}, datastore=r["datastore"]), 88)


# ── Le résultat ────────────────────────────────────────────────────────────

def _job(**kw):
    return {"id": 88, "status": "done", "run_id": "rr", "sub": LECTEUR, "app_id": "5",
            "app_recipe": "brouillons", "last_error": None,
            "result": {"outcome": "done", "recipe_receipt": {
                "ok": True, "done": True, "result": {"drafts": 4}, "calls": 3, "units": 1.5,
                "writes": {"slack_act:send": 3, "folk_record:create": 1},
                "journal": "secret log"}}, **kw}


def test_run_result_sert_le_recu_au_lanceur(s):
    s["jobs"] = [_job()]
    s["results"] = {"rr": {"outcome": "done", "note": "4 rows"}}
    run = call(action="run_result", job_id=88)["run"]
    assert run["status"] == "done" and run["mine"] and run["note"] == "4 rows"
    assert run["result"] == {"outcome": "done", "ok": True, "done": True,
                             "result": {"drafts": 4}, "calls": 3, "units": 1.5, "writes": 4}


def test_run_result_pas_fini_pas_de_recu(s):
    s["jobs"] = [_job(status="claimed")]
    assert call(action="run_result", job_id=88)["run"]["result"] is None


def test_run_result_d_un_autre_ou_d_une_autre_app(s):
    s["jobs"] = [_job(sub=AUTRE)]
    assert refus(call, action="run_result", job_id=88).code == "unknown_run"
    s["jobs"] = [_job(app_id="6")]
    assert refus(call, action="run_result", job_id=88).code == "unknown_run"
    s["jobs"] = [_job(app_recipe="retiree")]
    assert refus(call, action="run_result", job_id=88).code == "unknown_run"


def test_un_rendu_trop_long_n_est_pas_servi():
    out = C._recu_servi({"outcome": "done", "recipe_receipt": {"result": "x" * 5000,
                                                               "error": "e" * 3000}})
    assert out["result"] is None and out["result_truncated"] is True
    assert len(out["error"]) == C.MAX_RECIPE_ERROR


def test_un_rendu_raccourci_a_l_execution_le_dit():
    """Le reçu réel d'une recette trop bavarde (`recipes/code.raccourcir`) : servi, et
    marqué — l'app ne prend pas une liste coupée pour la liste entière."""
    from oto_mcp.recipes import code
    out = C._recu_servi({"outcome": "done", "recipe_receipt": {
        "ok": True, **code.raccourcir({"n": 900, "lignes": ["é" * 40] * 900})}})
    assert out["result"]["n"] == 900 and 0 < len(out["result"]["lignes"]) < 900
    assert out["result_truncated"] is True and "receipt_truncated" not in out


def test_un_rendu_accentue_a_la_borne_reste_servi():
    """Mesuré comme l'exécution le borne : « é » compte pour un caractère, pas six."""
    from oto_mcp.recipes import code
    rendu = {"texte": "é" * 3000}
    assert code._tient(rendu)
    out = C._recu_servi({"outcome": "done", "recipe_receipt": {"ok": True, "result": rendu}})
    assert out["result"] == rendu and "result_truncated" not in out


# ── Le manifeste ───────────────────────────────────────────────────────────

def test_forme_des_recettes():
    clean, problems = M.forme({"tables": {"f": {"table": "12"}},
                               "recipes": {"a": "slug-a",
                                           "b": {"slug": "b", "version": 2, "params": ["m"],
                                                 "table": "f"}}})
    assert problems == []
    assert clean["recipes"] == {"a": {"slug": "slug-a", "version": None, "params": [], "table": None},
                                "b": {"slug": "b", "version": 2, "params": ["m"], "table": "f"}}
    assert "recipes" not in M.forme({})[0]
    _, problems = M.forme({"recipes": {"a": {"version": 0}, "b": {"slug": "b", "table": "x",
                                                                  "params": "m", "run": True}}})
    assert any("recipes.a.slug" in p for p in problems)
    assert any("recipes.b.table" in p for p in problems)
    assert any("recipes.b.params" in p for p in problems)
    assert any("unknown keys: run" in p for p in problems)


def test_l_auteur_epingle_et_juge(s, monkeypatch):
    clean = {"tables": {"factures": {"table": "12"}},
             "recipes": {"b": {"slug": "brouillons-factures", "version": 3, "params": ["mois"],
                               "table": "factures"},
                         "e": {"slug": "export-csv", "version": None, "params": [], "table": None}}}

    def fiche(org, slug, version):
        return {"slug": slug}, {"version": version or 1, "body": s["versions"][(slug, version or 1)]}
    monkeypatch.setattr(DR, "_fiche_et_version", fiche)
    assert M._recettes_de_l_auteur(AUTEUR, ORG, clean) == []
    assert clean["recipes"]["e"]["version"] == 1   # la publiée du moment, épinglée
    clean["recipes"]["b"]["params"] = ["inconnu"]
    problems = M._recettes_de_l_auteur(AUTEUR, ORG, clean)
    assert any("no param `inconnu`" in p for p in problems)
    assert any("required param(s) `mois`" in p for p in problems)
    clean["recipes"]["b"].update(params=["mois"], table=None)
    assert any("table is required" in p for p in M._recettes_de_l_auteur(AUTEUR, ORG, clean))
    clean["recipes"]["b"]["table"] = "factures"
    s["ecrivent"].discard((AUTEUR, "12"))
    assert any("recipes.b.table" in p for p in M._recettes_de_l_auteur(AUTEUR, ORG, clean))
    assert M._recettes_de_l_auteur(AUTRE, ORG, clean) == [
        "recipes: only a member of this app's organization declares its recipes."]


def test_un_role_resserre_les_recettes():
    raw = {"tables": {}, "recipes": {"a": "slug-a", "b": "slug-b"},
           "roles": {"compta": {"recipes": ["a"]}, "lecteur": {"recipes": []},
                     "tous": {}},
           "default_role": "lecteur"}
    clean, problems = M.forme(raw)
    assert problems == []
    assert list(apps_roles.resserrer(clean, "compta")["recipes"]) == ["a"]
    assert "recipes" not in apps_roles.resserrer(clean, "lecteur")
    assert list(apps_roles.resserrer(clean, "tous")["recipes"]) == ["a", "b"]
    _, problems = M.forme({**raw, "roles": {"x": {"recipes": ["z"]}}, "default_role": "x"})
    assert any("declares no recipe z" in p for p in problems)


def test_un_role_sans_le_tableau_n_a_pas_la_recette():
    """Le lecteur de manifeste du front refuse l'app ENTIÈRE quand une recette nomme un
    tableau absent du manifeste servi : resserrer les tableaux emporte ces recettes."""
    raw = {"tables": {"factures": {"table": "12"}, "clients": {"table": "13"}},
           "recipes": {"ecrit": {"slug": "a", "table": "factures"}, "libre": "b"},
           "roles": {"partiel": {"tables": {"clients": True}}, "tout": {}},
           "default_role": "tout"}
    clean, problems = M.forme(raw)
    assert problems == []
    for role, attendues in (("partiel", {"libre"}), ("tout", {"ecrit", "libre"}),
                            (None, {"ecrit", "libre"})):
        servi = apps_roles.resserrer(clean, role)
        assert set(servi["recipes"]) == attendues
        assert all(r["table"] is None or r["table"] in servi["tables"]
                   for r in servi["recipes"].values())
    # La nommer pour ce rôle est une erreur dite à l'écriture.
    _, problems = M.forme({**raw, "roles": {"x": {"tables": {"clients": True},
                                                  "recipes": ["ecrit"]}}, "default_role": "x"})
    assert any("roles.x.recipes" in p and "factures" in p for p in problems)


def test_une_recette_retiree_du_role_ne_se_lance_pas(s, monkeypatch):
    monkeypatch.setattr(db.apps, "get_for_call", lambda i: {
        **APP, "manifest": {**MANIFEST, "roles": {"r": {"recipes": []}}, "role_order": ["r"],
                            "default_role": "r"}})
    # Un éditeur voit l'app comme le rôle (`as_role`) : la recette n'y est plus.
    assert refus(consent, as_role="r", **LANCER).code == "undeclared_recipe"


def test_les_recettes_comptent_dans_ce_qui_ouvre():
    from oto_mcp.capabilities import apps
    assert "recipes" in apps._CE_QUI_OUVRE

