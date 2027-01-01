"""Un agent lancé à la main (`run_now`, `rerun`) tourne sous son PROPRIÉTAIRE, comme à
l'heure prévue — joué sur une vraie base (22/12/2026).

1. Le travail porte l'identité du propriétaire, quel que soit celui qui clique ; qui a
   cliqué reste sur le travail (`_lance_par`, servi `launched_by`).
2. Lancent ceux qui modifient l'agent : le propriétaire, les admins de l'org, et ceux avec
   qui il est partagé en écriture, quel que soit celui qui a posé le partage. Sinon
   `trigger_run_forbidden`, et `can_run` le dit avant le clic.
3. Un agent sur l'abonnement du propriétaire ne se lance que si celui-ci le prête : la
   règle d'une retouche. Relancer demande les mêmes droits que lancer, et le prêt sur le
   modèle du run rejoué.
4. Ce qui n'est pas un lancement à la main ne bouge pas : un maillon de chaîne, une app,
   la réparation des agents par la plateforme.
"""
from __future__ import annotations

import asyncio

import psycopg
import pytest

from oto_mcp import org_store, verrou_org
from oto_mcp.capabilities import runner_jobs as RJ
from oto_mcp.capabilities import runner_triggers as RT
from oto_mcp.capabilities._types import AuthzDenied, ResolvedCtx

PROPRIO, ADMIN, MEMBRE, EQUIPIER = "lancer-proprio", "lancer-admin", "lancer-membre", "lancer-equipier"
MODELE, ABONNEMENT = "claude-sonnet-5", "sub:sonnet"
MARQUE_0035 = "migration:0035_agents_partages_a_l_org"


@pytest.fixture
def org(live, pg_module_dsn, monkeypatch):
    """Une org en base et ses membres. Ce banc ne parle ni du runner ni des clés."""
    for nom in ("exige_un_modele", "exige_un_runner", "exige_servi"):
        monkeypatch.setattr(RT._modele, nom, lambda *a, **k: None)
    monkeypatch.setattr(RT._cle_exigee, "exiger_a_la_pose", lambda *a, **k: None)
    monkeypatch.setattr(RT._abonnement, "exiger_a_la_pose", lambda *a, **k: None)
    with psycopg.connect(pg_module_dsn, autocommit=True) as c:
        oid = c.execute("INSERT INTO orgs (name) VALUES ('Lancer') RETURNING id").fetchone()[0]
        for m in (PROPRIO, ADMIN, MEMBRE, EQUIPIER):
            c.execute("INSERT INTO users (sub) VALUES (%s) ON CONFLICT DO NOTHING", (m,))
    for m in (PROPRIO, MEMBRE, EQUIPIER):
        org_store.add_org_member(oid, m, "org_member")
    org_store.add_org_member(oid, ADMIN, "org_admin")
    org_store.set_instruction("org", oid, "veille", "Veille.")
    return oid


def _appel(org, sub=PROPRIO, **kw):
    return asyncio.run(RT._triggers(ResolvedCtx(sub=sub, org_id=org), RT.TriggerInput(**kw)))


def _refus(org, sub, **kw) -> AuthzDenied:
    with pytest.raises(AuthzDenied) as e:
        _appel(org, sub=sub, **kw)
    return e.value


def _agent(org, model=MODELE) -> int:
    return _appel(org, op="create", procedure="veille", cron="0 8 * * *", tools=["a"],
                  model=model, enabled=False)["trigger"]["id"]


def _partager(org, tid, par=PROPRIO, role="editor", **a):
    _appel(org, sub=par, op="share", trigger_id=tid, role=role, **a)


def _travail(org, job_id) -> dict:
    from oto_mcp import db
    return db.get_job(int(job_id), org)


def _fini(job_id):
    from oto_mcp import db
    with db._connect() as conn:
        conn.execute("UPDATE runner_jobs SET status = 'failed', finished_at = NOW() "
                     "WHERE id = %s", (int(job_id),))


def _lancer(org, sub, tid) -> dict:
    return _travail(org, _appel(org, sub=sub, op="run_now", trigger_id=tid)["job"]["id"])


