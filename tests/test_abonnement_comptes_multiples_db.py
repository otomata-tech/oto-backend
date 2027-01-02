"""Un abonnement est un COMPTE désigné par son identifiant, EN BASE (18/12/2026).

Ce que ces bancs tiennent, avec UN compte par personne et par famille (la clé `(sub,
famille)` n'en admet pas d'autre avant le lot B, la bascule de clé) :

1. la réservation écrit dans la charge le compte qui sert (`_plateforme.abonnement_id`),
   la remise sert SON sandbox, et il n'a qu'un travail en vol ;
2. un travail pris avant la clé vise le plus ancien compte de son porteur ;
3. un identifiant de compte est borné à sa personne ;
4. une connexion en attente est reprise, pas empilée.
"""
from __future__ import annotations

import os

import pytest

_F = "claude_subscription"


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


def test_un_identifiant_de_compte_est_borne_a_sa_personne(live):
    from oto_mcp.db import user_subscriptions as US
    a = _compte("borne-moi")
    _personne("borne-autre")
    assert US.get_subscription("borne-autre", _F, a) is None
    assert US.marquer_statut("borne-autre", _F, US.DECONNECTE, compte_id=a) is None
    assert US.oublier("borne-autre", _F, a) is None
    assert US.get_subscription("borne-moi", _F, a)["statut"] == US.CONNECTE


def test_une_connexion_en_attente_est_reprise_pas_empilee(live):
    from oto_mcp.db import user_subscriptions as US
    _personne("att-moi")
    un = US.ouvrir_compte("att-moi", _F)
    deux = US.ouvrir_compte("att-moi", _F)
    assert un["id"] == deux["id"]
    assert un["sandbox_id"] is None and un["statut"] == US.DECONNECTE
