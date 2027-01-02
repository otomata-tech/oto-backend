"""LinkedIn Recruiter : chaque op des OUTILS, jusqu'à la requête HTTP, tenue contre la référence v2.

Les tests de contrat d'oto-core tiennent le client ; ceux-ci tiennent la couche au-dessus, là où
une revue a trouvé les défauts (un intitulé sans `name`, des listes tapées en chaîne, des
spotlights d'une autre opération). Pour chaque op : l'outil MCP est appelé avec le VRAI client
d'oto-core, dont le transport (`session.request`) enregistre au lieu d'envoyer ; la requête
enregistrée est validée contre l'extrait de la référence (`fixtures/unipile_v2_recruiter_openapi_
subset.json`, copie de celui d'oto-core, sha256 ci-dessous) : chemin, paramètres de requête et
corps, fermés à chaque niveau. Les aperçus (`dry_run`) le sont aussi. Puis des contrôles
mécaniques de la DOCUMENTATION : les énumérés qu'elle cite et le type (liste ou chaîne) des
paramètres, comparés à la référence.

Aucun compte Recruiter n'est disponible : rien ne part vers Unipile.
"""
import asyncio
import copy
import hashlib
import json
import re
from pathlib import Path

import jsonschema
import pytest

pytestmark = pytest.mark.exige_pin_oto_core

FIXTURE = Path(__file__).parent / "fixtures" / "unipile_v2_recruiter_openapi_subset.json"
FIXTURE_SHA256 = "99dc59c5d253122ce983ee707dbae5f3ef3dc1143fb264d78812db17a3e62d68"
SPEC = json.loads(FIXTURE.read_text())
OPS = SPEC["operations"]
DSN, COMPTE = "dsn.example", "acc-1"
BASE = f"https://{DSN}/v2/{COMPTE}"


def test_l_extrait_est_celui_d_oto_core():
    assert hashlib.sha256(FIXTURE.read_bytes()).hexdigest() == FIXTURE_SHA256
    assert SPEC["info"]["version"] == "2.85.0"


# --- banc : le vrai client, un transport qui enregistre ------------------------------------

class _Reponse:
    headers: dict = {}
    reason = "OK"

    def __init__(self, corps):
        self.status_code = 200
        self._corps = corps
        self.text = "" if corps is None else "{}"

    def json(self):
        return copy.deepcopy(self._corps)


def _reponse(method: str, url: str, body):
    """Une réponse au format de la référence, juste assez pour que l'outil la traite."""
    if url.endswith("/linkedin/recruiter/search/parameters"):
        return {"object": "LinkedinSearchParametersList", "data": [
            {"object": "SearchParameter", "id": f"{body['type'].lower()}-1",
             "name": body.get("keywords") or "x"}], "next_cursor": None}
    if url.endswith("/linkedin/search/parameters"):
        return {"object": "LinkedinSearchParametersList", "items": [{"id": "1001", "name": "x"}]}
    if "/users/" in url:
        return {"object": "UserProfile", "id": "AEMAAB9z8y7", "provider": "linkedin",
                "type": "user", "public_identifier": "marie-dupont",
                "specifics": {"member_id": "ACoAAB1x2y3"}}
    return {"object": "List", "items": [], "cursor": None}


@pytest.fixture(autouse=True)
def recruiter_ouvert(monkeypatch):
    """Recruiter opened, as on an organization that has the option."""
    monkeypatch.setattr("oto_mcp.access.has_option", lambda sub, option, **k: True)
    monkeypatch.setattr("oto_mcp.access.current_user_sub_or_raise", lambda: "sub-1")


