"""VERS QUEL MODÈLE chaque modèle d'abonnement se replie, EN BASE (22/12/2026,
`docs/repli-cle-plateforme.md` §Vers quel modèle).

Une org choisit, pour Opus, Sonnet et Haiku, un modèle OpenRouter qui prend le relais ; un
modèle sans choix se replie au même palier chez Anthropic. Sans aucun choix, rien ne change
(`test_repli_plafond_api.py`, `test_repli_cle_plateforme.py`, `test_repli_deconnexion.py` :
inchangés). Ce que ces bancs tiennent, contre une vraie base et par le vrai chemin de
réservation (`capabilities.runner_jobs._jobs`) :

1. ce que le catalogue propose et permet ; et tout ce que `charge()` émet est rendu par un
   repli défait ;
2. qui paie : la clé `openrouter` de l'org ; sinon la clé de plateforme, au coût, sous le
   quota du jour de l'accord ;
3. chaque worker ne prend que les travaux dont l'arrivée est à son dépôt, y compris dans
   une org au choix mélangé ;
4. ce qui attend : cible éteinte, région écartée, retirée du catalogue ;
5. la prise revérifie la cible, la remise défait au lieu d'arrêter ;
6. ce qui relit le travail ensuite : la reprise d'un run, le diagnostic d'un pool.
"""
from __future__ import annotations

import os
import re
import uuid
from datetime import datetime, timedelta, timezone

import pytest

from oto_mcp import runner_models

_F = "claude_subscription"
_API, _OR = "anthropic", "openrouter"
_CLES = {_API: "sk-ant-api03-banc-modeles", _OR: "sk-or-v1-banc-modeles"}
_CLE_PLATEFORME = "sk-or-v1-plateforme-banc"
_WORKER = "worker:banc-modeles"
_OPUS, _SONNET = "deepseek/deepseek-v4-pro", "deepseek/deepseek-v4.1-flash-1017"
#: Le modèle Anthropic COURANT du palier de Sonnet, lu au catalogue : un banc qui nommerait
#: une version rougirait à la génération suivante.
_PALIER = runner_models.repli_api("sub:sonnet")
#: Le choix des bancs : la proposition du catalogue, écrite par l'org.
_TOUT = dict(runner_models.REPLI_PROPOSE)


@pytest.fixture(scope="module", autouse=True)
def _cle_maitre():
    avant = os.environ.get("OTO_MCP_MASTER_KEY")
    os.environ["OTO_MCP_MASTER_KEY"] = "9" * 64
    yield
    if avant is None:
        os.environ.pop("OTO_MCP_MASTER_KEY", None)
    else:
        os.environ["OTO_MCP_MASTER_KEY"] = avant


@pytest.fixture(scope="module")
def cle_de_plateforme(live, _cle_maitre):
    """Les deux clés de plateforme : celle d'Anthropic ne doit JAMAIS servir une org qui a
    choisi un modèle OpenRouter."""
    from oto_mcp import credentials_store
    credentials_store.set_platform_key("plateforme", _OR, _CLE_PLATEFORME, set_by="banc")
    credentials_store.set_platform_key("plateforme", _API, _CLES[_API] + "-p", set_by="banc")
    return _CLE_PLATEFORME


@pytest.fixture(autouse=True)
def permis(monkeypatch):
    monkeypatch.setenv("OTO_REPLI_CLE_PLATEFORME_PERMIS", "1")
    monkeypatch.delenv("OTO_REPLI_API_PAR_DEFAUT", raising=False)


def _personne(sub):
    from oto_mcp.db._conn import _connect
    with _connect() as conn:
        conn.execute("INSERT INTO users (sub) VALUES (%s) ON CONFLICT DO NOTHING", (sub,))
    return sub


def _org(*, modeles=_TOUT, cles=(), plateforme=False, quota=1_000_000, mode=None):
    """Une org au repli OUVERT, ses modèles de repli choisis (None = jamais réglé), ses clés déposées (`cles`), et/ou
    la clé de plateforme `openrouter` choisie et accordée sous `quota` (µ$ par jour).
    Rend `(org, demandeur)`, le demandeur au plafond."""
    from oto_mcp import credentials_store, org_store
    from oto_mcp.db import org_subscription_pool as P
    from oto_mcp.db import user_subscriptions as US
    n = "rf-" + uuid.uuid4().hex[:8]
    admin, dem = _personne(f"{n}-admin"), _personne(f"{n}-dem")
    oid = org_store.create_org(f"Org {n}", created_by=admin)
    org_store.add_org_member(oid, admin, "org_admin")
    org_store.add_org_member(oid, dem, "org_member")
    P.set_repli_api(oid, _F, True, admin)
    if mode:
        P.poser_mode(oid, _F, mode, admin)
    if modeles is not None:
        P.set_repli_modeles(oid, _F, modeles, admin)
    for c in cles:
        credentials_store.set_credential("org", str(oid), c, _CLES[c])
    if plateforme:
        P.set_repli_cle_plateforme(oid, _F, True, admin)
        credentials_store.platform_grant(_OR, f"org:{oid}", daily_quota=quota)
    US.upsert_sandbox(dem, _F, f"sandbox-{dem}")
    US.marquer_statut(dem, _F, "paused_limit", ok=False, epuise=True,
                      limit_reset_at=datetime.now(timezone.utc) + timedelta(hours=1))
    return oid, dem


def _travail(org, sub, model="sub:sonnet", **charge):
    from oto_mcp import db
    from oto_mcp.db._conn import _connect
    with _connect() as conn:
        conn.execute("INSERT INTO user_model_subscription_orgs "
                     "(sub, famille, org_id, subscription_id) "
                     "SELECT ab.sub, ab.famille, %s, ab.id FROM user_model_subscriptions ab "
                     "WHERE ab.sub = %s AND ab.famille = %s ON CONFLICT DO NOTHING",
                     (org, sub, _F))
    return db.enqueue_job(org, "start", sub=sub, payload={
        "procedure": "p", "model": model, "model_family": _F, **charge})["id"]


def _worker(op, **champs):
    from oto_mcp.capabilities import runner_jobs as RJ
    from oto_mcp.capabilities._types import ResolvedCtx
    return RJ._jobs(ResolvedCtx(sub=_WORKER, org_id=None, platform_worker=True),
                    RJ.JobsInput(op=op, **champs))


def _reserver(orgs, depot=_OR, mesure=True):
    return _worker("claim", provider=depot, org_ids=list(orgs), meters_usage=mesure)["job"]


def _etat(jid):
    from oto_mcp.db._conn import _connect
    with _connect() as conn:
        return dict(conn.execute("SELECT status, attempts, payload FROM runner_jobs "
                                 "WHERE id = %s", (jid,)).fetchone())


def _attend(jid, model="sub:sonnet"):
    """Le travail ATTEND son abonnement : en file, aucune tentative comptée."""
    e = _etat(jid)
    assert (e["status"], e["attempts"]) == ("pending", 0), e
    assert (e["payload"]["model"], e["payload"]["model_family"]) == (model, _F)
    assert "repli" not in (e["payload"].get("_plateforme") or {})
    assert "providers" not in e["payload"]


def _maintenant(jid):
    """Un repli défait revient en file dans une minute : le rendre dû tout de suite."""
    from oto_mcp.db._conn import _connect
    with _connect() as conn:
        conn.execute("UPDATE runner_jobs SET due_at = NOW() WHERE id = %s", (jid,))


def _ecarter_la_chine(oid, permise=False):
    from oto_mcp.db import regions_de_modeles
    assert regions_de_modeles.poser_chine_permise(oid, permise)


# ── 1. la correspondance et la charge ───────────────────────────────────────

def test_chaque_modele_d_abonnement_a_une_proposition_permise():
    assert set(runner_models.REPLI_PROPOSE) == set(runner_models.MODELES_PERSONNELS)
    assert set(runner_models.REPLI_PROPOSE.values()) <= set(
        runner_models.MODELES_DE_REPLI_AU_CHOIX)
    assert {runner_models.famille(m)
            for m in runner_models.MODELES_DE_REPLI_AU_CHOIX} == {_OR}


