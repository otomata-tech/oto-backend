"""PLUSIEURS COMPTES d'abonnement par personne et par famille, EN BASE (18/12/2026).

Une personne peut connecter plusieurs comptes Claude : chacun a son bac à sable, son
état, son plafond, ses prêts et ses orgs. Ce que ces bancs tiennent, sur une vraie base :

1. la voie personnelle prend un compte SERVABLE du demandeur, ouvert dans l'org du
   travail et libre — le moins récemment servi d'abord — et l'écrit dans la charge
   (`_plateforme.abonnement_id`) ; la remise sert le sandbox de CE compte ;
2. un travail à la fois PAR COMPTE : deux comptes libres servent deux travaux en
   parallèle ;
3. tous les comptes au plafond : le travail ATTEND (aucune tentative brûlée), et ne se
   replie sur la clé de l'org que si AUCUN compte ne peut servir ;
4. le rapport de forfait va au compte qui a servi, et à lui seul ;
5. un travail pris avant la clé vise le plus ancien compte de son porteur ;
6. le pool : chaque compte prêté est un prêteur ;
7. un identifiant de compte est borné à sa personne ;
8. fusionner deux personnes abonnées garde les comptes des deux.
"""
from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone

import pytest

_F = "claude_subscription"
_API = "anthropic"


@pytest.fixture(scope="module", autouse=True)
def _cle_maitre():
    avant = os.environ.get("OTO_MCP_MASTER_KEY")
    os.environ["OTO_MCP_MASTER_KEY"] = "5" * 64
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


def _org(nom, *membres, mode="personnel", repli=False):
    from oto_mcp import org_store
    from oto_mcp.db import org_subscription_pool as P
    admin = _personne(f"{nom}-admin")
    oid = org_store.create_org(f"Org {nom}", created_by=admin)
    org_store.add_org_member(oid, admin, "org_admin")
    for m in membres:
        org_store.add_org_member(oid, _personne(m), "org_member")
    if mode:
        P.poser_mode(oid, _F, mode, admin)
    if repli:
        P.set_repli_api(oid, _F, True, admin)
    return oid


def _futur(heures=1):
    return datetime.now(timezone.utc) + timedelta(hours=heures)


def _compte(sub, *, statut="connected", reset=None, ouvert_dans=(), pret_a=()):
    """Un compte NEUF de `sub`, connecté dans son propre bac à sable (ou dans l'état
    `statut`), ouvert dans `ouvert_dans`, prêté à `pret_a`. Rend son identifiant."""
    from oto_mcp.db import org_subscription_pool as P
    from oto_mcp.db import user_subscriptions as US
    _personne(sub)
    cid = US.ouvrir_compte(sub, _F)["id"]
    US.upsert_sandbox(sub, _F, f"sb-{sub}-{cid}", compte_id=cid)
    US.marquer_statut(sub, _F, statut, limit_reset_at=reset, ok=statut == "connected",
                      epuise=statut == "paused_limit", compte_id=cid)
    if ouvert_dans:
        US.poser_orgs_servies(sub, _F, ouvert_dans, compte_id=cid)
    if pret_a:
        P.poser_prets(sub, _F, pret_a, compte_id=cid)
    return cid


def _travail(org, sub):
    from oto_mcp import db
    return db.enqueue_job(org, "start", sub=sub,
                          payload={"procedure": "p", "model": "sub:sonnet",
                                   "model_family": _F})["id"]


def _claim(org, worker="w-comptes"):
    from oto_mcp import db
    return db.claim_next_job(org, worker, lease_seconds=60, depot=_F, famille_seule=True)


def _compte_pris(job):
    return job["payload"]["_plateforme"]["abonnement_id"]


def _etat(job_id):
    from oto_mcp.db._conn import _connect
    with _connect() as conn:
        return dict(conn.execute("SELECT status, attempts FROM runner_jobs WHERE id = %s",
                                 (job_id,)).fetchone())


def test_le_premier_compte_au_plafond_le_travail_part_sur_le_SECOND(live):
    from oto_mcp.capabilities import runner_jobs as cap
    oid = _org("deux", "deux-dem")
    a = _compte("deux-dem", statut="paused_limit", reset=_futur(), ouvert_dans=[oid])
    b = _compte("deux-dem", ouvert_dans=[oid])
    assert a < b
    jid = _travail(oid, "deux-dem")

    pris = _claim(oid)
    assert pris is not None and pris["id"] == jid, "le second compte sert : rien n'attend"
    plateforme = pris["payload"]["_plateforme"]
    assert plateforme["abonnement"] == "deux-dem"
    assert plateforme["abonnement_id"] == b, "le compte au plafond est sauté"
    assert plateforme["pool"] is False
    remis = cap._avec_abonnement(pris, _F, "w-comptes")
    assert remis["sandbox_id"] == f"sb-deux-dem-{b}", "le sandbox du compte CHOISI"