@pytest.fixture
def envoye(monkeypatch):
    from oto.tools.unipile.client import UnipileClient
    from oto_mcp.tools import unipile as U

    c = UnipileClient(api_key="k", dsn=DSN, account_id=COMPTE)
    vu: list[dict] = []

    def request(method, url, **kw):
        vu.append({"method": method, "url": url, "params": kw.get("params"),
                   "json": kw.get("json")})
        return _Reponse(_reponse(method, url, kw.get("json")))

    monkeypatch.setattr(c.session, "request", request)
    monkeypatch.setattr(U, "unipile_client", lambda *a, **k: c)
    monkeypatch.setattr("oto_mcp.access.current_user_sub_or_raise", lambda: "sub-1")
    monkeypatch.setattr(U, "_rate_limit_guard", lambda sub: None)
    monkeypatch.setattr(U, "_within_limits", lambda c, quota, fn: fn())
    return vu


def _tool(name: str):
    from fastmcp import FastMCP
    from oto_mcp.tools import unipile as U

    m = FastMCP("t")
    U.register(m)
    return asyncio.run(m.get_tool(name))


def _ferme(schema):
    """Le schéma, fermé à chaque niveau qui déclare ses propriétés."""
    schema = copy.deepcopy(schema)

    def close(node):
        if isinstance(node, dict):
            if "properties" in node and "additionalProperties" not in node:
                node["additionalProperties"] = False
            for v in node.values():
                close(v)
        elif isinstance(node, list):
            for v in node:
                close(v)
    close(schema)
    return schema


def _correspond(gabarit: str, chemin: str) -> bool:
    motif = re.sub(r"\\\{[^}]+\\\}", "[^/]+", re.escape(gabarit))
    return re.fullmatch(motif, chemin) is not None


def _valide(op: str, method: str, chemin: str, query, corps):
    """Une requête (chemin SANS `/v2/{account_id}`) contre l'opération `op` de la référence."""
    spec = OPS[op]
    assert method == spec["method"], (op, method)
    assert _correspond(spec["path"], chemin), (op, chemin, spec["path"])
    declares = {p["name"]: p["schema"] for p in spec["parameters"] if p.get("in") == "query"}
    for nom, valeur in (query or {}).items():
        assert nom in declares, f"{op}: query `{nom}` hors référence ({sorted(declares)})"
        jsonschema.validate(valeur, declares[nom])
    requis = {p["name"] for p in spec["parameters"] if p.get("in") == "query" and p.get("required")}
    assert requis <= set(query or {}), (op, requis)
    if spec.get("requestBody"):
        if spec.get("requestBodyRequired"):
            assert corps is not None, op
        if corps is not None:
            jsonschema.validate(corps, _ferme(spec["requestBody"]))
    else:
        assert corps is None, (op, corps)


def _valide_envoi(op: str, envoi: dict):
    assert envoi["url"].startswith(BASE), envoi["url"]
    if op == FACETTES:
        assert (envoi["method"], envoi["url"][len(BASE):]) == ("GET", "/linkedin/search/parameters")
        return
    _valide(op, envoi["method"], envoi["url"][len(BASE):], envoi["params"], envoi["json"])


# --- chaque op des outils → sa requête ------------------------------------------------------

TROUVE = {"type": "SKILL", "source": "SEARCH"}
# La recherche de facettes classique (`GET /linkedin/search/parameters`), où la voie A prend ses ids :
# hors de l'extrait Recruiter de la référence, on n'en vérifie que la route.
FACETTES = "facettes classiques"
TITRE_OUVERT = [{"name": "Data engineer", "preferences": "OPEN_TO_WORK"}]

