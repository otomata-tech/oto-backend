"""Le modèle se déclare sur l'AGENT et part avec le TRAVAIL (oto#81).

Avant ce lot, le modèle d'un agent hébergé était une variable d'environnement du
worker : un déclencheur ne pouvait pas en nommer un, et une flotte en stockait un
que rien ne lisait — un champ qui PROMETTAIT une attribution qui n'arrivait pas.

Trois familles de bancs ici, sans base :

1. **le catalogue** — un nom inconnu est refusé à l'écriture, et un travail sans
   modèle reste le travail d'avant, à l'octet ;
2. **la promesse** — un agent ne se pose (ni ne se rallume, ni ne s'arme) sur un
   modèle qu'aucun worker vivant ne sert : son travail attendrait pour rien ;
3. **le transport** — le modèle et sa famille partent avec le travail, depuis le
   tick comme depuis une campagne, et un `continue` garde celui de son run.

Le filtre du claim et la présence par famille vivent en SQL : ils sont éprouvés en
base, dans `test_modele_de_l_agent_db.py`.
"""
from __future__ import annotations

import asyncio

import pytest

from oto_mcp import runner_models, runner_tick
from oto_mcp.capabilities import _modele
from oto_mcp.capabilities import runner_fleets as RF
from oto_mcp.capabilities import runner_jobs as RJ
from oto_mcp.capabilities import runner_triggers as RT
from oto_mcp.capabilities._types import AuthzDenied, ResolvedCtx

# Ce banc double la base des agents et ne parle pas de leur partage (conftest).
pytestmark = pytest.mark.usefixtures("agents_sans_partages", "procedures_connues")



@pytest.fixture(autouse=True)
def _l_appelant_possede_l_agent(monkeypatch):
    """Ce fichier ne parle pas du PARTAGE d'agents — il a son banc
    (`test_partage_agents.py`). L'appelant y est lu propriétaire de tout agent
    qu'on lui présente ; sans cette doublure, la lecture de rôle irait chercher la
    vraie base."""
    from oto_mcp.capabilities import _acces_agent
    monkeypatch.setattr(_acces_agent, "niveaux",
                        lambda sub, org_id, agents: {int(t["id"]): "owner" for t in agents})

@pytest.fixture(autouse=True)
def _cle_de_modele_non_exigee(monkeypatch):
    """Ce fichier ne parle pas de la garde de clé de modèle — elle a son propre banc
    (`test_cle_de_modele_exigee.py`). Le réglage est lu ÉTEINT, comme sur toute
    plateforme qui ne l'a pas allumé : sans cette doublure, la lecture irait
    chercher la vraie base et chaque banc tomberait sur une raison qui n'est pas
    la sienne."""
    monkeypatch.setattr("oto_mcp.db.connector_settings.get_connector_setting",
                        lambda *a, **k: None)


def _ctx(sub="alexis", org_id=2):
    return ResolvedCtx(sub=sub, org_id=org_id)


def _declencher(**kw):
    return asyncio.run(RT._triggers(_ctx(), RT.TriggerInput(**kw)))


def _runner(monkeypatch, familles=("anthropic",), armed=True):
    monkeypatch.setattr(RT.db, "runner_arme",
                        lambda org: {"armed": armed, "workers": int(armed),
                                     "last_seen": "2026-09-12 07:00:00",
                                     "families": list(familles)})


# ── 1. le catalogue ───────────────────────────────────────────────────────────

def test_la_famille_se_deduit_du_modele_et_l_inconnu_n_en_a_pas():
    assert runner_models.famille("claude-opus-5-6") == "anthropic"
    assert runner_models.famille("mistral-large-2512") == "mistral"
    assert runner_models.famille("gpt-9") is None
    assert runner_models.famille(None) is None


def test_un_modele_inconnu_ne_part_PAS_avec_le_travail():
    """Sans famille, rien ne sait le router : l'envoyer le ferait appeler par un
    worker quelconque chez un fournisseur qui ne le sert peut-être pas."""
    assert runner_models.charge("claude-opus-5-6") == {
        "model": "claude-opus-5-6", "model_family": "anthropic"}
    assert runner_models.charge("un-modele-libre") == {}
    assert runner_models.charge(None) == {}