def test_le_meme_palier_reste_la_regle_et_chaque_depot_connait_ses_arrivees():
    palier = runner_models.repli_au_meme_palier()
    assert palier == {m: runner_models.repli_api(m)
                      for m in runner_models.MODELES_PERSONNELS}
    # L'Opus d'avant en plus : l'arrivée d'une org sur sa clé qui n'a pas choisi le neuf.
    assert set(runner_models.arrivees_de_repli(_API)) == {*palier.values(),
                                                          "claude-opus-5-5"}
    assert runner_models.arrivees_de_repli(_OR) == runner_models.MODELES_DE_REPLI_AU_CHOIX
    for ailleurs in ("mistral", None):
        assert runner_models.arrivees_de_repli(ailleurs) == ()
        assert runner_models.familles_de_repli(ailleurs) == frozenset()


def _version(modele, palier):
    """`(majeure, mineure)` de `claude-<palier>-<majeure>[-<mineure>]`. Lève sur tout autre
    id : une version devinée laisserait passer un repli vers un modèle dépassé."""
    m = re.fullmatch(rf"claude-{re.escape(palier)}-(\d{{1,2}})(?:-(\d{{1,2}}))?", modele)
    if not m:
        raise ValueError(f"version illisible dans l'id `{modele}` (palier `{palier}`) : "
                         "apprendre cette forme à `_version`")
    return int(m[1]), int(m[2] or 0)


def _exiger_le_plus_recent_de_chaque_palier():
    for source in runner_models.MODELES_PERSONNELS:
        palier = source.split(":", 1)[1]
        versions = {m.id: _version(m.id, palier) for m in runner_models.MODELES
                    if m.family == _API and palier in m.id}
        assert versions, f"aucun modèle Anthropic au palier `{palier}`"
        recent, servi = max(versions, key=versions.get), runner_models.repli_api(source)
        assert servi == recent, (
            f"`{source}` se replie sur `{servi}` alors que `{recent}` est au catalogue : "
            "placer le plus récent AVANT dans `MODELES`")


def _catalogue_avec(monkeypatch, modele, *, en_tete):
    """Le catalogue, plus un modèle Anthropic `modele`."""
    neuf = runner_models.Modele(modele, modele, _API)
    monkeypatch.setattr(runner_models, "MODELES", (
        (neuf, *runner_models.MODELES) if en_tete else (*runner_models.MODELES, neuf)))
    monkeypatch.setitem(runner_models._PAR_ID, modele, neuf)


def test_le_repli_va_au_modele_claude_le_plus_recent_de_chaque_palier():
    _exiger_le_plus_recent_de_chaque_palier()


@pytest.mark.parametrize("source", runner_models.MODELES_PERSONNELS)
def test_un_modele_plus_recent_range_apres_l_ancien_se_voit(monkeypatch, source):
    """La preuve que la garde mord : `repli_api` prend le premier du palier, donc un modèle
    neuf ajouté en fin de liste ne prend pas le relais. La mineure à deux chiffres se
    compare en nombre (5-10 après 5-9), pas en texte."""
    palier = source.split(":", 1)[1]
    majeure, _ = _version(runner_models.repli_api(source), palier)
    neuf = f"claude-{palier}-{majeure}-10"
    with monkeypatch.context() as m:
        _catalogue_avec(m, neuf, en_tete=False)
        with pytest.raises(AssertionError, match=neuf):
            _exiger_le_plus_recent_de_chaque_palier()
    with monkeypatch.context() as m:
        _catalogue_avec(m, neuf, en_tete=True)
        _exiger_le_plus_recent_de_chaque_palier()


def test_les_versions_se_comparent_en_nombres_et_un_id_illisible_leve(monkeypatch):
    ids = ["claude-opus-5-10", "claude-opus-5-6", "claude-opus-5-5", "claude-opus-5",
           "claude-opus-4-5"]
    assert sorted(ids, key=lambda i: _version(i, "opus"), reverse=True) == ids
    for illisible in ("claude-opus-latest", "claude-opus-5-20261222", "claude-5-opus"):
        with monkeypatch.context() as m:
            _catalogue_avec(m, illisible, en_tete=False)
            with pytest.raises(ValueError, match=illisible):
                _exiger_le_plus_recent_de_chaque_palier()


def test_la_region_ecartee_se_lit_comme_a_la_remise(monkeypatch):
    """`MODELES_EN_CHINE` (le SQL du repli) et `region_bloquee` (la remise) : une règle."""
    from oto_mcp import db
    from oto_mcp.capabilities import _modele
    monkeypatch.setattr(db.regions_de_modeles, "chine_permise", lambda org_id: False)
    assert runner_models.MODELES_EN_CHINE
    assert set(runner_models.MODELES_EN_CHINE) == {
        m.id for m in runner_models.MODELES if _modele.region_bloquee(1, m.id)}


def test_un_repli_defait_retire_tout_ce_que_charge_emet():
    """`_CHARGE_DU_MODELE` couvre chaque clé que `runner_models.charge` peut poser : une
    clé oubliée resterait sur le travail d'abonnement rendu."""
    from oto_mcp.db import runner_jobs as DBRJ
    emises = set()
    for m in runner_models.MODELES:
        for effort in (None, *runner_models.efforts_admis(m.id)):
            emises |= set(runner_models.charge(m.id, effort))
    assert {"providers", "effort"} <= emises
    assert emises | {"max_tokens"} == set(DBRJ._CHARGE_DU_MODELE)


# ── 2. qui paie ─────────────────────────────────────────────────────────────

@pytest.mark.parametrize("model, attendu", [("sub:opus", _OPUS), ("sub:sonnet", _SONNET),
                                            ("sub:haiku", _SONNET)])
def test_la_cle_openrouter_de_l_org_paie_l_equivalent(live, model, attendu):
    from oto_mcp import db
    oid, dem = _org(cles=[_OR])
    jid = _travail(oid, dem, model=model)

    job = _reserver([oid])

    assert job is not None and job["id"] == jid
    assert job["model_key"] == _CLES[_OR] and "meter_usage" not in job
    charge = runner_models.charge(attendu)
    assert {k: job["payload"].get(k) for k in charge} == charge, "hôtes épinglés compris"
    assert job["payload"]["max_tokens"] == db.REPLI_MAX_TOKENS, "mêmes bornes"
    repli = _etat(jid)["payload"]["_plateforme"]["repli"]
    assert (repli["from_model"], repli["to_model"], repli["to_family"]) == (
        model, attendu, _OR)
    assert db.payeur_du_repli(repli) == "cle_org"


def test_la_cle_de_plateforme_paie_au_cout_et_l_usage_se_lit(cle_de_plateforme):
    """De bout en bout, par les verbes du worker : servi sur la clé partagée, le tour
    journalisé au coût et débité du quota de l'accord, l'usage lu `cle_plateforme` sous le
    modèle qui a tourné. Aucun barème posé : au coût, il n'en faut pas."""
    from oto_mcp import access, db
    oid, dem = _org(plateforme=True)
    jid = _travail(oid, dem)

    job = _reserver([oid])

    assert job is not None and job["id"] == jid
    assert job["model_key"] == cle_de_plateforme and job["meter_usage"] is True
    plateforme = _etat(jid)["payload"]["_plateforme"]
    assert plateforme["repli"]["payeur"] == "cle_plateforme"
    assert plateforme["cle_partagee"] == {"depot": _OR, "mode": "platform", "tentative": 1}

    usage = {"model": _SONNET, "usage_input": 1200, "usage_output": 300,
             "usage_cache_read": 0, "usage_cache_write": 0}
    assert _worker("reserve", job_id=jid, turn=0, max_tokens=16000)["held"] is False
    m = _worker("meter", job_id=jid, turn=0, result={**usage, "usage_cost_usd": 0.0005})
    assert (m["metered"], m["microdollars"]) == (True, 500)
    assert access.usage_today(dem, _OR) == 500, "débité du quota de l'accord"
    assert _worker("complete", job_id=jid, ok=True, result=usage)["status"] == "done"
    assert [(l["paye_par"], l["modele"], l["sortie"])
            for l in db.jetons_des_travaux(oid, 1)] == [("cle_plateforme", _SONNET, 300)]


def _depenser(dem, oid, microdollars):
    from oto_mcp import access
    from oto_mcp.capabilities import _cle_exigee
    with _cle_exigee._au_nom_du_travail(oid, dem):
        access.debiter_plateforme(dem, _OR, microdollars)