def _peut_lancer(org, sub, tid) -> bool:
    """`can_run`, et la preuve que `get` et `list` disent la même chose."""
    vu = _appel(org, sub=sub, op="get", trigger_id=tid)["trigger"]["can_run"]
    liste = {t["id"]: t["can_run"] for t in _appel(org, sub=sub, op="list")["triggers"]}
    assert liste[tid] is vu
    return vu


# ── 1. l'identité, et la trace ───────────────────────────────────────────────

@pytest.mark.parametrize("qui", [PROPRIO, MEMBRE])
def test_le_run_tourne_sous_le_proprietaire_et_dit_qui_l_a_lance(org, qui):
    tid = _agent(org)
    _partager(org, tid, share_with_sub=MEMBRE)
    job = _lancer(org, qui, tid)
    assert job["sub"] == PROPRIO
    assert job["payload"]["_lance_par"] == qui
    ctx = ResolvedCtx(sub=PROPRIO, org_id=org)
    servi, = RJ._jobs(ctx, RJ.JobsInput(op="list", trigger_id=tid))["jobs"]
    assert (servi["sub"], servi["launched_by"]) == (PROPRIO, qui)
    assert RJ._jobs(ctx, RJ.JobsInput(op="get", job_id=job["id"]))["job"]["launched_by"] == qui


def test_un_lecteur_de_l_agent_voit_qui_l_a_lance(org):
    """La charge lui est réduite (`payload_redacted`), la trace reste lisible."""
    tid = _agent(org)
    _partager(org, tid, share_with_sub=MEMBRE, role="viewer")
    job = _lancer(org, PROPRIO, tid)
    servi = RJ._jobs(ResolvedCtx(sub=MEMBRE, org_id=org),
                     RJ.JobsInput(op="get", job_id=job["id"]))["job"]
    assert servi["launched_by"] == PROPRIO and servi["payload"]["payload_redacted"]


def test_un_run_de_l_horloge_n_a_pas_de_lanceur(org):
    from oto_mcp import db
    tid = _agent(org)
    j = db.enqueue_job(org, "start", payload={"procedure": "veille", "trigger_id": tid},
                       sub=PROPRIO)
    assert RJ._jobs(ResolvedCtx(sub=PROPRIO, org_id=org),
                    RJ.JobsInput(op="get", job_id=j["id"]))["job"]["launched_by"] is None


def _passe(org, tid, sub) -> int:
    """Un run fini de l'agent, qui a tourné sous `sub`."""
    from oto_mcp import db
    j = db.enqueue_job(org, "start", sub=sub, payload={
        "procedure": "veille", "trigger_id": tid, "input": "go", "tools": ["a"],
        "model": MODELE, "model_family": "anthropic"})["id"]
    _fini(j)
    return j


def test_la_relance_suit_la_meme_regle(org):
    tid = _agent(org)
    _partager(org, tid, share_with_sub=MEMBRE)
    avant = _passe(org, tid, PROPRIO)
    rep = _appel(org, sub=MEMBRE, op="rerun", trigger_id=tid, job_id=avant)
    job = _travail(org, rep["job"]["id"])
    assert (job["sub"], job["payload"]["_lance_par"]) == (PROPRIO, MEMBRE)
    assert job["payload"]["rerun_of"] == avant


def test_seul_un_run_du_proprietaire_actuel_se_relance(org):
    """Un run porté par un autre, ou d'avant un don : refusé à tous, propriétaire compris."""
    tid = _agent(org)
    _partager(org, tid, share_with_sub=MEMBRE)
    du_membre, du_donneur = _passe(org, tid, MEMBRE), _passe(org, tid, PROPRIO)
    for qui in (MEMBRE, PROPRIO):
        e = _refus(org, qui, op="rerun", trigger_id=tid, job_id=du_membre)
        assert (e.status, e.code) == (409, "rerun_other_identity"), qui
    _appel(org, op="give", trigger_id=tid, share_with_sub=EQUIPIER)
    assert _refus(org, EQUIPIER, op="rerun", trigger_id=tid,
                  job_id=du_donneur).code == "rerun_other_identity"
    du_nouveau = _passe(org, tid, EQUIPIER)
    assert _appel(org, sub=EQUIPIER, op="rerun", trigger_id=tid,
                  job_id=du_nouveau)["rerun_of"] == du_nouveau


