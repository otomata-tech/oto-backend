"""Un agent DONNÉ arrive éteint, EN BASE, quel que soit ce qui le déclenche (22/12/2026).

L'agent agit avec les comptes de celui qui le reçoit : c'est à lui de l'allumer. Aucun
travail en attente ne part donc sous le destinataire à cause du don. Un banc par coup
d'envoi, joué par le vrai chemin de chacun :

1. l'HORLOGE : le tick ne voit plus l'agent, l'occurrence en attente périme ;
2. un WEBHOOK : une livraison est refusée (`trigger_paused`), celles d'avant sont
   retenues, passent au destinataire et ne repartent que quand IL allume ;
3. un ÉVÉNEMENT au nom d'un membre (Slack) : son travail retenu garde son identité ;
4. la RELANCE d'un run passé, et 5. l'ENCHAÎNEMENT par un autre agent : aucun ne part
   de lui-même, la relance ne tourne pas sous le destinataire, la chaîne est refusée ;
6. la REPRISE d'un admin (`take_over`) garde l'agent allumé et sa file.

Et le PREMIER allumage est au nouveau propriétaire seul (`trigger_awaiting_owner`).

La règle de file est celle d'une mise en pause (`db._regler_la_file_a_l_extinction`).
"""
from __future__ import annotations

import asyncio
import contextlib
import datetime

import psycopg
import pytest

from oto_mcp import db, org_store, runner_hook, runner_tick, verrou_org
from oto_mcp.capabilities import runner_don_prevenu, runner_jobs
from oto_mcp.capabilities import runner_triggers as RT
from oto_mcp.capabilities._types import AuthzDenied, ResolvedCtx

DONNEUR, NOUVEAU, ADMIN, MEMBRE = "don-donneur", "don-nouveau", "don-admin", "don-membre"
MODELE = "claude-sonnet-5"


@pytest.fixture
def org(live, pg_module_dsn, monkeypatch):
    """Une org servie par un worker, sa clé hors sujet."""
    monkeypatch.setattr(RT.db, "runner_arme",
                        lambda o: {"armed": True, "workers": 1, "families": ["anthropic"],
                                   "last_seen": "2026-12-22 07:00:00"})
    monkeypatch.setattr(RT._cle_exigee, "exiger_a_la_pose", lambda *a, **k: None)
    monkeypatch.setattr(RT.procedure_retiree, "archivee", lambda *a: None)
    with psycopg.connect(pg_module_dsn, autocommit=True) as c:
        o = c.execute("INSERT INTO orgs (name) VALUES ('Don') RETURNING id").fetchone()[0]
        for m in (DONNEUR, NOUVEAU, ADMIN, MEMBRE):
            c.execute("INSERT INTO users (sub, email) VALUES (%s, %s) ON CONFLICT DO NOTHING",
                      (m, f"{m}@exemple.test"))
    for m in (DONNEUR, NOUVEAU, MEMBRE):
        org_store.add_org_member(o, m, "org_member")
    org_store.add_org_member(o, ADMIN, "org_admin")
    org_store.set_instruction("org", o, "veille", "Veille.")
    return o


def _appel(org, sub, **kw):
    return RT._triggers_sync(ResolvedCtx(sub=sub, org_id=org), RT.TriggerInput(**kw))


def _donner(org, tid):
    return _appel(org, DONNEUR, op="give", trigger_id=tid, share_with_sub=NOUVEAU)


def _agent_a_l_heure(org, sub=DONNEUR):
    """Un agent programmé, allumé, dont l'échéance est passée."""
    due = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(minutes=1)
    return db.create_trigger(org, sub, procedure="veille", cron="5 6 * * *", tz="UTC",
                             tools=["a"], model=MODELE, next_due=due)["id"]


def _agent_webhook(org):
    t = db.create_trigger(org, DONNEUR, procedure="veille", tz="UTC", tools=["a"],
                          kind="webhook", model=MODELE)
    secret, hache = runner_hook.nouveau_secret()
    db.poser_secret_de_hook(t["id"], org, hache)
    return t["id"], secret


def _prendre(org):
    """Un worker de la famille du modèle sonde la file."""
    return db.claim_next_job(org, "w", lease_seconds=60, depot="anthropic")


def _travaux(tid) -> list[tuple]:
    with db._connect() as conn:
        return [(r["status"], r["sub"]) for r in conn.execute(
            "SELECT status, sub FROM runner_jobs WHERE payload->>'trigger_id' = %s "
            "ORDER BY id", (str(tid),)).fetchall()]