def test_un_quota_atteint_fait_attendre(cle_de_plateforme):
    oid, dem = _org(plateforme=True, quota=1000)
    jid = _travail(oid, dem)
    _depenser(dem, oid, 1000)

    assert _reserver([oid]) is None
    _attend(jid)


def test_un_quota_atteint_ou_illisible_a_la_remise_defait(cle_de_plateforme, monkeypatch):
    """Entre la prise et la remise, le quota s'épuise ou ne se lit plus : défait, jamais
    arrêté — et la prise suivante ne le reprend pas (même lecture)."""
    from oto_mcp.capabilities import _cle_exigee
    from oto_mcp.capabilities import runner_jobs as RJ

    def illisible(*a):
        raise RuntimeError("base injoignable")
    for lecture, mot in ((lambda *a: {"used": 9, "limit": 9}, "9/9"), (illisible, "illisible")):
        oid, dem = _org(plateforme=True)
        jid = _travail(oid, dem)
        with monkeypatch.context() as m:
            m.setattr(RJ, "plateforme_paie_le_repli", lambda *a, **k: True)
            m.setattr(_cle_exigee, "quota_partage_atteint", lecture)
            assert _reserver([oid]) is None
        _attend(jid)
        assert mot in _etat(jid)["payload"]["_plateforme"]["repli_defait"]["raison"]
        _maintenant(jid)
        with monkeypatch.context() as m:
            m.setattr(_cle_exigee, "quota_partage_atteint", lecture)
            assert _reserver([oid]) is None
            m.setattr(RJ.db, "defaire_le_repli",
                      lambda *a, **k: pytest.fail("repris puis défait : une boucle"))
            assert _reserver([oid]) is None


def test_ce_que_la_plateforme_ne_paie_pas_attend(cle_de_plateforme):
    """Sans accord, sur un worker qui ne mesure pas, ou quand chaque personne règle ses
    crédits (le journal au coût nomme le demandeur) : le travail attend."""
    from oto_mcp import credentials_store
    from oto_mcp.access import credits
    from oto_mcp.db import credits as db_credits
    from oto_mcp.db import org_subscription_pool as P
    sans_accord, dem = _org()
    P.set_repli_cle_plateforme(sans_accord, _F, True, "banc")
    credentials_store.platform_grant(_API, f"org:{sans_accord}")
    j1 = _travail(sans_accord, dem)
    accordee, dem2 = _org(plateforme=True)
    j2 = _travail(accordee, dem2)
    assert _reserver([sans_accord]) is None and _reserver([sans_accord], _API) is None
    assert _reserver([accordee], mesure=False) is None
    db_credits.poser_mode(accordee, "person")
    credits.oublier()
    assert _reserver([accordee]) is None
    _attend(j1)
    _attend(j2)


# ── 3. chaque worker ne prend que les orgs qui ont choisi son dépôt ─────────

def test_un_worker_anthropic_ne_prend_jamais_un_travail_envoye_chez_openrouter(live):
    """L'org a AUSSI une clé `anthropic` : elle ne paie pas ce repli, même sans clé
    `openrouter` déposée."""
    oid, dem = _org(cles=[_API])
    jid = _travail(oid, dem)
    assert _reserver([oid], _API) is None and _reserver([oid], _OR) is None
    _attend(jid)


@pytest.mark.parametrize("modeles", [None, {}, {"sub:opus": _OPUS}])
def test_un_worker_openrouter_ne_prend_rien_sans_choix_pour_ce_modele(live, modeles):
    oid, dem = _org(modeles=modeles, cles=[_API, _OR])
    jid = _travail(oid, dem)

    assert _reserver([oid], _OR) is None
    _attend(jid)
    job = _reserver([oid], _API)
    assert job["id"] == jid and job["payload"]["model"] == _PALIER
    assert job["model_key"] == _CLES[_API]


def test_un_choix_melange_partage_les_travaux_entre_les_deux_workers(live):
    """Opus chez OpenRouter, Sonnet au même palier : chaque worker prend le sien, sur la
    clé de SON dépôt. Un seul repli vole par forfait : l'un après l'autre."""
    from oto_mcp import db
    oid, dem = _org(modeles={"sub:opus": _OPUS}, cles=[_API, _OR])
    sonnet = _travail(oid, dem)
    opus = _travail(oid, dem, model="sub:opus")

    job = _reserver([oid], _OR)
    assert (job["id"], job["payload"]["model"]) == (opus, _OPUS)
    assert job["model_key"] == _CLES[_OR]
    assert _reserver([oid], _API) is None, "le forfait a déjà un repli en vol"
    _attend(sonnet)
    assert db.defaire_le_repli(opus, _WORKER, "banc")

    job = _reserver([oid], _API)
    assert (job["id"], job["payload"]["model"]) == (sonnet, _PALIER)
    assert job["model_key"] == _CLES[_API]


def test_un_choix_melange_paie_chaque_travail_sur_le_depot_de_son_arrivee(
        cle_de_plateforme):
    """Une clé `anthropic` déposée, aucune `openrouter` : Sonnet paie sur la clé de l'org,
    Opus sur la clé de plateforme `openrouter`."""
    from oto_mcp import db
    oid, dem = _org(modeles={"sub:opus": _OPUS}, cles=[_API], plateforme=True)
    opus = _travail(oid, dem, model="sub:opus")
    job = _reserver([oid], _OR)
    assert job["id"] == opus and job["model_key"] == cle_de_plateforme
    assert db.payeur_du_repli(_etat(opus)["payload"]["_plateforme"]["repli"]) == (
        "cle_plateforme")
    assert db.defaire_le_repli(opus, _WORKER, "banc")

    sonnet = _travail(oid, dem)
    job = _reserver([oid], _API)
    assert job["id"] == sonnet and job["model_key"] == _CLES[_API]
    assert db.payeur_du_repli(_etat(sonnet)["payload"]["_plateforme"]["repli"]) == "cle_org"


def test_l_arrivee_se_filtre_avant_la_limite(live):
    """Trente travaux plus anciens d'une org repliée chez OpenRouter ne cachent pas, au
    worker Anthropic, celui d'une org qui n'a rien choisi."""
    from oto_mcp.db._conn import _connect
    ailleurs, dem = _org(cles=[_API, _OR])
    for _ in range(30):
        _travail(ailleurs, dem)
    with _connect() as conn:
        conn.execute("UPDATE runner_jobs SET due_at = NOW() - interval '1 hour' "
                     "WHERE org_id = %s", (ailleurs,))
    payeuse, dem2 = _org(modeles=None, cles=[_API])
    jid = _travail(payeuse, dem2)
    assert _reserver([ailleurs, payeuse], _API)["id"] == jid


def test_interrupteur_eteint_le_choix_est_ignore(live, monkeypatch):
    """Comme `repli_quand` : l'instance qui referme rend le repli d'avant."""
    from oto_mcp.db import org_subscription_pool as P
    oid, dem = _org(cles=[_API, _OR])
    jid = _travail(oid, dem)
    monkeypatch.delenv("OTO_REPLI_CLE_PLATEFORME_PERMIS")
    assert P.modele_de_repli(oid, _F, "sub:sonnet") == _PALIER
    assert _reserver([oid], _OR) is None
    assert _reserver([oid], _API)["id"] == jid


@pytest.mark.parametrize("modeles", [None, {"sub:opus": _OPUS}])
def test_un_claude_plus_recent_prend_le_relais_sans_aucune_ecriture(live, monkeypatch,
                                                                    modeles):
    """« Le même palier » ne se fige nulle part : le réglage d'avant garde null, et le
    modèle se résout à la prise. Un Sonnet ajouté au catalogue APRÈS le réglage est servi
    par la lecture et pris par le travail, sans que l'org réécrive rien."""
    from oto_mcp.capabilities.orgs import model_subscriptions as MS
    from oto_mcp.db import org_subscription_pool as P
    oid, dem = _org(modeles=modeles, cles=[_API])
    jid = _travail(oid, dem)
    avant = P.get_mode(oid, _F)
    assert "claude-" not in str(avant["repli_modeles"])
    assert MS._repli_modeles_servi(oid, _F)["same_tier_models"]["sub:sonnet"] == _PALIER

    _catalogue_avec(monkeypatch, "claude-sonnet-99", en_tete=True)

    servi = MS._repli_modeles_servi(oid, _F)
    assert servi["same_tier_models"]["sub:sonnet"] == "claude-sonnet-99"
    assert servi["fallback_models"]["sub:sonnet"] is None
    job = _reserver([oid], _API)
    assert (job["id"], job["payload"]["model"]) == (jid, "claude-sonnet-99")
    assert P.get_mode(oid, _F) == avant, "aucune écriture du réglage"