def test_un_worker_qui_SONDE_prend_d_abord_le_compte_CONNECTE(live):
    """Un plafond ANCIEN se sert au worker qui sonde : il ne passe pas devant un compte
    connecté pour autant, même moins récemment servi."""
    from oto_mcp import db
    from oto_mcp.db._conn import _connect
    oid = _org("sonde", "sonde-dem")
    a = _compte("sonde-dem", statut="paused_limit", reset=_futur(), ouvert_dans=[oid])
    b = _compte("sonde-dem", ouvert_dans=[oid])
    with _connect() as conn:
        conn.execute("UPDATE user_model_subscriptions SET updated_at = NOW() - "
                     "interval '3 hours', servi_at = NULL WHERE id = %s", (a,))
        conn.execute("UPDATE user_model_subscriptions SET servi_at = NOW() "
                     "WHERE id = %s", (b,))
    _travail(oid, "sonde-dem")
    pris = db.claim_next_job(oid, "w-sonde", lease_seconds=60, depot=_F,
                             famille_seule=True, sonde=True)
    assert _compte_pris(pris) == b


def test_deux_comptes_libres_servent_deux_travaux_en_parallele_et_tournent(live):
    from oto_mcp import db
    oid = _org("para", "para-dem")
    a = _compte("para-dem", ouvert_dans=[oid])
    b = _compte("para-dem", ouvert_dans=[oid])
    jobs = [_travail(oid, "para-dem") for _ in range(4)]

    un, deux = _claim(oid), _claim(oid)
    assert (un["id"], _compte_pris(un)) == (jobs[0], a), "jamais servis : le plus ancien"
    assert (deux["id"], _compte_pris(deux)) == (jobs[1], b), "a est en vol : b, en parallèle"
    assert _claim(oid) is None, "un travail à la fois PAR COMPTE : le troisième attend"

    db.complete_job(un["id"], "w-comptes", ok=True)
    db.complete_job(deux["id"], "w-comptes", ok=True)
    assert _compte_pris(_claim(oid)) == a, "a a servi AVANT b : c'est lui le moins récent"


def test_un_compte_non_ouvert_dans_l_org_ne_sert_pas(live):
    oid = _org("ouv", "ouv-dem")
    autre = _org("ouv2", "ouv-dem")
    _compte("ouv-dem", ouvert_dans=[autre])
    b = _compte("ouv-dem", ouvert_dans=[oid])
    _travail(oid, "ouv-dem")
    assert _compte_pris(_claim(oid)) == b, "seul le compte ouvert ICI sert"


def test_tous_les_comptes_au_plafond_le_travail_ATTEND(live):
    oid = _org("plaf", "plaf-dem")
    _compte("plaf-dem", statut="paused_limit", reset=_futur(), ouvert_dans=[oid])
    _compte("plaf-dem", statut="paused_limit", reset=_futur(2), ouvert_dans=[oid])
    jid = _travail(oid, "plaf-dem")
    assert _claim(oid) is None
    assert _etat(jid) == {"status": "pending", "attempts": 0}, "attendre ne brûle rien"


def _cle_org(org_id):
    from oto_mcp import credentials_store as CR
    from oto_mcp.db import connector_settings as CS
    CS.set_connector_setting("org", str(org_id), _API, "runner.org_key_required", "true")
    CR.set_credential("org", str(org_id), _API, "sk-test-secret")


def _repli(org):
    from oto_mcp import db
    from oto_mcp.capabilities import _abonnement
    return db.repli_disponible(org, None, "w-api", _API, _abonnement.DEFAUT_LIMITE_PCT,
                               lease_seconds=60)