APPELS = [
    # (outil, arguments, opérations de la référence attendues, dans l'ordre)
    ("linkedin_unipile_recruiter", dict(op="parameters", type="JOB_TITLE", source="SEARCH",
                                        keywords="data", limit=10),
     ["getRecruiterSearchParameters"]),
    ("linkedin_unipile_recruiter", dict(op="parameters", type="SEAT", source="PIPELINE",
                                        project_id="p1", stage_id="s1"),
     ["getRecruiterSearchParameters"]),
    ("linkedin_unipile_recruiter", dict(op="parameters", type="CONTRACT", source="JOBS"),
     ["getRecruiterSearchParameters"]),
    ("linkedin_unipile_recruiter", dict(op="projects", status=["ACTIVE", "CLOSED"],
                                        sort_by="ALPHABETICAL", keywords="data", limit=20),
     ["getRecruiterHiringProjectList"]),
    ("linkedin_unipile_recruiter", dict(op="project", project_id="p1"),
     ["getRecruiterHiringProject"]),
    ("linkedin_unipile_recruiter", dict(op="pipeline", project_id="p1", filters={
        "stage_id": "s1", "spotlights": ["OPEN_TO_WORK"]}, limit=25),
     ["getRecruiterPipelineCandidates"]),
    ("linkedin_unipile_recruiter", dict(op="applicants", project_id="p1", filters={
        "spotlights": ["VERIFIED_APPLICANTS", "HIGHLIGHTED_FOR_REVIEW"]}),
     ["getRecruiterTalentPoolApplicants"]),
    ("linkedin_unipile_recruiter", dict(op="apply_starters", project_id="p1"),
     ["getRecruiterTalentPoolApplyStarters"]),
    ("linkedin_unipile_recruiter", dict(op="applicant", project_id="p1",
                                        applicant_id="AEMAAB1x2y3"),
     ["getRecruiterApplicantById"]),
    ("linkedin_unipile_recruiter", dict(op="talent_search", project_id="p1", filters={
        "channel_id": "c1", "spotlights": ["OPEN_TO_WORK", "REDISCOVERED_CANDIDATES"],
        "job_title": TITRE_OUVERT}),
     ["performRecruiterPeopleSearchFromTalentPool"]),
    ("linkedin_unipile_recruiter", dict(op="jobs", state=["OPEN", "DRAFT"],
                                        sort_by="CHRONOLOGICAL", location=["105015875"],
                                        job_poster=["seat-1"], contract=["ct-1"],
                                        workplace_type=["REMOTE", "HYBRID"], limit=10),
     ["getRecruiterJobPostingList"]),
    ("linkedin_unipile_recruiter", dict(op="job", job_id="j1"), ["getRecruiterJobPostingById"]),
    ("linkedin_unipile_recruiter", dict(op="project_job", project_id="p1"),
     ["getRecruiterJobPostingByProjectId"]),
    ("linkedin_unipile_recruiter", dict(op="job_budget", project_id="p1", job_id="j1"),
     ["getRecruiterJobPostingBudget"]),
    ("linkedin_unipile_recruiter", dict(op="job_slots"), ["getRecruiterJobSlotsCredits"]),
    # La recherche telle qu'on la fait : Open to Work + compétence + lieu + intitulé.
    # A (défaut, prouvée en production) : noms → recherche de facettes classique (hors de
    # l'extrait Recruiter de la référence : `FACETTES`), compétence `{name: <id>}`.
    ("linkedin_unipile_search", dict(api="recruiter", keywords="data", skills=["Python"],
                                     location=["Paris"], spotlights=["OPEN_TO_WORK"],
                                     recruiter_filters={"job_title": TITRE_OUVERT}),
     [FACETTES, FACETTES, "performRecruiterPeopleSearch"]),
    # B (conforme à la référence, jamais exécutée) : noms → paramètres Recruiter.
    ("linkedin_unipile_search", dict(api="recruiter", keywords="data", skills=["Python"],
                                     location=["Paris"], spotlights=["OPEN_TO_WORK"],
                                     recruiter_lookup="recruiter",
                                     recruiter_filters={"job_title": TITRE_OUVERT}),
     ["getRecruiterSearchParameters", "getRecruiterSearchParameters",
      "performRecruiterPeopleSearch"]),
    # Les arguments de la recherche d'avant, avec des ids (A) et avec des noms (A et B), et
    # des compétences déjà résolues passées telles quelles.
    ("linkedin_unipile_search", dict(api="recruiter", company=["1441"], location=["105015875"],
                                     industry={"include": ["4"], "exclude": ["6"]},
                                     skills={"include": ["5678"], "exclude": ["91"]},
                                     network_distance=[1, 2]),
     ["performRecruiterPeopleSearch"]),
    ("linkedin_unipile_search", dict(api="recruiter", recruiter_filters={"skills": [
        {"name": "Python", "id": "5678"}, {"name": "PHP", "id": "91", "priority": "DOESNT_HAVE"}]}),
     ["performRecruiterPeopleSearch"]),
    ("linkedin_unipile_search", dict(api="recruiter", company=["Acme"],
                                     industry={"include": ["Tech"]},
                                     skills={"include": ["Python"], "exclude": ["PHP"]}),
     [FACETTES] * 4 + ["performRecruiterPeopleSearch"]),
    ("linkedin_unipile_search", dict(api="recruiter", company=["Acme"],
                                     industry={"include": ["Tech"]}, recruiter_lookup="recruiter",
                                     skills={"include": ["Python"], "exclude": ["PHP"]}),
     ["getRecruiterSearchParameters"] * 4 + ["performRecruiterPeopleSearch"]),
    # L'exemple de la documentation de `recruiter_filters`.
    ("linkedin_unipile_search", dict(api="recruiter", recruiter_filters={
        "job_title": [{"name": "Data engineer", "id": "9", "priority": "MUST_HAVE",
                       "preferences": "OPEN_TO_WORK"}],
        "occupation": [{"name": "Software engineering"}], "first_name": ["Marie"],
        "seniority": ["SENIOR"], "years_of_experience": {"min": 3, "max": 10},
        "workplace_type": ["REMOTE"]}),
     ["performRecruiterPeopleSearch"]),
    ("linkedin_unipile_profile", dict(op="person", identifier="marie-dupont",
                                      variant="linkedin_recruiter"),
     ["getUserProfile"]),
    ("linkedin_unipile_profile", dict(op="person", identifier="ACoAAB1x2y3",
                                      variant="linkedin_recruiter"),
     ["getUserProfile"]),
    ("linkedin_unipile_account", dict(op="inmail_balance", service="recruiter"),
     ["getInmailCredits"]),
    ("linkedin_unipile", dict(op="inboxes"), ["getInboxesList"]),
    ("linkedin_unipile", dict(op="list", inbox="CLASSIC_INMAIL", with_names=False, limit=10),
     ["getInboxChatsList"]),
    ("linkedin_unipile_act", dict(op="update_member", api="recruiter",
                                  action="addCandidateToPipeline", identifier="cand-1",
                                  hiring_project_id="p1", stage="s1"),
     ["saveRecruiterCandidateToPipeline"]),
    ("linkedin_unipile_act", dict(op="create_project", fields={
        "name": "Data team", "visibility": "PRIVATE"}, dry_run=False),
     ["createRecruiterHiringProject"]),
    ("linkedin_unipile_act", dict(op="update_project", hiring_project_id="p1", fields={
        "name": "Data team 2"}, dry_run=False),
     ["editRecruiterHiringProject"]),
    ("linkedin_unipile_act", dict(op="request_company_email_check", company_id="1441",
                                  email="jobs@example.test", dry_run=False),
     ["verifyRecruiterCompanyMemberIdentity"]),
    ("linkedin_unipile_act", dict(op="set_company_email_code", company_id="1441",
                                  email="jobs@example.test", code="123456",
                                  challenge_id="ch-1", dry_run=False),
     ["submitRecruiterOtpCode"]),
    ("linkedin_unipile_act", dict(op="send_inmail", recipient_id="id-of-a-search-result",
                                  text="Bonjour", inbox="ib-1", dry_run=False, recruiter={
                                      "subject": "Poste", "signature": "RH",
                                      "visibility": "PRIVATE"}),
     ["startChatFromInbox"]),
    ("linkedin_unipile_act", dict(op="publish_job", hiring_project_id="p1", job_id="j1",
                                  publish_mode="FREE", dry_run=False),
     ["publishRecruiterJobPosting"]),
    ("linkedin_unipile_act", dict(op="disable_job", hiring_project_id="p1", job_id="j1",
                                  dry_run=False),
     ["closeRecruiterJobPosting"]),
    ("linkedin_unipile_act", dict(op="revoke_recruiter_session", dry_run=False),
     ["signOutRecruiterSession"]),
    ("linkedin_unipile_act", dict(op="revoke_other_recruiter_sessions", dry_run=False),
     ["signOutOtherRecruiterSessions"]),
]