def test_qui_a_lance_lit_l_etat_du_run_pas_son_fil(org):
    """`runner.jobs` sert l'état à tout membre de l'org : il suit son run jusqu'au bout.
    Le fil reste à celui sous qui le run tourne (et aux admins de l'org)."""
    from oto_mcp import db
    from oto_mcp.capabilities import run_thread
    tid = _agent(org)
    _partager(org, tid, share_with_sub=MEMBRE)
    job = _lancer(org, MEMBRE, tid)["id"]
    ctx = ResolvedCtx(sub=MEMBRE, org_id=org)
    for statut in ("pending", "claimed", "done", "failed"):
        with db._connect() as conn:
            conn.execute("UPDATE runner_jobs SET status = %s WHERE id = %s", (statut, job))
        un = RJ._jobs(ctx, RJ.JobsInput(op="get", job_id=job))["job"]
        liste, = RJ._jobs(ctx, RJ.JobsInput(op="list", trigger_id=tid))["jobs"]
        assert un["status"] == liste["status"] == statut
        assert un["launched_by"] == liste["launched_by"] == MEMBRE
    db.insert_run(f"fil-{job}", sub=PROPRIO, org_id=org, label="veille", guide=None)
    lire = run_thread.ThreadInput(op="read", run_id=f"fil-{job}")
    with pytest.raises(AuthzDenied) as e:
        run_thread._thread(ctx, lire)
    assert (e.value.status, e.value.code) == (404, "run_not_found")
    assert run_thread._thread(ResolvedCtx(sub=PROPRIO, org_id=org), lire)["messages"] == []


# ── 2. qui peut lancer ───────────────────────────────────────────────────────

def _equipe(org) -> int:
    from oto_mcp import group_store
    gid = group_store.create_group(org, "Équipe", created_by=ADMIN)
    group_store.add_group_member(gid, EQUIPIER, "group_member")
    return gid


def _lance_et_relance(org, qui, tid, sous=PROPRIO):
    """`qui` lance puis relance : les deux runs tournent `sous` le propriétaire, et portent
    le nom de `qui`."""
    assert _peut_lancer(org, qui, tid) is True
    job = _lancer(org, qui, tid)
    assert (job["sub"], job["payload"]["_lance_par"]) == (sous, qui)
    _fini(job["id"])
    neuf = _travail(org, _appel(org, sub=qui, op="rerun", trigger_id=tid,
                                job_id=job["id"])["job"]["id"])
    assert (neuf["sub"], neuf["payload"]["_lance_par"]) == (sous, qui)
    _fini(neuf["id"])


@pytest.mark.parametrize("qui", [PROPRIO, ADMIN])
def test_le_proprietaire_et_un_admin_de_l_org_lancent(org, qui):
    _lance_et_relance(org, qui, _agent(org))


@pytest.mark.parametrize("pose_par", [PROPRIO, ADMIN])
@pytest.mark.parametrize("cible", ["nomme", "equipe", "org"])
def test_un_partage_en_ecriture_ouvre_le_lancement(org, cible, pose_par):
    """Posé par le propriétaire ou par un admin : la même main sur l'agent."""
    tid = _agent(org)
    _partager(org, tid, par=pose_par, **{"nomme": {"share_with_sub": EQUIPIER},
                                         "equipe": {"share_with_group": _equipe(org)}
                                         if cible == "equipe" else {},
                                         "org": {"everyone": True}}[cible])
    _lance_et_relance(org, EQUIPIER, tid)


