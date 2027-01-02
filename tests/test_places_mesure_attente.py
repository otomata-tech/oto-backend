"""La mesure de l'attente d'une place (`functions/places.mesurer_attente`, 22/12/2026).

Le temps passé à attendre une place du bac à sable n'était écrit nulle part : on ne
pouvait pas dire si des recettes avaient attendu. Une acquisition qui attend plus de
`SEUIL_ATTENTE_MS` écrit UNE ligne `sandbox_place_wait` : l'attente en ms, le lieu
(`local` | `farm`), le plafond qui a retenu (`person` | `server`), l'issue (`got` |
`busy` | `cancelled`) et l'org — jamais la personne. Sous le seuil : rien.
"""
from __future__ import annotations

import asyncio
import logging
import re
import threading
import time

import pytest

from oto_mcp.functions import distant, places

_SUB = "sub-personne-secrete@example.com"
_LIGNE = re.compile(r"^sandbox_place_wait wait_ms=(\d+) where=(\w+) scope=(\w+) "
                    r"outcome=(\w+) org=(\w+)$")


@pytest.fixture(autouse=True)
def places_neuves(monkeypatch):
    for env in (places.ENV_MAX, places.ENV_RESERVE, places.ENV_ATTENTE):
        monkeypatch.delenv(env, raising=False)
    _vider()
    yield
    _vider()
    assert places.en_cours() == 0 and places.en_attente() == 0


def _vider() -> None:
    for f in (places.plafond, places.reserve, places.attente_max_s):
        f.cache_clear()


def _regler(monkeypatch, plafond: int, reserve: int = 1, attente: float = 5.0) -> None:
    monkeypatch.setenv(places.ENV_MAX, str(plafond))
    monkeypatch.setenv(places.ENV_RESERVE, str(reserve))
    monkeypatch.setenv(places.ENV_ATTENTE, str(attente))
    _vider()


def _mesures(caplog) -> list[tuple]:
    out = []
    for r in caplog.records:
        if r.name == places.logger.name and r.getMessage().startswith("sandbox_place_wait"):
            m = _LIGNE.match(r.getMessage())
            assert m, r.getMessage()
            out.append((int(m[1]), m[2], m[3], m[4], m[5]))
            # Ni la personne, ni rien qui la nomme : une org et des nombres.
            assert _SUB not in r.getMessage() and "@" not in r.getMessage()
    return out


def _liberer_apres(evenement: threading.Event, secondes: float) -> threading.Thread:
    def _f():
        time.sleep(secondes)
        evenement.set()
    t = threading.Thread(target=_f)
    t.start()
    return t


def _tenir(sub, org_id, fin: threading.Event, prise: threading.Event):
    with places.place(sub, 60, org_id=org_id):
        prise.set()
        fin.wait(5)


def test_une_place_servie_tout_de_suite_n_ecrit_rien(monkeypatch, caplog):
    _regler(monkeypatch, plafond=2)
    caplog.set_level(logging.INFO, logger=places.logger.name)
    with places.place(_SUB, 60, org_id=9001):
        pass
    assert _mesures(caplog) == []


def test_sous_le_seuil_rien_au_dessus_une_ligne(caplog):
    caplog.set_level(logging.INFO, logger=places.logger.name)
    ms = places.mesurer_attente(time.monotonic(), lieu="local", portee="server",
                                issue="got", org_id=1)
    assert ms <= places.SEUIL_ATTENTE_MS and _mesures(caplog) == []
    ms = places.mesurer_attente(time.monotonic() - 0.25, lieu="local", portee=None,
                                issue="got", org_id=None)
    assert ms >= 250
    [(attendu, ou, portee, issue, org)] = _mesures(caplog)
    assert (ou, portee, issue, org) == ("local", "unknown", "got", "none")


def test_une_place_obtenue_apres_attente_par_sa_part(monkeypatch, caplog):
    """La personne tient déjà sa part (plafond 2, réserve 1) : sa seconde demande attend
    — plafond `person` — puis l'obtient."""
    _regler(monkeypatch, plafond=2)
    caplog.set_level(logging.INFO, logger=places.logger.name)
    fin, prise = threading.Event(), threading.Event()
    tient = threading.Thread(target=_tenir, args=(_SUB, 9001, fin, prise))
    tient.start()
    assert prise.wait(5)
    t = _liberer_apres(fin, 0.2)
    with places.place(_SUB, 60, org_id=9001):
        pass
    t.join(), tient.join()
    [(attendu, ou, portee, issue, org)] = _mesures(caplog)
    assert attendu >= 150 and (ou, portee, issue, org) == ("local", "person", "got", "9001")


