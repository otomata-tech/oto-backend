"""LinkedIn Recruiter sur Unipile : le lecteur `linkedin_unipile_recruiter`, les ops Recruiter
de `linkedin_unipile_act` et les ajouts aux outils existants (recherche Open to Work, vue
Recruiter d'un profil, solde InMail par produit, boîtes de messagerie).

Aucun compte Recruiter n'est disponible pour un essai réel : la forme de chaque requête est
tenue côté oto-core par ses tests de contrat contre la référence v2 d'Unipile. Ce fichier
tient la SURFACE — quelle op appelle quelle méthode du client, avec quoi —, les refus avant
tout appel, et l'aperçu (`dry_run`) de chaque acte. L'envoi d'un
InMail et les gestes sur une offre en ligne sont fermés (`ENVOI_REEL_FERME`) : la fixture
`envoi_reel_ouvert` les ouvre, pour tenir le chemin réel prêt sans le servir.
"""
import asyncio
from unittest.mock import MagicMock

import pytest

from oto_mcp.mcp_errors import McpError
from oto_mcp.tools import unipile_recruiter as R


def _tool(name: str):
    from fastmcp import FastMCP
    from oto_mcp.tools import unipile as U

    m = FastMCP("t")
    U.register(m)
    return asyncio.run(m.get_tool(name)).fn


@pytest.fixture(autouse=True)
def recruiter_ouvert(monkeypatch):
    """Recruiter opened, as on an organization that has the option."""
    monkeypatch.setattr("oto_mcp.access.has_option", lambda sub, option, **k: True)
    monkeypatch.setattr("oto_mcp.access.current_user_sub_or_raise", lambda: "sub-1")


@pytest.fixture
def client(monkeypatch):
    from oto_mcp.tools import unipile as U

    inst = MagicMock()
    inst.appels = 0

    def fabrique(*a, **k):
        inst.appels += 1
        return inst

    monkeypatch.setattr(U, "unipile_client", fabrique)
    monkeypatch.setattr("oto_mcp.access.current_user_sub_or_raise", lambda: "sub-1")
    monkeypatch.setattr(U, "_rate_limit_guard", lambda sub: None)
    return inst


@pytest.fixture
def envoi_reel_ouvert(monkeypatch):
    """Ce que fera l'ouverture après l'essai réel : vider l'ensemble, rien d'autre."""
    monkeypatch.setattr(R, "ENVOI_REEL_FERME", frozenset())


# --- lecteur -------------------------------------------------------------------

LECTURES = [
    ("parameters", {"type": "JOB_TITLE", "source": "SEARCH", "keywords": "data"},
     "recruiter_search_parameters", ("JOB_TITLE", "SEARCH")),
    ("projects", {"status": ["ACTIVE"], "sort_by": "ALPHABETICAL"}, "list_hiring_projects", ()),
    ("project", {"project_id": "p1"}, "get_hiring_project", ("p1",)),
    ("pipeline", {"project_id": "p1", "filters": {"spotlights": ["OPEN_TO_WORK"]}},
     "list_pipeline_candidates", ("p1", {"spotlights": ["OPEN_TO_WORK"]})),
    ("pipeline", {"project_id": "p1"}, "list_pipeline_candidates", ("p1", {})),
    ("applicants", {"project_id": "p1"}, "list_talent_pool_applicants", ("p1", {})),
    ("apply_starters", {"project_id": "p1"}, "list_talent_pool_apply_starters", ("p1", {})),
    ("applicant", {"project_id": "p1", "applicant_id": "a1"}, "get_talent_pool_applicant",
     ("p1", "a1")),
    ("talent_search", {"project_id": "p1", "filters": {"channel_id": "c1"}},
     "search_talent_pool", ("p1", {"channel_id": "c1"})),
    ("jobs", {"state": ["OPEN"]}, "list_recruiter_job_postings", ()),
    ("job", {"job_id": "j1"}, "get_recruiter_job_posting", ("j1",)),
    ("project_job", {"project_id": "p1"}, "get_project_job_posting", ("p1",)),
    ("job_budget", {"project_id": "p1", "job_id": "j1"}, "get_recruiter_job_posting_budget",
     ("p1", "j1")),
    ("job_slots", {}, "recruiter_job_slots_credits", ()),
]