@pytest.mark.parametrize("marque", [MARQUE_0035, "reglage:partage_par_defaut"])
def test_un_partage_d_office_a_l_org_ouvre_le_lancement(org, marque):
    """Le partage que la révision 0035 a posé sur les anciens agents, et celui de l'ancien
    réglage d'org : leurs membres modifient l'agent, ils le lancent."""
    from oto_mcp import db
    tid = _agent(org)
    db.grant_resource("runner_trigger", str(tid), "org", str(org), role="editor",
                      granted_by=marque)
    _lance_et_relance(org, MEMBRE, tid)


def _slack(org, tid):
    from oto_mcp import db
    with db._connect() as conn:
        conn.execute("UPDATE runner_triggers SET kind = 'webhook', hook_auth = 'slack' "
                     "WHERE id = %s", (tid,))


@pytest.mark.parametrize("handoff", [None, "un contexte"])
def test_l_agent_slack_ne_se_lance_que_par_son_proprietaire(org, handoff):
    """Ni un éditeur que le propriétaire a nommé, ni un admin : `can_run` le dit."""
    tid = _agent(org)
    for qui in (MEMBRE, ADMIN):
        _partager(org, tid, share_with_sub=qui)
    _slack(org, tid)
    avant = _passe(org, tid, PROPRIO)
    for qui in (MEMBRE, ADMIN):
        assert _peut_lancer(org, qui, tid) is False, qui
        for geste in ({"op": "run_now", "handoff": handoff}, {"op": "rerun", "job_id": avant}):
            e = _refus(org, qui, trigger_id=tid, **geste)
            assert (e.status, e.code) == (403, "trigger_run_forbidden"), (qui, geste)
    assert _peut_lancer(org, PROPRIO, tid) is True
    job = _appel(org, op="run_now", trigger_id=tid, handoff=handoff)["job"]["id"]
    assert _travail(org, job)["sub"] == PROPRIO
    assert _appel(org, op="rerun", trigger_id=tid, job_id=avant)["rerun_of"] == avant


def test_un_lecteur_ne_lance_pas_et_un_agent_invisible_reste_inconnu(org):
    tid = _agent(org)
    avant = _passe(org, tid, PROPRIO)
    gestes = ({"op": "run_now"}, {"op": "rerun", "job_id": avant})
    for geste in gestes:
        e = _refus(org, MEMBRE, trigger_id=tid, **geste)
        assert (e.status, e.code) == (404, "trigger_not_found")
    _partager(org, tid, share_with_sub=MEMBRE, role="viewer")
    assert _peut_lancer(org, MEMBRE, tid) is False
    for geste in gestes:
        e = _refus(org, MEMBRE, trigger_id=tid, **geste)
        assert (e.status, e.code) == (403, "trigger_run_forbidden")


def test_un_agent_donne_ne_se_lance_que_par_son_proprietaire_avant_son_allumage(org):
    """Le lancer ferait agir le nouveau propriétaire avant qu'il l'ait allumé : éditeur,
    ancien propriétaire et admin refusés, et rien n'est enfilé. Lui, il l'essaie éteint."""
    tid = _agent(org)
    _partager(org, tid, share_with_sub=MEMBRE)
    _appel(org, op="give", trigger_id=tid, share_with_sub=EQUIPIER)
    avant = _passe(org, tid, EQUIPIER)
    for qui in (MEMBRE, PROPRIO, ADMIN):
        assert _peut_lancer(org, qui, tid) is False, qui
        for geste in ({"op": "run_now"}, {"op": "run_now", "handoff": "un contexte"},
                      {"op": "rerun", "job_id": avant}):
            e = _refus(org, qui, trigger_id=tid, **geste)
            assert (e.status, e.code) == (403, "trigger_awaiting_owner"), (qui, geste)
    travaux = RJ._jobs(ResolvedCtx(sub=EQUIPIER, org_id=org),
                       RJ.JobsInput(op="list", trigger_id=tid))["jobs"]
    assert [j["id"] for j in travaux] == [avant]
    assert _peut_lancer(org, EQUIPIER, tid) is True
    assert _lancer(org, EQUIPIER, tid)["sub"] == EQUIPIER


