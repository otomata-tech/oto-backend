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
from oto_mcp.capabilities import apps_recettes_ouvertes as O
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
           "enfiles": [], "publieur": AUTEUR, "admins": {AUTEUR},
           "outils": ["oto_recipe", "data_write"]}

    monkeypatch.setenv("OTO_APPS_RECIPES", "all")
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
                        lambda org, sub: None if org != ORG or sub not in rec["membres"]
                        else "org_admin" if sub in rec["admins"] else "org_member")

    def fiche_et_version(org, slug, version):
        corps = rec["versions"].get((slug, version))
        if org != ORG or corps is None:
            raise AuthzDenied(409, "recipe_version_unknown", f"`{slug}` has no published version {version}.")
        return {"slug": slug, "title": f"Titre {slug}"}, {"version": version, "body": corps,
                                                          "status": "publiee",
                                                          "decided_by": rec["publieur"]}
    monkeypatch.setattr(DR, "_fiche_et_version", fiche_et_version)

    def ecrivable(ns, sub, org):
        if (sub, str(ns)) not in rec["ecrivent"]:
            raise AuthzDenied(403, "datastore_read_only", f"table {ns} is read-only for you")
    monkeypatch.setattr(DR, "_tableau_ecrivable", ecrivable)

    def worker(org):
        if not rec["worker"]:
            raise AuthzDenied(409, "recipe_worker_unavailable", "no worker")
    monkeypatch.setattr(DR, "exiger_un_worker", worker)
    monkeypatch.setattr(DR, "outils", lambda org, r: list(rec["outils"]))
    monkeypatch.setattr(db, "get_user", lambda sub: {"name": sub.title(),
                                                     "email": f"{sub}@example.test"})
    monkeypatch.setattr(db.apps, "recipe_jobs_in_flight", lambda org, app, alias, sub: rec["en_vol"])

    def enfiler(org, app, alias, sub, payload, consent_id):
        if rec["en_vol"]:
            return None
        rec["enfiles"].append((org, payload, sub))
        list(rec["consents"].values())[consent_id - 1].update(job=88)
        return 88
    monkeypatch.setattr(db.apps, "enqueue_recipe_job", enfiler)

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
    monkeypatch.setattr(db.apps, "app_recipe_job",
                        lambda org, jid: next((j for j in rec["jobs"] if j["id"] == jid), None))
    monkeypatch.setattr(db.apps, "job_of_org", lambda org, jid: None)
    monkeypatch.setattr(db.apps, "run_results",
                        lambda ids, sub, org_id: {i: rec["results"][i] for i in ids if i in rec["results"]})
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
    out = call(consent=consent(**LANCER)["consent"], confirmed=True, **LANCER)
    assert out == {"job_id": 88}
    (org, charge, sub), = s["enfiles"]
    assert (org, sub) == (ORG, LECTEUR)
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
                           "table_id": "12", "published_by": "auteur@example.test (Auteur)"}
    assert r["content"] == {"params": {"mois": "2026-12"}, "tools": ["data_write"],
                            "writes": [], "sends": False, "sending_tools": [],
                            "reaches_beyond_app": True}
    assert "mois = 2026-12" in r["text"] and "as you" in r["text"] and "credits" in r["text"]


def test_une_recette_code_dit_ce_qu_elle_peut_appeler(s):
    args = dict(action="start_recipe", recipe="export")
    r = consent(**args)["summary"]
    assert r["content"]["writes"] == ["slack_act:send"] and "slack_act:send" in r["text"]
    call(consent=consent(**args)["consent"], confirmed=True, **args)
    assert "datastore" not in s["enfiles"][0][1]["recipe"]


def test_le_jeton_ne_vaut_que_pour_ces_parametres(s):
    jeton = consent(**LANCER)["consent"]
    autre = {**LANCER, "params": {"mois": "2027-01"}}
    assert refus(call, consent=jeton, confirmed=True, **autre).code == "consent_invalid"
    assert s["enfiles"] == []