def _id(cas):
    outil, args, _ = cas
    return f"{outil}:{args.get('op', args.get('api', ''))}:{'-'.join(sorted(args))[:40]}"


@pytest.mark.parametrize("outil,args,attendues", APPELS, ids=[_id(c) for c in APPELS])
def test_chaque_op_des_outils_envoie_une_requete_de_la_reference(envoye, monkeypatch, outil,
                                                                args, attendues):
    # Des ops sont fermées (`ENVOI_REEL_FERME`) tant qu'aucun vrai siège ne les a essayées :
    # ouvertes ici seulement, pour que leur requête réelle reste tenue contre la référence.
    from oto_mcp.tools import unipile_recruiter as R
    monkeypatch.setattr(R, "ENVOI_REEL_FERME", frozenset())
    _tool(outil).fn(**args)
    assert len(envoye) == len(attendues), [e["url"] for e in envoye]
    for op, envoi in zip(attendues, envoye):
        _valide_envoi(op, envoi)


def test_les_ops_d_ecriture_d_une_offre_suivent_la_reference(envoye, monkeypatch):
    """`create_job` / `update_job` : le corps est celui que l'appelant donne (`fields`) ; la
    forme minimale que la documentation décrit passe la référence."""
    offre = {"job_title": {"id": "9", "name": "Data engineer"},
             "company": {"id": "1441", "name": "Sample Co"}, "workplace_type": "REMOTE",
             "location": "105015875", "employment_status": "FULL_TIME",
             "seniority_level": "MID_SENIOR_LEVEL", "description": "x" * 200,
             "industry": ["4"], "job_function": ["ENG"],
             "apply_method": {"method": "linkedin", "notification_email": "jobs@example.test",
                              "resume_required": True}}
    from oto_mcp.tools import unipile_recruiter as R
    monkeypatch.setattr(R, "ENVOI_REEL_FERME", frozenset())
    act = _tool("linkedin_unipile_act").fn
    act(op="create_job", hiring_project_id="p1", fields=offre, dry_run=False)
    act(op="create_job", fields={**offre, "project_name": "Data team"}, dry_run=False)
    act(op="update_job", hiring_project_id="p1", job_id="j1", fields={"description": "y" * 200},
        dry_run=False)
    for op, envoi in zip(["createRecruiterJobPostingDraftInExistingProject",
                          "createRecruiterJobPostingDraftInNewProject",
                          "editRecruiterJobPosting"], envoye):
        _valide_envoi(op, envoi)
    assert len(envoye) == 3