def test_effort_est_une_propriete_du_modele_pas_un_reglage_global():
    """14/09/2026 : mistral-medium-2604 tourne en effort
    HAUT — c'est le catalogue qui le porte, pas un réglage par campagne. Un
    modèle qui n'en déclare aucun n'en émet aucun."""
    assert runner_models.charge("mistral-medium-2604") == {
        "model": "mistral-medium-2604", "model_family": "mistral", "effort": "high",
        "max_output_tokens": 16000}
    assert "effort" not in runner_models.charge("mistral-large-2512"), (
        "Large ne porte aucun effort")
    assert "effort" not in runner_models.charge("claude-sonnet-5-6")


def test_small_raisonne_en_effort_haut_sous_son_plafond():
    """14/09/2026 : l'opérateur des campagnes le choisit pour la passe F en effort haut.
    Il vient APRÈS Large dans l'ordre : le défaut proposé aux orgs ne change pas."""
    assert runner_models.charge("mistral-small-2603") == {
        "model": "mistral-small-2603", "model_family": "mistral", "effort": "high",
        "max_output_tokens": 16000}
    ids = [m.id for m in runner_models.MODELES]
    assert ids.index("mistral-large-2512") < ids.index("mistral-small-2603")


def test_haiku_5_5_part_sans_effort_force():
    """Haiku 5.5 accepte `output_config.effort` (`low` à `max`) : rien n'est imposé, le
    worker envoie le sien ou aucun."""
    assert "effort" not in runner_models.charge("claude-haiku-5-5")


def test_le_catalogue_ne_sert_que_les_modeles_claude_courants():
    anthropic = [m.id for m in runner_models.MODELES if m.family == "anthropic"]
    assert anthropic == ["claude-sonnet-5-6", "claude-opus-5-6", "claude-haiku-5-5"]
    assert not set(runner_models.SUCCESSEURS) & {m.id for m in runner_models.MODELES}
    assert set(runner_models.SUCCESSEURS.values()) <= set(anthropic)


@pytest.mark.parametrize("retire,courant", sorted(runner_models.SUCCESSEURS.items()))
def test_un_modele_retire_se_lit_par_son_successeur_et_enfile_sur_lui(retire, courant):
    """Un agent ou une campagne que la base laisse dessus tourne, sur le modèle courant ;
    sans successeur, une campagne enfilerait un travail sans modèle."""
    assert runner_models.famille(retire) == "anthropic"
    assert runner_models.motif_sans_famille(retire) is None
    assert runner_models.charge(retire) == runner_models.charge(courant)
    assert runner_models.charge(retire)["model"] == courant
    assert runner_models.hebergement(retire) == runner_models.hebergement(courant)


@pytest.mark.parametrize("abonnement,api", [("sub:sonnet", "claude-sonnet-5-6"),
                                            ("sub:opus", "claude-opus-5-6"),
                                            ("sub:haiku", "claude-haiku-5-5")])
def test_le_repli_d_un_abonnement_va_au_modele_courant_de_son_tier(abonnement, api):
    assert runner_models.repli_api(abonnement) == api


def test_un_modele_qui_raisonne_declare_son_plafond_de_completion():
    """Le raisonnement partage le plafond de complétion avec la réponse, et le worker
    lève sur un effort sans plafond. La garde porte sur le catalogue ENTIER : un modèle
    ajouté demain ne doit pas échouer à son premier tour."""
    sans = [m.id for m in runner_models.MODELES
            if m.effort not in (None, "none") and not m.max_output_tokens]
    assert sans == []


def test_le_plafond_part_avec_le_travail_seulement_s_il_est_declare():
    """8 192 pour Large : le plafond que ses workers servaient déjà, désormais écrit
    au catalogue plutôt que dans l'environnement d'un hôte."""
    assert runner_models.charge("mistral-large-2512")["max_output_tokens"] == 8192
    assert "max_output_tokens" not in runner_models.charge("claude-sonnet-5-6"), (
        "sans plafond déclaré, le worker garde le sien")