def test_seuls_les_parametres_listes_passent(s):
    assert refus(consent, **{**LANCER, "params": {"mois": "x", "devise": "USD"}}).code == "undeclared_param"
    assert refus(consent, **{**LANCER, "params": {"mois": {"a": 1}}}).code == "invalid_params"
    assert refus(consent, **{**LANCER, "params": {"mois": "x" * 2001}}).code == "invalid_params"
    # Requis par la recette, non passé : le contrat de la recette refuse.
    assert refus(consent, action="start_recipe", recipe="brouillons").code == "recipe_missing_params"
    assert refus(consent, action="start_recipe", recipe="nope").code == "undeclared_recipe"
    assert s["consents"] == {}


@pytest.mark.parametrize("valeur", [float("nan"), float("inf"), "a\x00b"])
def test_un_parametre_que_la_base_ne_range_pas_est_refuse(s, valeur):
    e = refus(consent, **{**LANCER, "params": {"mois": valeur}})
    assert (e.status, e.code) == (400, "invalid_params")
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


def test_le_tableau_parcouru_s_ecrit_aussi(s):
    """`for_each` marque chaque ligne parente : ce second tableau se juge comme le premier,
    avant l'accord, et le résumé le dit."""
    s["versions"][("brouillons-factures", 3)] = {
        **CORPS_DECLARATIF, "for_each": {"datastore": 13, "status_column": "etat"}}
    assert refus(consent, **LANCER).code == "app_author_lost_access"
    s["ecrivent"].add((AUTEUR, "13"))
    assert refus(consent, **LANCER).code == "datastore_read_only"
    s["ecrivent"].add((LECTEUR, "13"))
    r = consent(**LANCER)["summary"]
    assert r["target"]["parent_table_id"] == "13" and "table 13" in r["text"]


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
    call(consent=consent(**LANCER)["consent"], confirmed=True, **LANCER)
    charge = s["enfiles"][0][1]
    monkeypatch.setattr(db, "charge_du_travail", lambda job_id: charge, raising=False)
    r = charge["recipe"]
    REC._exiger_la_recette_du_travail(
        REC.RecipeInput(op="run", slug=r["slug"], scope="org", version=r["version"],
                        params=r["params"], datastore=r["datastore"]), 88)
    with pytest.raises(AuthzDenied):
        REC._exiger_la_recette_du_travail(
            REC.RecipeInput(op="run", slug=r["slug"], scope="org", version=r["version"],
                            params={"mois": "autre"}, datastore=r["datastore"]), 88)


# ── Le réglage de l'instance ──────────────────────────────────────────────

@pytest.fixture
def reglage(monkeypatch):
    O._lire.cache_clear()

    def poser(valeur):
        if valeur is None:
            monkeypatch.delenv("OTO_APPS_RECIPES", raising=False)
        else:
            monkeypatch.setenv("OTO_APPS_RECIPES", valeur)
    yield poser
    O._lire.cache_clear()


@pytest.mark.parametrize("valeur", ["all", " ALL ", "42", "7, 42"])
def test_ouvert_a_l_instance_ou_a_l_organisation_de_l_app(s, reglage, valeur):
    """L'org de l'app (42), pas celle de l'appel (43)."""
    reglage(valeur)
    jeton = consent(**LANCER)["consent"]
    assert call(consent=jeton, confirmed=True, **LANCER) == {"job_id": 88}
    assert M.recettes_a_signaler(ORG, MANIFEST) == []


@pytest.mark.parametrize("valeur", [None, "", "0", "off", "43", "7,43", "420"])
def test_ferme_ou_organisation_non_listee(s, reglage, valeur):
    reglage(valeur)
    e = refus(consent, **LANCER)
    assert (e.status, e.code) == (403, "app_recipes_closed") and "oto_recipe op=run" in e.message
    # L'app s'écrit : son auteur est averti, rien n'est refusé.
    assert "OTO_APPS_RECIPES" in M.recettes_a_signaler(ORG, MANIFEST)[0]
    assert M._recettes_de_l_auteur(AUTEUR, ORG, {
        **MANIFEST, "recipes": {k: dict(v) for k, v in MANIFEST["recipes"].items()}}) == []


@pytest.mark.parametrize("valeur", ["1", "42,x", "42,", "42;43", "true", "on", "all,42",
                                    "-42", "042", "4 2", "٤٢"])