def _raison(tid) -> str:
    with db._connect() as conn:
        return conn.execute("SELECT last_error FROM runner_jobs WHERE "
                            "payload->>'trigger_id' = %s", (str(tid),)).fetchone()["last_error"]


# ── 1. l'horloge ───────────────────────────────────────────────────────────────
def test_l_HORLOGE_ne_fait_pas_tourner_un_agent_donne(org):
    tid = _agent_a_l_heure(org)
    rep = _donner(org, tid)
    assert (rep["trigger"]["sub"], rep["trigger"]["enabled"]) == (NOUVEAU, False)

    runner_tick._tick()
    assert _travaux(tid) == [], "l'échéance passée ne part pas sous le destinataire"


def test_une_occurrence_EN_ATTENTE_perime_et_le_dit(org):
    tid = _agent_a_l_heure(org)
    runner_tick._tick()
    assert _travaux(tid) == [("pending", DONNEUR)]

    assert _donner(org, tid)["jobs_moved"] == 0
    assert _travaux(tid) == [("expired", DONNEUR)], "ni exécutée, ni passée à un autre"
    assert "donné à un autre membre" in _raison(tid)
    assert _prendre(org) is None

    # Rallumé par le destinataire, il reprend à la PROCHAINE occurrence.
    t = _appel(org, NOUVEAU, op="update", trigger_id=tid, enabled=True)["trigger"]
    assert t["enabled"] is True
    runner_tick._tick()
    assert _travaux(tid) == [("expired", DONNEUR)]


def test_un_travail_DEJA_PRIS_finit_sous_celui_qui_l_a_lance(org):
    tid = _agent_a_l_heure(org)
    runner_tick._tick()
    assert _prendre(org)
    _donner(org, tid)
    assert _travaux(tid) == [("claimed", DONNEUR)]


# ── 2. le webhook ──────────────────────────────────────────────────────────────
def test_un_WEBHOOK_donne_retient_ses_evenements_jusqu_a_l_allumage(org):
    tid, secret = _agent_webhook(org)
    runner_hook.declencher(tid, secret, None)
    runner_hook.declencher(tid, secret, None)

    rep = _donner(org, tid)
    assert (rep["trigger"]["enabled"], rep["jobs_moved"]) == (False, 2)
    assert _travaux(tid) == [("held", NOUVEAU)] * 2, "retenus, jamais perdus"
    assert _prendre(org) is None

    with pytest.raises(runner_hook.HookRefus) as e:
        runner_hook.declencher(tid, secret, None)
    assert e.value.code == "trigger_paused"

    _appel(org, NOUVEAU, op="update", trigger_id=tid, enabled=True)
    assert _travaux(tid) == [("pending", NOUVEAU)] * 2, "c'est SON geste qui les rend"
    assert _prendre(org), "et un worker les prend alors"


def test_le_destinataire_peut_VIDER_la_file_avant_d_allumer(org):
    tid, secret = _agent_webhook(org)
    runner_hook.declencher(tid, secret, None)
    _donner(org, tid)
    assert _appel(org, NOUVEAU, op="clear_queue", trigger_id=tid)["cleared"] == 1
    _appel(org, NOUVEAU, op="update", trigger_id=tid, enabled=True)
    assert [s for s, _ in _travaux(tid)] == ["expired"]


# ── 3. un événement au nom d'un membre (Slack) ─────────────────────────────────
def test_un_EVENEMENT_au_nom_d_un_membre_garde_son_identite(org):
    """Le run d'un message Slack tourne sous le membre qui parle (`enfiler(sub=…)`) :
    le don ne le fait pas passer au destinataire."""
    tid, _ = _agent_webhook(org)
    agent = db.get_trigger(tid, org)
    runner_hook.enfiler(agent, "ev-1", "slack", sub=MEMBRE)
    runner_hook.enfiler(agent, "ev-2", "slack")

    assert _donner(org, tid)["jobs_moved"] == 1
    assert _travaux(tid) == [("held", MEMBRE), ("held", NOUVEAU)]


@pytest.mark.parametrize("porteur", [None, MEMBRE])
def test_un_message_SLACK_recu_apres_le_don_ne_lance_rien(org, porteur):
    """Une réponse dans le fil d'un agent (sous son propriétaire) comme un message direct
    (sous qui écrit) passent par `enfiler` : refusés tant que l'agent est éteint."""
    tid = _agent_a_l_heure(org) if porteur is None else _agent_webhook(org)[0]
    _donner(org, tid)
    with pytest.raises(runner_hook.HookRefus) as e:
        runner_hook.enfiler(db.get_trigger(tid, org), "ev-9", "slack", sub=porteur)
    assert e.value.code == "trigger_paused" and _travaux(tid) == []

    _appel(org, NOUVEAU, op="update", trigger_id=tid, enabled=True)
    runner_hook.enfiler(db.get_trigger(tid, org), "ev-10", "slack", sub=porteur)
    assert _travaux(tid) == [("pending", porteur or NOUVEAU)]


