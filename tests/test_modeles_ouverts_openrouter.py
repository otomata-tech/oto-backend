"""Les modèles OUVERTS servis par OpenRouter (famille `openrouter`).

Ce que ces bancs tiennent :

1. **le catalogue** porte les modèles dans la famille `openrouter`, après les familles
   d'avant (le défaut proposé ne bouge pas), chacun avec son effort, son plafond de
   complétion et ses hôtes épinglés — et le travail les emporte (`charge`) ;
2. **le dépôt de clé** `openrouter` est un porteur de clé (aucun outil), à clé de
   plateforme FERMÉE : c'est ce qui permet à la réservation de le remettre au worker ;
3. **un tour sur la clé partagée** n'est ni réservé ni réglé au budget d'unités : il est
   JOURNALISÉ au coût que le fournisseur a rendu (`tours_au_cout`), une ligne par tour,
   sans aucun tarif côté oto ; sans coût déclaré il est refusé, rejoué il n'est écrit
   qu'une fois ;
4. **le quota de l'accord**, en µ$ : une clé de plateforme ne s'accorde pas sans lui ;
   chaque tour sur elle est refusé une fois le plafond atteint, et son coût débité une
   fois, jamais au rejeu.
"""
from __future__ import annotations

import contextlib

import pytest

from oto_mcp import access, credentials_store, db, providers, runner_models, tours_au_cout
from oto_mcp.access import credits_tours as tours
from oto_mcp.capabilities import _cle_exigee, _quota_d_octroi, runner_jobs
from oto_mcp.capabilities._types import AuthzDenied
from oto_mcp.db import usage as db_usage

FLASH = "deepseek/deepseek-v4.1-flash-1017"


@pytest.fixture(autouse=True)
def _propre(monkeypatch):
    for v in ("OTO_CREDITS_MODE", "OTO_CREDITS_MODE_FUNCTIONS", "OTO_CREDITS_JOB_FLOOR"):
        monkeypatch.delenv(v, raising=False)


# ── 1. le catalogue ─────────────────────────────────────────────────────────

def test_les_modeles_ouverts_sont_de_la_famille_openrouter_et_apres_les_autres():
    ouverts = [m for m in runner_models.MODELES if m.family == "openrouter"]
    assert [m.id for m in ouverts] == [FLASH, "deepseek/deepseek-v4-pro",
                                       "minimax/minimax-m3"]
    ids = [m.id for m in runner_models.MODELES]
    assert ids.index(FLASH) > ids.index("mistral-small-2603")
    for m in ouverts:
        assert m.providers and m.max_output_tokens and m.effort, m.id
        # jamais fp4 ni un alias `~` : la liste borne le prix réglé et la quantification
        assert not any("fp4" in p or p.startswith("~") for p in m.providers), m.id


def test_le_defaut_propose_ne_bouge_pas_quand_openrouter_est_servi():
    cat = runner_models.catalogue({"anthropic", "openrouter"})
    assert [m["id"] for m in cat if m["default"]] == ["claude-sonnet-5-5"]
    seul = runner_models.catalogue({"openrouter"})
    assert [m["id"] for m in seul if m["default"]] == [FLASH]


def test_le_travail_emporte_les_hotes_epingles():
    c = runner_models.charge(FLASH)
    assert c["model_family"] == "openrouter" and c["effort"] == "medium"
    assert c["max_output_tokens"] == 16000
    assert c["providers"] == ["stepfun/fp8", "streamlake/fp8", "deepinfra/fp8"]
    assert "providers" not in runner_models.charge("claude-sonnet-5")


# ── 2. le dépôt de clé ──────────────────────────────────────────────────────

def test_openrouter_est_un_porteur_de_cle_a_cle_de_plateforme_fermee():
    from oto_mcp.capabilities import _cle_exigee
    c = providers.connector_for_provider("openrouter")
    assert c.kind == "credential" and not c.namespaces
    assert {"byo_org", "platform"} <= set(c.auth_modes) and c.platform_key_open is False
    assert "openrouter" in _cle_exigee.fournisseurs_de_modele()


# ── 3. journalisé au coût, jamais tarifé ici ─────────────────────────────────

def test_seule_la_famille_openrouter_est_journalisee_au_cout():
    assert tours_au_cout.au_cout(FLASH)
    assert not tours_au_cout.au_cout("claude-sonnet-5")
    assert not tours_au_cout.au_cout("mistral-large-2512")
    assert not tours_au_cout.au_cout(None)


