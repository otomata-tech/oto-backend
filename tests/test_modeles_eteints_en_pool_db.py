"""Une org en POOL éteint TOUS ses modèles de clé, le dernier compris, SUR UNE VRAIE BASE.

La garde `model_is_default` lisait le défaut sans personne : le pool n'y comptait pas, le
défaut restait le premier modèle de clé, et une org servie par les abonnements de ses
membres gardait toujours un modèle payé à l'usage allumé (22/12/2026).

Ce que ces bancs tiennent :

1. **en pool avec un prêteur** : tout s'éteint, l'abonnement reste proposé et posable ;
2. **partout ailleurs, rien ne change** : hors pool, pool vide, chemin d'abonnement fermé
   à l'admin — le défaut reste verrouillé ;
3. **après coup** (pool vidé, mode quitté, prêteur parti) : rien ne se rallume, le défaut
   n'est jamais un modèle éteint, et ni la pose ni la réservation n'en servent un.

Les ids viennent du catalogue : une génération de modèles ne réécrit pas ce banc.
"""
from __future__ import annotations

import pytest

from oto_mcp import runner_models
from oto_mcp.capabilities._types import AuthzDenied
from oto_mcp.db import modeles_eteints as M

_F = "claude_subscription"
ADMIN, PRETEUR = "admin-eteints", "preteur-eteints"
CLAUDE = [m.id for m in runner_models.MODELES if m.family == "anthropic"]
OUVERTS = [m.id for m in runner_models.MODELES if m.family == "openrouter"]


@pytest.fixture
def servies(monkeypatch):
    """Les familles servies ; aucune clé exigée, chemin d'abonnement ouvert à tous."""
    from oto_mcp import db
    from oto_mcp.capabilities import _abonnement, _cle_exigee
    familles = ["anthropic", _F]
    monkeypatch.setattr(_cle_exigee, "manquantes", lambda *a, **k: [])
    monkeypatch.setattr(db, "runner_arme", lambda org_id: {"families": list(familles)})
    monkeypatch.setattr(_abonnement, "propose", lambda: True)
    monkeypatch.setattr(_abonnement, "ouvert", lambda sub: True)
    return familles


@pytest.fixture
def org(live, servies):
    """Une org en pool, un membre qui lui prête son abonnement connecté."""
    from oto_mcp import db, org_store
    from oto_mcp.db import org_subscription_pool as P
    from oto_mcp.db import user_subscriptions as US
    for sub in (ADMIN, PRETEUR):
        db.upsert_user(sub, email=f"{sub}@modeles.invalid", name=sub)
    oid = org_store.create_org("Org en pool", created_by=ADMIN)
    org_store.add_org_member(oid, ADMIN, "org_admin")
    org_store.add_org_member(oid, PRETEUR, "org_member")
    P.poser_mode(oid, _F, P.POOL, ADMIN)
    US.upsert_sandbox(PRETEUR, _F, "sandbox-banc")
    US.marquer_statut(PRETEUR, _F, "connected", ok=True)
    P.poser_prets(PRETEUR, _F, [oid])
    yield oid
    P.oublier_prets(PRETEUR, _F)


def _console(org_id, model, enabled):
    from oto_mcp.capabilities import org_console as oc
    from oto_mcp.capabilities._types import ResolvedCtx
    return oc._org_settings(
        ResolvedCtx(sub=ADMIN, org_id=org_id, role="org_admin"),
        oc.OrgSettingsInput(op="set", domain="models", org_id=org_id, model=model,
                            enabled=enabled))


def _rest(org_id, model, enabled):
    from oto_mcp.capabilities.orgs import models as om
    from oto_mcp.capabilities._types import ResolvedCtx
    return om._set(ResolvedCtx(sub=ADMIN, org_id=org_id, role="org_admin"),
                   om.SetModelInput(org_id=org_id, model=model, enabled=enabled))