def test_le_repli_ne_part_que_si_AUCUN_compte_ne_peut_servir(live):
    from oto_mcp import db
    oid = _org("rep", "rep-dem", repli=True)
    _cle_org(oid)
    _compte("rep-dem", statut="paused_limit", reset=_futur(), ouvert_dans=[oid])
    b = _compte("rep-dem", ouvert_dans=[oid])
    # b est OCCUPÉ (un travail en vol) : le suivant l'attend, il ne se replie pas.
    _travail(oid, "rep-dem")
    occupe = _claim(oid)
    assert _compte_pris(occupe) == b
    jid = _travail(oid, "rep-dem")
    assert _repli(oid) is None, "un compte occupé servira : pas de repli payé"

    # b passe au plafond à son tour : plus aucun compte ne peut servir.
    db.complete_job(occupe["id"], "w-comptes", ok=True)
    from oto_mcp.db import user_subscriptions as US
    US.marquer_statut("rep-dem", _F, US.PLAFOND, limit_reset_at=_futur(), epuise=True,
                      compte_id=b)
    row = _repli(oid)
    assert row is not None and row["id"] == jid, "tous au plafond : le repli part"
    assert row["payload"]["_plateforme"]["repli"]["mode"] == "personnel"


def test_un_compte_a_reconnecter_ne_bloque_pas_le_repli_de_l_autre_au_plafond(live):
    oid = _org("rep2", "rep2-dem", repli=True)
    _cle_org(oid)
    _compte("rep2-dem", statut="paused_limit", reset=_futur(), ouvert_dans=[oid])
    _compte("rep2-dem", statut="needs_login", ouvert_dans=[oid])
    jid = _travail(oid, "rep2-dem")
    assert _claim(oid) is None, "aucun compte ne sert : le travail attend"
    row = _repli(oid)
    assert row is not None and row["id"] == jid


def test_le_rapport_de_forfait_va_au_compte_qui_a_SERVI(live):
    from oto_mcp.capabilities import _abonnement
    from oto_mcp.db import user_subscriptions as US
    oid = _org("rap", "rap-dem")
    a = _compte("rap-dem", ouvert_dans=[oid])
    b = _compte("rap-dem", ouvert_dans=[oid])
    _travail(oid, "rap-dem")
    _travail(oid, "rap-dem")
    _claim(oid)
    sur_b = _claim(oid)
    assert _compte_pris(sur_b) == b
    echeance = int(_futur().timestamp())
    _abonnement.noter_rapport_du_travail(
        sur_b["id"], True, {"abonnement": {"etat": "rejected", "fenetre": "five_hour",
                                           "echeance": echeance}})
    assert US.get_subscription("rap-dem", _F, b)["statut"] == US.PLAFOND
    assert US.get_subscription("rap-dem", _F, a)["statut"] == US.CONNECTE, \
        "l'autre compte n'a rien rapporté : il sert toujours"


def test_un_travail_pris_avant_la_cle_vise_le_PLUS_ANCIEN_compte(live):
    from oto_mcp import db
    from oto_mcp.db._conn import _connect
    oid = _org("vieux", "vieux-dem")
    a = _compte("vieux-dem", ouvert_dans=[oid])
    _compte("vieux-dem", ouvert_dans=[oid])
    jid = _travail(oid, "vieux-dem")
    with _connect() as conn:
        # Un travail pris par le code d'AVANT : `_plateforme.abonnement` sans
        # `abonnement_id`.
        conn.execute(
            "UPDATE runner_jobs SET status = 'claimed', claimed_by = 'w-vieux', "
            "lease_until = NOW() + interval '1 minute', attempts = 1, "
            "payload = payload || jsonb_build_object('_plateforme', jsonb_build_object("
            "'abonnement', 'vieux-dem', 'pool', false)) WHERE id = %s", (jid,))
    assert db.porteur_et_famille(jid)["abonnement_id"] == a
    _travail(oid, "vieux-dem")
    assert _compte_pris(_claim(oid)) != a, "le plus ancien est en vol : l'autre sert"


def test_en_pool_chaque_compte_prete_est_un_preteur(live):
    from oto_mcp.db import org_subscription_pool as P
    oid = _org("pool", "pool-dem", "pool-p", mode="pool")
    a = _compte("pool-p", pret_a=[oid])
    b = _compte("pool-p", pret_a=[oid])
    assert P.taille_du_pool(oid, _F) == 2
    assert [p["subscription_id"] for p in P.preteurs(oid, _F)] == [a, b]
    _travail(oid, "pool-dem")
    _travail(oid, "pool-dem")
    pris = {_compte_pris(_claim(oid)), _compte_pris(_claim(oid))}
    assert pris == {a, b}, "deux comptes prêtés, deux travaux en parallèle"


