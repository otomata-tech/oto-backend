"""Le FILTRE d'un webhook (`hook_filtre`, `runner_triggers.hook_filter`) : une livraison
qui ne tient pas les clauses du propriétaire est enregistrée `filtered`, reçoit 200 et
n'enfile AUCUN run — sans modèle ni bac à sable.

Les deux règles qui comptent :
1. un champ ABSENT laisse passer (par défaut) : le filtre ne coupe que sur une valeur
   présente et contraire — jamais un événement perdu parce que la source a changé de
   forme ;
2. un filtre illisible laisse passer : un run de trop vaut mieux qu'un événement perdu.
"""
from __future__ import annotations

import asyncio

import pytest

from oto_mcp import hook_filtre, runner_hook
from oto_mcp.capabilities import runner_triggers as RT
from oto_mcp.capabilities._types import AuthzDenied, ResolvedCtx

pytestmark = pytest.mark.usefixtures("agents_sans_partages", "procedures_connues")

ORG = 77

# La forme d'un agent « fin d'appel » : appel décroché, d'au moins 20 s, d'un seul
# utilisateur — ou une note qui commence par « dq ».
FILTRE_APPEL = {"any_of": [
    [{"path": "type", "op": "eq", "value": "callEnded"},
     {"path": "callAnswer", "op": "eq", "value": "answered"},
     {"path": "duration", "op": "gte", "value": 20},
     {"path": "sendUserId", "op": "eq", "value": "usr_a"}],
    [{"path": "type", "op": "eq", "value": "annotated"},
     {"path": "note", "op": "prefix", "value": "dq"}],
]}


# ── 1. le JUGEMENT ────────────────────────────────────────────────────────────

@pytest.mark.parametrize("corps, passe", [
    ({"type": "callEnded", "callAnswer": "answered", "duration": 95,
      "sendUserId": "usr_a"}, True),
    ({"type": "callEnded", "callAnswer": "cancelled", "duration": 0}, False),
    ({"type": "callEnded", "callAnswer": "voice-mail", "duration": 40}, False),
    ({"type": "callEnded", "callAnswer": "answered", "duration": 12}, False),
    ({"type": "callEnded", "callAnswer": "answered", "duration": 60,
      "sendUserId": "usr_b"}, False),
    # Champs absents : on ne sait pas, on laisse passer (la consigne refiltre).
    ({"type": "callEnded"}, True),
    ({"type": "callEnded", "duration": "inconnue"}, True),
    ({"type": "annotated", "note": "  DQ Compte : pas de budget"}, True),
    ({"type": "annotated", "note": "rappeler jeudi"}, False),
    ({"type": "emailsOpened"}, False),
])
def test_le_filtre_ne_coupe_que_le_contraire(corps, passe):
    filtre = hook_filtre.valider(FILTRE_APPEL)
    assert (hook_filtre.ecartee(filtre, corps) is None) is passe


def test_if_missing_cut_coupe_l_absent():
    filtre = hook_filtre.valider([{"path": "data.id", "op": "exists"},
                                  {"path": "kind", "op": "in", "value": ["a", "b"],
                                   "if_missing": "cut"}])
    assert hook_filtre.ecartee(filtre, {"data": {"id": 3}, "kind": "a"}) is None
    assert hook_filtre.ecartee(filtre, {"data": {"id": 3}}) == "kind in [\"a\", \"b\"]"
    assert hook_filtre.ecartee(filtre, {"kind": "a"}).startswith("data.id exists")


def test_un_filtre_illisible_laisse_PASSER():
    assert hook_filtre.ecartee([{"op": "eq"}], {"x": 1}) is None
    assert hook_filtre.ecartee({"any_of": "n'importe"}, {"x": 1}) is None


@pytest.mark.parametrize("filtre", [
    [{"path": "", "op": "eq", "value": 1}],
    [{"path": "a", "op": "regex", "value": ".*"}],
    [{"path": "a", "op": "gte", "value": "20"}],
    [{"path": "a", "op": "in", "value": []}],
    [{"path": "a", "op": "exists", "value": 1}],
    [{"path": "a", "op": "eq", "value": 1, "autre": 2}],
    [{"path": "a", "op": "eq", "value": 1, "if_missing": "drop"}],
    {"all_of": []},
    "type == x",
    [{"path": "a", "op": "eq", "value": 1}] * (hook_filtre.MAX_CLAUSES + 1),
])
def test_une_pose_invalide_est_refusee_par_son_nom(filtre):
    with pytest.raises(hook_filtre.FiltreInvalide):
        hook_filtre.valider(filtre)


