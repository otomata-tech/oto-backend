"""L'ÉPISODE de blocage d'un agent, en base (`db/alertes_agents.py`, signal 1168).

Ce qu'une doublure ne peut pas prouver, c'est le SQL qui découpe les épisodes : des
travaux morts CONSÉCUTIFS depuis le dernier succès, annoncés une fois, rouverts par le
succès suivant — et rien pour un agent éteint ou sous le seuil. Joué sur une vraie base.
"""
from __future__ import annotations

import json

import pytest

ORG = 8400
SEUIL = 3


def _travail(tid, status, il_y_a_h, erreur=None, org=ORG):
    from oto_mcp.db._conn import _connect
    with _connect() as conn:
        conn.execute(
            "INSERT INTO runner_jobs (org_id, kind, payload, status, last_error, "
            "finished_at) VALUES (%s, 'start', %s::jsonb, %s, %s, "
            "NOW() - make_interval(hours => %s))",
            (org, json.dumps({"trigger_id": tid, "label": "x"}), status, erreur, il_y_a_h))


def _bloques():
    from oto_mcp.db import alertes_agents
    return {a["trigger_id"]: a for a in alertes_agents.agents_bloques(SEUIL)}


@pytest.fixture()
def agent(live):
    from oto_mcp.db import runner_triggers as rt
    t = rt.create_trigger(ORG, "jane", procedure="veille", tz="UTC", tools=["a"],
                          cron="0 6 * * *", next_due="2999-01-01 00:00:00+00",
                          label="Veille des leads")
    return t["id"]


def test_sous_le_seuil_rien(agent):
    _travail(agent, "failed", 30, "403")
    _travail(agent, "failed", 20, "403")
    assert agent not in _bloques()


def test_au_seuil_l_episode_se_releve_avec_son_dernier_motif(agent):
    for h, e in ((30, "ancien"), (20, "403 Access denied"), (10, "403 Access denied N")):
        _travail(agent, "failed", h, e)
    a = _bloques()[agent]
    assert (a["org_id"], a["libelle"], a["travaux"]) == (ORG, "Veille des leads", 3)
    assert a["motif"] == "403 Access denied N"


def test_un_succes_coupe_la_serie(agent):
    _travail(agent, "failed", 40)
    _travail(agent, "failed", 35)
    _travail(agent, "done", 30)
    _travail(agent, "failed", 20)
    _travail(agent, "failed", 10)
    assert agent not in _bloques(), "deux morts depuis le succès : sous le seuil"


def test_annonce_une_fois_puis_rouvert_par_le_succes_suivant(agent):
    from oto_mcp.db import alertes_agents
    for h in (30, 20, 10):
        _travail(agent, "failed", h)
    assert alertes_agents.marquer_annonces([agent]) == 1
    _travail(agent, "failed", 0)
    assert agent not in _bloques(), "même épisode : déjà annoncé"
    _travail(agent, "done", 0)
    for _ in range(3):
        _travail(agent, "failed", 0)
    # Le succès est postérieur à l'annonce : épisode neuf. (Même heure : on recule
    # l'annonce pour que l'ordre se lise sans ambiguïté.)
    from oto_mcp.db._conn import _connect
    with _connect() as conn:
        conn.execute("UPDATE runner_triggers SET echec_annonce_at = NOW() - interval "
                     "'1 hour' WHERE id = %s", (agent,))
    assert agent in _bloques()


def test_un_agent_eteint_ne_s_annonce_pas(agent):
    from oto_mcp.db import runner_triggers as rt
    for h in (30, 20, 10):
        _travail(agent, "failed", h)
    rt.update_trigger(agent, ORG, {"enabled": False})
    assert agent not in _bloques()


def test_hors_fenetre_rien(agent):
    for h in (24 * 9, 24 * 8, 24 * 7 + 1):
        _travail(agent, "failed", h)
    assert agent not in _bloques()


def test_la_marque_ne_date_pas_l_agent(agent):
    from oto_mcp.db import alertes_agents
    from oto_mcp.db import runner_triggers as rt
    alertes_agents.marquer_annonces([agent])
    assert rt.get_trigger(agent, ORG)["updated_at"] is None