# ── 4. la relance ──────────────────────────────────────────────────────────────
def test_une_RELANCE_ne_tourne_pas_sous_le_destinataire(org):
    """Une relance en attente périme avec le reste ; un run passé ne se relance pas de
    lui-même, et le geste du donneur, gardé éditeur, ne fait pas agir le nouveau : accepté
    ou refusé, aucun travail ne part sous le destinataire."""
    tid = _agent_a_l_heure(org)
    runner_tick._tick()
    premier = _prendre(org)["id"]
    with db._connect() as conn:
        conn.execute("UPDATE runner_jobs SET status = 'failed' WHERE id = %s", (premier,))
    _appel(org, DONNEUR, op="rerun", trigger_id=tid, job_id=premier)
    assert _travaux(tid) == [("failed", DONNEUR), ("pending", DONNEUR)]

    _donner(org, tid)
    assert _travaux(tid) == [("failed", DONNEUR), ("expired", DONNEUR)]
    with contextlib.suppress(AuthzDenied):
        _appel(org, DONNEUR, op="rerun", trigger_id=tid, job_id=premier)
    assert {sub for _, sub in _travaux(tid)} == {DONNEUR}


# ── 5. l'enchaînement ──────────────────────────────────────────────────────────
@contextlib.contextmanager
def _depuis_un_travail(org, sub):
    """Les appels faits depuis un travail hébergé de `sub` ; rend son numéro."""
    parent = db.enqueue_job(org, "start", sub=sub,
                            payload={"procedure": "p", "input": "x", "tools": ["oto_trigger"]})
    jeton = runner_jobs._delegue({"id": parent["id"], "sub": sub, "org_id": org},
                                 bail_s=60, claimant="test")["delegated_token"]
    verrou = verrou_org.poser(verrou_org.depuis_ligne(db.verify_api_token(jeton)))
    try:
        yield parent["id"]
    finally:
        verrou_org.lever(verrou)


@pytest.mark.parametrize("porteur", [DONNEUR, NOUVEAU])
def test_un_agent_qui_attend_ne_part_pas_en_maillon(org, porteur):
    """Ni d'une chaîne d'un autre, ni d'une chaîne du propriétaire, ni d'une app."""
    tid = _agent_a_l_heure(org)
    _donner(org, tid)
    with _depuis_un_travail(org, porteur) as parent:
        with pytest.raises(AuthzDenied) as e:
            _appel(org, porteur, op="run_now", trigger_id=tid)
    assert e.value.code == "trigger_awaiting_owner" and "enabled=true" in e.value.message
    with pytest.raises(AuthzDenied) as e:
        RT.lancer_pour_une_app(ResolvedCtx(sub=porteur, org_id=org), tid, None)
    assert e.value.code == "trigger_awaiting_owner"
    assert [t for t in _travaux(tid) if t[0] == "pending"] == []


def test_un_agent_en_pause_se_chaine_comme_avant(org):
    tid = _agent_a_l_heure(org)
    _appel(org, DONNEUR, op="update", trigger_id=tid, enabled=False)
    with _depuis_un_travail(org, DONNEUR) as parent:
        rep = _appel(org, DONNEUR, op="run_now", trigger_id=tid)
    assert rep["job"]["chain"]["parent_job"] == parent
    assert _travaux(tid) == [("pending", DONNEUR)]


# ── 6. la reprise, inchangée ───────────────────────────────────────────────────
def test_la_REPRISE_garde_l_agent_allume_et_sa_file(org):
    tid = _agent_a_l_heure(org)
    runner_tick._tick()
    org_store.remove_org_member(org, DONNEUR)
    rep = _appel(org, ADMIN, op="take_over", trigger_id=tid)
    assert (rep["trigger"]["sub"], rep["trigger"]["enabled"], rep["jobs_moved"]) == (
        ADMIN, True, 1)
    assert _travaux(tid) == [("pending", ADMIN)]
    assert rep.get("notified") is None, "qui reprend n'a pas à être prévenu"