def test_le_cout_en_microdollars_arrondi_au_dessus():
    assert tours_au_cout.microdollars(0.00113355722) == 1134  # un tour V4 Pro, 12/11
    assert tours_au_cout.microdollars(3 * 1e-05) == 30         # pas 31
    assert tours_au_cout.microdollars(0) == 0
    for brut in (None, True, "0.1", -1e-6, float("nan"), float("inf")):
        assert tours_au_cout.cout_declare(brut) is None, brut
    assert tours_au_cout.cout_declare(0) == 0.0


class _Ctx:
    sub = "worker-1"


@pytest.fixture
def tour_partage(monkeypatch):
    vu = {"lignes": [], "existe": False, "debits": [], "mode": "platform",
          "atteint": None, "quotas_lus": []}
    monkeypatch.setattr(runner_jobs.db, "tentative_en_cours", lambda job, sub: {
        "org_id": 42, "sub": "u-1", "attempts": 2, "run_id": "run-9", "model": FLASH,
        "cle_partagee": {"tentative": 2, "mode": vu["mode"], "depot": "openrouter"}})

    def inserer(row):
        if vu["existe"]:
            return False
        vu["lignes"].append(row)
        return True
    monkeypatch.setattr(db_usage, "inserer_tour_au_cout", inserer)
    monkeypatch.setattr(db, "transaction_d_ecriture", contextlib.nullcontext)
    monkeypatch.setattr(access, "debiter_plateforme",
                        lambda sub, provider, unites: vu["debits"].append(
                            (sub, provider, unites)))

    def quota(org, fournisseur, sub):
        vu["quotas_lus"].append((org, fournisseur, sub))
        if isinstance(vu["atteint"], Exception):
            raise vu["atteint"]
        return vu["atteint"]
    monkeypatch.setattr(_cle_exigee, "quota_partage_atteint", quota)

    def interdit(*a, **k):
        raise AssertionError("un tour au coût ne touche pas le budget d'unités")
    monkeypatch.setattr(tours, "reserver_tour", interdit)
    monkeypatch.setattr(tours, "regler_tour", interdit)
    return vu


_USAGE = {"model": FLASH, "usage_input": 152, "usage_output": 81,
          "usage_cache_read": 6912, "usage_cost_usd": 6.44952e-05}


def test_un_tour_au_cout_ne_se_reserve_pas(tour_partage):
    assert runner_jobs._reserver_un_tour(_Ctx(), 7, 0, 16000) == {"ok": True, "held": False}


def test_un_tour_au_cout_est_journalise_a_son_cout(tour_partage):
    r = runner_jobs._regler_un_tour(_Ctx(), 7, 3, dict(_USAGE))
    assert r == {"ok": True, "metered": True, "microdollars": 65, "duplicate": False}
    (ligne,) = tour_partage["lignes"]
    assert ligne["kind"] == "settlement" and ligne["tool"] == "openrouter"
    assert ligne["quantity"] == 65 and ligne["key_mode"] == "platform"
    assert (ligne["org_id"], ligne["sub"], ligne["run_id"]) == (42, "u-1", "run-9")
    assert ligne["call_uid"] == tours.cle_du_tour(7, 2, 3)
    assert {k: ligne["args"].get(k) for k in ("input_tokens", "output_tokens",
                                               "cache_read_input_tokens", "turn")} == {
        "input_tokens": 152, "output_tokens": 81, "cache_read_input_tokens": 6912, "turn": 3}
    assert ligne["args"]["cost_usd"] == 6.44952e-05


def test_un_tour_rejoue_n_est_ecrit_qu_une_fois(tour_partage):
    tour_partage["existe"] = True
    r = runner_jobs._regler_un_tour(_Ctx(), 7, 3, dict(_USAGE))
    assert r["duplicate"] is True and tour_partage["lignes"] == []


# ── 3 bis. le quota de l'accord, en µ$ ──────────────────────────────────────