def _propose(org_id, sub=ADMIN):
    """Le défaut proposé à `sub`, et le catalogue indexé."""
    from oto_mcp import db
    from oto_mcp.capabilities import _modele
    modeles = _modele.etat_servi(db.runner_arme(org_id), org_id, sub)["models"]
    defauts = [m["id"] for m in modeles if m["default"]]
    assert len(defauts) <= 1, "au plus un défaut"
    return (defauts[0] if defauts else None), {m["id"]: m for m in modeles}


def _tout_eteindre(org_id):
    for model in CLAUDE:
        _console(org_id, model, False)


def _vider(org_id):
    from oto_mcp.db import org_subscription_pool as P
    P.oublier_prets(PRETEUR, _F)


def _quitter_le_pool(org_id):
    from oto_mcp.db import org_subscription_pool as P
    P.poser_mode(org_id, _F, P.PERSONNEL, ADMIN)


def _deconnecter_le_preteur(org_id):
    from oto_mcp.db import user_subscriptions as US
    US.marquer_statut(PRETEUR, _F, "needs_login")


# ── 1. en pool, tout s'éteint ─────────────────────────────────────────────────

@pytest.mark.parametrize("geste", [_console, _rest], ids=["mcp", "rest"])
def test_en_pool_tous_les_modeles_de_cle_s_eteignent(org, geste):
    """⚠️ LE banc du lot, sur les deux faces."""
    for model in CLAUDE:
        rendu = geste(org, model, False)
    assert rendu["disabled"] == sorted(CLAUDE)
    defaut, modeles = _propose(org)
    assert runner_models.famille(defaut) == _F, "une nouvelle pose reste proposée"
    assert all(modeles[m]["allowed"] is False for m in CLAUDE)
    assert not any("disabled" in m for m in modeles.values() if m["family"] == _F)


def test_l_abonnement_reste_posable_et_la_cle_refusee(org):
    from oto_mcp.capabilities import _abonnement, _modele
    _tout_eteindre(org)
    defaut, _ = _propose(org)
    _modele.exige_modele_permis(org, defaut)
    _abonnement.exiger_a_la_pose(ADMIN, None, _F, org_id=org)
    for model in CLAUDE:
        with pytest.raises(AuthzDenied) as e:
            _modele.exige_modele_permis(org, model)
        assert e.value.code == "model_disabled"


def test_un_preteur_au_plafond_compte(org):
    """Un plafond tombe à son échéance : il ne reverrouille pas le modèle payant."""
    from datetime import datetime, timedelta, timezone
    from oto_mcp.db import user_subscriptions as US
    US.marquer_statut(PRETEUR, _F, "paused_limit", epuise=True,
                      limit_reset_at=datetime.now(timezone.utc) + timedelta(hours=3))
    _tout_eteindre(org)


def test_l_abonnement_ne_se_bascule_toujours_pas(org):
    with pytest.raises(AuthzDenied) as e:
        _console(org, runner_models.MODELES_PERSONNELS[0], False)
    assert (e.value.status, e.value.code) == (400, "unknown_model")


# ── 2. partout ailleurs, rien ne change ──────────────────────────────────────

@pytest.mark.parametrize("avant", [_quitter_le_pool, _vider, _deconnecter_le_preteur])
def test_hors_pool_ou_pool_vide_le_defaut_reste_verrouille(org, avant):
    avant(org)
    defaut, _ = _propose(org)
    assert defaut == CLAUDE[0]
    with pytest.raises(AuthzDenied) as e:
        _console(org, defaut, False)
    assert (e.value.status, e.value.code) == (409, "model_is_default")
    assert _console(org, CLAUDE[1], False)["disabled"] == [CLAUDE[1]]