def test_destinataires_sur_une_vraie_base_ecarte_l_operateur_et_le_suspendu(live):
    """Sur les VRAIES lignes `users` (`role`, `suspended_at`) : la doublure sans base ne
    prouve pas que la fiche lue porte ces colonnes."""
    from oto_mcp import alerte_agents_bloques as M
    from oto_mcp.db._conn import _connect
    with _connect() as conn:
        conn.execute("INSERT INTO orgs (id, name) VALUES (%s, 'o') ON CONFLICT (id) "
                     "DO NOTHING", (ORG,))
        for i, (sub, role, suspendu) in enumerate((
                ("op", "super_admin", False), ("adm", "member", False),
                ("susp", "member", True), ("prop", "member", False))):
            conn.execute(
                "INSERT INTO users (sub, email, role, suspended_at, suspended_by, "
                "suspended_reason) VALUES (%s, %s, %s, "
                "CASE WHEN %s THEN NOW() END, CASE WHEN %s THEN 'op' END, "
                "CASE WHEN %s THEN 'test' END)",
                (sub, f"{sub}@acme.test", role, suspendu, suspendu, suspendu))
            conn.execute(
                "INSERT INTO org_members (org_id, sub, org_role, joined_at) VALUES "
                "(%s, %s, %s, NOW() - make_interval(days => %s))",
                (ORG, sub, "org_member" if sub == "prop" else "org_admin", 10 - i))
    assert M.destinataires(ORG, proprietaires=["prop"]) == [
        ("prop", "prop@acme.test", False), ("adm", "adm@acme.test", True)]
    assert M.destinataire_admin(ORG) == ("adm", "adm@acme.test")


def test_ce_qu_un_membre_voit_suit_la_regle_d_acces_sur_une_vraie_base(live):
    """`agents_visibles` sur les VRAIES lectures de la règle d'accès des agents
    (`_acces_agent.niveaux` : rôle d'admin, partages vivants) : son agent, celui qu'on
    lui partage, jamais celui d'un autre ; un admin, tous."""
    from oto_mcp import alerte_agents_bloques as M
    from oto_mcp import ownership
    from oto_mcp.db import runner_triggers as rt
    from oto_mcp.db._conn import _connect
    with _connect() as conn:
        conn.execute("INSERT INTO orgs (id, name) VALUES (%s, 'o') ON CONFLICT (id) "
                     "DO NOTHING", (ORG,))
        for sub, role in (("v-adm", "org_admin"), ("v-m1", "org_member"), ("v-m2", "org_member")):
            conn.execute("INSERT INTO users (sub, email) VALUES (%s, %s) "
                         "ON CONFLICT (sub) DO NOTHING", (sub, f"{sub}@acme.test"))
            conn.execute("INSERT INTO org_members (org_id, sub, org_role) VALUES "
                         "(%s, %s, %s) ON CONFLICT DO NOTHING", (ORG, sub, role))

    def _agent(sub, label):
        return rt.create_trigger(ORG, sub, procedure="veille", tz="UTC", tools=["a"],
                                 cron="0 6 * * *", next_due="2999-01-01 00:00:00+00",
                                 label=label)["id"]
    a_m1, a_m2, a_m2_partage = _agent("v-m1", "a"), _agent("v-m2", "b"), _agent("v-m2", "c")
    ownership.grant("runner_trigger", str(a_m2_partage), "user", "v-m1", "read",
                    granted_by="v-m2")
    lignes = [{"trigger_id": t, "proprietaire": p}
              for t, p in ((a_m1, "v-m1"), (a_m2, "v-m2"), (a_m2_partage, "v-m2"))]
    vus = lambda sub: {a["trigger_id"] for a in M.agents_visibles(sub, ORG, lignes)}  # noqa: E731
    assert vus("v-m1") == {a_m1, a_m2_partage}
    assert vus("v-m2") == {a_m2, a_m2_partage}
    assert vus("v-adm") == {a_m1, a_m2, a_m2_partage}


# ── Les agents qui ATTENDENT un abonnement à reconnecter (`agents_sans_forfait`) ──────
# Leurs travaux ne meurent pas : la réservation les saute, ils attendent puis expirent.
# `agents_bloques` ne les voit jamais.

def _en_attente(tid, il_y_a_min, *, status="pending", sub="jane", famille="claude_subscription"):
    from oto_mcp.db._conn import _connect
    with _connect() as conn:
        conn.execute(
            "INSERT INTO runner_jobs (org_id, kind, payload, status, sub, created_at) "
            "VALUES (%s, 'start', %s::jsonb, %s, %s, NOW() - make_interval(mins => %s))",
            (ORG, json.dumps({"trigger_id": tid, "label": "x", "model_family": famille}),
             status, sub, il_y_a_min))