def test_une_valeur_illisible_ferme_pour_tous_et_se_journalise(s, reglage, caplog, valeur):
    reglage(valeur)
    with caplog.at_level("ERROR"):
        assert refus(consent, **LANCER).code == "app_recipes_closed"
        refus(consent, **LANCER)
    assert [r.levelname for r in caplog.records if "OTO_APPS_RECIPES" in r.getMessage()] == ["ERROR"]
    assert not O.ouvertes(1) and not O.quelque_part()


def test_un_jeton_d_avant_la_fermeture_ne_sert_plus_et_n_est_pas_brule(s, reglage):
    jeton = consent(**LANCER)["consent"]
    reglage("0")
    assert refus(call, consent=jeton, confirmed=True, **LANCER).code == "app_recipes_closed"
    assert not next(iter(s["consents"].values()))["used"] and s["enfiles"] == []


def test_un_travail_deja_en_file_se_lit_apres_la_fermeture(s, reglage):
    s["jobs"] = [_job()]
    reglage("0")
    assert call(action="run_result", job_id=88)["run"]["result"]["ok"] is True


def test_la_description_ne_nomme_run_recipe_que_si_une_organisation_l_a(reglage):
    from oto_mcp.capabilities import apps
    for valeur, attendu in (("0", False), ("1", False), ("42", True), ("all", True)):
        reglage(valeur)
        assert O.quelque_part() is attendu
    assert "runRecipe" in apps.description_app(False, False, True)
    ferme = apps.description_app(False, False, False)
    assert "runRecipe" not in ferme and "job(jobId) / runs(agent)" in ferme


# ── Qui a publié la version ────────────────────────────────────────────────

def test_la_version_d_un_membre_ne_tourne_que_pour_lui(s):
    s["membres"].add(AUTRE)
    s["publieur"] = AUTRE
    e = refus(consent, **LANCER)
    assert (e.status, e.code) == (403, "recipe_version_not_approved")
    assert "collegue@example.test" in e.message
    assert "op=publish slug=brouillons-factures version=3" in e.message
    assert s["consents"] == {}
    s["publieur"] = LECTEUR
    assert consent(**LANCER)["consent"]


@pytest.mark.parametrize("perdu", ["admins", "membres"])
def test_un_administrateur_qui_ne_l_est_plus_n_ouvre_plus_a_tous(s, perdu):
    """Jugé au consentement ET à l'appel ; le jeton n'est pas brûlé."""
    s["publieur"] = "chef"
    s["membres"].add("chef")
    s["admins"].add("chef")
    jeton = consent(**LANCER)["consent"]
    s[perdu].discard("chef")
    assert refus(call, consent=jeton, confirmed=True, **LANCER).code == "recipe_version_not_approved"
    assert refus(consent, **LANCER).code == "recipe_version_not_approved"
    assert not next(iter(s["consents"].values()))["used"] and s["enfiles"] == []


def test_une_version_sans_publieur_connu_ne_tourne_pas(s):
    s["publieur"] = None
    assert refus(consent, **LANCER).code == "recipe_version_not_approved"


def test_l_ecriture_de_l_app_signale_la_version_d_un_membre(s):
    assert M.recettes_a_signaler(ORG, MANIFEST) == []
    s["publieur"] = AUTRE
    dits = M.recettes_a_signaler(ORG, MANIFEST)
    assert len(dits) == 2 and "“brouillons”" in dits[0] and "for them only" in dits[0]
    assert M.recettes_a_signaler(ORG, {"tables": {}}) == []


# ── L'accord explicite ─────────────────────────────────────────────────────

def _code(s, *outils, **corps):
    """`brouillons` devient une recette-code qui écrit le tableau de l'app et cite `outils`."""
    s["versions"][("brouillons-factures", 3)] = {
        "kind": "code", "params": {"mois": {"required": True}}, **corps}
    s["outils"] = ["oto_recipe", "data_write", *outils]


def test_sur_le_tableau_de_l_app_le_clic_suffit(s):
    _code(s)
    accord = consent(**LANCER)
    assert accord["confirm"] is False
    assert accord["summary"]["content"]["reaches_beyond_app"] is False
    assert call(consent=accord["consent"], **LANCER) == {"job_id": 88}