@pytest.mark.parametrize("args,op", [
    (dict(op="send_inmail", recipient_id="id-of-a-search-result", text="Bonjour", inbox="ib-1",
          recruiter={"subject": "Poste", "signature": "RH", "send_as": "INMAIL",
                     "intent": "HIRE_FOR_OWN_COMPANY"}), "startChatFromInbox"),
    (dict(op="publish_job", hiring_project_id="p1", job_id="j1", publish_mode="PROMOTED",
          budget={"amount": 10, "currency": "EUR", "scope": "DAILY"}), "publishRecruiterJobPosting"),
    (dict(op="disable_job", hiring_project_id="p1", job_id="j1"), "closeRecruiterJobPosting"),
    (dict(op="update_job", hiring_project_id="p1", job_id="j1", fields={"description": "y" * 200}),
     "editRecruiterJobPosting"),
    (dict(op="request_company_email_check", company_id="c1", email="rh@example.test"),
     "verifyRecruiterCompanyMemberIdentity"),
    (dict(op="revoke_recruiter_session"), "signOutRecruiterSession"),
])
def test_l_apercu_montre_une_requete_de_la_reference(envoye, args, op):
    out = _tool("linkedin_unipile_act").fn(**args)
    assert out["dry_run"] is True and envoye == []
    (vu,) = out["would_send"]
    _valide(op, vu["method"], vu["path"], vu.get("query"), vu.get("body"))