def test_une_cle_de_plateforme_openrouter_ne_s_accorde_pas_sans_quota():
    assert providers.connector_for_provider("openrouter").grant_quota_unit
    for sans in (None, 0):
        with pytest.raises(credentials_store.QuotaDOctroiRequis):
            credentials_store.exiger_quota_d_octroi("openrouter", sans)
        with pytest.raises(AuthzDenied) as e:
            _quota_d_octroi.exiger("openrouter", sans)
        assert (e.value.status, e.value.code) == (400, "grant_quota_required")
    credentials_store.exiger_quota_d_octroi("openrouter", 5_000_000)


def test_un_tour_sur_la_cle_de_plateforme_debite_son_cout_une_fois(tour_partage):
    runner_jobs._regler_un_tour(_Ctx(), 7, 3, dict(_USAGE))
    assert tour_partage["debits"] == [("u-1", "openrouter", 65)]
    tour_partage["existe"] = True
    assert runner_jobs._regler_un_tour(_Ctx(), 7, 3, dict(_USAGE))["duplicate"] is True
    assert tour_partage["debits"] == [("u-1", "openrouter", 65)], "un rejeu ne débite pas"


def test_la_cle_du_tenant_n_a_pas_de_quota_d_accord(tour_partage):
    tour_partage["mode"] = "tenant"
    tour_partage["atteint"] = {"used": 9, "limit": 1}
    assert runner_jobs._reserver_un_tour(_Ctx(), 7, 0, 16000) == {"ok": True, "held": False}
    runner_jobs._regler_un_tour(_Ctx(), 7, 0, dict(_USAGE))
    assert tour_partage["quotas_lus"] == [] and tour_partage["debits"] == []
    assert len(tour_partage["lignes"]) == 1


def test_le_plafond_atteint_refuse_le_tour(tour_partage):
    assert runner_jobs._reserver_un_tour(_Ctx(), 7, 0, 16000) == {"ok": True, "held": False}
    assert tour_partage["quotas_lus"] == [(42, "openrouter", "u-1")]
    tour_partage["atteint"] = {"used": 130, "limit": 100}
    with pytest.raises(AuthzDenied) as e:
        runner_jobs._reserver_un_tour(_Ctx(), 7, 1, 16000)
    assert (e.value.status, e.value.code) == (402, "platform_quota_exhausted")
    assert "130/100" in str(e.value)


def test_un_quota_illisible_ne_laisse_rien_partir(tour_partage):
    tour_partage["atteint"] = RuntimeError("base injoignable")
    with pytest.raises(AuthzDenied) as e:
        runner_jobs._reserver_un_tour(_Ctx(), 7, 0, 16000)
    assert e.value.status == 503


class _RC:
    def __init__(self, mode):
        self.mode, self.key, self.config, self.entity_id = mode, "or-partagee", {}, None


@pytest.fixture
def lancement(monkeypatch):
    """Au lancement d'un travail au coût : rien de déposé par l'org, la clé de plateforme
    accordée. Chaque banc dit où en est le quota."""
    from oto_mcp.capabilities import _modele
    vu = {"estampilles": [], "atteint": None}
    monkeypatch.setattr(runner_jobs, "_cle_de_modele", lambda org, depot: (None, None))
    monkeypatch.setattr(runner_jobs, "_depot_pose", lambda org, depot: False)
    monkeypatch.setattr(_modele, "refus_de_region", lambda org, model: None)
    monkeypatch.setattr(db.regions_de_modeles, "regions_openrouter",
                        lambda org: vu.get("regions", ["global"]))
    monkeypatch.setattr(_cle_exigee, "cle_exigee", lambda org, f: False)
    monkeypatch.setattr(_cle_exigee, "cle_partagee",
                        lambda org, f, sub=None, strict=False: _RC("platform"))

    def quota(org, fournisseur, sub):
        if isinstance(vu["atteint"], Exception):
            raise vu["atteint"]
        return vu["atteint"]
    monkeypatch.setattr(_cle_exigee, "quota_partage_atteint", quota)
    monkeypatch.setattr(tours, "sous_le_plancher",
                        lambda *a: pytest.fail("pas de plancher d'unités au coût"))
    monkeypatch.setattr(runner_jobs.db, "estampiller_cle_partagee",
                        lambda job_id, sub, depot, mode:
                        vu["estampilles"].append((depot, mode)) or True)
    monkeypatch.setattr(runner_jobs.db, "arreter_definitivement",
                        lambda job_id, sub, raison: vu.update(arret=raison) or True)
    monkeypatch.setattr(runner_jobs.db, "rendre_a_la_file",
                        lambda job_id, sub, raison, delai_s=60: vu.update(rendu=raison) or True)
    return vu


