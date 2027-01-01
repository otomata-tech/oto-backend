"""Combien de travaux un abonnement sert à la fois (`OTO_ABONNEMENT_RUNS_PAR_COMPTE`), EN BASE.

La borne vit en SQL (`runner_jobs._en_vol`) et sa course se tranche au verrou consultatif :
rien de cela ne se juge sur une doublure. Le défaut (un) a ses bancs, inchangés
(`test_abonnement_personnel_db.py`, `test_pool_abonnements_db.py`) ; ici, l'instance l'a
monté — pour le titulaire d'un abonnement qu'il ne prête pas. Prêté au pool d'une org,
l'abonnement sert un travail à la fois, celui du titulaire ou celui du pool.
"""
from __future__ import annotations

import threading
import time

import pytest

from test_pool_abonnements_db import (_F, _abonne, _claim, _etat, _forfait, _org, _travail,
                                      live)  # noqa: F401 — `live` est une fixture

_VAR = "OTO_ABONNEMENT_RUNS_PAR_COMPTE"


@pytest.fixture
def deux(monkeypatch):
    monkeypatch.setenv(_VAR, "2")


def _ensemble(n, prise):
    """`n` prises lancées au même instant ; celles qui ont rendu un travail."""
    pris, barriere = [], threading.Barrier(n)

    def _un(i):
        barriere.wait()
        j = prise(i)
        if j:
            pris.append(j)
    fils = [threading.Thread(target=_un, args=(i,)) for i in range(n)]
    [f.start() for f in fils]
    [f.join() for f in fils]
    return pris


def test_sans_reglage_un_seul(live, monkeypatch):
    monkeypatch.delenv(_VAR, raising=False)
    oid = _org("rpc-defaut", "rpc-d", mode=None)
    _abonne("rpc-d")
    premier, _ = _travail(oid, "rpc-d"), _travail(oid, "rpc-d")
    assert _claim(oid)["id"] == premier
    assert _claim(oid) is None


def test_a_deux_le_troisieme_attend_puis_part(live, deux):
    from oto_mcp import db
    oid = _org("rpc-deux", "rpc-a", "rpc-b", mode=None)
    _abonne("rpc-a")
    _abonne("rpc-b")
    un, deux_, trois = (_travail(oid, "rpc-a") for _ in range(3))
    de_b = _travail(oid, "rpc-b")
    assert [_claim(oid)["id"] for _ in range(2)] == [un, deux_]
    assert _claim(oid)["id"] == de_b, "la borne est par abonnement : celui de B est libre"
    assert _claim(oid) is None
    assert _etat(trois) == {"status": "pending", "attempts": 0}, "il attend, sans tentative"
    db.complete_job(un, "w-pool", ok=True)
    assert _claim(oid)["id"] == trois


def test_quatre_prises_SIMULTANEES_en_gardent_exactement_deux(live, deux):
    oid = _org("rpc-course", "rpc-c", mode=None)
    _abonne("rpc-c")
    travaux = [_travail(oid, "rpc-c") for _ in range(6)]
    pris = _ensemble(4, lambda i: _claim(oid, worker=f"w-{i}"))
    assert len(pris) == 2, [j["id"] for j in pris]
    assert sum(_etat(t)["attempts"] for t in travaux) == 2, "une prise défaite ne compte pas"


def test_un_preteur_du_pool_reste_a_UN(live, deux):
    oid = _org("rpc-pool", "rpc-dem", "rpc-p")
    _abonne("rpc-p", pret_a=[oid])
    un, second = _travail(oid, "rpc-dem"), _travail(oid, "rpc-dem")
    pris = _claim(oid)
    assert (pris["id"], _forfait(pris)) == (un, "rpc-p")
    assert _claim(oid) is None
    assert _etat(second) == {"status": "pending", "attempts": 0}


def test_quatre_prises_SIMULTANEES_sur_un_preteur_en_gardent_UNE(live, deux):
    oid = _org("rpc-pool-course", "rpc-dem2", "rpc-p2")
    _abonne("rpc-p2", pret_a=[oid])
    for _ in range(6):
        _travail(oid, "rpc-dem2")
    pris = _ensemble(4, lambda i: _claim(oid, worker=f"w-{i}"))
    assert [_forfait(j) for j in pris] == ["rpc-p2"]


