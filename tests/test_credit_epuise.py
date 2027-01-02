"""Un CRÉDIT ÉPUISÉ chez le fournisseur ne se rejoue pas, et ne paie pas un repli.

22/12/2026 : la clé d'une org, Anthropic n'avait plus de crédit. Deux défauts :

1. chaque travail refusé en `billing_error` était rejoué jusqu'à son plafond —
   il conclut désormais
   `failed` à la première, la raison écrite ;
2. quand l'abonnement du demandeur touchait son plafond, ses travaux se repliaient
   sur cette clé et y mouraient — une clé connue sans crédit ne paie plus le repli :
   le travail reste en file pour son abonnement, comme dans une org sans clé.
"""
from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone

import pytest

from oto_mcp.db.runner_jobs import RAISON_CREDIT_EPUISE, credit_epuise, refus_passager

_F = "claude_subscription"
_API = "anthropic"
_BILLING_CLI = "fin_anormale (billing_error, HTTP 400 : Credit balance is too low)"
_BILLING_API = ("BadRequestError : HTTP 400 invalid_request_error — Your credit balance "
                "is too low to access the Anthropic API. Please go to Plans & Billing")


# ── Le motif ────────────────────────────────────────────────────────────────

_EPUISES = [
    _BILLING_CLI,
    _BILLING_API,
    "RateLimitError : HTTP 429 insufficient_quota — You exceeded your current quota",
    'RuntimeError : chat/completions → 429 : {"error": {"type": "insufficient_quota"}}',
    'RuntimeError : conversations → 402 : {"message": "payment required"}',
    "PermissionDeniedError : HTTP 403 billing_error — Your account cannot be billed",
    "APIStatusError : HTTP 402 — Insufficient credits",
    'RuntimeError : chat/completions → 402 : {"error": {"code": 402}}',
]


@pytest.mark.parametrize("motif", _EPUISES)
def test_un_credit_epuise_se_reconnait(motif):
    assert credit_epuise(motif)
    assert not refus_passager(motif), "jamais passager non plus"


_AUTRES = [
    None, "", "boom",
    "fin_anormale (rate_limit, HTTP 429 : Rate limit reached)",
    "fin_anormale (authentication_failed, HTTP 401 : invalid x-api-key)",
    "InternalServerError : HTTP 529 overloaded_error — Overloaded",
    "fin_anormale (max_tokens)",
    # Un « 402 » ou un « crédit » d'un AUTRE service que le fournisseur du modèle.
    "McpError : HTTP 402 — insufficient credits",
    'BackendError : /api/outils → 402 : {"detail": "insufficient credits"}',
    "RuntimeError : l'outil de recherche répond HTTP 402",
    "le CRM a refusé la ligne (HTTP 402, insufficient_quota)",
]


@pytest.mark.parametrize("motif", _AUTRES)
def test_un_autre_echec_n_en_est_pas_un(motif):
    assert not credit_epuise(motif)


def test_le_sql_reconnait_les_memes_motifs_que_python(live):
    """La porte du repli lit le motif en SQL, sur des travaux d'avant la raison en tête."""
    from oto_mcp.db.runner_jobs import _CREDIT_EPUISE_MOTIF
    from oto_mcp.db._conn import _connect
    with _connect() as conn:
        for motif in [*_EPUISES, *_AUTRES]:
            if motif is None:
                continue
            lu = conn.execute("SELECT %s::text ~* %s AS oui", (motif, _CREDIT_EPUISE_MOTIF))
            assert lu.fetchone()["oui"] is credit_epuise(motif), motif


# ── 1. Conclu sans rejeu ───────────────────────────────────────────────────

def _echouer(d, org_id, worker, motif):
    from oto_mcp.db._conn import _connect
    with _connect() as conn:
        conn.execute("UPDATE runner_jobs SET due_at = NOW() WHERE org_id = %s "
                     "AND status = 'pending'", (org_id,))
    job = d.claim_next_job(org_id, worker, lease_seconds=60)
    assert job, "le travail doit être réservable"
    return job["id"], d.complete_job(job["id"], worker, False, error=motif)


