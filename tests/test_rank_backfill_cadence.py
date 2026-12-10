"""La cadence du rattrapage des vecteurs : une source à jour est revue de moins en
moins souvent, une source qui se remplit garde le rythme court.

Sans ce recul, chaque tour relisait la table des lignes ENTIÈRE pour y chercher des
`search_vec IS NULL` qu'il ne trouvait pas (la colonne n'a pas d'index, à dessein).
"""
from __future__ import annotations

import asyncio

import pytest

from oto_mcp import rank_backfill_worker as w


def test_un_tour_vide_double_l_attente():
    assert w.prochaine_attente(w._POLL_S, 0) == 2 * w._POLL_S
    assert w.prochaine_attente(4 * w._POLL_S, 0) == 8 * w._POLL_S


def test_un_tour_qui_remplit_ramene_au_rythme_court():
    assert w.prochaine_attente(w._PLAFOND_S, 1) == w._POLL_S
    assert w.prochaine_attente(w._PLAFOND_S, w._BATCH) == w._POLL_S


def test_l_attente_ne_depasse_pas_le_plafond():
    attente = w._POLL_S
    for _ in range(50):
        attente = w.prochaine_attente(attente, 0)
    assert attente == w._PLAFOND_S


class _Fin(Exception):
    pass


def test_la_boucle_ne_revoit_que_les_sources_echues(monkeypatch):
    """Deux sources : l'une reste vide, l'autre remplit à chaque tour. Sur une heure
    simulée, la vide n'est plus revue qu'à chaque plafond ; l'autre l'est à chaque
    pas."""
    monkeypatch.setattr(w._search, "RANKED_SOURCES", {"vide": "x", "pleine": "y"})
    horloge = {"t": 0.0}
    vus: dict[str, int] = {"vide": 0, "pleine": 0}

    def tour(tables=None):
        tables = list(tables)
        for t in tables:
            vus[t] += 1
        return {"pleine": 3} if "pleine" in tables else {}

    async def en_ligne(fn, *a):
        return fn(*a)

    async def dormir(s):
        horloge["t"] += s
        if horloge["t"] >= 3600:
            raise _Fin

    monkeypatch.setattr(w, "_backfill_round", tour)
    monkeypatch.setattr(w, "run_in_threadpool", en_ligne)
    monkeypatch.setattr(w.asyncio, "sleep", dormir)
    monkeypatch.setattr(w.time, "monotonic", lambda: horloge["t"])

    with pytest.raises(_Fin):
        asyncio.run(w.run_rank_backfill_loop())

    assert vus["pleine"] == 3600 // w._POLL_S
    # 15, 30, 60, 120, 240, 480 s puis le plafond : une poignée de tours dans l'heure.
    assert vus["vide"] <= 10, vus