def test_un_admin_sans_le_chemin_d_abonnement_garde_le_verrou(org, monkeypatch):
    """Son écran lui propose un modèle de clé : la garde protège CE défaut-là."""
    from oto_mcp.capabilities import _abonnement
    monkeypatch.setattr(_abonnement, "ouvert", lambda sub: False)
    with pytest.raises(AuthzDenied) as e:
        _console(org, CLAUDE[0], False)
    assert e.value.code == "model_is_default"


# ── 3. après coup : rien ne se rallume ───────────────────────────────────────

@pytest.mark.parametrize("apres", [_vider, _quitter_le_pool, _deconnecter_le_preteur])
def test_le_pool_perdu_ne_rallume_rien(org, apres):
    from oto_mcp import db
    from oto_mcp.capabilities import _modele
    _tout_eteindre(org)
    apres(org)
    defaut, modeles = _propose(org)
    assert defaut is None, "aucun défaut, jamais un modèle éteint"
    assert db.modeles_eteints.eteints(org) == sorted(CLAUDE)
    assert all(modeles[m]["allowed"] is False for m in CLAUDE)
    with pytest.raises(AuthzDenied):
        _modele.exige_modele_permis(org, CLAUDE[0])


def test_le_pool_perdu_propose_un_modele_encore_allume(org, servies):
    """Une autre famille servie que l'admin a laissée allumée : elle est proposée."""
    servies.append("openrouter")
    _tout_eteindre(org)
    assert runner_models.famille(_propose(org)[0]) == _F
    _vider(org)
    assert _propose(org)[0] == OUVERTS[0]


def test_rallumer_reste_un_geste_d_admin(org):
    """Pool vidé, tout éteint : l'admin peut rallumer un modèle, et il redevient le défaut."""
    _tout_eteindre(org)
    _vider(org)
    _console(org, CLAUDE[1], True)
    assert _propose(org)[0] == CLAUDE[1]


def test_un_travail_replie_sur_un_modele_eteint_est_arrete_a_la_remise(org, monkeypatch):
    """Le repli d'un abonnement stampe le modèle de clé dans le travail : la remise juge
    ce modèle-là, avant toute clé."""
    from oto_mcp.capabilities import _modele, runner_jobs
    _tout_eteindre(org)
    _vider(org)
    monkeypatch.setattr(runner_jobs, "_refuser_sans_cle", lambda job, qui, raison: raison)
    monkeypatch.setattr(runner_jobs, "_cle_de_modele",
                        lambda *a, **k: pytest.fail("aucune clé ne doit être cherchée"))
    vers = runner_models.repli_api("sub:sonnet")
    job = {"id": 1, "org_id": org, "sub": ADMIN,
           "payload": {**runner_models.charge(vers), "_plateforme": {"repli": {
               "from_model": "sub:sonnet", "from_family": _F,
               "to_model": vers, "to_family": "anthropic"}}}}
    assert runner_jobs._avec_cle(job, "anthropic", "w", worker=True) == (
        _modele.RAISON_MODELE_ETEINT)


def test_un_travail_sans_modele_ne_prend_aucun_defaut(org, monkeypatch):
    from oto_mcp.capabilities import runner_jobs
    monkeypatch.setattr(runner_jobs, "_refuser_sans_cle", lambda job, qui, raison: raison)
    job = {"id": 2, "org_id": org, "sub": ADMIN, "payload": {}}
    assert runner_jobs._avec_cle(job, "anthropic", "w", worker=True) == (
        runner_jobs._SANS_MODELE)


# ── 4. Claude sur les comptes des membres seulement (`claude_plans_only`) ─────

def _reserver_aux_comptes(org_id, actif):
    from oto_mcp.capabilities import org_console as oc
    from oto_mcp.capabilities._types import ResolvedCtx
    return oc._org_settings(
        ResolvedCtx(sub=ADMIN, org_id=org_id, role="org_admin"),
        oc.OrgSettingsInput(op="set", domain="models", org_id=org_id,
                            claude_plans_only=actif))