# ── 4. ce qui attend : jamais un autre modèle, jamais Anthropic ─────────────

def test_un_equivalent_eteint_fait_attendre_ce_modele_seul(live):
    from oto_mcp.db import modeles_eteints
    oid, dem = _org(cles=[_API, _OR])
    opus = _travail(oid, dem, model="sub:opus")
    assert modeles_eteints.poser(oid, _OPUS, allume=False)

    assert _reserver([oid]) is None and _reserver([oid], _API) is None
    _attend(opus, "sub:opus")

    sonnet = _travail(oid, dem)
    assert _reserver([oid])["id"] == sonnet, "l'équivalent de Sonnet, lui, est allumé"


def test_une_region_ecartee_fait_attendre(live):
    oid, dem = _org(cles=[_API, _OR])
    jid = _travail(oid, dem)
    _ecarter_la_chine(oid)
    assert _reserver([oid]) is None and _reserver([oid], _API) is None
    _attend(jid)
    _ecarter_la_chine(oid, permise=True)
    assert _reserver([oid])["id"] == jid


def test_un_equivalent_retire_du_catalogue_fait_attendre(live, monkeypatch):
    oid, dem = _org(cles=[_API, _OR])
    jid = _travail(oid, dem, model="sub:opus")
    monkeypatch.delitem(runner_models._PAR_ID, _OPUS)
    monkeypatch.setattr(runner_models, "MODELES_DE_REPLI_AU_CHOIX", tuple(
        m for m in runner_models.MODELES_DE_REPLI_AU_CHOIX if m != _OPUS))
    assert _reserver([oid]) is None and _reserver([oid], _API) is None
    _attend(jid, "sub:opus")


# ── 5. la prise revérifie, la remise défait ─────────────────────────────────

def _prendre(jid, modele):
    from oto_mcp import db
    from oto_mcp.capabilities import _abonnement
    return db.claim_fallback_job(jid, "w-course", modele, runner_models.famille(modele),
                                 _abonnement.DEFAUT_LIMITE_PCT)


@pytest.mark.parametrize("avant, apres", [
    (_SONNET, _PALIER), (_PALIER, _SONNET),
    # Même fournisseur, autre modèle : c'est la CIBLE qui se revérifie, pas le dépôt.
    (_SONNET, _OPUS)])
def test_un_choix_change_entre_la_lecture_et_la_prise_gagne(live, avant, apres):
    from oto_mcp import db
    from oto_mcp.capabilities import _abonnement
    from oto_mcp.db import org_subscription_pool as P

    def choix(modele):
        return {} if modele == _PALIER else {"sub:sonnet": modele}
    oid, dem = _org(modeles=choix(avant), cles=[_API, _OR])
    jid = _travail(oid, dem)
    (cand,) = db.candidats_repli_abonnement(None, [oid], frozenset({_F}),
                                            runner_models.famille(avant),
                                            _abonnement.DEFAUT_LIMITE_PCT)
    assert (cand["id"], cand["to_model"], cand["deposee"]) == (jid, avant, True)

    P.set_repli_modeles(oid, _F, choix(apres), "banc")

    assert _prendre(jid, avant) is None
    _attend(jid)
    assert _prendre(jid, apres)["id"] == jid


def test_l_instance_refermee_entre_la_lecture_et_la_prise_gagne(live, monkeypatch):
    oid, dem = _org(cles=[_API, _OR])
    jid = _travail(oid, dem)
    monkeypatch.delenv("OTO_REPLI_CLE_PLATEFORME_PERMIS")
    assert _prendre(jid, _SONNET) is None
    _attend(jid)


def test_une_region_ecartee_entre_la_lecture_et_la_prise_gagne(live):
    oid, dem = _org(cles=[_OR])
    jid = _travail(oid, dem)
    _ecarter_la_chine(oid)
    assert _prendre(jid, _SONNET) is None
    _attend(jid)


@pytest.mark.parametrize("cause", ["region", "eteint", "retire"])
@pytest.mark.parametrize("payeur", ["org", "plateforme"])
def test_un_modele_refuse_apres_la_prise_se_defait_au_lieu_d_arreter(
        cle_de_plateforme, monkeypatch, cause, payeur):
    """L'org l'écarte entre la prise et la remise : le travail retrouve son abonnement, sa
    charge à l'octet, et la prise ne le reprend pas."""
    from oto_mcp import db
    from oto_mcp.db import modeles_eteints
    oid, dem = _org(cles=[_OR] if payeur == "org" else (), plateforme=payeur != "org")
    jid = _travail(oid, dem, max_tokens=1234)
    avant = _etat(jid)["payload"]
    vraie = db.repli_disponible

    def puis_ecarte(*a, **k):
        pris = vraie(*a, **k)
        if cause == "region":
            _ecarter_la_chine(oid)
        elif cause == "eteint":
            modeles_eteints.poser(oid, _SONNET, allume=False)
        else:
            monkeypatch.delitem(runner_models._PAR_ID, _SONNET)
            monkeypatch.setattr(runner_models, "MODELES_DE_REPLI_AU_CHOIX", tuple(
                m for m in runner_models.MODELES_DE_REPLI_AU_CHOIX if m != _SONNET))
        return pris
    monkeypatch.setattr(db, "repli_disponible", puis_ecarte)
    assert _reserver([oid]) is None
    monkeypatch.setattr(db, "repli_disponible", vraie)

    _attend(jid)
    apres = _etat(jid)["payload"]
    defait = apres.pop("_plateforme")["repli_defait"]
    avant.pop("_plateforme", None)
    assert apres == avant, "la charge d'avant, `providers` compris"
    assert {"region": "model_region_blocked", "eteint": "model_disabled",
            "retire": "inconnu du catalogue"}[cause] in defait["raison"]
    _maintenant(jid)
    assert _reserver([oid]) is None
    _attend(jid)


def test_un_repli_anthropic_refuse_a_la_remise_garde_l_arret_d_avant(live, monkeypatch):
    """Sans le réglage, la remise est celle d'avant, à l'identique : arrêté, raison
    écrite — le défaire est propre au repli vers un modèle choisi."""
    from oto_mcp import db
    from oto_mcp.db import modeles_eteints
    oid, dem = _org(modeles=None, cles=[_API])
    jid = _travail(oid, dem)
    vraie = db.repli_disponible

    def puis_eteint(*a, **k):
        pris = vraie(*a, **k)
        modeles_eteints.poser(oid, _PALIER, allume=False)
        return pris
    monkeypatch.setattr(db, "repli_disponible", puis_eteint)
    assert _reserver([oid], _API)["delegation_refusee"]
    assert _etat(jid)["status"] == "failed"


# ── 6. ce qui relit le travail ensuite ──────────────────────────────────────

def test_la_reprise_d_un_run_replie_garde_son_modele_et_ses_hotes(live):
    from oto_mcp import db
    from oto_mcp.db._conn import _connect
    oid, dem = _org(cles=[_OR])
    jid = _travail(oid, dem)
    assert _reserver([oid])["id"] == jid
    run_id = f"r-{uuid.uuid4().hex[:8]}"
    with _connect() as conn:
        conn.execute("INSERT INTO runs (run_id, sub, org_id, label) VALUES (%s, %s, %s, %s)",
                     (run_id, dem, oid, "banc"))
    assert db.bind_job_run(jid, _WORKER, run_id)
    assert db.modele_du_run(run_id, oid) == runner_models.charge(_SONNET)


def test_des_hotes_changes_au_catalogue_ne_contredisent_pas_un_run_detache(live):
    """Deux travaux détachés du même run, même modèle, hôtes épinglés différents : la
    reprise garde ceux du premier, elle ne lève pas."""
    from psycopg.types.json import Jsonb

    from oto_mcp import db
    from oto_mcp.db._conn import _connect
    oid, dem = _org()
    run_id = f"r-{uuid.uuid4().hex[:8]}"
    for hotes in (["premier"], ["second"]):
        with _connect() as conn:
            conn.execute(
                "INSERT INTO runner_jobs (org_id, kind, sub, payload) "
                "VALUES (%s, 'start', %s, %s)",
                (oid, dem, Jsonb({**runner_models.charge(_SONNET), "providers": hotes,
                                  "_plateforme": {"runs_detaches": [{"run_id": run_id}]}})))
    assert db.modele_du_run(run_id, oid)["providers"] == ["premier"]