def test_un_travail_perso_du_preteur_ferme_le_pool(live, deux):
    perso = _org("rpc-perso", "rpc-m", mode=None)
    pool = _org("rpc-pool-m", "rpc-dem3", "rpc-m")
    _abonne("rpc-m", pret_a=[pool])
    a_moi = _travail(perso, "rpc-m")
    _travail(pool, "rpc-dem3")
    assert _claim(perso)["id"] == a_moi
    assert _claim(pool) is None, "un prêteur n'est choisi que sans aucun travail en vol"


# ── un abonnement PRÊTÉ sert UN travail, pour son titulaire aussi ───────────────
def _preteur(cle, nom):
    """`(perso, pool)` : deux orgs, et `nom` qui prête son abonnement à la seconde."""
    perso = _org(f"{cle}-perso", nom, mode=None)
    pool = _org(f"{cle}-pool", f"{nom}-dem", nom)
    _abonne(nom, pret_a=[pool])
    return perso, pool


def test_un_travail_du_pool_ferme_l_abonnement_a_son_titulaire(live, deux):
    from oto_mcp import db
    perso, pool = _preteur("rpc-n", "rpc-n")
    au_pool, a_moi = _travail(pool, "rpc-n-dem"), _travail(perso, "rpc-n")
    assert _claim(pool)["id"] == au_pool
    assert _claim(perso) is None, "un abonnement prêté ne sert qu'un travail"
    assert _etat(a_moi) == {"status": "pending", "attempts": 0}
    db.complete_job(au_pool, "w-pool", ok=True)
    assert _claim(perso)["id"] == a_moi


def test_le_titulaire_d_un_abonnement_prete_reste_a_UN(live, deux):
    """Le prêt suffit, même sans travail du pool, et même servi dans une autre org."""
    from oto_mcp.db import org_subscription_pool as P
    perso, _pool = _preteur("rpc-q", "rpc-q")
    un, second = _travail(perso, "rpc-q"), _travail(perso, "rpc-q")
    assert _claim(perso)["id"] == un
    assert _claim(perso) is None
    P.poser_prets("rpc-q", _F, [])
    assert _claim(perso)["id"] == second, "le prêt retiré, le réglage de l'instance vaut"


def test_un_pret_RETIRE_pendant_qu_il_sert_reste_a_UN_jusqu_a_la_fin(live, deux):
    from oto_mcp import db
    from oto_mcp.db import org_subscription_pool as P
    perso, pool = _preteur("rpc-r", "rpc-r")
    au_pool = _travail(pool, "rpc-r-dem")
    miens = [_travail(perso, "rpc-r") for _ in range(2)]
    assert _claim(pool)["id"] == au_pool
    P.poser_prets("rpc-r", _F, [])
    assert _claim(perso) is None
    db.complete_job(au_pool, "w-pool", ok=True)
    assert [_claim(perso)["id"] for _ in range(2)] == miens


def test_un_pret_CREE_pendant_que_deux_travaux_tournent(live, deux):
    """Ils finissent ; rien d'autre ne part sur cet abonnement tant qu'il en reste un."""
    from oto_mcp import db
    from oto_mcp.db import org_subscription_pool as P
    perso, pool = _preteur("rpc-s", "rpc-s")
    P.poser_prets("rpc-s", _F, [])
    un, deux_, trois = (_travail(perso, "rpc-s") for _ in range(3))
    au_pool = _travail(pool, "rpc-s-dem")
    assert [_claim(perso)["id"] for _ in range(2)] == [un, deux_]
    P.poser_prets("rpc-s", _F, [pool])
    assert [_etat(j)["status"] for j in (un, deux_)] == ["claimed"] * 2
    for fini in (un, deux_):
        assert _claim(pool) is None and _claim(perso) is None
        db.complete_job(fini, "w-pool", ok=True)
    assert _claim(pool)["id"] == au_pool
    assert _claim(perso) is None
    assert _etat(trois) == {"status": "pending", "attempts": 0}