@pytest.mark.parametrize("op,kwargs,method,args", LECTURES)
def test_chaque_lecture_appelle_sa_methode(client, op, kwargs, method, args):
    getattr(client, method).return_value = {"items": [], "cursor": None}
    _tool("linkedin_unipile_recruiter")(op=op, **kwargs)
    appel = getattr(client, method).call_args
    assert appel is not None, method
    assert appel.args[:len(args)] == args


def test_toutes_les_lectures_sont_couvertes():
    assert {op for op, *_ in LECTURES} | {"cv"} == set(R.LECTURES)


def test_le_cv_rend_une_source_de_fichier_sans_rien_telecharger(client):
    client.talent_pool_resume_url.return_value = "https://dsn.example/v2/acc/linkedin/x/resume"
    out = _tool("linkedin_unipile_recruiter")(op="cv", project_id="p1", applicant_id="AEM1")
    assert out["source"] == {"kind": "unipile", "channel": "linkedin",
                             "url": "https://dsn.example/v2/acc/linkedin/x/resume"}
    client.talent_pool_resume_url.assert_called_once_with("p1", "AEM1")


@pytest.mark.parametrize("op,kwargs,manque", [
    ("project", {}, "project_id"),
    ("parameters", {"type": "SKILL"}, "source"),
    ("applicant", {"project_id": "p1"}, "applicant_id"),
    ("talent_search", {"project_id": "p1", "filters": {}}, "channel_id"),
    ("job", {}, "job_id"),
])
def test_un_argument_manquant_est_refuse_avant_le_client(client, op, kwargs, manque):
    with pytest.raises(McpError, match=manque):
        _tool("linkedin_unipile_recruiter")(op=op, **kwargs)
    assert client.appels == 0


def test_un_argument_qu_une_op_ne_prend_pas_est_refuse(client):
    with pytest.raises(McpError, match="does not take job_id"):
        _tool("linkedin_unipile_recruiter")(op="project", project_id="p1", job_id="j1")
    assert client.appels == 0


def test_fields_projette_une_liste_en_gardant_les_ids(client):
    client.list_pipeline_candidates.return_value = {"items": [
        {"id": "1", "candidate_id": "c1", "member_id": "m1", "headline": "h", "name": "N"}],
        "cursor": None}
    out = _tool("linkedin_unipile_recruiter")(op="pipeline", project_id="p1",
                                              fields=["name"])
    assert out["items"] == [{"id": "1", "candidate_id": "c1", "member_id": "m1", "name": "N"}]


def _429(retry_after=120):
    from oto.tools.unipile.client import UnipileRateLimited
    return UnipileRateLimited("Unipile 429", retry_after=retry_after)


@pytest.fixture
def pause(request, monkeypatch):
    """La vraie garde de cadence (la fixture `client` la neutralise), sans pause en cours."""
    from oto_mcp.tools import unipile as U
    vraie = U._rate_limit_guard
    client = request.getfixturevalue("client")
    monkeypatch.setattr(U, "_rate_limit_guard", vraie)
    monkeypatch.setattr(U, "_RATE_LIMIT_UNTIL", {})
    return client


@pytest.mark.parametrize("op,kwargs,method,args", LECTURES)
def test_un_429_met_les_lectures_recruiter_en_pause(pause, op, kwargs, method, args):
    lit = _tool("linkedin_unipile_recruiter")
    getattr(pause, method).side_effect = _429()
    for _ in range(2):
        with pytest.raises(McpError) as e:
            lit(op=op, **kwargs)
        assert e.value.error.data["code"] == "unipile_rate_limited"
    assert getattr(pause, method).call_count == 1, "la seconde lecture n'est pas partie"


def test_une_lecture_recruiter_respecte_la_pause_d_une_autre_lecture(pause):
    pause.search.side_effect = _429()
    with pytest.raises(McpError):
        _tool("linkedin_unipile_search")(keywords="data")
    with pytest.raises(McpError) as e:
        _tool("linkedin_unipile_recruiter")(op="projects")
    assert e.value.error.data["code"] == "unipile_rate_limited"
    assert not pause.list_hiring_projects.called