@pytest.mark.parametrize("familles, attendu", [
    ((), None),
    (("mistral",), "mistral-large-2512"),
    (("anthropic",), "claude-sonnet-5-6"),
    (("anthropic", "mistral"), "claude-sonnet-5-6"),
])
def test_le_defaut_propose_est_le_premier_modele_SERVI_et_aucun_sans_famille(
        familles, attendu):
    """Le défaut se DÉRIVE de ce qui est servi. Une marque en dur proposait
    `claude-sonnet-5` alors que les workers de production ne servent que `mistral` :
    un agent qui la suivait se faisait refuser `model_not_served`."""
    modeles = runner_models.catalogue(familles)
    defauts = [m for m in modeles if m["default"]]
    assert len(defauts) <= 1, "au plus un défaut"
    assert all(m["served"] for m in defauts), "un défaut non servi serait refusé"
    if not familles:
        assert defauts == [], "rien de servi, rien à proposer — pas de repli"
    # L'ordre du catalogue est la préférence : le défaut est le PREMIER servi.
    premier_servi = next((m["id"] for m in modeles if m["served"]), None)
    assert (defauts[0]["id"] if defauts else None) == premier_servi == attendu


def test_le_catalogue_servi_marque_ce_qu_un_worker_vivant_sert():
    etat = _modele.etat_servi({"armed": True, "workers": 1, "last_seen": None,
                               "families": ["mistral"]})
    servis = {m["id"]: m["served"] for m in etat["models"]}
    assert servis["mistral-large-2512"] is True
    assert servis["claude-sonnet-5-6"] is False


def test_un_etat_SANS_familles_se_sert_avec_une_liste_vide():
    """Un worker au jeton d'org, ou un état lu avant ce lot : `families` manque.
    Servi `[]`, jamais absent — un écran lirait l'absence comme « inconnu »."""
    etat = _modele.etat_servi({"armed": True, "workers": 1, "last_seen": None})
    assert etat["families"] == []
    assert not any(m["served"] for m in etat["models"])


# ── 2. la promesse — déclencheurs ─────────────────────────────────────────────

@pytest.fixture
def pose(monkeypatch):
    vu = {}
    monkeypatch.setattr(RT.db, "triggers_for_procedure", lambda o, p: [])
    monkeypatch.setattr(RT.db, "create_trigger",
                        lambda org, sub, **kw: vu.update(kw) or {"id": 1, **kw})
    return vu


def test_un_agent_pose_AVEC_un_modele_l_ecrit(monkeypatch, pose):
    _runner(monkeypatch, familles=("anthropic",))
    _declencher(op="create", procedure="veille", cron="5 6 * * *", tools=["a"],
                model="claude-opus-5-6")
    assert pose["model"] == "claude-opus-5-6"


def test_un_agent_pose_SANS_modele_est_REFUSE(monkeypatch, pose):
    """⚠️ Jusqu'au 24/09/2026, NULL voulait dire « n'importe quel worker, sur le
    sien » — c'est-à-dire sur NOTRE clé, sans qu'aucune clé d'org ne soit exigée.
    Les agents hébergés s'ouvrent à toutes les orgs : chacune paie son modèle, donc
    chacun en déclare un. Le refus se lit AVANT la présence du runner : il se
    corrige dans l'appel, comme un modèle inconnu."""
    monkeypatch.setattr(RT.db, "runner_arme",
                        lambda org: pytest.fail("le modèle manque : rien d'autre à lire"))
    with pytest.raises(AuthzDenied) as e:
        _declencher(op="create", procedure="veille", cron="5 6 * * *", tools=["a"])
    assert (e.value.status, e.value.code) == (400, "model_required")
    assert "claude-sonnet-5-6" in e.value.message, "le refus nomme les modèles servis"
    assert "model" not in pose, "un refus n'écrit rien"


def test_un_modele_hors_catalogue_est_refuse_et_nomme(monkeypatch, pose):
    _runner(monkeypatch)
    with pytest.raises(AuthzDenied) as e:
        _declencher(op="create", procedure="veille", cron="5 6 * * *", tools=["a"],
                    model="gpt-9")
    assert (e.value.status, e.value.code) == (400, "invalid_model")
    assert "gpt-9" in e.value.message and "claude-sonnet-5-6" in e.value.message
    assert "model" not in pose, "un refus n'écrit rien"


def test_le_modele_inconnu_se_juge_AVANT_la_presence_du_runner(monkeypatch, pose):
    """Même ordre que le cron : ce qui se corrige dans l'appel se dit d'abord."""
    _runner(monkeypatch, familles=(), armed=False)
    with pytest.raises(AuthzDenied) as e:
        _declencher(op="create", procedure="veille", cron="5 6 * * *", tools=["a"],
                    model="gpt-9")
    assert e.value.code == "invalid_model"