def test_un_lecteur_d_un_agent_donne_garde_son_refus(org):
    tid = _agent(org)
    _partager(org, tid, share_with_sub=MEMBRE, role="viewer")
    _appel(org, op="give", trigger_id=tid, share_with_sub=EQUIPIER)
    assert _refus(org, MEMBRE, op="run_now", trigger_id=tid).code == "trigger_run_forbidden"


def test_apres_un_don_les_editeurs_lancent_sous_le_nouveau_proprietaire(org):
    """Une fois qu'il l'a allumé. Les partages restent, celui que le don laisse à l'ancien
    propriétaire compris."""
    tid = _agent(org)
    _partager(org, tid, share_with_sub=MEMBRE)
    _appel(org, op="give", trigger_id=tid, share_with_sub=EQUIPIER)
    _appel(org, sub=EQUIPIER, op="update", trigger_id=tid, enabled=True)
    for qui in (MEMBRE, PROPRIO, EQUIPIER):
        _lance_et_relance(org, qui, tid, sous=EQUIPIER)


# ── 3. l'abonnement du propriétaire ──────────────────────────────────────────

def test_sur_l_abonnement_du_proprietaire_il_faut_qu_il_le_prete(org):
    """Nommé : prêté. À toute l'org : seulement après `op=lend`."""
    tid = _agent(org, ABONNEMENT)
    _partager(org, tid, everyone=True)
    assert _peut_lancer(org, EQUIPIER, tid) is False
    e = _refus(org, EQUIPIER, op="run_now", trigger_id=tid)
    assert (e.status, e.code) == (400, "subscription_personal_only")
    _partager(org, tid, share_with_sub=MEMBRE)
    assert _peut_lancer(org, MEMBRE, tid) is True
    job = _lancer(org, MEMBRE, tid)
    assert (job["sub"], job["payload"]["model"]) == (PROPRIO, ABONNEMENT)
    _fini(job["id"])
    _appel(org, op="lend", trigger_id=tid, lent=True)
    assert _peut_lancer(org, EQUIPIER, tid) is True
    assert _lancer(org, EQUIPIER, tid)["sub"] == PROPRIO


def test_la_relance_se_juge_sur_le_modele_du_run_rejoue(org):
    """L'agent est passé à la clé de l'org ; le run rejoué, lui, repartirait sur
    l'abonnement du propriétaire : le prêt ne vaut plus, lui seul le relance."""
    tid = _agent(org, ABONNEMENT)
    _partager(org, tid, share_with_sub=MEMBRE)
    job = _lancer(org, PROPRIO, tid)["id"]
    _fini(job)
    _appel(org, op="update", trigger_id=tid, model=MODELE)
    assert _refus(org, MEMBRE, op="rerun", trigger_id=tid,
                  job_id=job).code == "subscription_personal_only"
    assert _appel(org, op="rerun", trigger_id=tid, job_id=job)["rerun_of"] == job


def test_relancer_demande_les_memes_droits_que_lancer(org):
    """L'agent est passé sur l'abonnement du propriétaire : qui ne le lance plus ne relance
    pas non plus un run d'avant, avec le même refus. Prêté, les deux gestes s'ouvrent."""
    tid = _agent(org)
    _partager(org, tid, everyone=True)
    avant = _passe(org, tid, PROPRIO)
    _lance_et_relance(org, EQUIPIER, tid)
    _appel(org, op="update", trigger_id=tid, model=ABONNEMENT)
    gestes = ({"op": "run_now"}, {"op": "rerun", "job_id": avant})
    for qui in (EQUIPIER, ADMIN):
        assert _peut_lancer(org, qui, tid) is False
        refus = [_refus(org, qui, trigger_id=tid, **g) for g in gestes]
        assert {(e.status, e.code) for e in refus} == {(400, "subscription_personal_only")}
        assert refus[0].message == refus[1].message
    _lance_et_relance(org, PROPRIO, tid)
    _appel(org, op="lend", trigger_id=tid, lent=True)
    _lance_et_relance(org, EQUIPIER, tid)
    assert _appel(org, sub=EQUIPIER, op="rerun", trigger_id=tid,
                  job_id=avant)["rerun_of"] == avant