@pytest.mark.parametrize("args", [a for _, a, _ in APPELS
                                  if a.get("op") in ("send_inmail", "publish_job", "disable_job",
                                                     "request_company_email_check",
                                                     "set_company_email_code")])
def test_l_envoi_reel_ferme_ne_touche_pas_le_transport(envoye, args):
    from oto_mcp.mcp_errors import McpError
    with pytest.raises(McpError, match="not open for real yet"):
        _tool("linkedin_unipile_act").fn(**args)
    assert envoye == []


# --- les ids d'un élément survivent à `fields` -------------------------------------------

def test_fields_garde_les_ids_sous_profile(monkeypatch):
    """Un élément du pipeline est `{object, profile}`, un candidat porte ses ids sous
    `profile` (référence v2) : `fields` ne les perd pas."""
    from oto_mcp.tools import unipile_recruiter as R

    page = {"object": "List", "cursor": "c2", "items": [
        {"object": "PipelineCandidate", "profile": {
            "candidate_id": "cand-1", "id": "u-1", "member_id": "m-1",
            "public_identifier": "marie-dupont", "first_name": "Marie", "headline": "Data"}}]}
    out = R.projeter(page, ["profile.first_name"])
    assert out["cursor"] == "c2"
    assert out["items"] == [{"profile": {"candidate_id": "cand-1", "id": "u-1",
                                         "member_id": "m-1", "public_identifier": "marie-dupont",
                                         "first_name": "Marie"}}]
    with pytest.raises(R.Refus, match="absent"):
        R.projeter(page, ["headline"])


# --- la documentation, comparée mécaniquement à la référence ----------------------------------

def _texte(nom: str) -> str:
    """Ce que le modèle lit d'un outil : sa description et celle de chaque paramètre (fastmcp
    déplace la section `Args:` dans les paramètres), en une ligne."""
    outil = _tool(nom)
    morceaux = [outil.description or ""] + [
        str(p.get("description") or "") for p in outil.parameters["properties"].values()]
    return " ".join(" ".join(morceaux).split())


def _enum_corps(op: str, champ: str) -> set:
    node = OPS[op]["requestBody"]["properties"][champ]
    while "items" in node:
        node = node["items"]
    return set(node["enum"])


def _section(doc: str, op: str) -> str:
    debut = doc.index(f'- **"{op}"**')
    fin = doc.find("\n        - **", debut + 1)
    return doc[debut:fin if fin > 0 else len(doc)]


def _jetons_apres(texte: str, mot: str) -> set:
    i = texte.index(mot)
    queue = texte[i + len(mot):]
    queue = re.split(r"\)|;|\n\s*- \*\*", queue)[0]
    return set(re.findall(r"\b[A-Z][A-Z_]{3,}\b", queue))


@pytest.mark.parametrize("section,op", [
    ("pipeline", "getRecruiterPipelineCandidates"),
    ("applicants", "getRecruiterTalentPoolApplicants"),
    ("talent_search", "performRecruiterPeopleSearchFromTalentPool"),
])
def test_les_spotlights_documentes_sont_ceux_de_leur_operation(section, op):
    doc = _tool("linkedin_unipile_recruiter").description
    cites = _jetons_apres(_section(doc, section), "spotlights")
    assert cites, section
    assert cites <= _enum_corps(op, "spotlights"), cites - _enum_corps(op, "spotlights")


def test_les_spotlights_de_la_recherche_sont_ceux_de_la_reference():
    doc = _texte("linkedin_unipile_search")
    cites = _jetons_apres(doc[doc.index("Recruiter spotlights"):], "spotlights")
    assert cites == _enum_corps("performRecruiterPeopleSearch", "spotlights")