def test_un_modele_qu_aucun_worker_ne_sert_n_est_PAS_promis(monkeypatch, pose):
    """LE banc du lot côté promesse. Un runner armé, mais d'une autre famille : le
    travail attendrait un worker Mistral qui n'existe pas, puis périmerait — et le
    déclencheur aurait l'air de marcher."""
    _runner(monkeypatch, familles=("anthropic",))
    with pytest.raises(AuthzDenied) as e:
        _declencher(op="create", procedure="veille", cron="5 6 * * *", tools=["a"],
                    model="mistral-large-2512")
    assert (e.value.status, e.value.code) == (400, "model_not_served")
    assert "anthropic" in e.value.message, "le refus dit ce qui EST servi"
    assert "model" not in pose


def test_un_modele_retire_ne_se_pose_plus_et_le_refus_nomme_son_successeur(monkeypatch, pose):
    _runner(monkeypatch, familles=("anthropic",))
    with pytest.raises(AuthzDenied) as e:
        _declencher(op="create", procedure="veille", cron="5 6 * * *", tools=["a"],
                    model="claude-opus-5-5")
    assert (e.value.status, e.value.code) == (400, "invalid_model")
    assert "`claude-opus-5-6`" in e.value.message
    assert "model" not in pose, "un refus n'écrit rien"


def test_sans_runner_du_tout_le_refus_reste_no_runner_armed(monkeypatch, pose):
    """Deux causes, deux gestes : monter un runner n'est pas choisir un modèle."""
    _runner(monkeypatch, familles=(), armed=False)
    monkeypatch.setattr(RT.db, "runner_arme",
                        lambda org: {"armed": False, "workers": 0, "last_seen": None,
                                     "families": []})
    with pytest.raises(AuthzDenied) as e:
        _declencher(op="create", procedure="veille", cron="5 6 * * *", tools=["a"],
                    model="claude-opus-5-6")
    assert e.value.code == "no_runner_armed"


@pytest.fixture
def retouche(monkeypatch):
    vu = {"stocke": {"id": 3, "enabled": True, "cron": "5 6 * * *", "tz": "UTC",
                     "model": None}}
    monkeypatch.setattr(RT.db, "get_trigger", lambda i, o: dict(vu["stocke"]))
    monkeypatch.setattr(RT.db, "update_trigger",
                        lambda i, o, champs, **k: vu.update(champs=champs) or {"id": i, **champs})
    return vu


def test_changer_le_modele_d_un_agent_ALLUME_vers_un_non_servi_est_refuse(
        monkeypatch, retouche):
    _runner(monkeypatch, familles=("anthropic",))
    with pytest.raises(AuthzDenied) as e:
        _declencher(op="update", trigger_id=3, model="mistral-large-2512")
    assert e.value.code == "model_not_served"
    assert "champs" not in retouche


def test_changer_le_modele_d_un_agent_ETEINT_ne_promet_rien_et_passe(
        monkeypatch, retouche):
    """Même doctrine que le cron : corriger un agent éteint reste ouvert, sinon un
    agent mort deviendrait impossible à ranger."""
    retouche["stocke"]["enabled"] = False
    monkeypatch.setattr(RT.db, "runner_arme",
                        lambda org: pytest.fail("un agent éteint ne promet rien"))
    _declencher(op="update", trigger_id=3, model="mistral-large-2512")
    assert retouche["champs"]["model"] == "mistral-large-2512"


def test_rallumer_un_agent_dont_le_modele_STOCKE_n_est_plus_servi_est_refuse(
        monkeypatch, retouche):
    """Une famille peut disparaître pendant qu'un agent dort. Le rallumer promet à
    nouveau ce modèle-là, même si l'appel ne le nomme pas."""
    retouche["stocke"].update(enabled=False, model="mistral-large-2512")
    _runner(monkeypatch, familles=("anthropic",))
    with pytest.raises(AuthzDenied) as e:
        _declencher(op="update", trigger_id=3, enabled=True)
    assert e.value.code == "model_not_served"