def test_le_cv_n_appelle_rien_donc_ignore_la_pause(pause):
    from oto_mcp.tools import unipile as U
    U._note_rate_limited("sub-1", _429())
    pause.talent_pool_resume_url.return_value = "https://dsn.example/v2/acc/resume"
    out = _tool("linkedin_unipile_recruiter")(op="cv", project_id="p1", applicant_id="AEM1")
    assert out["source"]["url"] == "https://dsn.example/v2/acc/resume"


# --- acteur --------------------------------------------------------------------

#: Tous les actes Recruiter : aperçu par défaut.
CONFIRMES = [
    ("create_project", {"fields": {"name": "Data", "visibility": "PRIVATE"}},
     "create_hiring_project", ({"name": "Data", "visibility": "PRIVATE"},)),
    ("update_project", {"hiring_project_id": "p1", "fields": {"name": "X"}},
     "edit_hiring_project", ("p1", {"name": "X"})),
    ("create_job", {"hiring_project_id": "p1", "fields": {"job_title": {"id": "9"}}},
     "create_recruiter_job_posting", ("p1", {"job_title": {"id": "9"}})),
    ("create_job", {"fields": {"project_name": "New"}},
     "create_recruiter_job_posting_in_new_project", ({"project_name": "New"},)),
    ("send_inmail", {"recipient_id": "ACoA1", "text": "Bonjour", "inbox": "ib1",
                     "recruiter": {"subject": "Poste", "signature": "RH"}},
     "send_recruiter_inmail", ("ACoA1", "Bonjour", "ib1", {"subject": "Poste",
                                                          "signature": "RH"})),
    ("publish_job", {"hiring_project_id": "p1", "job_id": "j1", "publish_mode": "FREE"},
     "publish_recruiter_job_posting", ("p1", "j1", "FREE")),
    ("disable_job", {"hiring_project_id": "p1", "job_id": "j1"},
     "close_recruiter_job_posting", ("p1", "j1")),
    ("update_job", {"hiring_project_id": "p1", "job_id": "j1", "fields": {"a": 1}},
     "edit_recruiter_job_posting", ("p1", "j1", {"a": 1})),
    ("request_company_email_check", {"company_id": "c1", "email": "rh@example.test"},
     "verify_recruiter_company_email", ("c1", "rh@example.test")),
    ("set_company_email_code", {"company_id": "c1", "email": "rh@example.test",
                                 "code": "123456", "challenge_id": "ch1"},
     "submit_recruiter_company_otp", ("c1", "rh@example.test", "123456", "ch1")),
    ("revoke_recruiter_session", {}, "sign_out_recruiter_session", ()),
    ("revoke_other_recruiter_sessions", {}, "sign_out_other_recruiter_sessions", ()),
]


@pytest.mark.parametrize("op,kwargs,method,args", CONFIRMES)
def test_chaque_acte_appelle_sa_methode(client, envoi_reel_ouvert, op, kwargs, method, args,
                                        monkeypatch):
    from oto_mcp.tools import unipile as U
    monkeypatch.setattr(U, "_within_limits", lambda c, quota, fn: fn())
    confirme = {"dry_run": False} if op in R.A_CONFIRMER else {}
    _tool("linkedin_unipile_act")(op=op, **confirme, **kwargs)
    appel = getattr(client, method).call_args
    assert appel is not None, method
    assert appel.args[:len(args)] == args


def test_tous_les_actes_sont_couverts():
    assert {op for op, *_ in CONFIRMES} == set(R.ACTES)
    assert {op for op, *_ in CONFIRMES} == R.A_CONFIRMER


class _Transport:
    """Un client dont chaque méthode construit une requête par `_request` — le transport
    réel, ici une alarme : l'aperçu doit le remplacer sur sa copie, jamais l'appeler."""

    def __init__(self):
        self.envoye = []

    def account_id(self):
        return "acc-1"

    def _acct(self, sub):
        return "/acc-1" + sub

    def _request(self, *a, **k):
        self.envoye.append(a)
        return {}

    def __getattr__(self, nom):
        if nom.startswith("_") or nom == "envoye":
            raise AttributeError(nom)
        return lambda *a, **k: self._request("POST", self._acct(f"/{nom}"), json={"a": a})


