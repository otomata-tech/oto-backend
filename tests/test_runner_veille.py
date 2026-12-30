"""`runner.jobs op=wait` : un worker en attente est réveillé par un travail devenu dû.

Sur vraie base pour la marque (`db.marques_des_travaux_dus`), par la vraie capacité
(`_execution.execute`) pour l'attente. Ce qui compte : rien de manqué entre la réservation
vide et l'attente, aucun réveil en boucle, une lecture partagée.
"""
from __future__ import annotations

import asyncio
import time

import pytest

from oto_mcp import runner_veille as V
from oto_mcp.capabilities import _execution, runner_jobs as RJ
from oto_mcp.capabilities._types import AuthzDenied, ResolvedCtx

ORG = 9310
WORKER = ResolvedCtx(sub="worker:veille", org_id=None, role="platform_worker",
                     platform_worker=True)


@pytest.fixture(autouse=True)
def neuf(monkeypatch):
    monkeypatch.setattr(V, "_releve", None)
    monkeypatch.setattr(V, "_lecture", None)
    monkeypatch.setattr(V, "CADENCE_S", 0.02)


@pytest.fixture
def file(live):
    from oto_mcp.db._conn import _connect
    with _connect() as conn:
        conn.execute("DELETE FROM runner_jobs")
    return live


def _enfiler(famille="openrouter", org=ORG, **kw):
    from oto_mcp import db
    charge = {"input": "go", "tools": []}
    if famille:
        charge["model_family"] = famille
    return db.enqueue_job(org, "start", payload=charge, **kw)["id"]


async def _wait(ctx=WORKER, **kw):
    kw.setdefault("provider", "openrouter")
    kw.setdefault("org_key_only", True)
    inp = RJ.JobsInput(op="wait", **kw)
    return (await _execution.execute(RJ._jobs, lambda: (ctx, inp)))[1]


def test_un_travail_enfile_PENDANT_l_attente_reveille(file):
    async def scene():
        attente = asyncio.create_task(_wait(wait_seconds=10))
        await asyncio.sleep(0.2)
        assert not attente.done()
        debut = time.monotonic()
        await asyncio.to_thread(_enfiler)
        out = await attente
        return out, time.monotonic() - debut
    out, delai = asyncio.run(scene())
    assert out["woken"] is True and delai < 2


def test_sans_travail_l_attente_finit_et_garde_son_curseur(file):
    async def scene():
        un = await _wait(wait_seconds=0)
        return un, await _wait(wait_seconds=0, cursor=un["next_cursor"])
    un, deux = asyncio.run(scene())
    assert un["woken"] is False and deux == un


def test_un_travail_que_personne_ne_prend_ne_reveille_QU_UNE_fois(file):
    _enfiler()

    async def scene():
        un = await _wait(wait_seconds=0)
        return un, await _wait(wait_seconds=0, cursor=un["next_cursor"])
    un, deux = asyncio.run(scene())
    assert un["woken"] is True
    assert deux == {"woken": False, "next_cursor": un["next_cursor"]}


def test_un_travail_arrive_entre_la_reservation_vide_et_l_attente_n_est_pas_manque(file):
    from oto_mcp import db
    _enfiler()
    curseur = asyncio.run(_wait(wait_seconds=0))["next_cursor"]
    assert db.claim_next_job(None, "worker:x", depot="openrouter", famille_seule=True)
    assert db.claim_next_job(None, "worker:x", depot="openrouter", famille_seule=True) is None
    _enfiler()
    time.sleep(0.05)
    assert asyncio.run(_wait(wait_seconds=0, cursor=curseur))["woken"] is True


def test_un_travail_DIFFERE_reveille_a_son_echeance(file):
    _enfiler(delai_s=1)

    async def scene():
        tot = await _wait(wait_seconds=0)
        return tot, await _wait(wait_seconds=10, cursor=tot["next_cursor"])
    tot, apres = asyncio.run(scene())
    assert tot["woken"] is False and apres["woken"] is True


@pytest.mark.parametrize("famille,appel,reveil", [
    ("openrouter", {}, True),
    ("anthropic", {}, False),
    (None, {}, False),                          # sans famille : pas pour un worker à clé d'org
    (None, {"org_key_only": False}, True),
    ("openrouter", {"org_ids": [ORG]}, True),
    ("openrouter", {"org_ids": [ORG + 1]}, False),
    ("recette", {"provider": "recette", "org_key_only": False}, True),
    (None, {"provider": "recette", "org_key_only": False}, False),
])
def test_on_n_attend_que_ce_qu_on_peut_reclamer(file, famille, appel, reveil):
    _enfiler(famille)
    assert asyncio.run(_wait(wait_seconds=0, **appel))["woken"] is reveil


@pytest.mark.parametrize("appel", [
    {"provider": None, "org_key_only": False}, {"provider": "openrouter", "org_key_only": False},
    {}, {"provider": "anthropic"}, {"provider": "anthropic", "engine": "farm"},
    {"provider": "recette", "org_key_only": False}, {"org_ids": [ORG]}, {"org_ids": [ORG + 1]},
])
@pytest.mark.parametrize("famille", ["openrouter", "anthropic", "recette", None])
def test_tout_travail_que_la_reservation_SERVIRAIT_reveille(file, famille, appel):
    """L'attente redit les règles de famille de `claim_next_job` : si elles divergeaient,
    un worker dormirait devant un travail qu'il peut prendre. Jugé contre la vraie prise.
    (Un réveil de trop est permis : la ferme et le forfait ne se jugent qu'à la prise.)"""
    from oto_mcp import db
    _enfiler(famille)
    appel = {"provider": "openrouter", "org_key_only": True, **appel}
    reveil = asyncio.run(_wait(wait_seconds=0, **appel))["woken"]
    inp = RJ.JobsInput(op="claim", **appel)
    servi = db.claim_next_job(None, "worker:x", depot=inp.provider,
                              famille_seule=RJ._famille_seule(inp), org_ids=inp.org_ids,
                              ferme=inp.engine == "farm")
    assert reveil or servi is None
    if inp.engine is None:
        assert reveil is (servi is not None)


