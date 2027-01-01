"""Combien de travaux un abonnement sert à la fois (`OTO_ABONNEMENT_RUNS_PAR_COMPTE`), EN BASE.

La borne vit en SQL (`runner_jobs._en_vol`) et sa course se tranche au verrou consultatif :
rien de cela ne se juge sur une doublure. Le défaut (un) a ses bancs, inchangés
(`test_abonnement_personnel_db.py`, `test_pool_abonnements_db.py`) ; ici, l'instance l'a
monté — pour le titulaire seulement, jamais pour un abonnement prêté au pool d'une org.
"""
from __future__ import annotations

import threading

import pytest

from test_pool_abonnements_db import (_abonne, _claim, _etat, _forfait, _org, _travail,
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


def test_un_travail_du_pool_compte_dans_les_deux_du_titulaire(live, deux):
    perso = _org("rpc-perso2", "rpc-n", mode=None)
    pool = _org("rpc-pool-n", "rpc-dem4", "rpc-n")
    _abonne("rpc-n", pret_a=[pool])
    au_pool = _travail(pool, "rpc-dem4")
    a_moi, _ = _travail(perso, "rpc-n"), _travail(perso, "rpc-n")
    assert _claim(pool)["id"] == au_pool
    assert _claim(perso)["id"] == a_moi
    assert _claim(perso) is None, "un du pool et un à lui : la borne est atteinte"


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


def test_a_un_la_requete_reste_un_EXISTS_nu():
    from oto_mcp.db import runner_jobs
    assert runner_jobs._en_vol("a", "b").startswith("EXISTS (")


def test_sans_porteur_la_borne_vaut_FAUX_jamais_NULL(live, deux):
    """Comme l'`EXISTS` : un NULL dans un `NOT IN` écarterait le travail sans un mot."""
    from oto_mcp.db import runner_jobs
    from oto_mcp.db._conn import _connect
    oid = _org("rpc-nul", "rpc-z", mode=None)
    _abonne("rpc-z")
    for _ in range(2):
        _travail(oid, "rpc-z")
        assert _claim(oid)
    with _connect() as conn:
        def pleine(porteur):
            sql = runner_jobs._en_vol("%s::text", "%s::text", borne=2)
            return conn.execute(f"SELECT {sql} AS p",
                                ("claude_subscription", porteur)).fetchone()["p"]
        assert pleine("rpc-z") is True
        assert pleine(None) is False


def test_a_deux_la_charge_se_lit_UNE_fois_par_reservation(live, deux):
    """Corrélé, le compte se relisait pour chaque travail dû : quadratique en rafale. Le
    plan ne doit lire `runner_jobs` qu'un nombre fixe de fois, quelle que soit la file."""
    from oto_mcp.db import runner_jobs
    from oto_mcp.db._conn import _connect
    borne = runner_jobs._en_vol("rj.sub", "rj.payload->>'model_family'", borne=2)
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


def test_la_raison_de_peremption_dit_la_borne(monkeypatch):
    from oto_mcp.capabilities import _abonnement
    dire = lambda: _abonnement._sert_un_travail_a_la_fois("x", "claude_subscription")
    monkeypatch.delenv(_VAR, raising=False)
    assert "un travail à la fois" in dire()
    monkeypatch.setenv(_VAR, "2")
    assert "2 travaux à la fois" in dire()
    monkeypatch.setenv(_VAR, "illisible")
    assert "un travail à la fois" in dire(), "un diagnostic n'arrête pas le tick"