def test_rallumer_en_CHANGEANT_de_modele_juge_le_nouveau(monkeypatch, retouche):
    retouche["stocke"].update(enabled=False, model="mistral-large-2512")
    _runner(monkeypatch, familles=("anthropic",))
    _declencher(op="update", trigger_id=3, enabled=True, model="claude-sonnet-5-6")
    assert retouche["champs"]["model"] == "claude-sonnet-5-6"


def test_une_chaine_VIDE_ne_rend_plus_l_agent_au_modele_du_worker(monkeypatch, retouche):
    """Le geste « modèle du worker » d'un écran n'existe plus (24/09/2026) : il
    remettait l'agent sur notre clé. Une retouche change le modèle, elle ne le
    retire pas."""
    monkeypatch.setattr(RT.db, "runner_arme",
                        lambda org: pytest.fail("refusé avant toute lecture"))
    with pytest.raises(AuthzDenied) as e:
        _declencher(op="update", trigger_id=3, model="")
    assert (e.value.status, e.value.code) == (400, "model_required")
    assert "champs" not in retouche, "un refus n'écrit rien"


def test_list_sert_le_catalogue_marque(monkeypatch):
    _runner(monkeypatch, familles=("anthropic",))
    monkeypatch.setattr(RT.db, "list_triggers", lambda org: [])
    runner = _declencher(op="list")["runner"]
    assert runner["families"] == ["anthropic"]
    servis = {m["id"]: m["served"] for m in runner["models"]}
    assert servis == {"claude-sonnet-5-6": True, "claude-opus-5-6": True,
                      "claude-haiku-5-5": True,
                      "mistral-large-2512": False,
                      "mistral-medium-2604": False, "mistral-small-2603": False,
                      # Les modèles ouverts d'OpenRouter : aucun worker ne les sert ici.
                      "deepseek/deepseek-v4.1-flash-1017": False,
                      "deepseek/deepseek-v4-pro": False,
                      "minimax/minimax-m3": False,
                      # L'abonnement personnel (OTO-130) est un dépôt comme un
                      # autre pour le catalogue : servi quand un worker de cette
                      # famille sonde la file, et jamais proposé par défaut ici.
                      "sub:sonnet": False, "sub:opus": False, "sub:haiku": False}
    assert [m["id"] for m in runner["models"] if m["default"]] == ["claude-sonnet-5-6"]
    # Servi par la seule famille des workers de production : le défaut la suit.
    _runner(monkeypatch, familles=("mistral",))
    runner = _declencher(op="list")["runner"]
    assert [m["id"] for m in runner["models"] if m["default"]] == ["mistral-large-2512"]
    # Aucune famille : aucun défaut, et `families: []` le dit.
    _runner(monkeypatch, familles=())
    runner = _declencher(op="list")["runner"]
    assert runner["families"] == []
    assert not any(m["default"] for m in runner["models"])
    # Et la sortie typée l'accepte : un champ servi hors modèle n'est dans aucun
    # schéma, donc aucun front ne sait qu'il peut le lire.
    RT.TriggerOut(**{"triggers": [], "runner": runner})


# ── 3. le transport — le tick ─────────────────────────────────────────────────

def _tick_avec(monkeypatch, **declencheur):
    enfile = {}
    t = {"id": 5, "org_id": 2, "cron": "5 6 * * *", "tz": "Europe/Paris",
         "next_due": "2026-09-12 04:05:00", "procedure": "veille",
         "project_id": None, "tools": ["data_write"], "input": None,
         "label": None, "max_steps": None, **declencheur}
    monkeypatch.setattr(runner_tick.db, "due_triggers", lambda limit=50: [t])
    monkeypatch.setattr(runner_tick.db, "consume_due", lambda i, vu, p: True)
    monkeypatch.setattr(runner_tick.db, "perimer_travaux_du_declencheur",
                        lambda t, o: 0)
    monkeypatch.setattr(runner_tick.db, "enqueue_job",
                        lambda org, kind, payload=None, **_: enfile.update(payload))
    assert runner_tick._tick() == 1
    return enfile


def test_le_tick_emporte_le_modele_ET_sa_famille(monkeypatch):
    charge = _tick_avec(monkeypatch, model="claude-opus-5-6")
    assert charge["model"] == "claude-opus-5-6"
    assert charge["model_family"] == "anthropic", "sans famille, rien ne route"