@pytest.mark.parametrize("motif", [_BILLING_CLI, _BILLING_API])
def test_un_credit_epuise_conclut_failed_a_la_premiere_tentative(live, motif):
    from oto_mcp import db as d

    org = 9401 if motif == _BILLING_CLI else 9402
    d.enqueue_job(org, "start", payload={"procedure": "p"})
    jid, res = _echouer(d, org, "w-credit", motif)

    assert res["status"] == "failed" and res["attempts"] == 1
    job = d.get_job(jid, org)
    assert job["status"] == "failed"
    assert job["finished_at"] is not None
    assert job["last_error"].startswith(RAISON_CREDIT_EPUISE)
    assert motif[:40] in job["last_error"], "le motif du fournisseur reste lisible"
    erreurs = job["attempt_errors"]
    assert len(erreurs) == 1 and erreurs[0]["error"].startswith(RAISON_CREDIT_EPUISE)


def test_un_echec_ordinaire_est_toujours_rejoue(live):
    from oto_mcp import db as d

    org = 9403
    d.enqueue_job(org, "start", payload={"procedure": "p"})
    jid, res = _echouer(d, org, "w-ordinaire", "boom")
    assert res["status"] == "pending"
    assert d.get_job(jid, org)["last_error"] == "boom"


# ── 2. Pas de repli vers une clé sans crédit ───────────────────────────────

@pytest.fixture(scope="module", autouse=True)
def _cle_maitre():
    avant = os.environ.get("OTO_MCP_MASTER_KEY")
    os.environ["OTO_MCP_MASTER_KEY"] = "6" * 64
    yield
    if avant is None:
        os.environ.pop("OTO_MCP_MASTER_KEY", None)
    else:
        os.environ["OTO_MCP_MASTER_KEY"] = avant


def _personne(sub):
    from oto_mcp.db._conn import _connect
    with _connect() as conn:
        conn.execute("INSERT INTO users (sub) VALUES (%s) ON CONFLICT DO NOTHING", (sub,))
    return sub


def _org_au_plafond(nom):
    """Une org au repli ouvert, sa clé Anthropic déposée, un demandeur dont
    l'abonnement (ouvert dans l'org) est au plafond jusqu'à dans une heure."""
    from oto_mcp import org_store
    from oto_mcp import credentials_store as CR
    from oto_mcp.db import org_subscription_pool as P
    from oto_mcp.db import user_subscriptions as US
    from oto_mcp.db._conn import _connect
    admin, dem = _personne(f"{nom}-admin"), _personne(f"{nom}-dem")
    oid = org_store.create_org(f"Org {nom}", created_by=admin)
    org_store.add_org_member(oid, admin, "org_admin")
    org_store.add_org_member(oid, dem, "org_member")
    P.set_repli_api(oid, _F, True, admin)
    US.upsert_sandbox(dem, _F, f"sandbox-{dem}")
    US.marquer_statut(dem, _F, "paused_limit",
                      limit_reset_at=datetime.now(timezone.utc) + timedelta(hours=1),
                      ok=False, epuise=True)
    with _connect() as conn:
        conn.execute("INSERT INTO user_model_subscription_orgs "
                     "(sub, famille, org_id, subscription_id) "
                     "SELECT ab.sub, ab.famille, %s, ab.id FROM user_model_subscriptions ab "
                     "WHERE ab.sub = %s AND ab.famille = %s ON CONFLICT DO NOTHING",
                     (oid, dem, _F))
    CR.set_credential("org", str(oid), _API, "sk-test-secret")
    # La clé est ancienne : les refus des tests lui sont postérieurs.
    with _connect() as conn:
        conn.execute("UPDATE connector_credentials SET set_at = NOW() - interval '1 day' "
                     "WHERE entity_type = 'org' AND entity_id = %s", (str(oid),))
    return oid, dem


def _travail(oid, dem, *, a_la_main=False, **charge):
    """`a_la_main` : la personne qui l'a lancé (`_lance_par`), posée par le serveur."""
    from oto_mcp import db
    return db.enqueue_job(oid, "start", sub=dem, lance_par=dem if a_la_main else None,
                          payload={"procedure": "p", "model": "sub:sonnet",
                                   "model_family": _F, **charge})["id"]