def test_le_diagnostic_d_un_pool_nomme_le_depot_choisi(live, monkeypatch):
    from oto_mcp import credentials_store
    from oto_mcp.capabilities import _abonnement
    from oto_mcp.db import org_subscription_pool as P
    oid, dem = _org(cles=[_API], mode="pool")
    P.poser_prets(dem, _F, [oid])

    def raison():
        return _abonnement.raison_de_peremption(dem, oid, _F, {"families": [_F]},
                                                modele="sub:sonnet")
    assert "aucune clé `openrouter` déposée" in raison()
    P.set_repli_cle_plateforme(oid, _F, True, "banc")
    assert "quota du jour" in raison() and "barème" not in raison()
    credentials_store.set_credential("org", str(oid), _OR, _CLES[_OR])
    assert "openrouter" not in raison()
    _ecarter_la_chine(oid)
    assert f"`{_SONNET}`" in raison() and "écartée" in raison()
    monkeypatch.delenv("OTO_REPLI_CLE_PLATEFORME_PERMIS")
    assert "openrouter" not in raison()


# ── le réglage, en base ─────────────────────────────────────────────────────

@pytest.mark.parametrize("declare, attendu", [(None, False), ("1", True)])
def test_une_ligne_nee_du_reglage_ne_choisit_rien_d_autre(live, monkeypatch, declare,
                                                          attendu):
    from oto_mcp import org_store
    from oto_mcp.db import org_subscription_pool as P
    if declare:
        monkeypatch.setenv("OTO_REPLI_API_PAR_DEFAUT", declare)
    admin = _personne("rf-" + uuid.uuid4().hex[:8])
    oid = org_store.create_org(f"Org {admin}", created_by=admin)
    assert P.modele_de_repli(oid, _F, "sub:opus") == runner_models.repli_api("sub:opus")

    P.set_repli_modeles(oid, _F, {"sub:opus": _OPUS}, admin)

    ligne = P.get_mode(oid, _F)
    assert (ligne["mode"], ligne["repli_api"], ligne["repli_quand"],
            ligne["repli_cle_plateforme"], ligne["updated_by"]) == (
        None, attendu, "plafond", False, None)
    assert (ligne["repli_modeles"], ligne["repli_modeles_by"]) == (
        {"sub:opus": _OPUS}, admin)
    assert P.modele_de_repli(oid, _F, "sub:sonnet") == _PALIER
    for faux in ({"sub:sonnet": _PALIER}, {_PALIER: _OPUS}):
        with pytest.raises(ValueError):
            P.set_repli_modeles(oid, _F, faux, admin)


# ── 7. la tentative d'avant, la suivante, et la suite du fil ────────────────

#: Les tours d'un fil, `(rôle, brut)`, tels que le worker d'abonnement les appose : l'ordre,
#: puis ce que le CLI rend. `_REFUS` est le message qu'il FABRIQUE d'un plafond (aucun
#: modèle n'a répondu) ; `_TEXTE`, un vrai tour.
_ORDRE = ("user", {"role": "user", "content": "ordre"})
_REFUS = ("assistant", {"model": "<synthetic>", "role": "assistant",
                        "usage": {"input_tokens": 0, "output_tokens": 0},
                        "content": [{"type": "text", "text": "You've hit your limit"}]})
_TEXTE = ("assistant", {"model": "claude-sonnet-5-5", "role": "assistant",
                        "content": [{"type": "text", "text": "Je commence."}]})


def _apposer(run, *tours):
    from oto_mcp import db
    for role, brut in tours:
        db.append_run_message(run, role, {"text": "…"}, provider_raw=brut)


def _appel(run, oid, dem, tool="data_write"):
    """Un appel d'outil du run, au journal."""
    from oto_mcp import db
    db.insert_tool_call({"tool": tool, "sub": dem, "org_id": oid, "run_id": run,
                         "args": {}, "ok": True})


def _run_lie(jid, oid, dem, porteur=_WORKER, clos=True, fil=(_ORDRE, _REFUS)):
    """Un run ouvert par la tentative en cours, puis CLOS (le fait `run_finish`) — ou
    laissé OUVERT : le worker est mort avant de conclure, ou vit encore."""
    from oto_mcp import db
    run_id = uuid.uuid4().hex
    db.insert_run(run_id, sub=dem, org_id=oid, label="banc")
    db.insert_tool_call({"tool": "run_start", "sub": dem, "org_id": oid, "run_id": run_id,
                         "args": {}, "ok": True})
    assert db.bind_job_run(jid, porteur, run_id)
    _apposer(run_id, *fil)
    if clos:
        db.insert_tool_call({"tool": "run_finish", "sub": dem, "org_id": oid,
                             "run_id": run_id, "ok": True,
                             "args": {"run_id": run_id, "outcome": "failed"}})
    return run_id


def _au_plafond(oid, dem, model="sub:sonnet", clos=True,
                fil=(_ORDRE, _REFUS)):
    """Un travail qu'un worker d'abonnement a pris, puis rendu au plafond : son run porte
    un fil au format de Claude — par défaut, l'ordre et le refus, rien de FAIT. Rend
    `(travail, run)`."""
    from oto_mcp import db
    from oto_mcp.db._conn import _connect
    jid = _travail(oid, dem, model=model)
    with _connect() as conn:
        conn.execute("UPDATE runner_jobs SET status = 'claimed', claimed_by = 'w-abo', "
                     "attempts = 1, lease_until = NOW() + interval '5 minutes' "
                     "WHERE id = %s", (jid,))
    run = _run_lie(jid, oid, dem, "w-abo", clos, fil)
    assert db.complete_job(jid, "w-abo", False, error="plafond")["status"] == "pending"
    _maintenant(jid)
    return jid, run


def _echoue(jid):
    """La tentative repliée échoue : le travail revient en file, encore replié."""
    from oto_mcp import db
    assert db.complete_job(jid, _WORKER, False, error="panne")["status"] == "pending"
    _maintenant(jid)


def _run_du(jid):
    from oto_mcp.db._conn import _connect
    with _connect() as conn:
        return conn.execute("SELECT run_id FROM runner_jobs WHERE id = %s",
                            (jid,)).fetchone()["run_id"]


def _continuer(oid, dem, run, **charge):
    """« Continuer » sur un run, par le chemin d'enfilage réel. Rend le travail."""
    from oto_mcp import db
    from oto_mcp.capabilities import runner_jobs as RJ
    from oto_mcp.capabilities._types import ResolvedCtx
    payload = RJ.charge_et_modele(
        ResolvedCtx(sub=dem, org_id=oid),
        RJ.JobsInput(op="enqueue", kind="continue", run_id=run,
                     payload={"input": "suite", **charge}))
    return db.enqueue_job(oid, "continue", sub=dem, run_id=run, payload=payload)["id"]


def test_un_travail_refuse_avant_d_avoir_rien_fait_se_replie_sans_son_run(live):
    """Le travail qui DÉCOUVRE le plafond a déjà un run, et un fil au format de Claude :
    l'ordre et le refus. Rien n'est fait : il se replie, dans un run NEUF ; l'ancien reste
    tracé et garde SON modèle."""
    from oto_mcp import db
    oid, dem = _org(cles=[_OR])
    jid, run = _au_plafond(oid, dem)

    job = _reserver([oid])

    assert job["id"] == jid and job["run_id"] is None and _run_du(jid) is None
    (trace,) = _etat(jid)["payload"]["_plateforme"]["runs_detaches"]
    assert (trace["run_id"], trace["raison"]) == (run, "repli")
    assert db.modele_du_run(run, oid) == {"model": "sub:sonnet", "model_family": _F}, (
        "« Continuer » l'ancien run reste sur sa voie")


def _avec_un_appel(oid, dem):
    jid, run = _au_plafond(oid, dem)
    _appel(run, oid, dem)
    return jid, run


def _debut_purge(oid, dem):
    from oto_mcp.db._conn import _connect
    jid, run = _au_plafond(oid, dem)
    with _connect() as conn:
        conn.execute("DELETE FROM run_messages WHERE run_id = %s AND seq = 1", (run,))
    return jid, run