def test_un_agent_sans_modele_n_enfile_plus_rien(monkeypatch):
    """Inversé le 21/10/2026 : le travail d'AVANT (sans famille) n'était servable par
    personne. L'occurrence est refusée et motivée (`test_declencheur_sans_modele.py`)."""
    sautees = []
    t = {"id": 5, "org_id": 2, "cron": "5 6 * * *", "tz": "Europe/Paris",
         "next_due": "2026-09-12 04:05:00", "procedure": "veille", "model": None}
    monkeypatch.setattr(runner_tick.db, "due_triggers", lambda limit=50: [t])
    monkeypatch.setattr(runner_tick.db, "consume_due", lambda i, vu, p: True)
    monkeypatch.setattr(runner_tick.org_suspension, "etat", lambda org: None)
    monkeypatch.setattr(runner_tick.procedure_retiree, "archivee", lambda *a: None)
    monkeypatch.setattr(runner_tick, "_occurrence_sautee",
                        lambda t, issue: sautees.append(issue))
    monkeypatch.setattr(runner_tick.db, "enqueue_job",
                        lambda *a, **k: pytest.fail("rien ne doit être enfilé"))
    assert runner_tick._tick() == 0
    assert sautees == ["refused_no_model"]


# ── 3. le transport — une file enfilée à la main ──────────────────────────────

@pytest.fixture
def file(monkeypatch):
    vu = {}
    monkeypatch.setattr(RJ.db, "enqueue_job",
                        lambda org_id, kind, payload=None, **_: vu.update(payload=payload)
                        or {"id": 7, "status": "pending", "due_at": "2026-09-12"})
    monkeypatch.setattr(RJ.db, "get_run_head",
                        lambda run_id: {"sub": "alexis", "org_id": 2})
    monkeypatch.setattr(RJ.db, "modele_du_run", lambda run_id, org_id: {})
    return vu


def _enfiler(**kw):
    return RJ._jobs(_ctx(), RJ.JobsInput(op="enqueue", **kw))


def test_un_continue_GARDE_le_modele_de_son_run(monkeypatch, file):
    """Un fil ouvert sur une voie ne se poursuit pas sur une autre. Le modèle passé
    à l'appel est ignoré au profit de celui du run."""
    monkeypatch.setattr(RJ.db, "modele_du_run", lambda run_id, org_id: {
        "model": "claude-opus-5-6", "model_family": "anthropic"})
    _enfiler(kind="continue", run_id="run-X",
             payload={"model": "mistral-large-2512", "model_family": "mistral"})
    assert file["payload"] == {"model": "claude-opus-5-6", "model_family": "anthropic"}


def test_un_continue_d_un_run_parti_sur_un_modele_retire_garde_son_id(monkeypatch, file):
    """Anthropic le sert encore : le fil ne change pas de modèle en route."""
    monkeypatch.setattr(RJ.db, "modele_du_run", lambda run_id, org_id: {
        "model": "claude-opus-5-5", "model_family": "anthropic"})
    _enfiler(kind="continue", run_id="run-X", payload={})
    assert file["payload"]["model"] == "claude-opus-5-5"


def test_un_continue_d_un_run_sans_modele_n_invente_rien(file):
    """La charge d'avant, à l'octet : aucune, si l'appel n'en passait pas."""
    _enfiler(kind="continue", run_id="run-X")
    assert file["payload"] is None


def test_la_famille_ne_se_DECLARE_pas_elle_se_deduit(file):
    """Une famille posée par l'appelant enverrait un modèle Anthropic à un worker
    Mistral, qui le recevrait comme une commande valide."""
    _enfiler(kind="start", payload={"procedure": "p", "model": "claude-sonnet-5-6",
                                    "model_family": "mistral"})
    assert file["payload"]["model_family"] == "anthropic"
    _enfiler(kind="start", payload={"procedure": "p", "model_family": "mistral"})
    assert "model_family" not in file["payload"]


def test_un_start_au_modele_inconnu_est_refuse(file):
    with pytest.raises(AuthzDenied) as e:
        _enfiler(kind="start", payload={"procedure": "p", "model": "gpt-9"})
    assert e.value.code == "invalid_model"


# ── flottes : déclarer, armer ─────────────────────────────────────────────────