def _fini(oid, status, erreur=None, il_y_a_s=60, famille=_API, plateforme=None):
    """Un travail de l'org déjà conclu, sur `famille`, il y a `il_y_a_s` secondes."""
    from oto_mcp.db._conn import _connect
    import json
    payload = {"procedure": "p", "model": "claude-sonnet-5-5", "model_family": famille}
    if plateforme:
        payload["_plateforme"] = plateforme
    with _connect() as conn:
        conn.execute(
            "INSERT INTO runner_jobs (org_id, kind, payload, status, attempts, "
            "last_error, finished_at) VALUES (%s, 'start', %s::jsonb, %s, 1, %s, "
            "NOW() - make_interval(secs => %s))",
            (oid, json.dumps(payload), status, erreur, il_y_a_s))


def _repli(oid):
    from oto_mcp import db
    from oto_mcp.capabilities import _abonnement
    return db.repli_disponible(oid, None, "w-api", _API, _abonnement.DEFAUT_LIMITE_PCT,
                               lease_seconds=60)


def _statut(jid):
    from oto_mcp.db._conn import _connect
    with _connect() as conn:
        return conn.execute("SELECT status FROM runner_jobs WHERE id = %s",
                            (jid,)).fetchone()["status"]


def test_temoin_sans_refus_le_travail_se_replie(live):
    oid, dem = _org_au_plafond("cr0")
    jid = _travail(oid, dem)
    row = _repli(oid)
    assert row is not None and row["id"] == jid


def test_une_cle_sans_credit_ne_paie_pas_le_repli(live):
    oid, dem = _org_au_plafond("cr1")
    _fini(oid, "failed", RAISON_CREDIT_EPUISE + _BILLING_CLI)
    jid = _travail(oid, dem)

    assert _repli(oid) is None, "la clé connue sans crédit ne paie pas le repli"
    assert _statut(jid) == "pending", "le travail attend son abonnement, sans échec"


def test_un_refus_d_avant_le_correctif_compte_aussi(live):
    """Un `failed` au plafond de tentatives, sans la raison en tête (avant ce lot)."""
    oid, dem = _org_au_plafond("cr2")
    _fini(oid, "failed", _BILLING_API)
    _travail(oid, dem)
    assert _repli(oid) is None


def test_un_succes_depuis_rouvre_le_repli(live):
    """L'org a rechargé : un travail réussi sur la même famille après le refus."""
    oid, dem = _org_au_plafond("cr3")
    _fini(oid, "failed", _BILLING_CLI, il_y_a_s=600)
    _fini(oid, "done", il_y_a_s=60)
    jid = _travail(oid, dem)
    row = _repli(oid)
    assert row is not None and row["id"] == jid


def test_un_refus_ancien_ne_ferme_plus_le_repli(live):
    from oto_mcp.db.runner_jobs import CLE_SANS_CREDIT_S
    oid, dem = _org_au_plafond("cr4")
    _fini(oid, "failed", _BILLING_CLI, il_y_a_s=CLE_SANS_CREDIT_S + 60)
    jid = _travail(oid, dem)
    row = _repli(oid)
    assert row is not None and row["id"] == jid


def test_seul_un_refus_paye_par_la_cle_de_l_org_compte(live):
    """Un refus sur une clé PARTAGÉE, ou d'un repli payé par la plateforme, ne dit rien
    du crédit de la clé de l'org ; un refus sur une autre famille non plus."""
    oid, dem = _org_au_plafond("cr5")
    _fini(oid, "failed", _BILLING_CLI, plateforme={"cle_partagee": {"depot": _API}})
    _fini(oid, "failed", _BILLING_CLI,
          plateforme={"repli": {"payeur": "cle_plateforme"}})
    _fini(oid, "failed", _BILLING_CLI, famille="openai")
    jid = _travail(oid, dem)
    row = _repli(oid)
    assert row is not None and row["id"] == jid