def test_la_forme_d_un_intitule_documentee_est_celle_de_la_reference():
    """`job_title` / `occupation` : la référence exige `name` ; la documentation le dit."""
    doc = _texte("linkedin_unipile_search")
    forme = re.search(r"`job_title` / `occupation` \(`\[\{([^}]*)\}\]`", doc)
    assert forme, "la forme documentée n'est plus trouvée"
    cles = [c.strip() for c in forme.group(1).split(",")]
    obligatoires = {c for c in cles if not c.endswith("?")}
    for champ in ("job_title", "occupation"):
        items = OPS["performRecruiterPeopleSearch"]["requestBody"]["properties"][champ]["items"]
        assert set(items["required"]) <= obligatoires, champ
        assert {c.rstrip("?") for c in cles} <= set(items["properties"]), champ


def _accepte_une_liste(schema: dict) -> bool:
    variantes = schema.get("anyOf") or [schema]
    return any(v.get("type") == "array" for v in variantes)


def _items_enum(schema: dict):
    for v in schema.get("anyOf") or [schema]:
        if v.get("type") == "array":
            return set((v.get("items") or {}).get("enum") or ())
    return set()


@pytest.mark.parametrize("outil,op_ref,params", [
    ("linkedin_unipile_recruiter", "getRecruiterJobPostingList",
     ("state", "location", "job_poster", "contract", "workplace_type")),
    ("linkedin_unipile_recruiter", "getRecruiterHiringProjectList", ("status",)),
])
def test_une_liste_de_la_reference_est_une_liste_de_l_outil(outil, op_ref, params):
    props = _tool(outil).parameters["properties"]
    ref = {p["name"]: p["schema"] for p in OPS[op_ref]["parameters"]}
    for nom in params:
        assert ref[nom]["type"] == "array", nom
        assert _accepte_une_liste(props[nom]), f"{nom} : la référence prend une liste"
        attendu = set(ref[nom]["items"].get("enum") or ())
        if attendu:
            assert _items_enum(props[nom]) == attendu, nom


def test_les_tris_documentes_sont_ceux_de_la_reference():
    doc = " ".join(_tool("linkedin_unipile_recruiter").description.split())
    jobs = doc[doc.index('- **"jobs"**'):]
    cites = _jetons_apres(jobs, "`sort_by`")
    ref = next(p["schema"]["enum"] for p in OPS["getRecruiterJobPostingList"]["parameters"]
               if p["name"] == "sort_by")
    assert cites == set(ref)


# --- garde d'exhaustivité : aucune op ne passe à côté de la validation ------------------------

def test_chaque_op_recruiter_est_validee_ci_dessus():
    from oto_mcp.tools import unipile_recruiter as R

    lues = {a["op"] for o, a, _ in APPELS if o == "linkedin_unipile_recruiter"}
    actes = {a["op"] for o, a, _ in APPELS if o == "linkedin_unipile_act"}
    actes |= {"create_job", "update_job"}  # test_les_ops_d_ecriture_d_une_offre_…
    assert set(R.LECTURES) - {"cv"} <= lues, set(R.LECTURES) - {"cv"} - lues  # cv : aucun appel
    assert set(R.ACTES) <= actes, set(R.ACTES) - actes


# --- la vue Recruiter d'un profil, quel que soit le format de ses ids --------------------------

@pytest.mark.parametrize("member_id", ["123456789", "ACoAAB1x2y3", None])
@pytest.mark.parametrize("demande", ["marie-dupont", "ACoAAB1x2y3"])
def test_la_vue_recruiter_d_un_profil_passe_la_garde(envoye, monkeypatch, demande, member_id):
    """La référence ne documente ni le format de `id` ni celui de `specifics.member_id` : une
    réponse qui nomme le membre autrement que la demande (par id) n'est pas rejetée."""
    reponse = {"object": "UserProfile", "id": "AEMAAB9z8y7", "provider": "linkedin",
               "type": "user", "public_identifier": "marie-dupont",
               "specifics": {} if member_id is None else {"member_id": member_id}}
    monkeypatch.setitem(globals(), "_reponse", lambda m, u, b: reponse)
    out = _tool("linkedin_unipile_profile").fn(op="person", identifier=demande,
                                               variant="linkedin_recruiter")
    assert out["public_identifier"] == "marie-dupont"
    _valide_envoi("getUserProfile", envoye[0])