# ── 4. ce qui n'est pas un lancement à la main ───────────────────────────────

def _enchainer(org, sub, depuis, vers):
    """`run_now` de `vers` par un run hébergé de `depuis`, porté par `sub`."""
    from oto_mcp import db
    parent = db.enqueue_job(org, "start", sub=sub,
                            payload={"procedure": "veille", "trigger_id": depuis})["id"]
    jeton = verrou_org.poser(verrou_org.Verrou(sub=sub, org_id=org, job_id=parent))
    try:
        return parent, RT._triggers_sync(
            ResolvedCtx(sub=sub, org_id=org),
            RT.TriggerInput(op="run_now", trigger_id=vers, handoff="suite"))
    finally:
        verrou_org.lever(jeton)


def test_un_enchainement_vers_l_agent_slack_suit_la_meme_regle(org):
    a, b = _agent(org), _agent(org)
    _partager(org, b, share_with_sub=MEMBRE)
    _slack(org, b)
    with pytest.raises(AuthzDenied) as e:
        _enchainer(org, MEMBRE, a, b)
    assert e.value.code == "trigger_run_forbidden"
    assert _travail(org, _enchainer(org, PROPRIO, a, b)[1]["job"]["id"])["sub"] == PROPRIO


def test_un_maillon_de_chaine_garde_l_identite_de_son_porteur(org):
    from oto_mcp import db
    a, b = _agent(org), _agent(org)
    db.grant_resource("runner_trigger", str(b), "user", MEMBRE, role="editor",
                      granted_by=ADMIN)
    parent, rep = _enchainer(org, MEMBRE, a, b)
    job = _travail(org, rep["job"]["id"])
    assert job["sub"] == MEMBRE and "_lance_par" not in job["payload"]
    assert job["payload"]["_chaine"]["parent_job"] == parent


def test_une_app_lance_au_nom_de_son_lecteur(org):
    tid = _agent(org)
    _partager(org, tid, share_with_sub=MEMBRE)
    rep = RT.lancer_pour_une_app(ResolvedCtx(sub=MEMBRE, org_id=org), tid, "entrée")
    job = _travail(org, rep["job"]["id"])
    assert job["sub"] == MEMBRE and "_lance_par" not in job["payload"]
    autre = _agent(org)
    with pytest.raises(AuthzDenied) as e:
        RT.lancer_pour_une_app(ResolvedCtx(sub=MEMBRE, org_id=org), autre, None)
    assert e.value.code == "trigger_not_found"


def test_la_reparation_remet_en_file_avec_l_identite_du_travail_mort(org):
    """`medecin_agents.relancer` (la boucle et `oto_admin_agent_repair op=rerun`) ne passe
    pas par le droit de lancer : le travail repart tel quel, sous celui qui le portait —
    même s'il n'est ni le propriétaire ni un éditeur —, sans se dire lancé à la main."""
    from oto_mcp import db, medecin_agents
    from oto_mcp.db import episodes_agents
    tid = _agent(org)
    mort = db.enqueue_job(org, "start", sub=EQUIPIER, lance_par=MEMBRE, payload={
        "procedure": "veille", "trigger_id": tid, "input": "go"})["id"]
    _fini(mort)
    ep = episodes_agents.ouvrir_ou_rafraichir(
        org_id=org, trigger_id=tid, classe="surcharge", cote="plateforme",
        motif="529", job_id=mort, travaux=1)
    j = _travail(org, mort)
    assert medecin_agents.relancer(
        {"org_id": org, "trigger_id": tid, "job_id": mort, "kind": j["kind"],
         "payload": j["payload"], "sub": j["sub"], "dernier": j["finished_at"]},
        ep) is None
    with db._connect() as conn:
        neuf = dict(conn.execute(
            "SELECT id, sub, payload FROM runner_jobs WHERE org_id = %s AND id > %s "
            "AND payload->>'trigger_id' = %s", (org, mort, str(tid))).fetchone())
    assert neuf["sub"] == EQUIPIER
    assert neuf["payload"]["input"] == "go" and "_lance_par" not in neuf["payload"]