def _du_fil(*fil, clos=True):
    return lambda oid, dem: _au_plafond(oid, dem, clos=clos, fil=fil)


#: Ce qui fait d'un run un run COMMENCÉ, ou dont on ne sait pas s'il l'est.
_COMMENCES = {
    "appel-au-journal-seul": _avec_un_appel,
    "tour-de-texte": _du_fil(_ORDRE, _TEXTE, _REFUS),
    "resultat-d-outil": _du_fil(_ORDRE, ("tool", {"role": "user", "content": []}), _REFUS),
    "tour-au-brut-absent": _du_fil(_ORDRE, ("assistant", None)),
    "fil-vide-ou-purge": _du_fil(),
    "debut-du-fil-purge": _debut_purge,
    "run-encore-ouvert": _du_fil(_ORDRE, _REFUS, clos=False),
}


@pytest.mark.parametrize("cas", _COMMENCES)
def test_un_run_commence_ou_illisible_attend_claude(live, cas):
    """Un run qui a fait quelque chose, ou dont on ne peut pas l'exclure, ne change pas de
    fournisseur : le repli ne refait jamais une action. Écarté à la lecture ET à la prise."""
    oid, dem = _org(cles=[_OR])
    jid, run = _COMMENCES[cas](oid, dem)
    assert _prendre(jid, _SONNET) is None
    assert _reserver([oid]) is None
    e = _etat(jid)
    assert (e["status"], e["attempts"], e["payload"]["model"]) == ("pending", 1, "sub:sonnet")
    assert _run_du(jid) == run and "_plateforme" not in e["payload"]


def _claude_revient(dem):
    from oto_mcp.db import user_subscriptions as US
    US.marquer_statut(dem, _F, "connected", ok=True)


def _par_claude(oid):
    from oto_mcp import db
    return db.claim_next_job(None, "w-abo", depot=_F, famille_seule=True, org_ids=[oid])


@pytest.mark.parametrize("clos", [True, False])
def test_un_run_commence_repart_une_seule_fois_quand_claude_revient(live, clos):
    """Le forfait revenu, le MÊME travail repart sur son abonnement, une fois, par la règle
    d'avant : un run resté ouvert est repris ; un run que le worker a clos est détaché, et
    la tentative en ouvre un neuf (`claim_next_job`, inchangé)."""
    oid, dem = _org(cles=[_OR])
    jid, run = _au_plafond(oid, dem, clos=clos)
    _appel(run, oid, dem)
    assert _par_claude(oid) is None and _reserver([oid]) is None, "il attend"
    assert _etat(jid)["attempts"] == 1, "attendre ne coûte aucune tentative"
    _claude_revient(dem)

    assert _reserver([oid]) is None
    job = _par_claude(oid)

    assert (job["id"], job["attempts"], job["payload"]["model"]) == (jid, 2, "sub:sonnet")
    assert job["run_id"] == (None if clos else run)
    assert _par_claude(oid) is None and _reserver([oid]) is None, "jamais pris deux fois"


def test_un_run_deja_detache_compte_encore(live):
    """Une prise par l'abonnement détache le run clos, puis rend le travail sans l'avoir
    lancé (la sonde du forfait) : le travail n'a plus de `run_id`, mais il a commencé."""
    from oto_mcp import db
    from oto_mcp.db import user_subscriptions as US
    oid, dem = _org(cles=[_OR])
    jid, run = _avec_un_appel(oid, dem)
    _claude_revient(dem)
    assert _par_claude(oid)["run_id"] is None
    assert db.rendre_a_la_file(jid, "w-abo", "forfait épuisé")
    US.marquer_statut(dem, _F, "paused_limit", ok=False, epuise=True,
                      limit_reset_at=datetime.now(timezone.utc) + timedelta(hours=1))
    _maintenant(jid)
    assert _run_du(jid) is None
    assert _prendre(jid, _SONNET) is None and _reserver([oid]) is None


def test_un_run_qui_commence_entre_la_lecture_et_la_prise_gagne(live):
    from oto_mcp import db
    from oto_mcp.capabilities import _abonnement
    oid, dem = _org(cles=[_OR])
    jid, run = _au_plafond(oid, dem)
    (cand,) = db.candidats_repli_abonnement(None, [oid], frozenset({_F}), _OR,
                                            _abonnement.DEFAUT_LIMITE_PCT)
    assert cand["id"] == jid
    _apposer(run, _TEXTE)
    assert _prendre(jid, _SONNET) is None
    assert _run_du(jid) == run


def test_les_runs_commences_s_ecartent_avant_la_limite(live):
    """Vingt-six travaux commencés, plus anciens, n'occupent aucune place."""
    from oto_mcp.db._conn import _connect
    oid, dem = _org(cles=[_OR])
    for _ in range(26):
        _au_plafond(oid, dem, fil=(_ORDRE, _TEXTE))
    with _connect() as conn:
        conn.execute("UPDATE runner_jobs SET due_at = NOW() - interval '1 hour' "
                     "WHERE org_id = %s", (oid,))
    jid = _travail(oid, dem)
    job = _reserver([oid])
    assert job is not None and job["id"] == jid


def test_un_repli_commence_garde_son_modele_puis_attend_s_il_est_defait(live):
    """Commencé sur le modèle ouvert, il y reste à chaque tentative. Défait parce que l'org
    a changé de cible, il attend Claude : il ne se replie pas une seconde fois."""
    from oto_mcp.db import org_subscription_pool as P
    oid, dem = _org(cles=[_OR])
    jid = _travail(oid, dem)
    assert _reserver([oid])["id"] == jid
    _appel(_run_lie(jid, oid, dem), oid, dem)
    _echoue(jid)
    job = _reserver([oid])
    assert (job["id"], job["payload"]["model"], job["attempts"]) == (jid, _SONNET, 2)
    _echoue(jid)
    P.set_repli_modeles(oid, _F, {"sub:sonnet": _OPUS}, "banc")
    assert _reserver([oid]) is None
    _maintenant(jid)
    assert _reserver([oid]) is None
    assert _etat(jid)["payload"]["model"] == "sub:sonnet"


def test_un_repli_au_meme_palier_garde_le_run_comme_avant(live):
    """Même COMMENCÉ : la règle ne vaut que vers un modèle choisi."""
    oid, dem = _org(modeles=None, cles=[_API])
    jid, run = _au_plafond(oid, dem, fil=(_ORDRE, _TEXTE, _REFUS))
    _appel(run, oid, dem)
    job = _reserver([oid], _API)
    assert job["id"] == jid and job["run_id"] == run
    assert "run_avant" not in _etat(jid)["payload"]["_plateforme"]["repli"]


def test_un_continue_ne_se_replie_jamais_chez_un_autre_fournisseur(live):
    """La suite d'un fil Claude attend son abonnement ; au même palier, elle se replie
    comme avant."""
    oid, dem = _org(cles=[_API, _OR])
    _, run = _au_plafond(oid, dem)
    from oto_mcp.db import org_subscription_pool as P
    from oto_mcp.db._conn import _connect
    suite = _continuer(oid, dem, run)
    with _connect() as conn:
        conn.execute("DELETE FROM runner_jobs WHERE org_id = %s AND kind = 'start'", (oid,))
    assert _reserver([oid]) is None
    assert _prendre(suite, _SONNET) is None, "la prise le revérifie"
    _attend(suite)
    P.set_repli_modeles(oid, _F, {}, "banc")
    assert _reserver([oid], _API)["id"] == suite


def test_defaire_rend_le_run_d_avant_et_les_runs_gardent_leur_modele(live):
    """Défait après une tentative chez OpenRouter : le travail retrouve son run Claude, et
    le run OpenRouter, tracé, se continue toujours sur SON modèle et sous SES bornes."""
    from oto_mcp import db
    from oto_mcp.db import org_subscription_pool as P
    oid, dem = _org(cles=[_OR])
    jid, claude = _au_plafond(oid, dem)
    assert _reserver([oid])["id"] == jid
    ouvert = _run_lie(jid, oid, dem)
    _echoue(jid)
    P.set_repli_modeles(oid, _F, {}, "banc")

    assert _reserver([oid]) is None

    assert _run_du(jid) == claude
    e = _etat(jid)
    assert (e["status"], e["payload"]["model"]) == ("pending", "sub:sonnet")
    (trace,) = e["payload"]["_plateforme"]["runs_detaches"]
    assert trace["run_id"] == ouvert, "l'ancien n'est plus détaché"
    assert db.modele_du_run(claude, oid)["model"] == "sub:sonnet"
    assert db.modele_du_run(ouvert, oid) == runner_models.charge(_SONNET)
    assert db.suite_de_repli(ouvert, oid) == {"max_tokens": db.REPLI_MAX_TOKENS}
    assert db.suite_de_repli(claude, oid) is None


