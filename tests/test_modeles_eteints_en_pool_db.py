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