@pytest.mark.parametrize("premier", ["pool", "perso"])
def test_une_prise_a_soi_et_une_du_pool_SIMULTANEES_n_en_gardent_qu_UNE(
        live, deux, monkeypatch, premier):
    """Deux connexions. La première tient sa transaction ouverte (et le verrou) ; la
    seconde prend sans la voir, puis l'attend : seule la relecture sous verrou tranche."""
    from oto_mcp.db import runner_jobs
    from oto_mcp.db._conn import _connect
    nom = f"rpc-t-{premier}"
    perso, pool = _preteur(nom, nom)
    travaux = {"pool": _travail(pool, f"{nom}-dem"), "perso": _travail(perso, nom)}
    orgs = {"pool": pool, "perso": perso}
    second = "perso" if premier == "pool" else "pool"
    tenue, finir, rendu = threading.Event(), threading.Event(), {}
    relire = runner_jobs._deja_en_vol

    def _relire(conn, pris):
        pleine = relire(conn, pris)
        if pris["id"] == travaux[premier]:
            tenue.set()
            assert finir.wait(20)
        return pleine
    monkeypatch.setattr(runner_jobs, "_deja_en_vol", _relire)

    def _prendre(voie):
        rendu[voie] = _claim(orgs[voie], worker=f"w-{voie}")
    fils = {v: threading.Thread(target=_prendre, args=(v,)) for v in (premier, second)}
    try:
        fils[premier].start()
        assert tenue.wait(20)
        fils[second].start()
        limite, attend = time.monotonic() + 20, 0
        while not attend and time.monotonic() < limite:
            with _connect() as conn:
                attend = conn.execute(
                    "SELECT COUNT(*) AS n FROM pg_locks WHERE locktype = 'advisory' "
                    "AND NOT granted AND database = (SELECT oid FROM pg_database "
                    "WHERE datname = current_database())").fetchone()["n"]
            time.sleep(0.02)
        assert attend == 1, "la seconde prise doit attendre le verrou de la première"
    finally:
        finir.set()
        [f.join(20) for f in fils.values() if f.ident]
    assert rendu[premier]["id"] == travaux[premier]
    assert rendu[second] is None, "deux travaux en vol sur un abonnement prêté"
    assert _etat(travaux[second]) == {"status": "pending", "attempts": 0}


def test_le_pool_choisit_le_preteur_LIBRE_reglage_a_deux(live, deux):
    """Le premier au tourniquet a un travail à lui : le pool prend l'autre."""
    perso = _org("rpc-u-perso", "rpc-u1", mode=None)
    pool = _org("rpc-u-pool", "rpc-u-dem", "rpc-u1", "rpc-u2")
    _abonne("rpc-u1", pret_a=[pool])
    _abonne("rpc-u2", pret_a=[pool])
    a_lui, au_pool = _travail(perso, "rpc-u1"), _travail(pool, "rpc-u-dem")
    assert _claim(perso)["id"] == a_lui
    pris = _claim(pool)
    assert pris and (pris["id"], _forfait(pris)) == (au_pool, "rpc-u2")


def test_une_autre_famille_reste_sans_borne(live, deux):
    from oto_mcp import db
    oid = _org("rpc-cle", "rpc-k", mode=None)
    travaux = [_travail(oid, "rpc-k", "anthropic") for _ in range(3)]
    pris = [db.claim_next_job(oid, "w", lease_seconds=60, depot="anthropic")["id"]
            for _ in range(3)]
    assert pris == travaux


@pytest.mark.parametrize("brut,lu", [(None, 1), ("", 1), ("1", 1), (" 2 ", 2), ("4", 4)])
def test_le_reglage_se_lit(monkeypatch, brut, lu):
    from oto_mcp.db import runner_jobs
    monkeypatch.delenv(_VAR, raising=False)
    if brut is not None:
        monkeypatch.setenv(_VAR, brut)
    assert runner_jobs.runs_par_compte() == lu


@pytest.mark.parametrize("brut", ["0", "5", "-1", "deux", "1.5", "²"])
def test_une_valeur_illisible_LEVE(monkeypatch, brut):
    from oto_mcp.db import runner_jobs
    from oto_mcp.interrupteurs import InterrupteurIllisible
    monkeypatch.setenv(_VAR, brut)
    with pytest.raises(InterrupteurIllisible, match=_VAR):
        runner_jobs.runs_par_compte()