# --- un refus d'Unipile, par le vrai client, jusqu'au message de l'agent ---------------------

def test_un_400_d_unipile_dit_sa_cause_sans_le_reste_de_son_corps(monkeypatch):
    from oto.tools.unipile.client import UnipileClient
    from oto_mcp.error_taxonomy import classify
    from oto_mcp.tools import unipile as U

    class _Refus(_Reponse):
        def __init__(self):
            super().__init__({"status": 400, "type": "errors/invalid_parameters",
                              "title": "Invalid parameters", "detail": "Invalid body",
                              "errors": [{"path": "job_title.0.name", "message": "Required"}]})
            self.status_code = 400
            self.reason = "Bad Request"

    c = UnipileClient(api_key="k", dsn=DSN, account_id=COMPTE)
    monkeypatch.setattr(c.session, "request", lambda *a, **k: _Refus())
    monkeypatch.setattr(U, "unipile_client", lambda *a, **k: c)
    monkeypatch.setattr("oto_mcp.access.current_user_sub_or_raise", lambda: "sub-1")
    monkeypatch.setattr(U, "_rate_limit_guard", lambda sub: None)
    with pytest.raises(Exception) as e:
        _tool("linkedin_unipile_search").fn(api="recruiter", recruiter_filters={
            "job_title": [{"name": "Data engineer"}]})
    info = classify(e.value)
    assert info.code == "upstream_4xx"
    assert "Invalid body" in info.message and "errors/invalid_parameters" in info.message
    assert "job_title.0.name" not in info.message


def test_a_par_defaut_la_competence_part_comme_prouve_en_production(envoye):
    """A — prouvée en production (21/07/2026), DIVERGENTE de la référence sur le sens : l'id de
    facette classique sous `name`, que la référence décrit comme le libellé. Le schéma (une
    chaîne) l'accepte ; la validation stricte du reste du corps est gardée ci-dessus."""
    _tool("linkedin_unipile_search").fn(api="recruiter", skills=["Python"], location=["Paris"],
                                        spotlights=["OPEN_TO_WORK"])
    assert envoye[-1]["json"]["skills"] == [{"name": "1001"}]
    assert envoye[-1]["json"]["location"] == [{"id": "1001"}]


def test_b_la_competence_part_par_son_libelle(envoye):
    """B — référence : `skills[].name` = « The skill name » (requis), `id` = l'id des paramètres."""
    _tool("linkedin_unipile_search").fn(api="recruiter", skills=["Python"], location=["Paris"],
                                        spotlights=["OPEN_TO_WORK"], recruiter_lookup="recruiter")
    assert envoye[-1]["json"]["skills"] == [{"name": "Python", "id": "skill-1"}]


def test_un_nom_ambigu_est_dit_a_l_agent(envoye, monkeypatch):
    def reponse(method, url, body):
        if url.endswith("/linkedin/recruiter/search/parameters"):
            return {"object": "LinkedinSearchParametersList", "data": [
                {"object": "SearchParameter", "id": "7", "name": "Paris, Texas"},
                {"object": "SearchParameter", "id": "8", "name": "Paris Area"}]}
        return {"object": "List", "items": [], "cursor": None}
    monkeypatch.setitem(globals(), "_reponse", reponse)
    out = _tool("linkedin_unipile_search").fn(api="recruiter", location=["Paris"],
                                              recruiter_lookup="recruiter")
    assert any("'Paris Area' (id 8)" in w for w in out["warnings"]), out


def test_recruiter_lookup_hors_recruiter_est_refuse(envoye):
    from oto_mcp.mcp_errors import McpError
    with pytest.raises(McpError, match="recruiter_lookup"):
        _tool("linkedin_unipile_search").fn(api="classic", keywords="x", recruiter_lookup="recruiter")
    assert envoye == []