@pytest.mark.parametrize("op,kwargs,method,args", CONFIRMES)
def test_par_defaut_rien_ne_part(monkeypatch, op, kwargs, method, args):
    from oto_mcp.tools import unipile as U
    reel = _Transport()
    monkeypatch.setattr(U, "unipile_client", lambda *a, **k: reel)
    out = _tool("linkedin_unipile_act")(op=op, **kwargs)
    assert out["dry_run"] is True and out["op"] == op
    assert out["would_send"] == [{"method": "POST", "path": f"/{method}",
                                  "body": {"a": args}}]
    assert reel.envoye == [], "le transport réel n'a rien vu partir"


@pytest.mark.parametrize("op,kwargs,manque", [
    ("send_inmail", {"recipient_id": "ACoA1", "text": "t", "recruiter": {}}, "inbox"),
    ("send_inmail", {"recipient_id": "ACoA1", "text": "t", "inbox": "ib1"}, "recruiter"),
    ("publish_job", {"hiring_project_id": "p1", "job_id": "j1"}, "publish_mode"),
    ("update_job", {"hiring_project_id": "p1", "fields": {"a": 1}}, "job_id"),
])
def test_un_acte_incomplet_est_refuse_avant_le_client(client, op, kwargs, manque):
    with pytest.raises(McpError, match=manque):
        _tool("linkedin_unipile_act")(op=op, **kwargs)
    assert client.appels == 0


def test_dry_run_sur_un_acte_sans_apercu_est_refuse(client):
    """Un `dry_run=True` sur un envoi ordinaire ne doit jamais envoyer en croyant simuler."""
    with pytest.raises(McpError, match="dry_run"):
        _tool("linkedin_unipile_act")(op="send", recipient_id="ACoA1", text="t", dry_run=True)
    with pytest.raises(McpError, match="dry_run"):
        _tool("linkedin_unipile_act")(op="invite", identifier="ACoA1", dry_run=False)
    assert client.appels == 0
    assert not client.send_message.called


OPS_FERMEES = ["send_inmail", "create_project", "update_project", "create_job", "update_job",
               "publish_job", "disable_job", "request_company_email_check",
               "set_company_email_code", "revoke_recruiter_session",
               "revoke_other_recruiter_sessions"]
FERMES = [c for c in CONFIRMES if c[0] in OPS_FERMEES]


def test_les_ops_fermees():
    """En ouvrir une est un acte : après un essai sur un vrai siège."""
    assert R.ENVOI_REEL_FERME == set(OPS_FERMEES) == R.A_CONFIRMER == set(R.ACTES)


@pytest.mark.parametrize("op,kwargs,method,args", FERMES)
def test_l_envoi_reel_ferme_est_refuse_avant_tout_appel(client, monkeypatch, op, kwargs, method,
                                                        args):
    from oto_mcp.tools import unipile as U
    monkeypatch.setattr(U, "_within_limits", lambda *a: pytest.fail("compté"))
    with pytest.raises(McpError) as e:
        _tool("linkedin_unipile_act")(op=op, dry_run=False, **kwargs)
    message = e.value.error.message
    assert "not open for real yet" in message and "preview works" in message
    assert client.appels == 0 and not getattr(client, method).called


@pytest.mark.parametrize("op", OPS_FERMEES)
def test_le_refus_ne_depend_pas_des_arguments(client, op):
    """Sinon l'agent complète son appel pour se voir refuser ensuite."""
    with pytest.raises(McpError, match="not open for real yet"):
        _tool("linkedin_unipile_act")(op=op, dry_run=False)
    assert client.appels == 0


@pytest.mark.parametrize("dry_run", [None, True])
@pytest.mark.parametrize("op,kwargs,method,args", CONFIRMES)
def test_l_apercu_dit_si_l_envoi_reel_est_ouvert(monkeypatch, op, kwargs, method, args, dry_run):
    from oto_mcp.tools import unipile as U
    reel = _Transport()
    monkeypatch.setattr(U, "unipile_client", lambda *a, **k: reel)
    out = _tool("linkedin_unipile_act")(op=op, dry_run=dry_run, **kwargs)
    assert out["would_send"] and reel.envoye == []
    assert ("dry_run=False" in out["next_step"]) is (op not in R.ENVOI_REEL_FERME)
    assert ("not open yet" in out["next_step"]) is (op in R.ENVOI_REEL_FERME)