# ── 7. le destinataire est prévenu ─────────────────────────────────────────────
@pytest.fixture
def poste(monkeypatch):
    partis: list[dict] = []
    monkeypatch.setattr(runner_don_prevenu.email, "send_resource_transferred_email",
                        lambda to, **kw: partis.append({"to": to, **kw}) or True)
    return partis


def test_le_destinataire_recoit_un_e_mail_qui_dit_d_allumer(org, poste, monkeypatch):
    monkeypatch.setattr(runner_don_prevenu.links, "link_for",
                        lambda kind, **p: f"https://app.test/{kind}/{p['org']}/{p['id']}")
    tid, secret = _agent_webhook(org)
    runner_hook.declencher(tid, secret, None)
    assert _donner(org, tid)["notified"] is True
    (mail,) = poste
    assert (mail["to"], mail["sharer"]) == (f"{NOUVEAU}@exemple.test",
                                            f"{DONNEUR}@exemple.test")
    assert (mail["name"], mail["type_label"]) == ("veille", "agent")
    assert (mail["a_allumer"], mail["retenus"]) == (True, 1)
    assert mail["app_url"] == f"https://app.test/agent/{org}/{tid}"


@pytest.mark.parametrize("garder", [None, True, False])
def test_l_e_mail_sait_si_le_donneur_reste_editeur(org, poste, garder):
    tid = _agent_a_l_heure(org)
    rep = _appel(org, DONNEUR, op="give", trigger_id=tid, share_with_sub=NOUVEAU,
                 keep_previous_owner=garder)
    (mail,) = poste
    assert mail["garde"] is rep["kept_previous_owner"] is (garder is not False)


def test_un_e_mail_qui_casse_ne_defait_pas_le_don(org, monkeypatch):
    def _casse(*a, **k):
        raise RuntimeError("transport")
    monkeypatch.setattr(runner_don_prevenu.email, "send_resource_transferred_email", _casse)
    tid = _agent_a_l_heure(org)
    rep = _donner(org, tid)
    assert rep["notified"] is False
    assert db.get_trigger(tid, org)["sub"] == NOUVEAU


def test_se_donner_son_agent_ne_l_eteint_pas(org, poste):
    tid = _agent_a_l_heure(org)
    _appel(org, DONNEUR, op="give", trigger_id=tid, share_with_sub=DONNEUR)
    assert db.get_trigger(tid, org)["enabled"] is True and poste == []


# ── 8. le premier allumage est au nouveau propriétaire ─────────────────────────
def _allumer(org, sub, tid):
    return _appel(org, sub, op="update", trigger_id=tid, enabled=True)["trigger"]


def _refus(org, sub, tid) -> tuple:
    with pytest.raises(AuthzDenied) as e:
        _allumer(org, sub, tid)
    return e.value.status, e.value.code


def _vu(org, sub, tid) -> tuple:
    """`(awaiting_owner, can_enable)`, tels que `get` ET `list` les servent."""
    ctx = ResolvedCtx(sub=sub, org_id=org)
    un = asyncio.run(RT._triggers(ctx, RT.TriggerInput(op="get", trigger_id=tid)))["trigger"]
    lus = asyncio.run(RT._triggers(ctx, RT.TriggerInput(op="list")))["triggers"]
    liste = next(t for t in lus if t["id"] == tid)
    assert (un["awaiting_owner"], un["can_enable"]) == (liste["awaiting_owner"],
                                                        liste["can_enable"])
    return un["awaiting_owner"], un["can_enable"]


@pytest.mark.parametrize("genre", ["schedule", "webhook", "slack", "deja_eteint"])
def test_un_agent_donne_ne_s_allume_d_abord_que_par_son_proprietaire(org, genre):
    """Éditeur gardé, éditeur nommé par un admin, admin : refusés, quel que soit l'agent.
    Allumé une fois par son propriétaire, les droits ordinaires reprennent."""
    tid = _agent_webhook(org)[0] if genre in ("webhook", "slack") else _agent_a_l_heure(org)
    if genre == "slack":
        db.poser_auth_de_hook(tid, org, "slack", effacer_le_secret=True)
    if genre == "deja_eteint":
        _appel(org, DONNEUR, op="update", trigger_id=tid, enabled=False)
    _donner(org, tid)
    _appel(org, ADMIN, op="share", trigger_id=tid, share_with_sub=MEMBRE, role="editor")
    for qui in (DONNEUR, MEMBRE, ADMIN):
        assert _refus(org, qui, tid) == (403, "trigger_awaiting_owner"), qui
        assert _vu(org, qui, tid) == (True, False), qui
        # Éteindre reste ouvert, et n'ouvre rien.
        _appel(org, qui, op="update", trigger_id=tid, enabled=False)
        assert _refus(org, qui, tid) == (403, "trigger_awaiting_owner"), qui
    assert db.get_trigger(tid, org)["enabled"] is False
    assert _vu(org, NOUVEAU, tid) == (True, True)

    assert _allumer(org, NOUVEAU, tid)["enabled"] is True
    assert _vu(org, MEMBRE, tid) == (False, True)
    _appel(org, MEMBRE, op="update", trigger_id=tid, enabled=False)
    assert _allumer(org, MEMBRE, tid)["enabled"] is True