@pytest.fixture
def flotte(monkeypatch):
    vu = {}
    monkeypatch.setattr(RF.db, "create_fleet",
                        lambda *a, **k: vu.update(k) or {"id": 1})
    return vu


def _flotte(**kw):
    return RF._fleets(_ctx(), RF.FleetInput(op="create", label="l", procedure="p",
                                            tools=["data_rows"], **kw))


def test_une_flotte_declare_un_modele_du_catalogue_et_le_fournisseur_s_en_deduit(flotte):
    _flotte(model="mistral-large-2512")
    assert (flotte["model"], flotte["provider"]) == ("mistral-large-2512", "mistral")


def test_une_flotte_sans_modele_est_REFUSEE(flotte):
    """Un passage sans modèle tournait sur celui du worker, donc sur notre clé
    (24/09/2026) : il déclare le sien, ou il ne se déclare pas."""
    with pytest.raises(AuthzDenied) as e:
        _flotte()
    assert (e.value.status, e.value.code) == (400, "model_required")
    assert not flotte, "un refus n'écrit rien"


@pytest.mark.parametrize("champs", [
    {"model": "un-modele-libre"},
    {"model": "claude-sonnet-5-6", "provider": "openai"},
    {"provider": "anthropic"},
])
def test_une_flotte_refuse_un_contexte_qui_ne_route_pas(flotte, champs):
    """Un modèle libre, un fournisseur qui contredit le modèle, un fournisseur seul :
    trois champs posés qui ne s'appliqueraient pas."""
    with pytest.raises(AuthzDenied) as e:
        _flotte(**champs)
    assert e.value.code == "invalid_model"
    assert not flotte, "un refus n'écrit rien"


@pytest.fixture
def armement(monkeypatch):
    from oto_mcp import roles
    monkeypatch.setattr(roles, "is_org_admin", lambda *a, **k: True)
    monkeypatch.setattr(RF, "_run_courant", lambda: None)
    vu = {"stockee": {"id": 1, "status": "draft", "procedure": "p", "input": "x",
                      "model": "mistral-large-2512"}}
    monkeypatch.setattr(RF.db, "get_fleet", lambda *a, **k: dict(vu["stockee"]))
    monkeypatch.setattr(RF.db, "armer",
                        lambda *a, **k: vu.update(armee=True) or {"id": 1, "status": "armed"})
    return vu


def test_armer_un_passage_au_modele_NON_servi_est_refuse_et_n_arme_rien(
        monkeypatch, armement):
    """Armé, il passerait `running` au premier travail produit, que le claim
    filtre ; et `campagne_a_servir` n'en produit plus tant qu'il attend. Un passage
    `running` pour toujours, sans une erreur."""
    monkeypatch.setattr(RF.db, "runner_arme",
                        lambda org: {"armed": True, "workers": 1, "last_seen": None,
                                     "families": ["anthropic"]})
    with pytest.raises(AuthzDenied) as e:
        RF._fleets(_ctx(), RF.FleetInput(op="launch", fleet_id=1))
    assert e.value.code == "model_not_served"
    assert "armee" not in armement


def test_armer_un_passage_au_modele_servi_arme(monkeypatch, armement):
    monkeypatch.setattr(RF.db, "runner_arme",
                        lambda org: {"armed": True, "workers": 1, "last_seen": None,
                                     "families": ["mistral"]})
    RF._fleets(_ctx(), RF.FleetInput(op="launch", fleet_id=1))
    assert armement["armee"]


def test_armer_un_passage_SANS_modele_est_REFUSE(monkeypatch, armement):
    """Un passage déclaré sans modèle avant le 24/09/2026 ne s'arme plus : il
    tournerait sur le modèle du worker, donc sur notre clé. Le modèle étant figé à
    la déclaration, la sortie est d'en déclarer un autre — le refus le dit."""
    armement["stockee"]["model"] = None
    monkeypatch.setattr(RF.db, "runner_arme", lambda org: {
        "armed": True, "workers": 1, "last_seen": None, "families": ["anthropic"]})
    with pytest.raises(AuthzDenied) as e:
        RF._fleets(_ctx(), RF.FleetInput(op="launch", fleet_id=1))
    assert (e.value.status, e.value.code) == (400, "model_required")
    assert not armement.get("armee"), "un refus n'arme rien"