# ── 3. Un lancement À LA MAIN passe la porte ───────────────────────────────
# Une personne qui relance (`run_now`, `rerun`) a peut-être rechargé le crédit de son
# org : elle doit pouvoir débloquer sans attendre la fin de la fenêtre.

def test_un_lancement_a_la_main_passe_la_porte_puis_son_succes_la_rouvre(live):
    from oto_mcp import db
    oid, dem = _org_au_plafond("cr6")
    _fini(oid, "failed", RAISON_CREDIT_EPUISE + _BILLING_CLI)
    programme = _travail(oid, dem, trigger_id=1)
    main = _travail(oid, dem, a_la_main=True, trigger_id=1)

    row = _repli(oid)
    assert row is not None and row["id"] == main, "le lancement à la main seul se replie"
    assert _statut(programme) == "pending", "le travail programmé attend toujours"

    # Il réussit (l'org avait rechargé) : la porte se rouvre pour tous.
    db.complete_job(main, "w-api", True)
    row = _repli(oid)
    assert row is not None and row["id"] == programme


def test_un_lancement_a_la_main_refuse_conclut_une_fois_en_le_disant(live):
    from oto_mcp import db
    oid, dem = _org_au_plafond("cr7")
    _fini(oid, "failed", RAISON_CREDIT_EPUISE + _BILLING_CLI)
    main = _travail(oid, dem, a_la_main=True)

    row = _repli(oid)
    assert row is not None and row["id"] == main
    res = db.complete_job(main, "w-api", False, error=_BILLING_CLI)
    assert res["status"] == "failed" and res["attempts"] == 1, "aucun rejeu"
    erreur = db.get_job(main, oid)["last_error"]
    assert erreur.startswith(RAISON_CREDIT_EPUISE) and "plus de crédit" in erreur


@pytest.mark.parametrize("charge", [
    {"trigger_id": 1},                                     # programmé (horloge)
    {"trigger_id": 1, "hook": {"delivery_id": 1}},         # webhook
    {"trigger_id": 1, "_lance_par": "sub-forge"},          # marqueur glissé dans la charge
])
def test_programme_webhook_ou_charge_forgee_respectent_la_porte(live, charge):
    from oto_mcp import db
    oid, dem = _org_au_plafond(f"cr8-{len(charge)}-{'hook' in charge}")
    _fini(oid, "failed", RAISON_CREDIT_EPUISE + _BILLING_CLI)
    jid = _travail(oid, dem, **charge)
    assert db.CHAMP_LANCE_PAR not in db.charge_du_travail(jid), \
        "seul le serveur pose le marqueur"
    assert _repli(oid) is None
    assert _statut(jid) == "pending"


def test_une_cle_reposee_depuis_le_refus_rouvre_le_repli(live):
    """Remplacer la clé vide n'attend pas la fin de la fenêtre."""
    from oto_mcp import credentials_store as CR
    oid, dem = _org_au_plafond("cr9")
    _fini(oid, "failed", _BILLING_CLI)
    jid = _travail(oid, dem)
    assert _repli(oid) is None
    CR.set_credential("org", str(oid), _API, "sk-test-neuve")
    row = _repli(oid)
    assert row is not None and row["id"] == jid


def test_les_travaux_d_une_org_sans_credit_ne_cachent_pas_ceux_des_autres(live):
    """Plus de travaux bloqués que la limite des candidats : l'autre org se replie."""
    from oto_mcp import db
    from oto_mcp.capabilities import _abonnement
    sans, dem_sans = _org_au_plafond("cr11")
    _fini(sans, "failed", _BILLING_CLI)
    bloques = [_travail(sans, dem_sans) for _ in range(30)]
    autre, dem_autre = _org_au_plafond("cr12")
    jid = _travail(autre, dem_autre)

    row = db.repli_disponible(None, [sans, autre], "w-api", _API,
                              _abonnement.DEFAUT_LIMITE_PCT, lease_seconds=60)
    assert row is not None and row["id"] == jid
    assert {_statut(j) for j in bloques} == {"pending"}