def test_l_inmail_compte_dans_la_limite_de_messages(client, envoi_reel_ouvert, monkeypatch):
    from oto_mcp.tools import unipile as U
    vu = []
    monkeypatch.setattr(U, "_within_limits", lambda c, quota, fn: (vu.append(quota), fn())[1])
    _tool("linkedin_unipile_act")(op="send_inmail", recipient_id="ACoA1", text="t",
                                  inbox="ib1", recruiter={"subject": "s", "signature": "g"},
                                  dry_run=False)
    assert vu == ["message"] and client.send_recruiter_inmail.called


def test_une_limite_atteinte_refuse_l_inmail_avant_l_envoi(client, envoi_reel_ouvert,
                                                           monkeypatch):
    from oto_mcp.tools import unipile as U

    def plein(c, quota, fn):
        raise U.McpError(U.ErrorData(code=U.INVALID_PARAMS, message="linkedin_sending_limit_reached"))
    monkeypatch.setattr(U, "_within_limits", plein)
    with pytest.raises(McpError, match="limit"):
        _tool("linkedin_unipile_act")(op="send_inmail", recipient_id="ACoA1", text="t",
                                      inbox="ib1", recruiter={"subject": "s", "signature": "g"},
                                      dry_run=False)
    assert not client.send_recruiter_inmail.called


def test_l_apercu_de_l_inmail_ne_consomme_pas_la_limite(client, monkeypatch):
    from oto_mcp.tools import unipile as U
    monkeypatch.setattr(U, "_within_limits", lambda *a: pytest.fail("compté"))
    out = _tool("linkedin_unipile_act")(op="send_inmail", recipient_id="ACoA1", text="t",
                                        inbox="ib1", recruiter={"subject": "s",
                                                                "signature": "g"})
    assert out["dry_run"] is True


def test_fields_hors_liste_est_refuse(client):
    with pytest.raises(McpError, match="fields"):
        _tool("linkedin_unipile_recruiter")(op="project", project_id="p1", fields=["name"])


def test_un_acte_refuse_ce_qu_il_ne_prend_pas(client):
    with pytest.raises(McpError, match="does not take"):
        _tool("linkedin_unipile_act")(op="create_project", fields={"name": "x"},
                                      job_id="j1")


def test_l_apercu_est_la_requete_que_le_client_construit():
    """L'aperçu passe par les méthodes du client : ses contrôles jouent, et ce qui
    s'affiche est exactement ce qui partirait — sans le compte dans le chemin."""
    class Faux:
        def account_id(self):
            return "acc 1"

        def _acct(self, sub):
            return "/acc%201" + sub

        def _request(self, *a, **k):
            raise AssertionError("rien ne doit partir")

        def send_recruiter_inmail(self, rid, text, inbox, opts):
            return self._request("POST", self._acct(f"/inboxes/{inbox}/chats/send"),
                                 json={"users_ids": rid, "text": text,
                                       "specifics": {"linkedin": {"recruiter": opts}}})

    out = R.agir(Faux, "send_inmail", {"recipient_id": "ACoA1", "text": "t", "inbox": "ib",
                                       "recruiter": {"subject": "s", "signature": "g"}},
                 dry_run=True)
    assert out["would_send"] == [{
        "method": "POST", "path": "/inboxes/ib/chats/send",
        "body": {"users_ids": "ACoA1", "text": "t",
                 "specifics": {"linkedin": {"recruiter": {"subject": "s",
                                                          "signature": "g"}}}}}]


# --- ajouts aux outils existants ---------------------------------------------

def test_open_to_work_passe_par_recruiter_filters(client):
    client.search.return_value = {"items": [{"id": "1", "is_open_to_work": True}],
                                  "cursor": None}
    out = _tool("linkedin_unipile_search")(api="recruiter", keywords="data",
                                           spotlights=["OPEN_TO_WORK"],
                                           recruiter_filters={"seniority": ["SENIOR"]})
    kw = client.search.call_args.kwargs
    assert kw["recruiter_filters"] == {"seniority": ["SENIOR"], "spotlights": ["OPEN_TO_WORK"]}
    assert out["items"][0]["is_open_to_work"] is True