def _lancer(depot="openrouter", par_region=True):
    return runner_jobs._avec_cle(
        {"id": 9, "org_id": 42, "sub": "u-1", "delegated_token": "otd_x",
         "payload": {"model_family": "openrouter", "model": FLASH}},
        depot, "worker:banc", worker=True, metre=True, par_region=par_region)


def test_sous_le_plafond_le_travail_part_sur_la_cle_de_plateforme(lancement):
    rendu = _lancer()
    assert rendu["model_key"] == "or-partagee" and rendu["meter_usage"] is True
    assert lancement["estampilles"] == [("openrouter", "platform")]


def test_plafond_atteint_le_travail_ne_part_pas(lancement):
    lancement["atteint"] = {"used": 100, "limit": 100}
    rendu = _lancer()
    assert "model_key" not in rendu and "100/100" in rendu["delegation_refusee"]
    assert lancement["estampilles"] == [] and "rendu" not in lancement


def test_un_quota_illisible_au_lancement_rend_le_travail_a_la_file(lancement):
    lancement["atteint"] = RuntimeError("base injoignable")
    assert _lancer() is None
    assert lancement["estampilles"] == [] and "arret" not in lancement
    assert "quota" in lancement["rendu"]


def test_un_tour_sans_cout_declare_arrete_le_travail(tour_partage):
    with pytest.raises(AuthzDenied) as e:
        runner_jobs._regler_un_tour(_Ctx(), 7, 3, {**_USAGE, "usage_cost_usd": None})
    assert e.value.status == 422 and tour_partage["lignes"] == []


def test_l_hote_qui_a_servi_le_tour_part_au_journal(tour_partage):
    runner_jobs._regler_un_tour(_Ctx(), 7, 3, {**_USAGE, "usage_host": "StepFun"})
    (ligne,) = tour_partage["lignes"]
    assert ligne["args"]["host"] == "StepFun"


# ── 4. où tourne un modèle ───────────────────────────────────────────────────

def test_chaque_hote_epingle_dit_ou_il_tourne():
    """Un hôte ajouté à une liste sans sa région ferait servir un modèle sans dire où il
    tourne : `hebergement` lève, et ce banc le voit."""
    for m in runner_models.MODELES:
        h = runner_models.hebergement(m.id)
        assert h and h["region"] in ("us", "eu", "cn") and h["hosts"], m.id


def test_la_region_d_un_modele_est_la_pire_de_ses_hotes():
    assert runner_models.hebergement("claude-sonnet-5")["region"] == "us"
    assert runner_models.hebergement("mistral-large-2512")["region"] == "eu"
    flash = runner_models.hebergement(FLASH)
    assert flash["region"] == "cn" and flash["router"] == {"name": "OpenRouter", "region": "us"}
    assert [(h["name"], h["region"], h["role"]) for h in flash["hosts"]] == [
        ("StepFun", "cn", "first"), ("StreamLake", "cn", "backup"),
        ("DeepInfra", "us", "last_backup")]
    # Premier hôte aux US, un secours en Chine : la Chine, dite.
    minimax = runner_models.hebergement("minimax/minimax-m3")
    assert minimax["hosts"][0]["region"] == "us" and minimax["region"] == "cn"
    assert runner_models.hebergement("inconnu") is None


def test_un_hote_inconnu_leve(monkeypatch):
    m = runner_models._PAR_ID[FLASH]
    monkeypatch.setitem(runner_models._PAR_ID, FLASH, m._replace(providers=("nouveau/fp8",)))
    with pytest.raises(KeyError):
        runner_models.hebergement(FLASH)


# ── 5. la route de l'org, lue par les gardes ────────────────────────────────

@pytest.fixture
def chine(monkeypatch):
    from oto_mcp import db
    vu = {"regions": ["global"]}
    from oto_mcp.capabilities import _cle_exigee
    monkeypatch.setattr(db.regions_de_modeles, "regions_openrouter",
                        lambda org: vu["regions"])
    monkeypatch.setattr(_cle_exigee, "manquantes", lambda *a, **k: [])
    return vu