def test_un_identifiant_de_compte_est_borne_a_sa_personne(live):
    from oto_mcp.db import user_subscriptions as US
    a = _compte("borne-moi")
    _personne("borne-autre")
    assert US.get_subscription("borne-autre", _F, a) is None
    assert US.marquer_statut("borne-autre", _F, US.DECONNECTE, compte_id=a) is None
    assert US.oublier("borne-autre", _F, a) is None
    assert US.get_subscription("borne-moi", _F, a)["statut"] == US.CONNECTE


def test_dix_comptes_au_plus(live):
    from oto_mcp.db import user_subscriptions as US
    for _ in range(US.COMPTES_MAX):
        _compte("dix-moi")
    with pytest.raises(US.TropDeComptes):
        US.ouvrir_compte("dix-moi", _F)


def test_une_connexion_en_attente_est_reprise_pas_empilee(live):
    from oto_mcp.db import user_subscriptions as US
    _personne("att-moi")
    un = US.ouvrir_compte("att-moi", _F)
    deux = US.ouvrir_compte("att-moi", _F)
    assert un["id"] == deux["id"]
    assert un["sandbox_id"] is None and un["statut"] == US.DECONNECTE


def test_la_reservation_ecrit_le_COMPTE_et_la_remise_sert_SON_sandbox(live):
    from oto_mcp.capabilities import runner_jobs as cap
    oid = _org("ecrit", "ecrit-dem")
    a = _compte("ecrit-dem", ouvert_dans=[oid])
    jid = _travail(oid, "ecrit-dem")
    pris = _claim(oid)
    assert pris is not None and pris["id"] == jid
    plateforme = pris["payload"]["_plateforme"]
    assert (plateforme["abonnement"], plateforme["abonnement_id"], plateforme["pool"]) == (
        "ecrit-dem", a, False)
    assert cap._avec_abonnement(pris, _F, "w-comptes")["sandbox_id"] == f"sb-ecrit-dem-{a}"
    _travail(oid, "ecrit-dem")
    assert _claim(oid) is None, "un travail à la fois PAR COMPTE"


def test_un_travail_pris_avant_la_cle_vise_le_compte_de_son_porteur(live):
    from oto_mcp import db
    from oto_mcp.db._conn import _connect
    oid = _org("avant", "avant-dem")
    a = _compte("avant-dem", ouvert_dans=[oid])
    jid = _travail(oid, "avant-dem")
    with _connect() as conn:
        # Un travail pris par le code d'AVANT : `_plateforme.abonnement` sans
        # `abonnement_id`.
        conn.execute(
            "UPDATE runner_jobs SET status = 'claimed', claimed_by = 'w-vieux', "
            "lease_until = NOW() + interval '1 minute', attempts = 1, "
            "payload = payload || jsonb_build_object('_plateforme', jsonb_build_object("
            "'abonnement', 'avant-dem', 'pool', false)) WHERE id = %s", (jid,))
    assert db.porteur_et_famille(jid)["abonnement_id"] == a
    _travail(oid, "avant-dem")
    assert _claim(oid) is None, "son compte est en vol : le suivant attend"


def test_en_pool_le_COMPTE_prete_sert(live):
    from oto_mcp.db import org_subscription_pool as P
    oid = _org("pool-un", "pool-un-dem", "pool-un-p", mode="pool")
    a = _compte("pool-un-p", pret_a=[oid])
    assert [p["subscription_id"] for p in P.preteurs(oid, _F)] == [a]
    _travail(oid, "pool-un-dem")
    assert _compte_pris(_claim(oid)) == a


def test_fusionner_deux_ABONNES_garde_les_comptes_des_deux(live):
    from oto_mcp import db
    from oto_mcp.db import org_subscription_pool as P
    from oto_mcp.db import user_subscriptions as US
    oid = _org("fus", "fus-ancien", "fus-reste")
    a = _compte("fus-ancien", ouvert_dans=[oid], pret_a=[oid])
    b = _compte("fus-reste", ouvert_dans=[oid], pret_a=[oid])
    assert db.migrate_sub("fus-ancien", "fus-reste", operator_source="test") is True
    assert [c["id"] for c in US.comptes("fus-reste", _F)] == [a, b]
    assert [c["id"] for c in US.comptes_ouverts_dans("fus-reste", _F, oid)] == [a, b]
    assert [(p["sub"], p["subscription_id"]) for p in P.preteurs(oid, _F)] == [
        ("fus-reste", a), ("fus-reste", b)]