def test_une_recherche_sans_filtre_recruiter_n_envoie_pas_la_cle(client):
    client.search.return_value = {"items": [], "cursor": None}
    _tool("linkedin_unipile_search")(keywords="data")
    assert "recruiter_filters" not in client.search.call_args.kwargs


def test_spotlights_donne_deux_fois_est_refuse(client):
    with pytest.raises(McpError, match="twice"):
        _tool("linkedin_unipile_search")(api="recruiter", spotlights=["OPEN_TO_WORK"],
                                         recruiter_filters={"spotlights": ["ACTIVE_TALENT"]})


def test_la_vue_recruiter_d_un_profil(client, monkeypatch):
    from oto_mcp.tools import unipile as U
    monkeypatch.setattr(U, "_within_limits", lambda c, quota, fn: fn())
    client.get_profile.return_value = {"public_identifier": "marie-dupont"}
    _tool("linkedin_unipile_profile")(op="person", identifier="marie-dupont",
                                      variant="linkedin_recruiter")
    assert client.get_profile.call_args.kwargs["variant"] == "linkedin_recruiter"


def test_variant_hors_person_est_refuse(client):
    with pytest.raises(McpError, match="variant"):
        _tool("linkedin_unipile_profile")(op="company", identifier="x",
                                          variant="linkedin_recruiter")


def test_solde_inmail_du_siege_recruiter(client):
    _tool("linkedin_unipile_account")(op="inmail_balance", service="recruiter")
    client.inmail_balance.assert_called_once_with(service="recruiter")


def test_les_boites_et_la_liste_d_une_boite(client):
    _tool("linkedin_unipile")(op="inboxes")
    client.list_inboxes.assert_called_once_with()
    client.list_chats.return_value = {"items": [], "cursor": None}
    _tool("linkedin_unipile")(op="list", inbox="CLASSIC_INMAIL", with_names=False)
    assert client.list_chats.call_args.kwargs["inbox"] == "CLASSIC_INMAIL"


@pytest.mark.exige_pin_oto_core
def test_l_apercu_d_un_inmail_avec_le_vrai_client(monkeypatch):
    """Avec le client d'oto-core : ses contrôles jouent (sujet et signature exigés), et
    l'aperçu montre le corps v2 — `users_ids` en chaîne pour un 1-à-1."""
    from oto.tools.unipile.client import UnipileClient

    c = UnipileClient(api_key="k", dsn="dsn.example", account_id="acc-1")
    monkeypatch.setattr(c.session, "request", lambda *a, **k: pytest.fail("parti"))
    out = R.agir(lambda: c, "send_inmail", {
        "recipient_id": "ACoA1", "text": "Bonjour", "inbox": "ib1",
        "recruiter": {"subject": "Poste", "signature": "RH", "visibility": "PRIVATE"}},
        dry_run=True)
    assert out["would_send"] == [{"method": "POST", "path": "/inboxes/ib1/chats/send", "body": {
        "users_ids": "ACoA1", "text": "Bonjour", "specifics": {"linkedin": {"recruiter": {
            "subject": "Poste", "signature": "RH", "visibility": "PRIVATE"}}}}}]
    from oto.tools.unipile.client import UnipileError
    with pytest.raises(UnipileError, match="signature"):
        R.agir(lambda: c, "send_inmail", {"recipient_id": "ACoA1", "text": "t",
                                          "inbox": "ib1", "recruiter": {"subject": "s"}},
               dry_run=True)


@pytest.mark.exige_pin_oto_core
def test_chaque_methode_appelee_existe_dans_le_client_epingle():
    """`test_tools_client_methods_exist` lit les appels `_client().x()` ; ceux de ce module
    passent par `c.x(` dans des lambdas, qu'il ne voit pas : la garde est ici."""
    import inspect
    import re
    from oto.tools.unipile.client import UnipileClient

    appeles = set(re.findall(r"\bc\.(\w+)\(", inspect.getsource(R)))
    appeles |= {m for m in re.findall(r'"(list_\w+)"', inspect.getsource(R))}
    assert appeles, "le motif ne trouve plus les appels"
    assert sorted(m for m in appeles if not hasattr(UnipileClient, m)) == []