@pytest.mark.parametrize("payeur, geste", [
    ("plateforme", "cible"), ("plateforme", "repli_api"), ("plateforme", "payeur"),
    ("plateforme", "instance"),
    ("org", "cible"), ("org", "repli_api"), ("org", "instance")])
def test_une_nouvelle_tentative_suit_le_choix_courant_de_l_org(
        cle_de_plateforme, monkeypatch, payeur, geste):
    """Replié, échoué, en file : ce que l'org a changé depuis vaut pour la tentative
    suivante. Défait, il attend — et n'est pas repris en boucle."""
    from oto_mcp.db import org_subscription_pool as P
    oid, dem = _org(**({"plateforme": True} if payeur == "plateforme" else {"cles": [_OR]}))
    jid = _travail(oid, dem)
    assert _reserver([oid])["id"] == jid
    _echoue(jid)
    {"cible": lambda: P.set_repli_modeles(oid, _F, {"sub:sonnet": _OPUS}, "banc"),
     "repli_api": lambda: P.set_repli_api(oid, _F, False, "banc"),
     "payeur": lambda: P.set_repli_cle_plateforme(oid, _F, False, "banc"),
     "instance": lambda: monkeypatch.delenv("OTO_REPLI_CLE_PLATEFORME_PERMIS")}[geste]()

    assert _reserver([oid]) is None

    e = _etat(jid)
    assert (e["status"], e["payload"]["model"], e["attempts"]) == ("pending", "sub:sonnet", 1)
    assert "repli" not in e["payload"]["_plateforme"]
    _maintenant(jid)
    job = _reserver([oid])
    assert (job["payload"]["model"] if job else None) == (_OPUS if geste == "cible" else None)


def test_une_nouvelle_tentative_sans_changement_repart(live):
    oid, dem = _org(cles=[_OR])
    jid = _travail(oid, dem)
    assert _reserver([oid])["id"] == jid
    _echoue(jid)
    job = _reserver([oid])
    assert (job["id"], job["payload"]["model"], job["attempts"]) == (jid, _SONNET, 2)


def test_une_nouvelle_tentative_au_meme_palier_garde_le_comportement_d_avant(live):
    from oto_mcp.db import org_subscription_pool as P
    oid, dem = _org(modeles=None, cles=[_API])
    jid = _travail(oid, dem)
    assert _reserver([oid], _API)["id"] == jid
    _echoue(jid)
    P.set_repli_api(oid, _F, False, "banc")
    assert _reserver([oid], _API)["id"] == jid


def _run_replie(oid, dem):
    jid = _travail(oid, dem)
    assert _reserver([oid])["id"] == jid
    run = _run_lie(jid, oid, dem)
    assert _worker("complete", job_id=jid, ok=True, result={})["status"] == "done"
    return run


@pytest.mark.parametrize("demande, attendu", [(None, 500_000), (9_000_000, 500_000),
                                              (1000, 1000)])
def test_la_suite_d_un_run_replie_garde_le_plafond_de_jetons(live, demande, attendu):
    from oto_mcp import db
    assert db.REPLI_MAX_TOKENS == 500_000
    oid, dem = _org(cles=[_OR])
    run = _run_replie(oid, dem)
    suite = _continuer(oid, dem, run, **({"max_tokens": demande} if demande else {}))
    job = _reserver([oid])
    assert job["id"] == suite and job["model_key"] == _CLES[_OR]
    assert job["payload"]["model"] == _SONNET and job["payload"]["max_tokens"] == attendu


def test_la_suite_d_un_run_replie_ne_part_pas_sur_une_cle_non_choisie(cle_de_plateforme):
    """L'org avait payé sur SA clé. Elle la retire ; la clé partagée lui est accordée pour
    autre chose, sans qu'elle ait choisi de se replier dessus : la suite s'arrête, raison
    écrite. Le choix posé, elle est servie et mesurée."""
    from oto_mcp import credentials_store
    from oto_mcp.db import org_subscription_pool as P
    oid, dem = _org(cles=[_OR])
    run = _run_replie(oid, dem)
    assert credentials_store.clear_credential("org", str(oid), _OR)
    credentials_store.platform_grant(_OR, f"org:{oid}", daily_quota=1_000_000)

    refusee = _continuer(oid, dem, run)
    job = _reserver([oid])
    assert job["id"] == refusee and "delegation_refusee" in job and not job.get("model_key")
    assert _etat(refusee)["status"] == "failed"

    P.set_repli_cle_plateforme(oid, _F, True, "banc")
    P.set_repli_api(oid, _F, False, "banc")
    fermee = _continuer(oid, dem, run)
    assert "delegation_refusee" in _reserver([oid]), "le repli refermé ferme sa suite"
    assert _etat(fermee)["status"] == "failed"

    P.set_repli_api(oid, _F, True, "banc")
    servie = _continuer(oid, dem, run)
    job = _reserver([oid])
    assert job["id"] == servie and job["model_key"] == cle_de_plateforme
    assert job["meter_usage"] is True


def test_une_org_bloquee_ne_cache_pas_les_autres(cle_de_plateforme):
    """Vingt-six personnes d'une org au quota atteint, plus anciennes : l'org d'après, qui
    peut payer, passe au même sondage."""
    from oto_mcp.db._conn import _connect
    from oto_mcp.db import user_subscriptions as US
    bloquee, dem = _org(plateforme=True, quota=1)
    _depenser(dem, bloquee, 1)
    from oto_mcp import org_store
    for i in range(26):
        p = _personne(f"rf-foule-{uuid.uuid4().hex[:8]}")
        org_store.add_org_member(bloquee, p, "org_member")
        US.upsert_sandbox(p, _F, f"sandbox-{p}")
        US.marquer_statut(p, _F, "paused_limit", ok=False, epuise=True,
                          limit_reset_at=datetime.now(timezone.utc) + timedelta(hours=1))
        _depenser(p, bloquee, 1)
        _travail(bloquee, p)
    with _connect() as conn:
        conn.execute("UPDATE runner_jobs SET due_at = NOW() - interval '1 hour' "
                     "WHERE org_id = %s", (bloquee,))
    payable, dem2 = _org(plateforme=True)
    jid = _travail(payable, dem2)
    job = _reserver([bloquee, payable])
    assert job is not None and job["id"] == jid


@pytest.mark.parametrize("modeles", [_TOUT, None])
def test_relancer_un_travail_replie_mort_repart_du_modele_demande(live, monkeypatch, modeles):
    """La relance d'un travail mort (`medecin_agents.relancer`) recopie sa charge, et
    l'enfilage retire le stamp : recopiée repliée, elle tournerait chez OpenRouter sans
    la règle du payeur. Elle repart du modèle de l'agent ; au même palier, comme avant."""
    from oto_mcp import db, medecin_agents
    from oto_mcp.db import episodes_agents
    oid, dem = _org(modeles=modeles, cles=[_OR if modeles else _API])
    jid = _travail(oid, dem)
    assert _reserver([oid], _OR if modeles else _API)["id"] == jid
    replie = _etat(jid)["payload"]
    monkeypatch.setattr(db, "file_du_declencheur",
                        lambda *a: {"pending": 0, "held": 0, "claimed": 0})
    monkeypatch.setattr(episodes_agents, "noter_reparation", lambda *a, **k: 1)
    monkeypatch.setattr(medecin_agents, "_deja_relance", lambda *a: False)
    enfiles = []
    monkeypatch.setattr(db, "enqueue_job", lambda *a, **k: enfiles.append(k["payload"]))

    assert medecin_agents.relancer(
        {"job_id": jid, "org_id": oid, "trigger_id": 1, "kind": "start", "sub": dem,
         "payload": replie}, {"id": 1, "classe": "x"}) is None

    (charge,) = enfiles
    if modeles:
        assert charge["model"] == "sub:sonnet" and charge["model_family"] == _F
        assert "max_tokens" not in charge and "providers" not in charge
    else:
        assert charge == replie