def test_un_worker_d_abonnement_n_attend_que_sa_famille(file):
    from oto_mcp.capabilities import _abonnement
    from oto_mcp.runner_models import FAMILLES
    abo = next(f for f in FAMILLES if _abonnement.est_abonnement(f))
    _enfiler(None)
    assert asyncio.run(_wait(provider=abo, org_key_only=False, wait_seconds=0))["woken"] is False
    _enfiler(abo)
    time.sleep(0.05)
    assert asyncio.run(_wait(provider=abo, org_key_only=False, wait_seconds=0))["woken"] is True


def test_la_lecture_repetee_ne_touche_que_les_travaux_vivants(file, monkeypatch):
    """Deux lectures par seconde, tout le jour : elle passe par l'index partiel des
    travaux vivants, jamais par l'historique. Plan de la requête ÉMISE."""
    from oto_mcp import db
    from oto_mcp.db import runner_jobs as M
    from oto_mcp.db._conn import _connect
    with _connect() as conn:
        conn.execute("INSERT INTO runner_jobs (org_id, kind, status, due_at) SELECT 1 + g % 50, "
                     "'start', 'done', NOW() - make_interval(secs => g) "
                     "FROM generate_series(1, 70000) g")
        conn.execute("INSERT INTO runner_jobs (org_id, kind, status, due_at) SELECT 1 + g % 50, "
                     "'start', 'pending', NOW() - make_interval(secs => g) "
                     "FROM generate_series(1, 2000) g")
    with _connect() as conn:
        conn.execute("ANALYZE runner_jobs")
    emis = []

    class _Espion:
        def __init__(self, c):
            self.c = c

        def execute(self, sql, params=()):
            emis.append((sql, params))
            return self.c.execute(sql, params)

    import contextlib

    @contextlib.contextmanager
    def espionne():
        with _connect() as c:
            yield _Espion(c)
    monkeypatch.setattr(M, "_connect", espionne)
    assert len(db.marques_des_travaux_dus()) == 50
    with _connect() as conn:
        plan = "\n".join(r["QUERY PLAN"] for r in conn.execute(
            "EXPLAIN (ANALYZE, BUFFERS) " + emis[0][0], emis[0][1]).fetchall())
    print(plan)
    assert "idx_runner_jobs_live" in plan and "Seq Scan" not in plan, plan


def test_un_arriere_ancien_ou_un_travail_pris_n_est_pas_une_nouvelle(file):
    from oto_mcp import db
    from oto_mcp.db._conn import _connect
    vieux = _enfiler()
    with _connect() as conn:
        conn.execute("UPDATE runner_jobs SET due_at = NOW() - interval '1 hour' "
                     "WHERE id = %s", (vieux,))
    assert db.marques_des_travaux_dus() == []
    pris = _enfiler(org=ORG + 5)
    assert len(db.marques_des_travaux_dus()) == 1
    with _connect() as conn:
        conn.execute("UPDATE runner_jobs SET status = 'claimed' WHERE id = %s", (pris,))
    assert db.marques_des_travaux_dus() == []


def test_vingt_workers_partagent_la_lecture_et_un_depart_ne_l_annule_pas(monkeypatch):
    lectures = []

    def lente():
        lectures.append(1)
        time.sleep(0.1)
        return []
    monkeypatch.setattr(V.db, "marques_des_travaux_dus", lente)
    monkeypatch.setattr(V, "CADENCE_S", 5)

    async def scene():
        taches = [asyncio.create_task(V.attendre("openrouter", duree_s=0))
                  for _ in range(20)]
        await asyncio.sleep(0.03)
        taches[0].cancel()
        return await asyncio.gather(*taches, return_exceptions=True)
    rendus = asyncio.run(scene())
    assert isinstance(rendus[0], asyncio.CancelledError)
    assert rendus[1:] == [(False, 0)] * 19 and len(lectures) == 1


def test_une_lecture_qui_echoue_se_dit_puis_se_retente(monkeypatch):
    issues = [RuntimeError("base"), []]

    def lire():
        r = issues.pop(0)
        if isinstance(r, Exception):
            raise r
        return r
    monkeypatch.setattr(V.db, "marques_des_travaux_dus", lire)

    async def scene():
        with pytest.raises(RuntimeError):
            await V.attendre("openrouter", duree_s=0)
        return await V.attendre("openrouter", duree_s=0)
    assert asyncio.run(scene()) == (False, 0)


def test_un_membre_n_attend_pas():
    membre = ResolvedCtx(sub="bob", org_id=ORG, role="org_member")
    with pytest.raises(AuthzDenied) as e:
        asyncio.run(_wait(membre))
    assert (e.value.status, e.value.code) == (403, "platform_worker_only")


@pytest.mark.parametrize("curseur", ["pas-un-curseur", RJ._curseur(12), "é"])
def test_un_curseur_etranger_est_refuse(curseur):
    with pytest.raises(AuthzDenied) as e:
        asyncio.run(_wait(cursor=curseur))
    assert e.value.code == "invalid_cursor"