def _forfait(statut, *, depuis_min=120, sub="jane", last_ok_il_y_a_min=None):
    from oto_mcp.db._conn import _connect
    with _connect() as conn:
        # Un compte par personne dans ces bancs : celui qui existe est réécrit.
        conn.execute("DELETE FROM user_model_subscriptions WHERE sub = %s "
                     "AND famille = 'claude_subscription'", (sub,))
        conn.execute(
            "INSERT INTO user_model_subscriptions (sub, famille, sandbox_id, statut, "
            "updated_at, last_ok_at) VALUES (%s, 'claude_subscription', 'sb', %s, "
            "NOW() - make_interval(mins => %s), "
            "CASE WHEN %s::int IS NULL THEN NULL "
            "     ELSE NOW() - make_interval(mins => %s::int) END)",
            (sub, statut, depuis_min, last_ok_il_y_a_min, last_ok_il_y_a_min))


def _en_attente_de_forfait():
    from oto_mcp.db import alertes_agents
    return {a["trigger_id"]: a for a in alertes_agents.agents_sans_forfait()}


@pytest.fixture()
def agent_forfait(live):
    # La base est celle du MODULE : chaque banc part sans abonnement ni travail laissé
    # par un autre.
    from oto_mcp.db._conn import _connect
    with _connect() as conn:
        conn.execute("DELETE FROM user_model_subscriptions")
        conn.execute("DELETE FROM org_model_subscription_modes WHERE org_id = %s", (ORG,))
        conn.execute("DELETE FROM runner_jobs WHERE org_id = %s", (ORG,))
    from oto_mcp.db import runner_triggers as rt
    t = rt.create_trigger(ORG, "jane", procedure="veille", tz="UTC", tools=["a"],
                          cron="0 6 * * *", next_due="2999-01-01 00:00:00+00",
                          label="Alerte réponses", model="sub:sonnet")
    return t["id"]


def test_un_forfait_a_reconnecter_sous_un_travail_qui_attend_s_annonce(agent_forfait):
    _forfait("needs_login")
    _en_attente(agent_forfait, 90, status="expired")
    _en_attente(agent_forfait, 45)
    a = _en_attente_de_forfait()[agent_forfait]
    assert (a["org_id"], a["proprietaire"], a["libelle"]) == (ORG, "jane", "Alerte réponses")
    assert (a["forfait"], a["travaux"]) == ("needs_login", 2)
    assert agent_forfait not in _bloques(), "aucun travail mort : l'autre épisode est aveugle"


def test_une_connexion_jamais_finie_n_est_pas_un_forfait_deconnecte(agent_forfait):
    from oto_mcp.db._conn import _connect
    _forfait("disconnected")
    with _connect() as conn:
        conn.execute("UPDATE user_model_subscriptions SET sandbox_id = NULL "
                     "WHERE sub = 'jane'")
    _en_attente(agent_forfait, 90)
    assert agent_forfait not in _en_attente_de_forfait()


def _second_compte(statut):
    from oto_mcp.db._conn import _connect
    with _connect() as conn:
        return conn.execute(
            "INSERT INTO user_model_subscriptions (sub, famille, sandbox_id, statut, "
            "updated_at) VALUES ('jane', 'claude_subscription', 'sb2', %s, "
            "NOW() - interval '1 hour') RETURNING id", (statut,)).fetchone()["id"]