def test_un_refus_apres_attente_dit_le_plafond_du_serveur(monkeypatch, caplog):
    """Deux autres personnes tiennent les deux places : l'attente expire, `busy`,
    plafond `server`."""
    _regler(monkeypatch, plafond=2, attente=0.2)
    caplog.set_level(logging.INFO, logger=places.logger.name)
    fin = threading.Event()
    prises = [threading.Event(), threading.Event()]
    tiennent = [threading.Thread(target=_tenir, args=(f"autre-{i}", 7, fin, prises[i]))
                for i in range(2)]
    for t in tiennent:
        t.start()
    assert all(p.wait(5) for p in prises)
    with pytest.raises(places.BacASableOccupe) as e:
        with places.place(_SUB, 60, org_id=9001):
            pass
    fin.set()
    for t in tiennent:
        t.join()
    assert e.value.portee == "server"
    [(attendu, ou, portee, issue, org)] = _mesures(caplog)
    assert attendu >= 150 and (ou, portee, issue, org) == ("local", "server", "busy", "9001")


def test_la_boucle_mesure_aussi_et_l_annulation_se_dit(monkeypatch, caplog):
    _regler(monkeypatch, plafond=2)
    caplog.set_level(logging.INFO, logger=places.logger.name)

    async def scenario():
        fin = asyncio.Event()

        async def tenir():
            async with places.place_async(_SUB, 60, org_id=9001):
                await fin.wait()

        tache = asyncio.ensure_future(tenir())
        await asyncio.sleep(0.02)

        async def liberer():
            await asyncio.sleep(0.2)
            fin.set()

        asyncio.ensure_future(liberer())
        async with places.place_async(_SUB, 60, org_id=9001):
            pass
        await tache
        # Une seconde attente, annulée (client parti).
        fin.clear()
        tache = asyncio.ensure_future(tenir())
        await asyncio.sleep(0.02)

        async def attendre():
            async with places.place_async(_SUB, 60, org_id=9001):
                pass

        attente = asyncio.ensure_future(attendre())
        await asyncio.sleep(0.15)
        attente.cancel()
        with pytest.raises(asyncio.CancelledError):
            await attente
        fin.set()
        await tache

    asyncio.run(scenario())
    mesures = _mesures(caplog)
    assert [(m[1], m[2], m[3], m[4]) for m in mesures] == [
        ("local", "person", "got", "9001"), ("local", "person", "cancelled", "9001")]
    assert all(m[0] > places.SEUIL_ATTENTE_MS for m in mesures)


# ── la ferme, aller simple : l'attente CHEZ elle, mesurée par `executor` ──────
# (`distant.py` fait partie de l'empreinte du bac à sable : la mesure vit chez ses
# appelants, `executor` et `pont` — le pont est éprouvé contre un vrai agent dans
# `test_ferme_recettes.py`.)

def _aller(monkeypatch, jouer):
    from oto_mcp.functions import executor
    monkeypatch.setattr(distant, "jouer_aller", jouer)
    monkeypatch.setattr(executor, "empreinte", lambda: "e" * 32)
    return executor._executer_sur_la_ferme(sources={"f.py": "x"}, entrypoint="f:run",
                                           requirements=[], mode="run", sub=_SUB,
                                           entree={}, org_id=9001)


def test_l_aller_simple_mesure_l_attente_chez_la_ferme(monkeypatch, caplog):
    _regler(monkeypatch, plafond=2)
    caplog.set_level(logging.INFO, logger=places.logger.name)

    def jouer(*, tache, **kw):
        time.sleep(0.2)          # la ferme fait attendre sa place
        tache("/p", [])
        raise TimeoutError       # la suite n'importe pas ici

    with pytest.raises(Exception):
        _aller(monkeypatch, jouer)
    [(attendu, ou, portee, issue, org)] = _mesures(caplog)
    assert attendu >= 150 and (ou, portee, issue, org) == ("farm", "server", "got", "9001")


def test_l_aller_simple_ferme_pleine_mesure_un_refus(monkeypatch, caplog):
    _regler(monkeypatch, plafond=2)
    caplog.set_level(logging.INFO, logger=places.logger.name)

    def jouer(**kw):
        time.sleep(0.2)
        raise places.BacASableOccupe("sandbox_busy: the recipe farm is full", 3)

    with pytest.raises(places.BacASableOccupe):
        _aller(monkeypatch, jouer)
    [(attendu, ou, portee, issue, org)] = _mesures(caplog)
    assert (ou, portee, issue, org) == ("farm", "server", "busy", "9001")


def test_l_aller_simple_servi_tout_de_suite_n_ecrit_rien(monkeypatch, caplog):
    _regler(monkeypatch, plafond=2)
    caplog.set_level(logging.INFO, logger=places.logger.name)

    def jouer(*, tache, **kw):
        tache("/p", [])
        raise TimeoutError

    with pytest.raises(Exception):
        _aller(monkeypatch, jouer)
    assert _mesures(caplog) == []