def test_route_globale_rien_n_est_ecarte(chine):
    """Plus d'interrupteur Chine (30/11/2026) : en route globale, tout modèle ouvert reste
    proposé, ses hôtes chinois compris — l'org qui n'en veut pas route en `eu`/`us`."""
    from oto_mcp.capabilities import _modele
    etat = _modele.etat_servi({"families": ["openrouter"]}, 42)
    assert all(m.get("allowed", True) for m in etat["models"])
    _modele.exige_region_permise(42, FLASH)


def test_un_travail_hors_region_deja_en_file_est_arrete_a_la_reservation(chine, monkeypatch):
    chine["regions"] = ["eu"]
    arrete = {}
    monkeypatch.setattr(runner_jobs.db, "arreter_definitivement",
                        lambda jid, qui, raison: arrete.update(jid=jid, raison=raison))
    job = {"id": 5, "org_id": 42, "payload": {"model": "minimax/minimax-m3",
                                              "model_family": "openrouter"}}
    out = runner_jobs._avec_cle(job, "openrouter", "worker:x", worker=True, metre=True)
    assert arrete["jid"] == 5 and "EU" in arrete["raison"]
    assert out["delegation_refusee"] == arrete["raison"]


# ── 6. les régions OpenRouter de l'org : UE, États-Unis, global ────────────────

def test_chaque_modele_ouvert_dit_ou_openrouter_le_sert_dans_une_region():
    for m in runner_models.MODELES:
        assert m.regions <= {"eu", "us"}, m.id
        if m.family != "openrouter":
            assert not m.regions, m.id
    assert runner_models._PAR_ID[FLASH].regions == {"eu", "us"}


def test_routee_l_hebergement_dit_la_region_sans_hotes():
    h = runner_models.hebergement(FLASH, ["eu"])
    assert h["region"] == "eu" and h["hosts"] == [] and h["in_region"] is True
    assert h["router"] == {"name": "OpenRouter", "region": "eu"}
    # La route ne touche que la famille routée.
    assert runner_models.hebergement("claude-sonnet-5", ["eu"])["region"] == "us"
    assert runner_models.hebergement(FLASH, ["global"])["region"] == "cn"


def test_hors_de_la_region_un_modele_n_est_plus_propose_ni_posable(chine):
    from oto_mcp.capabilities import _modele
    chine["regions"] = ["eu"]
    etat = _modele.etat_servi({"families": ["openrouter"]}, 42)
    par_id = {m["id"]: m for m in etat["models"]}
    assert par_id[FLASH].get("allowed", True) and par_id[FLASH]["default"] is True
    assert par_id[FLASH]["hosting"]["region"] == "eu"
    for autre in ("deepseek/deepseek-v4-pro", "minimax/minimax-m3"):
        assert par_id[autre]["allowed"] is False and par_id[autre]["default"] is False
        with pytest.raises(AuthzDenied) as e:
            _modele.exige_region_permise(42, autre)
        assert e.value.code == "model_region_blocked" and "EU" in str(e.value)
    _modele.exige_region_permise(42, FLASH)


def test_routee_us_aucun_modele_ouvert_ne_tourne_en_chine(chine):
    from oto_mcp.capabilities import _modele
    chine["regions"] = ["us"]
    etat = _modele.etat_servi({"families": ["openrouter"]}, 42)
    ouverts = [m for m in etat["models"] if m["family"] == "openrouter"]
    assert all(m.get("allowed", True) and m["hosting"]["region"] == "us" for m in ouverts)


def test_un_travail_route_part_sur_la_cle_business_sans_hotes_epingles(lancement):
    lancement["regions"] = ["eu"]
    rendu = runner_jobs._avec_cle(
        {"id": 9, "org_id": 42, "sub": "u-1", "delegated_token": "otd_x",
         "payload": {"model_family": "openrouter", "model": FLASH,
                     "providers": ["stepfun/fp8"]}},
        "openrouter", "worker:banc", worker=True, metre=True, par_region=True)
    assert rendu["model_key"] == "or-partagee"
    assert rendu["payload"]["openrouter_region"] == "eu"
    assert "providers" not in rendu["payload"]
    assert lancement["estampilles"] == [("openrouter_business", "platform")]


def test_route_globale_rien_ne_change(lancement):
    rendu = _lancer()
    assert "openrouter_region" not in rendu["payload"]
    assert lancement["estampilles"] == [("openrouter", "platform")]