def test_une_autre_retouche_n_ouvre_pas_l_allumage(org):
    tid = _agent_a_l_heure(org)
    _donner(org, tid)
    _appel(org, DONNEUR, op="update", trigger_id=tid, label="renommé")
    _appel(org, NOUVEAU, op="update", trigger_id=tid, label="à moi")
    assert _refus(org, DONNEUR, tid) == (403, "trigger_awaiting_owner")


def test_l_ecriture_juge_aussi_le_premier_allumage(org):
    """Un don glissé entre la lecture et l'écriture : rien n'est écrit."""
    tid = _agent_a_l_heure(org)
    _donner(org, tid)
    for par in (DONNEUR, None):
        assert db.update_trigger(tid, org, {"enabled": True}, par=par) is None
    assert db.get_trigger(tid, org)["enabled"] is False


def test_un_second_don_attend_le_second_proprietaire(org):
    tid = _agent_a_l_heure(org)
    _donner(org, tid)
    _allumer(org, NOUVEAU, tid)
    _appel(org, NOUVEAU, op="give", trigger_id=tid, share_with_sub=MEMBRE)
    for qui in (NOUVEAU, DONNEUR, ADMIN):
        assert _refus(org, qui, tid) == (403, "trigger_awaiting_owner"), qui
    assert _allumer(org, MEMBRE, tid)["enabled"] is True


def test_la_reprise_d_un_agent_donne_n_attend_plus_personne(org):
    """`take_over` : qui reprend a fait le geste, les droits ordinaires s'appliquent."""
    tid = _agent_a_l_heure(org)
    _donner(org, tid)
    org_store.remove_org_member(org, NOUVEAU)
    assert _refus(org, ADMIN, tid) == (403, "trigger_awaiting_owner")
    _appel(org, ADMIN, op="take_over", trigger_id=tid)
    assert _vu(org, ADMIN, tid) == (False, True)
    assert _allumer(org, DONNEUR, tid)["enabled"] is True


def test_un_agent_qui_n_a_pas_ete_donne_se_rallume_comme_avant(org):
    tid = _agent_a_l_heure(org)
    _appel(org, DONNEUR, op="share", trigger_id=tid, share_with_sub=MEMBRE, role="editor")
    _appel(org, DONNEUR, op="update", trigger_id=tid, enabled=False)
    for qui in (MEMBRE, ADMIN):
        assert _vu(org, qui, tid) == (False, True), qui
        assert _allumer(org, qui, tid)["enabled"] is True, qui
        _appel(org, qui, op="update", trigger_id=tid, enabled=False)


def test_un_evenement_retenu_garde_les_reglages_de_sa_reception(org):
    """Ce que dit l'e-mail : la charge est composée à la réception, l'allumage la rend
    telle quelle."""
    tid, secret = _agent_webhook(org)
    _appel(org, DONNEUR, op="update", trigger_id=tid, input="consigne d'avant")
    runner_hook.declencher(tid, secret, None)
    _donner(org, tid)
    _appel(org, NOUVEAU, op="update", trigger_id=tid, input="consigne d'après")
    _allumer(org, NOUVEAU, tid)
    travail = _prendre(org)
    assert "consigne d'avant" in travail["payload"]["input"]
    assert "consigne d'après" not in travail["payload"]["input"]


def test_l_e_mail_compte_tout_ce_qui_attend_et_parle_du_secret(org, poste):
    """`retenus` = la file entière, y compris ce qu'un autre membre porte ; le secret n'est
    évoqué que pour une porte qui en a un."""
    tid, secret = _agent_webhook(org)
    runner_hook.declencher(tid, secret, None)
    runner_hook.enfiler(db.get_trigger(tid, org), "ev-1", "slack", sub=MEMBRE)
    _donner(org, tid)
    _donner(org, _agent_a_l_heure(org))
    assert [(m["retenus"], m["secret"]) for m in poste] == [(2, True), (0, False)]