def test_un_second_compte_ne_tait_l_alerte_que_s_il_est_OUVERT_dans_l_org(agent_forfait):
    """Connecté ailleurs, il ne sert pas ce travail : sans alerte, l'attente serait
    muette."""
    from oto_mcp.db._conn import _connect
    _forfait("needs_login")
    _en_attente(agent_forfait, 45)
    with _connect() as conn:
        conn.execute("INSERT INTO orgs (id, name) VALUES (%s, 'o') ON CONFLICT DO NOTHING",
                     (ORG,))
        conn.execute("INSERT INTO users (sub) VALUES ('jane') ON CONFLICT DO NOTHING")
        conn.execute("INSERT INTO org_members (org_id, sub) VALUES (%s, 'jane') "
                     "ON CONFLICT DO NOTHING", (ORG,))
        conn.execute("DELETE FROM user_model_subscription_orgs WHERE sub = 'jane'")

        def ouvrir(compte):
            conn.execute("INSERT INTO user_model_subscription_orgs (sub, famille, org_id, "
                         "subscription_id) VALUES ('jane', 'claude_subscription', %s, %s)",
                         (ORG, compte))
            conn.commit()
        premier = conn.execute("SELECT id FROM user_model_subscriptions "
                               "WHERE sub = 'jane'").fetchone()["id"]
        conn.commit()
        second = _second_compte("connected")
        assert agent_forfait not in _en_attente_de_forfait(), \
            "aucun n'est ouvert ici : reconnecter le premier ne changerait rien"
        ouvrir(premier)
        assert _en_attente_de_forfait()[agent_forfait]["forfait"] == "needs_login"
        ouvrir(second)
        assert agent_forfait not in _en_attente_de_forfait(), "le second sert ici"


def test_rien_tant_que_l_attente_est_courte_ou_le_forfait_sert(agent_forfait):
    _forfait("needs_login", depuis_min=5)
    _en_attente(agent_forfait, 45)
    assert agent_forfait not in _en_attente_de_forfait(), "un needs_login de cinq minutes"
    _forfait("needs_login")
    from oto_mcp.db._conn import _connect
    with _connect() as conn:
        conn.execute("DELETE FROM runner_jobs WHERE org_id = %s", (ORG,))
    _en_attente(agent_forfait, 5)
    assert agent_forfait not in _en_attente_de_forfait(), "un travail tout juste enfilé"
    _en_attente(agent_forfait, 45)
    for statut in ("connected", "paused_limit"):
        _forfait(statut)
        assert agent_forfait not in _en_attente_de_forfait(), statut


def test_un_agent_passe_sur_une_cle_ou_eteint_ne_s_annonce_pas(agent_forfait):
    from oto_mcp.db import runner_triggers as rt
    _forfait("disconnected")
    _en_attente(agent_forfait, 45)
    assert agent_forfait in _en_attente_de_forfait()
    rt.update_trigger(agent_forfait, ORG, {"model": "claude-sonnet-5"})
    assert agent_forfait not in _en_attente_de_forfait(), "un vieux travail attend encore"
    rt.update_trigger(agent_forfait, ORG, {"model": "sub:sonnet", "enabled": False})
    assert agent_forfait not in _en_attente_de_forfait()


def test_annonce_une_fois_puis_rouvert_par_la_preuve_que_le_forfait_tenait(agent_forfait):
    from oto_mcp.db import alertes_agents
    from oto_mcp.db._conn import _connect
    _forfait("needs_login")
    _en_attente(agent_forfait, 45)
    assert alertes_agents.marquer_forfait_annonces([agent_forfait]) == 1
    assert agent_forfait not in _en_attente_de_forfait(), "déjà annoncé"
    # Reconnecté (preuve après l'annonce), puis retombé : une panne neuve.
    with _connect() as conn:
        conn.execute("UPDATE runner_triggers SET forfait_annonce_at = NOW() - interval "
                     "'3 hours' WHERE id = %s", (agent_forfait,))
    _forfait("needs_login", last_ok_il_y_a_min=150)
    assert agent_forfait in _en_attente_de_forfait()


def test_un_travail_que_le_pool_de_l_org_sert_n_attend_pas_le_titulaire(agent_forfait):
    # Org en pool exclusif : ses travaux ne tournent jamais sur le forfait du titulaire,
    # le reconnecter ne changerait rien — c'est la règle même de la réservation.
    from oto_mcp.db._conn import _connect
    _forfait("needs_login")
    _en_attente(agent_forfait, 45)
    assert agent_forfait in _en_attente_de_forfait()
    with _connect() as conn:
        conn.execute("INSERT INTO orgs (id, name) VALUES (%s, 'o') ON CONFLICT (id) "
                     "DO NOTHING", (ORG,))
        conn.execute("INSERT INTO org_model_subscription_modes (org_id, famille, mode) "
                     "VALUES (%s, 'claude_subscription', 'pool')", (ORG,))
    assert agent_forfait not in _en_attente_de_forfait()



def test_le_run_porte_par_un_autre_membre_n_est_pas_la_panne_du_titulaire(agent_forfait):
    _forfait("needs_login", sub="bob")
    _forfait("connected")
    _en_attente(agent_forfait, 45, sub="bob")
    assert agent_forfait not in _en_attente_de_forfait()