@pytest.mark.parametrize("clause", [
    {"path": "a." * 101, "op": "exists"},
    {"path": "a", "op": "eq", "value": "x" * 201},
    {"path": "a", "op": "prefix", "value": "x" * 201},
    {"path": "a", "op": "in", "value": ["ok", "x" * 201]},
    {"path": "a", "op": "not_in", "value": [{"k": 1}]},
    {"path": "a", "op": "gte", "value": 10 ** 250},
])
def test_chemin_et_valeurs_sont_bornes(clause):
    with pytest.raises(hook_filtre.FiltreInvalide):
        hook_filtre.valider([clause])


def test_a_la_borne_la_pose_passe():
    assert hook_filtre.valider([{"path": "a" * 200, "op": "eq", "value": "x" * 200}])


def test_vide_retire():
    assert hook_filtre.valider([]) is None and hook_filtre.valider({}) is None


# ── 2. la RÉCEPTION ───────────────────────────────────────────────────────────

class _Conn:
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


@pytest.fixture
def porte(monkeypatch):
    vu = {"livraisons": []}
    t = {"id": 5, "org_id": ORG, "sub": "proprio", "procedure": "veille",
         "tools": ["a"], "input": "go", "enabled": True, "kind": "webhook",
         "payload_mode": "inline", "payload_fields": None, "max_per_hour": None,
         "fraicheur_s": None, "model": "claude-sonnet-5", "project_id": None,
         "max_steps": None, "label": None, "hook_auth": "bearer", "max_per_day": None,
         "hook_slug": None, "hook_filter": hook_filtre.valider(FILTRE_APPEL)}
    vu["trigger"] = t
    monkeypatch.setattr(runner_hook.db, "trigger_par_secret", lambda i, h: dict(t))
    monkeypatch.setattr(runner_hook.db, "_connect", lambda: _Conn())
    monkeypatch.setattr(runner_hook.db, "verrouiller_le_declencheur", lambda c, i: None)
    monkeypatch.setattr(runner_hook.db, "retard_de_lissage", lambda c, t_, d, f: 0)
    monkeypatch.setattr(
        runner_hook.db, "enregistrer",
        lambda c, t_, o, outcome, job_id=None, source=None, due_at=None,
        external_id=None, reason=None: vu["livraisons"].append((outcome, reason)) or 1)
    monkeypatch.setattr(runner_hook.db, "enqueue_job",
                        lambda org, kind, **kw: vu.update(enfile=kw) or {"id": 900})
    return vu


def test_une_livraison_ECARTEE_est_journalisee_et_n_enfile_rien(porte):
    out = runner_hook.declencher(5, "otoh_x", {"type": "callEnded",
                                               "callAnswer": "cancelled"}, "src")
    assert out["filtered"] is True and out["job_id"] is None
    assert out.statut_http == 200
    assert "enfile" not in porte
    assert porte["livraisons"] == [(runner_hook.db.FILTERED,
                                    "callAnswer eq answered | type eq annotated")]


def test_une_livraison_qui_tient_le_filtre_part(porte):
    out = runner_hook.declencher(5, "otoh_x", {"type": "callEnded",
                                               "callAnswer": "answered",
                                               "duration": 80}, "src")
    assert out["job_id"] == 900 and "filtered" not in out
    assert porte["livraisons"] == [(runner_hook.db.QUEUED, None)]


def test_la_route_slack_n_est_pas_filtree(porte):
    """Un message Slack passe `entree` et pas de corps de source : le filtre n'en dit
    rien, il ne s'applique pas (sinon `if_missing: cut` couperait tout message)."""
    porte["trigger"]["hook_filter"] = hook_filtre.valider(
        [{"path": "type", "op": "exists"}])
    out = runner_hook.enfiler(dict(porte["trigger"]), None, "slack", entree="réponds")
    assert out["job_id"] == 900 and "filtered" not in out


def test_sans_filtre_rien_ne_change(porte):
    porte["trigger"]["hook_filter"] = None
    assert runner_hook.declencher(5, "otoh_x", {"type": "nimporte"}, "src")["job_id"] == 900


def test_un_agent_en_pause_reste_refuse_avant_le_filtre(porte):
    porte["trigger"]["enabled"] = False
    with pytest.raises(runner_hook.HookRefus):
        runner_hook.declencher(5, "otoh_x", {"type": "emailsOpened"}, "src")
    assert porte["livraisons"][0][0] == runner_hook.db.REFUSE_PAUSED