def test_une_valeur_illisible_refuse_le_DEMARRAGE(monkeypatch):
    """Par le vrai `server.main`, avant la base et les étapes suivantes."""
    from oto_mcp import links, sentry_setup, server
    from oto_mcp.interrupteurs import InterrupteurIllisible

    def _trop_loin():
        raise AssertionError("le démarrage a continué")
    monkeypatch.setenv(_VAR, "deux")
    monkeypatch.setattr(sentry_setup, "init_sentry", lambda: None)
    monkeypatch.setattr(server.sys, "setswitchinterval", lambda s: None)
    monkeypatch.setattr(links, "verifier_reglages", _trop_loin)
    with pytest.raises(InterrupteurIllisible, match=_VAR):
        server.main()


def test_a_un_la_requete_ne_regroupe_rien():
    """À 1, tout travail en vol remplit son compte : ni compte à faire, ni prêt à lire."""
    from oto_mcp.db import runner_jobs
    nu = runner_jobs._en_vol("a", "b")
    assert "GROUP BY" not in nu and "loans" not in nu


@pytest.mark.parametrize("borne", [1, 2])
def test_sans_compte_la_borne_vaut_FAUX_jamais_NULL(live, deux, borne):
    """Un NULL dans un `NOT IN` écarterait le travail sans un mot."""
    from oto_mcp.db import runner_jobs
    from oto_mcp.db._conn import _connect
    from oto_mcp.db import user_subscriptions
    qui = f"rpc-z{borne}"
    oid = _org(f"rpc-nul{borne}", qui, mode=None)
    _abonne(qui)
    compte = user_subscriptions.get_subscription(qui, "claude_subscription")["id"]
    for _ in range(2):
        _travail(oid, qui)
        assert _claim(oid)
    with _connect() as conn:
        def pleine(compte):
            sql = runner_jobs._en_vol("%s::bigint", "%s::text", borne=borne)
            return conn.execute(f"SELECT {sql} AS p",
                                ("claude_subscription", compte)).fetchone()["p"]
        assert pleine(compte) is True
        assert pleine(None) is False


def test_a_deux_la_charge_se_lit_UNE_fois_par_reservation(live, deux):
    """Corrélé, le compte se relisait pour chaque travail dû : quadratique en rafale. Le
    plan ne doit lire `runner_jobs` qu'un nombre fixe de fois, quelle que soit la file ;
    les prêts, une fois par abonnement en vol, jamais par travail dû."""
    from oto_mcp.db import runner_jobs
    from oto_mcp.db._conn import _connect
    borne = runner_jobs._en_vol("rj.id", "rj.payload->>'model_family'", borne=2)
    with _connect() as conn:
        plan = conn.execute(
            "EXPLAIN (ANALYZE, FORMAT JSON) SELECT rj.id FROM runner_jobs rj "
            f"WHERE NOT {borne}").fetchone()
        plan = next(iter(plan.values()))[0]["Plan"]

    def noeuds(p):
        yield p
        for e in p.get("Plans", []):
            yield from noeuds(e)
    lus = [n["Actual Loops"] for n in noeuds(plan) if n.get("Relation Name") == "runner_jobs"]
    assert len(lus) == 2 and max(lus) == 1, plan
    prets = [n for n in noeuds(plan) if "loans" in n.get("Relation Name", "")
             or "loans" in n.get("Index Name", "")]
    with _connect() as conn:
        en_vol = conn.execute("SELECT COUNT(*) AS n FROM runner_jobs "
                              "WHERE status = 'claimed'").fetchone()["n"]
    assert prets and max(n["Actual Loops"] for n in prets) <= en_vol, plan


def test_la_raison_de_peremption_dit_la_borne(monkeypatch):
    from oto_mcp.capabilities import _abonnement
    dire = lambda: _abonnement._sert_un_travail_a_la_fois(
        "x", "claude_subscription", [{"id": 1}, {"id": 2}])
    prets = []
    monkeypatch.setattr(_abonnement.org_subscription_pool, "est_prete",
                        lambda compte: compte in prets)
    monkeypatch.delenv(_VAR, raising=False)
    assert "un travail à la fois" in dire()
    monkeypatch.setenv(_VAR, "2")
    assert "2 travaux à la fois" in dire()
    prets.append(1)
    assert "2 travaux à la fois" in dire(), "l'autre compte ouvert ici n'est pas prêté"
    prets.append(2)
    assert "un travail à la fois" in dire(), "un compte prêté reste à un"
    prets.clear()
    monkeypatch.setenv(_VAR, "illisible")
    assert "un travail à la fois" in dire(), "un diagnostic n'arrête pas le tick"