@pytest.mark.parametrize("outil", ["gmail", "data_rows", "oto_doc"])
def test_un_autre_outil_demande_l_accord_et_garde_le_jeton(s, outil):
    """Lecture comprise ; le tableau de `data_rows` ne se connaît qu'à l'exécution."""
    _code(s, outil)
    accord = consent(**LANCER)
    assert accord["confirm"] is True
    e = refus(call, consent=accord["consent"], **LANCER)
    assert (e.status, e.code) == (403, "confirmation_required")
    assert not next(iter(s["consents"].values()))["used"] and s["enfiles"] == []
    assert call(consent=accord["consent"], confirmed=True, **LANCER) == {"job_id": 88}
    assert s["enfiles"][0][1]["tools"] == ["oto_recipe", "data_write", outil]


def test_une_recette_declarative_ou_qui_ecrit_dehors_demande_l_accord(s):
    assert consent(**LANCER)["confirm"] is True
    assert consent(action="start_recipe", recipe="export")["confirm"] is True


@pytest.mark.parametrize("publieur, auteur_de_l_app", [
    (LECTEUR, AUTEUR), (LECTEUR, LECTEUR), (AUTEUR, LECTEUR)])
def test_l_accord_ne_depend_pas_de_qui_a_publie(s, monkeypatch, publieur, auteur_de_l_app):
    """Le lecteur publieur de la version, auteur de l'app, ou les deux : même accord, au
    consentement et à l'appel."""
    _code(s, "gmail")
    s["publieur"] = publieur
    s["admins"].add(LECTEUR)
    monkeypatch.setattr(db.apps, "get_for_call",
                        lambda i: {**APP, "updated_by": auteur_de_l_app})
    accord = consent(**LANCER)
    assert accord["confirm"] is True
    assert refus(call, consent=accord["consent"], **LANCER).code == "confirmation_required"
    assert not next(iter(s["consents"].values()))["used"] and s["enfiles"] == []
    assert call(consent=accord["consent"], confirmed=True, **LANCER) == {"job_id": 88}


@pytest.mark.parametrize("outils", [(), ("gmail",)])
def test_l_app_reecrite_par_un_autre_apres_le_jeton(s, monkeypatch, outils):
    _code(s, *outils)
    s["publieur"] = LECTEUR
    s["admins"].add(LECTEUR)
    jeton = consent(**LANCER)["consent"]
    monkeypatch.setattr(db.apps, "get_for_call", lambda i: {**APP, "edited_by": AUTRE})
    assert refus(call, consent=jeton, **LANCER).code == "confirmation_required"
    # Réécrite sur une autre version : l'accord ne vaut plus, confirmé ou non.
    s["versions"][("brouillons-factures", 4)] = s["versions"][("brouillons-factures", 3)]
    recettes = {"brouillons": {**MANIFEST["recipes"]["brouillons"], "version": 4}}
    monkeypatch.setattr(db.apps, "get_for_call", lambda i: {
        **APP, "edited_by": AUTRE, "manifest": {**MANIFEST, "recipes": recettes}})
    assert refus(call, consent=jeton, confirmed=True, **LANCER).code == "consent_invalid"
    assert s["enfiles"] == []


def test_le_resume_nomme_les_outils_le_publieur_et_les_envois(s):
    _code(s, "gmail", "slack_act", writes=["slack_act:send", "folk_record:create"],
          allow_sending=True)
    r = consent(**LANCER)["summary"]
    assert r["content"]["tools"] == ["data_write", "gmail", "slack_act"]
    assert r["content"]["sending_tools"] == ["slack_act:send"]
    for dit in ("gmail", "with your own accounts", "published by auteur@example.test (Auteur)",
                "may send messages, with slack_act:send"):
        assert dit in r["text"]


def _compte(monkeypatch, **compte):
    monkeypatch.setattr(db, "get_user", lambda sub: compte or None)