def test_routee_l_org_qui_a_depose_sa_cle_la_garde(lancement, monkeypatch):
    lancement["regions"] = ["us"]
    monkeypatch.setattr(runner_jobs, "_depot_pose", lambda org, depot: depot == "openrouter")
    monkeypatch.setattr(runner_jobs, "_cle_de_modele",
                        lambda org, depot: ("sk-or-sienne", None) if depot == "openrouter"
                        else (None, None))
    rendu = _lancer()
    assert rendu["model_key"] == "sk-or-sienne" and "meter_usage" not in rendu
    assert rendu["payload"]["openrouter_region"] == "us"
    assert lancement["estampilles"] == []


@pytest.mark.parametrize("depot, par_region", [
    # Un worker d'avant la route : il appellerait l'URL globale, hôtes libres.
    ("openrouter", False),
    # Un worker qui ne nomme aucun dépôt : il tournerait en global sur sa clé.
    (None, False), (None, True),
])
def test_routee_un_worker_sans_la_route_de_region_rend_le_travail_a_la_file(
        lancement, depot, par_region):
    lancement["regions"] = ["us"]
    assert _lancer(depot, par_region) is None
    assert "us" in lancement["rendu"] and "arret" not in lancement
    assert lancement["estampilles"] == []


def test_routee_le_global_reste_servi_a_tout_worker(lancement):
    rendu = _lancer(par_region=False)
    assert "openrouter_region" not in rendu["payload"]


def test_routee_sans_aucune_cle_business_le_travail_est_arrete(lancement, monkeypatch):
    """Ni clé de l'org, ni clé de plateforme posée : servi sans clé, il tournerait sur
    celle de l'environnement du worker. Arrêté, raison écrite."""
    lancement["regions"] = ["eu"]
    monkeypatch.setattr(_cle_exigee, "cle_partagee",
                        lambda org, f, sub=None, strict=False: None)
    monkeypatch.setattr(_cle_exigee, "cle_de_plateforme_posee", lambda f: False)
    rendu = _lancer()
    assert "model_key" not in rendu
    assert "openrouter_business" in lancement["arret"]


def test_routee_cle_de_plateforme_non_ouverte_dit_le_compte_business(lancement,
                                                                    monkeypatch):
    lancement["regions"] = ["eu"]
    monkeypatch.setattr(_cle_exigee, "cle_partagee",
                        lambda org, f, sub=None, strict=False: None)
    monkeypatch.setattr(_cle_exigee, "cle_de_plateforme_posee", lambda f: True)
    _lancer()
    assert "Business" in lancement["arret"] and "crédits" not in lancement["arret"]


def test_routee_un_coffre_illisible_rend_le_travail_a_la_file(lancement, monkeypatch):
    lancement["regions"] = ["eu"]
    monkeypatch.setattr(runner_jobs, "_depot_pose", lambda org, depot: None)
    assert _lancer() is None and "rendu" in lancement and "arret" not in lancement


def test_un_tour_business_debite_son_propre_quota_et_se_nomme(tour_partage, monkeypatch):
    monkeypatch.setattr(runner_jobs.db, "tentative_en_cours", lambda job, sub: {
        "org_id": 42, "sub": "u-1", "attempts": 2, "run_id": "run-9", "model": FLASH,
        "cle_partagee": {"tentative": 2, "mode": "platform",
                         "depot": "openrouter_business"}})
    runner_jobs._regler_un_tour(_Ctx(), 7, 3, {**_USAGE, "usage_region": "eu"})
    (ligne,) = tour_partage["lignes"]
    assert ligne["tool"] == "openrouter"
    assert ligne["args"]["key"] == "openrouter_business" and ligne["args"]["region"] == "eu"
    assert [d[1] for d in tour_partage["debits"]] == ["openrouter_business"]


def test_un_tour_classique_ne_porte_ni_cle_ni_region(tour_partage):
    runner_jobs._regler_un_tour(_Ctx(), 7, 3, dict(_USAGE))
    (ligne,) = tour_partage["lignes"]
    assert "key" not in ligne["args"] and "region" not in ligne["args"]
    assert [d[1] for d in tour_partage["debits"]] == ["openrouter"]


def test_openrouter_business_est_un_porteur_de_cle_a_cle_de_plateforme_fermee():
    c = providers.connector_for_provider("openrouter_business")
    o = providers.connector_for_provider("openrouter")
    assert c.kind == "credential" and c.platform_key_open is False
    assert c.grant_quota_unit == o.grant_quota_unit and c.cardinality == "mono"