def test_ecartee_n_est_ni_acceptee_ni_refusee():
    assert not runner_hook.db.FILTERED.startswith("refused")
    assert runner_hook.db.FILTERED not in (runner_hook.db.QUEUED, runner_hook.db.DELAYED)


# ── 3. la POSE ────────────────────────────────────────────────────────────────

def _appel(**kw):
    return asyncio.run(RT._triggers(ResolvedCtx(sub="proprio", org_id=ORG),
                                    RT.TriggerInput(**kw)))


@pytest.fixture
def base(monkeypatch):
    monkeypatch.setattr("oto_mcp.db.connector_settings.get_connector_setting",
                        lambda portee, ident, fournisseur, cle: None)
    monkeypatch.setattr(RT.db, "runner_arme",
                        lambda org: {"armed": True, "workers": 1,
                                     "last_seen": None, "families": ["anthropic"]})
    monkeypatch.setattr(RT.db, "triggers_for_procedure", lambda o, p: [])
    monkeypatch.setattr(RT.db, "comptage_livraisons",
                        lambda t, o: {"recues_24h": 0, "refusees_24h": 0,
                                      "derniere": None})
    monkeypatch.setattr(RT.db, "file_du_declencheur",
                        lambda t, o: {"pending": 0, "held": 0})
    monkeypatch.setattr(RT.db, "derniers_travaux", lambda org, ids: {int(i): {} for i in ids})
    monkeypatch.setattr(RT.db, "comptage_perime",
                        lambda o, t: {"expired_count": 0, "expired_since": None,
                                      "expired_last": None})
    ligne = {"id": 5, "org_id": ORG, "sub": "proprio", "kind": "webhook",
             "procedure": "veille", "tools": ["a"], "enabled": True,
             "payload_mode": "ignore", "payload_fields": None,
             "model": "claude-sonnet-5", "hook_auth": "bearer",
             "max_per_day": None, "hook_slug": "h_x", "hook_filter": None}
    etat = {"ligne": ligne, "ecrit": []}

    def _update(t, o, champs, hors_abonnement_d_autrui=None, par=None,
                attendre_le_proprietaire=False):
        etat["ecrit"].append(dict(champs))
        ligne.update(champs)
        return dict(ligne)

    def _create(org, sub, **kw):
        etat["cree"] = kw
        ligne.update(kw)
        return dict(ligne)

    monkeypatch.setattr(RT.db, "create_trigger", _create)
    monkeypatch.setattr(RT.db, "get_trigger", lambda t, o: dict(ligne))
    monkeypatch.setattr(RT.db, "update_trigger", _update)
    monkeypatch.setattr(RT.db, "poser_secret_de_hook", lambda t, o, h: True)
    monkeypatch.setattr(RT.db, "poser_adresse_de_hook",
                        lambda t, o, slug: ligne.update(hook_slug=slug) or True)
    return etat


def test_poser_puis_retirer_le_filtre(base):
    out = _appel(op="update", trigger_id=5, hook_filter=FILTRE_APPEL)
    assert base["ecrit"][-1] == {"hook_filter": hook_filtre.valider(FILTRE_APPEL)}
    assert out["trigger"]["hook_filter"] == hook_filtre.valider(FILTRE_APPEL)
    _appel(op="update", trigger_id=5, hook_filter=[])
    assert base["ecrit"][-1] == {"hook_filter": None}


def test_un_filtre_invalide_est_refuse_sans_rien_ecrire(base):
    with pytest.raises(AuthzDenied) as e:
        _appel(op="update", trigger_id=5, hook_filter=[{"path": "a", "op": "regex"}])
    assert e.value.code == "invalid_hook_filter"
    assert base["ecrit"] == []


def test_un_filtre_sur_un_agent_PROGRAMME_est_refuse(base):
    base["ligne"]["kind"] = "schedule"
    with pytest.raises(AuthzDenied) as e:
        _appel(op="update", trigger_id=5, hook_filter=FILTRE_APPEL)
    assert e.value.code == "not_a_webhook"


def test_creer_un_webhook_avec_son_filtre(base):
    _appel(op="create", kind="webhook", procedure="veille", tools=["a"],
           model="claude-sonnet-5", hook_filter=FILTRE_APPEL)
    assert base["cree"]["hook_filter"] == hook_filtre.valider(FILTRE_APPEL)