@pytest.mark.parametrize("nom, email, attendu", [
    ("Zoé Martin", "z@example.test", "z@example.test (Zoé Martin)"),
    # Un nom qui imite une adresse ne passe jamais devant la vraie.
    ("chef@example.test (Chef)", "z@example.test", "z@example.test (chef@example.test (Chef))"),
    ("x" * 80, "z@example.test", f"z@example.test ({'x' * 80})"),
    ("x" * 500, "z@example.test", f"z@example.test ({'x' * 79}…)"),
    ("Zoé\r\nMartin\u2028\u202e\x00 Z", "z@example.test", "z@example.test (Zoé Martin Z)"),
    ("Zoé Martin", None, "Zoé Martin (address unknown)"),
    ("x" * 500, "", f"{'x' * 79}… (address unknown)"),
    ("", "z@example.test", "z@example.test"),
    (None, "z@example.test", "z@example.test"),
    (" \n\u200f", "z@example.test", "z@example.test"),
    ("Z@Example.test", "z@example.test", "z@example.test"),
    ("\n", None, None),
    (None, None, None),
])
def test_un_compte_se_nomme_par_son_adresse_d_abord(monkeypatch, nom, email, attendu):
    _compte(monkeypatch, name=nom, email=email)
    assert DR.nom_du_compte(AUTEUR) == attendu


def test_un_compte_inconnu_n_a_pas_de_nom(monkeypatch):
    _compte(monkeypatch)
    assert DR.nom_du_compte(AUTEUR) is None
    assert DR.nom_du_compte(None) is None


def test_le_resume_le_refus_et_l_avertissement_nomment_pareil(s, monkeypatch):
    _compte(monkeypatch, name="chef@example.test\n" + "x" * 500, email="z@example.test")
    attendu = f"z@example.test (chef@example.test {'x' * 61}…)"
    r = consent(**LANCER)["summary"]
    assert r["target"]["published_by"] == attendu
    assert f"published by {attendu}" in r["text"]
    s["admins"].clear()
    assert f"published by {attendu}, " in refus(consent, **LANCER).message
    assert f"published by {attendu}, " in M.recettes_a_signaler(ORG, MANIFEST)[0]