# --- une recherche ne sauvegarde rien ; `advanced_keywords` n'existe pas en Recruiter ---------

@pytest.mark.parametrize("cle", ["save_search", "save_custom_filter"])
def test_une_recherche_recruiter_ne_sauvegarde_rien(client, cle):
    with pytest.raises(McpError, match="only reads"):
        _tool("linkedin_unipile_search")(api="recruiter", recruiter_filters={cle: {"name": "x"}})
    with pytest.raises(McpError, match="only reads"):
        _tool("linkedin_unipile_recruiter")(op="talent_search", project_id="p1",
                                            filters={"channel_id": "c1", cle: {"name": "x"}})
    assert client.appels == 0


def test_advanced_keywords_est_refuse_en_recruiter(client):
    with pytest.raises(McpError, match="recruiter_filters"):
        _tool("linkedin_unipile_search")(api="recruiter", advanced_keywords={"title": "CTO"})
    assert client.appels == 0


@pytest.mark.parametrize("boite", ["RECRUITER", "ib1", "classic_primary", ""])
def test_les_fils_de_la_boite_recruiter_ne_sont_pas_listes(client, boite):
    """`send` avec `chat_id` et `react_message` écriraient aussitôt dans un fil Recruiter."""
    with pytest.raises(McpError, match="CLASSIC_PRIMARY.*not served yet"):
        _tool("linkedin_unipile")(op="list", inbox=boite)
    assert client.appels == 0


def test_un_profil_non_verifie_arrive_avec_sa_mise_en_garde(client):
    client.get_profile.return_value = {"id": "AEMAAB1", "identity_verified": False,
                                       "identity_note": "it may be someone else"}
    out = _tool("linkedin_unipile_profile")(op="person", identifier="ACoAAB1x2y3",
                                            variant="linkedin_recruiter")
    assert out["identity_verified"] is False and out["identity_note"]


def test_publier_une_offre_ne_propose_pas_de_sauter_la_verification():
    import inspect
    assert not [p for p in inspect.signature(_tool("linkedin_unipile_act")).parameters
                if "bypass" in p]


# --- closed by default ---------------------------------------------------------

FERMES = [
    ("linkedin_unipile_recruiter", {"op": "projects"}),
    ("linkedin_unipile_act", {"op": "send_inmail", "recipient_id": "r", "text": "t",
                              "inbox": "i", "recruiter": {"subject": "s"}}),
    ("linkedin_unipile_act", {"op": "update_member", "identifier": "ACoAA1",
                              "api": "recruiter", "action": "addToPipeline"}),
    ("linkedin_unipile_search", {"api": "recruiter", "keywords": "data"}),
    ("linkedin_unipile_search", {"spotlights": ["OPEN_TO_WORK"]}),
    ("linkedin_unipile_search", {"url": "https://www.linkedin.com/talent/search?x=1"}),
    ("linkedin_unipile_profile", {"identifier": "jane-doe", "variant": "linkedin_recruiter"}),
    ("linkedin_unipile_job", {"op": "projects"}),
    ("linkedin_unipile_account", {"op": "inmail_balance", "service": "recruiter"}),
]


@pytest.mark.parametrize("outil,kwargs", FERMES)
def test_recruiter_ferme_sans_option(client, monkeypatch, outil, kwargs):
    vu = []
    monkeypatch.setattr("oto_mcp.access.has_option", lambda sub, opt, **k: vu.append(opt))
    with pytest.raises(McpError, match="not open for this organization"):
        _tool(outil)(**kwargs)
    assert vu == [R.OPTION]
    assert client.appels == 0


@pytest.mark.parametrize("kwargs", [
    {"recipient_id": "r", "text": "t", "inbox": "i"},
    {"op": "send", "recipient_id": "r", "text": "t", "recruiter": {"subject": "s"}},
    {"recipient_id": "r", "text": "t", "api": "recruiter"},
    {"recipient_id": "r", "text": "t", "hiring_project_id": "p1"},
    {"op": "publish_post", "text": "t", "fields": {"a": 1}},
])
def test_argument_recruiter_hors_des_gestes_refuse(client, kwargs):
    with pytest.raises(McpError, match="does not take"):
        _tool("linkedin_unipile_act")(**kwargs)
    assert client.appels == 0 and not client.send_message.called