# ── 7. chaque modèle, sa première région (01/12/2026) ───────────────────────

PRO, MINIMAX = "deepseek/deepseek-v4-pro", "minimax/minimax-m3"


@pytest.mark.parametrize("regions, attendu", [
    (["eu", "us"], {FLASH: "eu", PRO: "us", MINIMAX: "us"}),
    (["us", "eu"], {FLASH: "eu", PRO: "us", MINIMAX: "us"}),   # l'ordre posé ne compte pas
    (["eu"], {FLASH: "eu", PRO: None, MINIMAX: None}),
    ([], {FLASH: None, PRO: None, MINIMAX: None}),
    (["global", "eu"], {FLASH: "eu", PRO: "global", MINIMAX: "global"}),
    (["global"], {FLASH: "global", PRO: "global", MINIMAX: "global"}),
    (["us", "global"], {FLASH: "us", PRO: "us", MINIMAX: "us"}),
])
def test_chaque_modele_tourne_dans_la_premiere_region_qui_le_sert(regions, attendu):
    for modele, region in attendu.items():
        assert runner_models.region_du_modele(modele, regions) == region, (modele, regions)
        assert runner_models.hors_route(modele, regions) is (region is None)
        assert runner_models.route_effective(modele, regions) == (
            region if region in ("eu", "us") else None)


def test_le_resolveur_ne_touche_que_la_famille_routee():
    assert runner_models.region_du_modele("claude-sonnet-5", []) == "global"
    assert runner_models.hors_route("claude-sonnet-5", []) is False
    # Aucune org (réglage non lu) : le routage global.
    assert runner_models.region_du_modele(FLASH, None) == "global"


def test_eu_et_us_le_catalogue_dit_la_region_de_chaque_modele(chine):
    from oto_mcp.capabilities import _modele
    chine["regions"] = ["eu", "us"]
    etat = _modele.etat_servi({"families": ["openrouter"]}, 42)
    par_id = {m["id"]: m for m in etat["models"]}
    assert par_id[FLASH]["hosting"]["region"] == "eu"
    assert par_id[PRO]["hosting"]["region"] == "us"
    assert par_id[MINIMAX]["hosting"]["region"] == "us"
    assert all(par_id[i].get("allowed", True) for i in (FLASH, PRO, MINIMAX))


def test_global_et_eu_les_autres_gardent_leurs_hotes_epingles(chine):
    from oto_mcp.capabilities import _modele
    chine["regions"] = ["global", "eu"]
    etat = _modele.etat_servi({"families": ["openrouter"]}, 42)
    par_id = {m["id"]: m for m in etat["models"]}
    assert par_id[FLASH]["hosting"]["in_region"] is True
    assert par_id[PRO]["hosting"]["hosts"] and not par_id[PRO]["hosting"].get("in_region")


def test_ensemble_vide_aucun_modele_ouvert(chine):
    from oto_mcp.capabilities import _modele
    chine["regions"] = []
    etat = _modele.etat_servi({"families": ["openrouter"]}, 42)
    ouverts = [m for m in etat["models"] if m["family"] == "openrouter"]
    assert ouverts and all(m["allowed"] is False and m["default"] is False for m in ouverts)
    with pytest.raises(AuthzDenied) as e:
        _modele.exige_region_permise(42, FLASH)
    assert e.value.code == "model_region_blocked" and "aucune" in str(e.value)


def test_le_depot_se_decide_par_travail(lancement):
    """`{global, eu}` : Flash part en UE sur le compte Business, V4 Pro en global sur le
    compte classique — la même org, deux dépôts."""
    lancement["regions"] = ["global", "eu"]
    flash = _lancer()
    assert flash["payload"]["openrouter_region"] == "eu"
    pro = runner_jobs._avec_cle(
        {"id": 10, "org_id": 42, "sub": "u-1", "delegated_token": "otd_x",
         "payload": {"model_family": "openrouter", "model": PRO,
                     "providers": ["streamlake/fp8"]}},
        "openrouter", "worker:banc", worker=True, metre=True, par_region=True)
    assert "openrouter_region" not in pro["payload"]
    assert pro["payload"]["providers"] == ["streamlake/fp8"]
    assert lancement["estampilles"] == [("openrouter_business", "platform"),
                                        ("openrouter", "platform")]