def test_l_accord_vaut_pour_les_outils_montres(s):
    _code(s, "gmail")
    jeton = consent(**LANCER)["consent"]
    s["outils"].append("outlook")
    assert refus(call, consent=jeton, confirmed=True, **LANCER).code == "consent_invalid"
    assert s["enfiles"] == []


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
    # Une recette à lignes parentes : leur tableau aussi, et pas celui où elle écrit.
    s["ecrivent"].add((AUTEUR, "12"))
    monkeypatch.setattr(M, "tableau_de_l_org", lambda ns, org: ns != "14")
    for parent, dit in ((13, "read-only"), (12, "another one"), (14, "organization")):
        s["versions"][("brouillons-factures", 3)] = {
            **CORPS_DECLARATIF, "for_each": {"datastore": parent, "status_column": "etat"}}
        assert any(dit in p for p in M._recettes_de_l_auteur(AUTEUR, ORG, clean))
    s["ecrivent"].add((AUTEUR, "13"))
    s["versions"][("brouillons-factures", 3)]["for_each"]["datastore"] = 13
    assert M._recettes_de_l_auteur(AUTEUR, ORG, clean) == []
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
    raw = {"tables": {"factures": {"table": "12", "add": ["mois"]}, "clients": {"table": "13"}},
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


LIT = {"factures": {"set": {}, "add": []}}


@pytest.mark.parametrize("role, ouverte", [
    ({}, True),                                         # écrit comme le manifeste
    ({"tables": LIT}, False),                           # lit seulement
    ({"tables": LIT, "recipes": ["ecrit"]}, True),      # lit, mais la nomme
    ({"recipes": []}, False),
    ({"rows": {"factures": {"mail": "$email"}}}, False),  # n'écrit que ses lignes
    ({"rows": {"factures": {"mail": "$email"}}, "recipes": ["ecrit"]}, True),
    # Le même tableau sous un autre alias, que le rôle écrit.
    ({"tables": {**LIT, "saisie": True}}, True),
    ({"tables": {**LIT, "saisie": True}, "rows": {"saisie": {"mail": "$email"}}}, False),
])
def test_une_recette_ne_s_ouvre_par_defaut_qu_a_qui_ecrit_son_tableau(role, ouverte):
    clean, _ = M.forme({"tables": {"factures": {"table": "12", "add": ["mois"]},
                                   "saisie": {"table": "12", "add": ["mois"]}},
                        "recipes": {"ecrit": {"slug": "a", "table": "factures"}, "libre": "b"},
                        "roles": {"r": role}, "default_role": "r"})
    servies = apps_roles.resserrer(clean, "r").get("recipes") or {}
    assert ("ecrit" in servies) is ouverte
    assert ("libre" in servies) is (role.get("recipes") is None)
    assert "ecrit" in apps_roles.resserrer(clean, None)["recipes"], "un éditeur garde tout"


def test_une_recette_qu_aucun_role_n_ouvre_se_signale():
    from oto_mcp.capabilities import apps_garde_fous as G
    raw = {"tables": {"factures": {"table": "12"}},
           "recipes": {"ecrit": {"slug": "a", "table": "factures"}},
           "roles": {"r": {}}, "default_role": "r"}
    assert any("“ecrit”" in w for w in G.a_surveiller(M.forme(raw)[0]))
    raw["roles"]["r"] = {"recipes": ["ecrit"]}
    assert G.a_surveiller(M.forme(raw)[0]) == []


def test_sans_role_rien_ne_change():
    clean, problems = M.forme({"tables": {"f": {"table": "12"}},
                               "recipes": {"a": {"slug": "a", "table": "f"}}})
    assert problems == [] and "a" in apps_roles.resserrer(clean, None)["recipes"]


def _app_a_role(monkeypatch, role, portees=()):
    """L'app vue par un lecteur qui tient `role` : son manifeste, et le périmètre de son
    partage."""
    m = {**MANIFEST, "tables": {"factures": {"table": "12", "add": ["mois"]},
                                "clients": {"table": "13", "fields": None}},
         "roles": {"r": role}, "role_order": ["r"], "default_role": "r"}
    monkeypatch.setattr(db.apps, "get_for_call", lambda i: {**APP, "manifest": m})
    monkeypatch.setattr(apps_roles, "choix_du_lecteur", lambda sub, app: {
        "sans_pret": False, "editeur": False, "role": "r", "portees": list(portees), "partages": []})


def test_un_role_en_lecture_seule_ne_lance_pas(s, monkeypatch):
    _app_a_role(monkeypatch, {"tables": LIT})
    assert refus(consent, **LANCER).code == "undeclared_recipe"
    _app_a_role(monkeypatch, {"tables": LIT, "recipes": ["brouillons"]})
    assert consent(**LANCER)["consent"]
    # L'ouvrir au rôle ne donne aucun droit sur le tableau.
    s["ecrivent"].discard((LECTEUR, "12"))
    assert refus(consent, **LANCER).code == "datastore_read_only"


def test_ce_que_le_manifeste_ne_dit_pas_se_juge_a_l_appel(s, monkeypatch):
    # Le périmètre posé sur le partage.
    _app_a_role(monkeypatch, {}, [{"12": {"client": "acme"}}])
    assert refus(consent, **LANCER).code == "recipe_not_open_to_role"
    _app_a_role(monkeypatch, {"recipes": ["brouillons"]}, [{"12": {"client": "acme"}}])
    assert consent(**LANCER)["consent"]
    # Le tableau parent, que le rôle lit sans l'écrire.
    s["ecrivent"] |= {(LECTEUR, "13"), (AUTEUR, "13")}
    s["versions"][("brouillons-factures", 3)] = {
        **CORPS_DECLARATIF, "for_each": {"datastore": 13, "status_column": "etat"}}
    _app_a_role(monkeypatch, {})
    assert refus(consent, **LANCER).code == "recipe_not_open_to_role"
    _app_a_role(monkeypatch, {"recipes": ["brouillons"]})
    assert consent(**LANCER)["consent"]


def test_un_role_ne_recoit_que_nommee_une_recette_qui_ecrit_dehors(s, monkeypatch):
    """Même sans `table` : `export` déclare une écriture chez un tiers."""
    export = dict(action="start_recipe", recipe="export")
    _app_a_role(monkeypatch, {})
    e = refus(consent, **export)
    assert (e.status, e.code) == (403, "recipe_not_open_to_role") and "slack_act:send" in e.message
    m = {**MANIFEST, "tables": {"factures": {"table": "12", "add": ["mois"]}},
         "roles": {"r": {}}, "role_order": ["r"], "default_role": "r"}
    servi = apps_roles.resserrer(m, "r")
    assert set(M.recettes_du_role(ORG, servi, [])["recipes"]) == {"brouillons"}
    assert set(M.recettes_du_role(ORG, servi, ["export"])["recipes"]) == {"brouillons", "export"}
    assert any("“export” writes outside" in w and "`r`" in w for w in M.recettes_a_signaler(ORG, m))
    _app_a_role(monkeypatch, {"recipes": ["export"]})
    assert consent(**export)["consent"]
    # Pour qui modifie l'app, ou sans rôle déclaré : rien ne change.
    monkeypatch.setattr(apps_roles, "choix_du_lecteur", lambda sub, app: {
        "sans_pret": False, "editeur": True, "role": None, "portees": [], "partages": []})
    assert consent(**export)["consent"]


def test_une_recette_retiree_du_role_ne_se_lance_pas(s, monkeypatch):
    monkeypatch.setattr(db.apps, "get_for_call", lambda i: {
        **APP, "manifest": {**MANIFEST, "roles": {"r": {"recipes": []}}, "role_order": ["r"],
                            "default_role": "r"}})
    # Un éditeur voit l'app comme le rôle (`as_role`) : la recette n'y est plus.
    assert refus(consent, as_role="r", **LANCER).code == "undeclared_recipe"


def test_les_recettes_comptent_dans_ce_qui_ouvre():
    from oto_mcp.capabilities import apps
    assert "recipes" in apps._CE_QUI_OUVRE



def test_une_recette_qui_declare_d_autres_tableaux_ne_part_pas_d_une_app(s):
    s["versions"][("brouillons-factures", 3)] = {
        "kind": "code", "sources": {}, "params": {"mois": {}}, "tables": [99]}
    r = refus(consent, **LANCER)
    assert (r.status, r.code) == (409, "recipe_unavailable") and "tables" in r.message
    assert s["enfiles"] == []
    clean = {**MANIFEST, "recipes": {"b": dict(MANIFEST["recipes"]["brouillons"])}}
    assert any("`tables`" in p for p in M._recettes_de_l_auteur(AUTEUR, ORG, clean))


def test_une_recette_qui_cree_des_tableaux_ne_part_pas_d_une_app(s):
    """Le travail d'une app ne peut pas lier au projet : refusé avant le départ."""
    s["versions"][("brouillons-factures", 3)] = {
        "kind": "code", "sources": {}, "params": {"mois": {}},
        "writes": ["data_create_datastore"]}
    r = refus(consent, **LANCER)
    assert (r.status, r.code) == (409, "recipe_unavailable")
    assert "data_create_datastore" in r.message and s["enfiles"] == []
    clean = {**MANIFEST, "recipes": {"b": dict(MANIFEST["recipes"]["brouillons"])}}
    assert any("data_create_datastore" in p
               for p in M._recettes_de_l_auteur(AUTEUR, ORG, clean))


def test_une_recette_qui_supprime_exige_le_droit_de_retirer(s):
    s["versions"][("brouillons-factures", 3)] = {
        "kind": "code", "sources": {}, "params": {"mois": {}},
        "writes": ["data_delete_row"]}
    r = refus(consent, **LANCER)
    assert (r.status, r.code) == (403, "recipe_not_open_to_role") and s["enfiles"] == []
    clean = {**MANIFEST, "recipes": {"b": dict(MANIFEST["recipes"]["brouillons"])}}
    assert any("remove: true" in p for p in M._recettes_de_l_auteur(AUTEUR, ORG, clean))


def test_l_accord_dit_qu_une_recette_supprime(s, monkeypatch):
    s["versions"][("brouillons-factures", 3)] = {
        "kind": "code", "sources": {}, "params": {"mois": {}},
        "writes": ["data_delete_row"]}
    tables = {"factures": {**MANIFEST["tables"]["factures"], "remove": True}}
    monkeypatch.setitem(APP, "manifest", {**MANIFEST, "tables": tables})
    r = consent(**LANCER)["summary"]
    assert "deletes rows of table “factures”" in str(r)