def test_annonce_a_reconnecter_puis_trois_echecs_sans_succes_s_annonce(agent_forfait):
    """L'agent est annoncé « abonnement à reconnecter » ; son titulaire reconnecte ;
    l'agent échoue ensuite trois fois pour une autre cause, sans jamais réussir.
    L'épisode d'échecs doit s'annoncer : l'annonce d'attente a sa marque à elle."""
    from oto_mcp.db import alertes_agents
    _forfait("needs_login")
    _en_attente(agent_forfait, 45)
    assert agent_forfait in _en_attente_de_forfait()
    assert alertes_agents.marquer_forfait_annonces([agent_forfait]) == 1
    _forfait("connected", last_ok_il_y_a_min=20)
    assert agent_forfait not in _en_attente_de_forfait()
    for h in (3, 2, 1):
        _travail(agent_forfait, "failed", h, "403 refusé")
    assert agent_forfait in _bloques(), "trois échecs après l'annonce d'attente"
    assert alertes_agents.marquer_annonces([agent_forfait]) == 1
    assert agent_forfait not in _bloques(), "annoncé une fois"


def test_annonce_d_echecs_puis_abonnement_a_reconnecter_s_annonce(agent_forfait):
    """L'inverse : un épisode d'échecs annoncé n'empêche pas l'attente d'abonnement qui
    suit (sans succès entre les deux) d'être annoncée."""
    from oto_mcp.db import alertes_agents
    for h in (6, 5, 4):
        _travail(agent_forfait, "failed", h, "403 refusé")
    assert alertes_agents.marquer_annonces([agent_forfait]) == 1
    _forfait("needs_login")
    _en_attente(agent_forfait, 45)
    assert agent_forfait in _en_attente_de_forfait()


def test_sans_abonnement_a_reconnecter_la_lecture_sort_d_emblee(agent_forfait, monkeypatch):
    from oto_mcp.db import alertes_agents
    _forfait("connected")
    _en_attente(agent_forfait, 45)
    lus = []
    from oto_mcp.db import runner_jobs
    monkeypatch.setattr(runner_jobs, "_par_le_pool",
                        lambda: lus.append(1) or "FALSE")
    assert alertes_agents.agents_sans_forfait() == []
    assert lus == [], "la requête des travaux n'a pas été composée"


def test_une_panne_plus_vieille_que_la_fenetre_dit_son_vrai_debut(agent_forfait):
    """Seize jours de panne s'annonçaient vieux de sept : le début et le compte étaient
    lus dans la fenêtre. Ils se lisent depuis le dernier succès — à commencer par le
    travail qui a ÉCHOUÉ en constatant la déconnexion."""
    from datetime import datetime, timedelta, timezone
    _forfait("needs_login")
    _en_attente(agent_forfait, 16 * 24 * 60, status="failed")
    for jours in (15, 10, 8, 2):
        _en_attente(agent_forfait, jours * 24 * 60, status="expired")
    _en_attente(agent_forfait, 45)
    a = _en_attente_de_forfait()[agent_forfait]
    assert a["travaux"] == 6
    depuis = a["depuis"]
    if isinstance(depuis, str):  # la connexion rend les dates en texte
        depuis = datetime.fromisoformat(depuis)
    if depuis.tzinfo is None:
        depuis = depuis.replace(tzinfo=timezone.utc)
    ecart = datetime.now(timezone.utc) - depuis
    assert timedelta(days=16) - timedelta(minutes=5) < ecart < timedelta(days=16, minutes=5)


def test_le_compte_s_arrete_au_dernier_succes(agent_forfait):
    _forfait("needs_login")
    _en_attente(agent_forfait, 5 * 24 * 60, status="expired")
    _travail(agent_forfait, "done", 3 * 24)
    _en_attente(agent_forfait, 2 * 24 * 60, status="failed")
    _en_attente(agent_forfait, 45)
    a = _en_attente_de_forfait()[agent_forfait]
    assert a["travaux"] == 2, "le travail d'avant le succès n'est pas de cette panne"


def test_une_panne_entierement_hors_fenetre_ne_s_annonce_pas(agent_forfait):
    _forfait("needs_login")
    _en_attente(agent_forfait, 10 * 24 * 60, status="expired")
    assert agent_forfait not in _en_attente_de_forfait(), "plus rien ne court"