# ── la version d'avant les comptes, sur la même base ────────────────────────────
def test_la_prise_attend_le_verrou_de_la_version_D_AVANT(live, monkeypatch):
    """Pendant une bascule, deux versions réservent sur la même base. L'ancienne verrouille
    la PERSONNE (`abonnement:{famille}:{sub}`) et n'écrit pas le compte : la nouvelle doit
    attendre ce verrou-là, puis voir sa prise."""
    from oto_mcp.db._conn import _connect
    monkeypatch.delenv(_VAR, raising=False)
    oid = _org("rpc-av", "rpc-av", mode=None)
    _abonne("rpc-av")
    ancien, neuf = _travail(oid, "rpc-av"), _travail(oid, "rpc-av")
    rendu = {}
    fil = threading.Thread(target=lambda: rendu.update(j=_claim(oid, worker="w-neuf")))
    with _connect() as conn, conn.transaction():
        conn.execute(
            "UPDATE runner_jobs SET status = 'claimed', claimed_by = 'w-ancien', "
            "lease_until = NOW() + interval '1 minute', attempts = 1, "
            "payload = payload || jsonb_build_object('_plateforme', jsonb_build_object("
            "'abonnement', 'rpc-av', 'pool', false)) WHERE id = %s", (ancien,))
        conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
                     (f"abonnement:{_F}:rpc-av",))
        fil.start()
        limite, attend = time.monotonic() + 10, 0
        while not attend and fil.is_alive() and time.monotonic() < limite:
            attend = conn.execute(
                "SELECT COUNT(*) AS n FROM pg_locks WHERE locktype = 'advisory' "
                "AND NOT granted AND database = (SELECT oid FROM pg_database "
                "WHERE datname = current_database())").fetchone()["n"]
            time.sleep(0.02)
    fil.join(20)
    assert attend == 1, "la prise n'a pas attendu le verrou de la version d'avant"
    assert rendu == {"j": None}, "deux travaux en vol sur un même bac à sable"
    assert _etat(neuf) == {"status": "pending", "attempts": 0}


@pytest.mark.parametrize("borne", ["1", "2"])
def test_la_reservation_ne_relit_rien_d_entier_par_travail_DU(live, monkeypatch, borne):
    """Le plan de la VRAIE prise, avec 60 travaux dus et tous les comptes occupés : ni les
    travaux en vol, ni les prêts, ni les ouvertures ne se relisent en entier à chacun."""
    import psycopg

    from oto_mcp import db
    from oto_mcp.db._conn import _connect
    monkeypatch.setenv(_VAR, borne)
    nom = f"rpc-plan{borne}"
    oid = _org(nom, nom, mode=None)
    _abonne(nom)
    for _ in range(60 + int(borne)):
        _travail(oid, nom)
    for _ in range(int(borne)):
        assert _claim(oid)
    plans, brut = [], psycopg.Connection.execute

    def _expliquer(self, requete, params=None, **k):
        if isinstance(requete, str) and "WITH charge AS" in requete:
            brut(self, "SET LOCAL enable_seqscan = off")     # de petites tables d'essai
            plan = brut(self, "EXPLAIN (ANALYZE, FORMAT JSON) " + requete, params).fetchone()
            plans.append(next(iter(plan.values()))[0]["Plan"])
        return brut(self, requete, params, **k)
    monkeypatch.setattr(psycopg.Connection, "execute", _expliquer)
    assert db.claim_next_job(oid, "w", depot=_F, famille_seule=True) is None
    monkeypatch.setattr(psycopg.Connection, "execute", brut)

    def noeuds(p):
        yield p
        for e in p.get("Plans", []):
            yield from noeuds(e)
    (plan,) = plans
    tous = list(noeuds(plan))
    en_vol = [n["Actual Loops"] for n in tous
              if str(n.get("Alias", "")).startswith("vol")]
    assert en_vol and max(en_vol) <= 1, "les travaux en vol se relisent par travail dû"
    ouvertures = [n for n in tous if n["Actual Loops"] >= 60
                  and n.get("Relation Name") == "user_model_subscription_orgs"]
    assert ouvertures, "chaque travail dû cherche l'ouverture de son compte"
    for n in ouvertures:
        assert "sub" in n.get("Index Cond", ""), ("ouvertures lues sans la personne", n)
    assert len(ouvertures) <= 2, "la voie (`viap`) se recalcule à chacun de ses emplois"