def test_un_seul_interrupteur_ferme_tout_claude_payant(org, servies):
    """Même effet que les éteindre un par un ; le reste du catalogue n'y perd rien."""
    from oto_mcp.capabilities import _modele
    servies.append("openrouter")
    rendu = _reserver_aux_comptes(org, True)
    assert rendu == {"org_id": org, "disabled": [], "claude_plans_only": True,
                     "awaiting_choice": [M.A_CHOISIR], "notices": {M.A_CHOISIR: M.AVERTISSEMENT},
                     "agents_on_paid_claude": {"count": 0, "ids": []}}
    defaut, modeles = _propose(org)
    assert runner_models.famille(defaut) == _F
    assert all(modeles[m]["allowed"] is False and modeles[m]["disabled"] for m in CLAUDE)
    assert not any("disabled" in modeles[m] for m in OUVERTS)
    for model in CLAUDE:
        with pytest.raises(AuthzDenied) as e:
            _modele.exige_modele_permis(org, model)
        assert e.value.code == "model_disabled"
    _modele.exige_modele_permis(org, defaut)
    _modele.exige_modele_permis(org, OUVERTS[0])


def test_un_modele_claude_ajoute_plus_tard_est_ferme_aussi(org, monkeypatch):
    """⚠️ Ce que la liste d'ids ne sait pas faire."""
    from oto_mcp.capabilities import _modele
    _reserver_aux_comptes(org, True)
    modele = next(m for m in runner_models.MODELES if m.id == CLAUDE[0])
    neuf = modele._replace(id="claude-sonnet-99")
    monkeypatch.setattr(runner_models, "MODELES", (*runner_models.MODELES, neuf))
    assert _modele.modele_eteint(org, "claude-sonnet-99")


def test_rouvrir_rend_a_chaque_modele_sa_position(org):
    _console(org, CLAUDE[1], False)
    assert _reserver_aux_comptes(org, True)["disabled"] == [CLAUDE[1]]
    # Rallumer UN modèle pendant ce temps se retient, sans le rouvrir.
    assert _console(org, CLAUDE[1], True)["disabled"] == []
    assert _propose(org)[1][CLAUDE[1]]["allowed"] is False
    _console(org, CLAUDE[1], False)
    rendu = _reserver_aux_comptes(org, False)
    assert (rendu["disabled"], rendu["claude_plans_only"]) == ([CLAUDE[1]], False)
    _, modeles = _propose(org)
    assert modeles[CLAUDE[0]].get("allowed", True) and not modeles[CLAUDE[1]]["allowed"]


def test_les_agents_sur_claude_payant_sont_rendus_en_pause_compris(org):
    from oto_mcp.db._conn import _connect
    ids = []
    with _connect() as c:
        for model, actif in ((CLAUDE[0], True), (CLAUDE[1], False), ("sub:sonnet", True)):
            ids.append(c.execute(
                "INSERT INTO runner_triggers (org_id, sub, procedure, tools, model, enabled)"
                " VALUES (%s, %s, 'veille', '[]'::jsonb, %s, %s) RETURNING id",
                (org, ADMIN, model, actif)).fetchone()["id"])
    assert _reserver_aux_comptes(org, True)["agents_on_paid_claude"] == {
        "count": 2, "ids": sorted(ids[:2])}


@pytest.mark.parametrize("avant", [_quitter_le_pool, _vider, _deconnecter_le_preteur])
def test_sans_compte_prete_claude_ne_se_reserve_pas(org, avant):
    from oto_mcp import db
    avant(org)
    with pytest.raises(AuthzDenied) as e:
        _reserver_aux_comptes(org, True)
    assert (e.value.status, e.value.code) == (409, "model_is_default")
    assert db.modeles_eteints.lire(org)["claude_plans_only"] is False