@pytest.mark.parametrize("fin", ["done", "failed"])
@pytest.mark.parametrize("cas", ["repli-referme", "cle-partagee-non-choisie"])
def test_relancer_un_run_replie_repart_du_modele_de_l_agent(
        cle_de_plateforme, monkeypatch, cas, fin):
    """`runner.triggers op=rerun` recopie la charge d'un travail FINI, et l'enfilage retire
    le stamp. Repliée, la copie serait un travail OpenRouter ordinaire : payable par la clé
    partagée sans que l'org l'ait choisi, et servi même le repli refermé. Le contrôle et la
    copie partent du modèle demandé."""
    from oto_mcp import credentials_store, db
    from oto_mcp.capabilities import _acces_agent
    from oto_mcp.capabilities import runner_triggers as RT
    from oto_mcp.capabilities._types import ResolvedCtx
    from oto_mcp.db import org_subscription_pool as P
    from oto_mcp.db._conn import _connect
    oid, dem = _org(cles=[_OR])
    jid = _travail(oid, dem, trigger_id=77)
    assert _reserver([oid])["id"] == jid
    with _connect() as conn:
        conn.execute("UPDATE runner_jobs SET status = %s, finished_at = NOW() WHERE id = %s",
                     (fin, jid))
    if cas == "repli-referme":
        P.set_repli_api(oid, _F, False, "banc")
    else:   # sa clé retirée ; la clé partagée accordée pour autre chose, pas pour ce repli
        assert credentials_store.clear_credential("org", str(oid), _OR)
        credentials_store.platform_grant(_OR, f"org:{oid}", daily_quota=1_000_000)
    monkeypatch.setattr(db, "get_trigger", lambda *a, **k: {"id": 77, "sub": dem})
    monkeypatch.setattr(_acces_agent, "exiger", lambda *a, **k: "owner")
    monkeypatch.setattr(RT, "exiger_un_lancement_sans_role_plateforme", lambda *a, **k: None)
    monkeypatch.setattr(RT, "_avec_hook", lambda org, t: t)
    juges = []
    monkeypatch.setattr(RT, "_exiger_lancable", lambda ctx, t, proc, model: juges.append(model))
    monkeypatch.setattr(RT.runner_jobs._abonnement, "exiger_a_la_pose", lambda *a, **k: None)

    neuf = RT._relancer(ResolvedCtx(sub=dem, org_id=oid),
                        RT.TriggerInput(op="rerun", trigger_id=77, job_id=jid))["job"]["id"]

    assert juges == ["sub:sonnet"], "le contrôle porte sur ce qui va tourner"
    p = _etat(neuf)["payload"]
    assert (p["model"], p["model_family"], p["rerun_of"]) == ("sub:sonnet", _F, jid)
    assert "max_tokens" not in p and "providers" not in p
    assert _reserver([oid]) is None, "ni repli ni clé non choisie : il attend Claude"
    _claude_revient(dem)
    assert _par_claude(oid)["id"] == neuf


def test_un_repli_vers_un_choix_se_reconnait_a_sa_famille(live):
    """Relance, suite et défaire reconnaissent ce repli à `to_family`, le champ que le stamp
    porte toujours — jamais à la présence de `run_avant`, qui n'est qu'une donnée."""
    from oto_mcp import db
    from oto_mcp.db._conn import _connect
    oid, dem = _org(cles=[_OR])
    jid = _travail(oid, dem)
    assert _reserver([oid])["id"] == jid
    run = _run_lie(jid, oid, dem)
    with _connect() as conn:
        conn.execute("UPDATE runner_jobs SET payload = payload #- "
                     "'{_plateforme,repli,run_avant}' WHERE id = %s", (jid,))
    assert db.charge_sans_repli(_etat(jid)["payload"])["model"] == "sub:sonnet"
    assert db.suite_de_repli(run, oid) == {"max_tokens": db.REPLI_MAX_TOKENS}
    assert db.defaire_le_repli(jid, _WORKER, "banc")
    assert _run_du(jid) is None, "un run OpenRouter ne reste pas sur un travail de Claude"
    assert db.modele_du_run(run, oid)["model"] == _SONNET


def _mourir_au_plafond(oid, dem, fil):
    """Le travail heurte le plafond à sa TROISIÈME et dernière tentative : il échoue, avec
    un run qui porte `fil`."""
    from oto_mcp import db
    from oto_mcp.db._conn import _connect
    jid = _travail(oid, dem)
    with _connect() as conn:
        conn.execute("UPDATE runner_jobs SET status = 'claimed', claimed_by = 'w-abo', "
                     "attempts = 3, lease_until = NOW() + interval '5 minutes' "
                     "WHERE id = %s", (jid,))
    _run_lie(jid, oid, dem, "w-abo", fil=fil)
    assert db.complete_job(jid, "w-abo", False, error="HTTP 429")["status"] == "failed"
    return jid


def _relance_du_medecin(jid, oid, dem, monkeypatch):
    """La relance automatique, par son vrai chemin d'enfilage. Rend la copie."""
    from oto_mcp import db, medecin_agents
    from oto_mcp.db import episodes_agents
    from oto_mcp.db._conn import _connect
    monkeypatch.setattr(db, "file_du_declencheur",
                        lambda *a: {"pending": 0, "held": 0, "claimed": 0})
    monkeypatch.setattr(episodes_agents, "noter_reparation", lambda *a, **k: 1)
    monkeypatch.setattr(medecin_agents, "_deja_relance", lambda *a: False)
    assert medecin_agents.relancer(
        {"job_id": jid, "org_id": oid, "trigger_id": 1, "kind": "start", "sub": dem,
         "payload": _etat(jid)["payload"]}, {"id": 1, "classe": "refus_passager"}) is None
    with _connect() as conn:
        copie = conn.execute("SELECT MAX(id) AS id FROM runner_jobs WHERE org_id = %s",
                             (oid,)).fetchone()["id"]
    assert copie != jid
    return copie


def test_la_relance_automatique_d_un_run_commence_attend_claude(live, monkeypatch):
    """La copie n'a aucun run : sans le fait porté par le serveur, elle se replierait
    aussitôt et referait l'ordre. Il suit aussi la relance de la relance."""
    from oto_mcp.db._conn import _connect
    oid, dem = _org(cles=[_OR])
    jid = _mourir_au_plafond(oid, dem, (_ORDRE, _TEXTE, _REFUS))
    copie = _relance_du_medecin(jid, oid, dem, monkeypatch)
    assert _reserver([oid]) is None and _prendre(copie, _SONNET) is None
    with _connect() as conn:
        conn.execute("UPDATE runner_jobs SET status = 'failed' WHERE id = %s", (copie,))
    seconde = _relance_du_medecin(copie, oid, dem, monkeypatch)
    assert _reserver([oid]) is None and _prendre(seconde, _SONNET) is None
    _claude_revient(dem)
    assert _par_claude(oid)["id"] == seconde


def test_la_relance_automatique_d_un_travail_jamais_commence_se_replie(live, monkeypatch):
    oid, dem = _org(cles=[_OR])
    copie = _relance_du_medecin(_mourir_au_plafond(oid, dem, (_ORDRE, _REFUS)),
                                oid, dem, monkeypatch)
    job = _reserver([oid])
    assert (job["id"], job["payload"]["model"]) == (copie, _SONNET)


def test_un_appelant_ne_pose_ni_ne_retire_le_fait_d_avoir_commence(live):
    """Par l'enfilage, `_plateforme` d'un appelant est ignoré, et le travail d'origine n'est
    pas un champ qu'il puisse nommer."""
    from oto_mcp import db
    from oto_mcp.capabilities import runner_jobs as RJ
    oid, dem = _org(cles=[_OR])
    pose = _travail(oid, dem, _plateforme={"deja_commence": 1})
    assert "_plateforme" not in _etat(pose)["payload"]
    assert _reserver([oid])["id"] == pose
    commence = _mourir_au_plafond(oid, dem, (_ORDRE, _TEXTE))
    copie = db.enqueue_job(oid, "start", sub=dem, relance_de=commence, payload={
        "model": "sub:sonnet", "model_family": _F, "_plateforme": {"deja_commence": None}})
    assert _etat(copie["id"])["payload"]["_plateforme"] == {"deja_commence": commence}
    assert "relance_de" not in RJ.JobsInput.model_fields