@pytest.mark.parametrize("apres", [_vider, _quitter_le_pool])
def test_le_pool_perdu_ne_rouvre_pas_claude_payant(org, apres):
    _reserver_aux_comptes(org, True)
    apres(org)
    assert _propose(org)[0] is None
    assert _reserver_aux_comptes(org, True)["claude_plans_only"], "le redire reste permis"
    assert _reserver_aux_comptes(org, False)["claude_plans_only"] is False
    assert _propose(org)[0] == CLAUDE[0]


def test_un_travail_sur_claude_payant_est_arrete_a_la_remise(org, monkeypatch):
    """Le cas de l'interrupteur d'instance éteint : le repli a pris le travail, la remise
    l'arrête, avant toute clé."""
    from oto_mcp.capabilities import _modele, runner_jobs
    _reserver_aux_comptes(org, True)
    monkeypatch.setattr(runner_jobs, "_refuser_sans_cle", lambda job, qui, raison: raison)
    monkeypatch.setattr(runner_jobs, "_cle_de_modele",
                        lambda *a, **k: pytest.fail("aucune clé ne doit être cherchée"))
    job = {"id": 3, "org_id": org, "sub": ADMIN, "payload": runner_models.charge(CLAUDE[0])}
    assert runner_jobs._avec_cle(job, "anthropic", "w", worker=True) == (
        _modele.RAISON_MODELE_ETEINT)


def test_un_reglage_a_la_fois(org):
    from oto_mcp.capabilities import org_console as oc
    from oto_mcp.capabilities._types import ResolvedCtx
    with pytest.raises(AuthzDenied) as e:
        oc._org_settings(ResolvedCtx(sub=ADMIN, org_id=org, role="org_admin"),
                         oc.OrgSettingsInput(op="set", domain="models", org_id=org,
                                             model=CLAUDE[0], enabled=False,
                                             claude_plans_only=True))
    assert e.value.code == "one_setting_at_a_time"


def test_eteint_l_interrupteur_ne_change_rien_et_ne_touche_aucun_pret(org, servies):
    """Éteint par défaut : rien n'est fermé ; allumé puis éteint, les prêts restent."""
    from oto_mcp import db
    from oto_mcp.capabilities import _modele
    from oto_mcp.db._conn import _connect

    def prets():
        with _connect() as c:
            return [dict(r) for r in c.execute(
                "SELECT * FROM user_model_subscription_loans WHERE org_id = %s "
                "ORDER BY sub, famille", (org,)).fetchall()]

    avant = prets()
    assert avant, "le banc a un prêt"
    assert db.modeles_eteints.lire(org) == {"disabled": [], "claude_plans_only": False}
    assert db.modeles_eteints.ids_eteints(org) == {M.A_CHOISIR}, "il attend un choix"
    for model in set(CLAUDE) - {M.A_CHOISIR}:
        _modele.exige_modele_permis(org, model)
    _reserver_aux_comptes(org, True)
    _reserver_aux_comptes(org, False)
    assert prets() == avant
    assert db.modeles_eteints.ids_eteints(org) == {M.A_CHOISIR}


@pytest.mark.parametrize("cle_de_l_org", [True, False])
def test_l_agent_integre_suit_l_interrupteur(org, monkeypatch, cle_de_l_org):
    """Allumé : refusé et dit, même sur la clé de l'org. Éteint : il reprend."""
    from oto_mcp.capabilities.copilot import cle
    monkeypatch.setattr(cle, "_cle_de_modele",
                        lambda *a: ("sk-test" if cle_de_l_org else None, None))
    if cle_de_l_org:
        assert cle.resoudre(org, ADMIN).secret == "sk-test"
    _reserver_aux_comptes(org, True)
    with pytest.raises(cle.SansCle) as e:
        cle.resoudre(org, ADMIN)
    assert (e.value.code, e.value.statut) == ("claude_plans_only", 409)
    assert "admin" in e.value.message
    _reserver_aux_comptes(org, False)
    if cle_de_l_org:
        assert cle.resoudre(org, ADMIN).secret == "sk-test"
