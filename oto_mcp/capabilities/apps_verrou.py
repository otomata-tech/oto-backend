"""Un geste qui juge le standard de sécurité d'une app puis écrit, l'un après l'autre.

Le standard (`apps.exiger_le_standard`) se juge sur ce que le geste LAISSE : partager en
Utiliser lit le manifeste en ligne, écrire le manifeste lit les partages. Deux gestes
simultanés sur la même app se jugeraient chacun sur l'état d'avant l'autre. Ils se
SÉRIALISENT donc par app : `tenir(app_id)` le temps du jugement et de l'écriture.

**Deux étages** :
1. dans le processus, un verrou par app (`threading.Lock`), attendu au plus `ATTENTE_S`
   (3 s). L'attente ne coûte ni place ni connexion ;
2. entre processus, un verrou consultatif PostgreSQL de SESSION, pris par
   `pg_try_advisory_lock` sur une connexion dédiée hors pool, en autocommit (comme
   `db/verrou_de_boucle.py`) : le jugement et l'écriture passent par plusieurs
   connexions (`ownership.grant`, `db.apps.update`…), qu'un verrou de transaction ne
   couvrirait pas. Pris sans attendre ; s'il est tenu ailleurs, la connexion se ferme,
   rend sa place, et l'essai reprend jusqu'à l'échéance.

Seule la requête qui TIENT le verrou occupe une place : celle du plafond des connexions
hors pool du processus (`db._conn._place_hors_pool`, partagé avec le DDL à chaud).
Toute échéance dépassée — attente du verrou local, place, connexion
(`connect_timeout`), verrou tenu par un autre processus — rend 409 `conflict` sans rien
écrire : pour le client, « rejoue dans un instant » (pas un 503, qu'un proxy ou une
sonde lirait comme une panne du service). Réentrant dans un même contexte. Pris APRÈS
le contrôle d'accès du geste.

Pris seulement quand l'instance EXIGE le standard (`apps.standard_exige`) : éteint, rien
ne se refuse, il n'y a pas de course à fermer — et pas de connexion de plus par geste.
La clé PostgreSQL (`_FAMILLE`, numéro d'app) sert aussi au verrou de TRANSACTION
d'`apps-lecteurs-actifs --appliquer`, qui entre en conflit avec celui-ci.
"""
from __future__ import annotations

import logging
import threading
import time
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Iterator

import psycopg

from ._types import AuthzDenied

log = logging.getLogger(__name__)

# Famille de verrous propre aux apps (premier entier de la clé), à côté de celles des
# boucles (0x0704_0B0C) et des campagnes (0x0704_0C41).
_FAMILLE = 0x0704_0A99   # « oto app »
ATTENTE_S = 3.0
# Entre deux essais du verrou PostgreSQL tenu par un autre processus.
_PAUSE_S = 0.1
_OCCUPEE = ("Another change to this app's manifest or sharing is in progress: nothing "
            "was written, retry in a moment.")

_TENUES: ContextVar[frozenset] = ContextVar("apps_verrou_tenues", default=frozenset())

# Les verrous du processus, par app, avec le nombre de requêtes qui les attendent ou les
# tiennent : un verrou sans personne sort du dictionnaire.
_LOCAUX: dict[int, list] = {}
_LOCAUX_GARDE = threading.Lock()


def _connexion() -> psycopg.Connection:
    from ..db import _hors_boucle
    from ..db._conn import _connect_options, _database_url, _str_dict_row
    _hors_boucle.verifier()
    return psycopg.connect(_database_url(), options=_connect_options(borne_par_defaut=False),
                           row_factory=_str_dict_row, autocommit=True,
                           connect_timeout=max(1, int(ATTENTE_S)))


def _refus(cle: int, pourquoi: str) -> AuthzDenied:
    log.warning("app %s : verrou refusé (%s)", cle, pourquoi)
    return AuthzDenied(409, "conflict", _OCCUPEE)


@contextmanager
def _local(cle: int, echeance: float) -> Iterator[None]:
    with _LOCAUX_GARDE:
        entree = _LOCAUX.setdefault(cle, [threading.Lock(), 0])
        entree[1] += 1
    try:
        if not entree[0].acquire(timeout=max(0.0, echeance - time.monotonic())):
            raise _refus(cle, f"attente de {ATTENTE_S:g} s dans le processus dépassée")
        try:
            yield
        finally:
            entree[0].release()
    finally:
        with _LOCAUX_GARDE:
            entree[1] -= 1
            if entree[1] == 0 and _LOCAUX.get(cle) is entree:
                del _LOCAUX[cle]


def _prendre(cle: int):
    """Une place hors pool, une connexion, le verrou PostgreSQL pris sans attendre :
    `(place, conn)` tenus, ou `None` s'il est tenu par un autre processus (place et
    connexion rendues)."""
    from ..db import _conn
    place = _conn._place_hors_pool(attendre=False, sans_attente=True)
    try:
        place.__enter__()
    except _conn.HorsPoolSature:
        raise _refus(cle, f"{_conn._places()._initial_value} places hors pool du processus "
                          "occupées") from None
    try:
        conn = _connexion()
    except psycopg.OperationalError as e:
        place.__exit__(None, None, None)
        raise _refus(cle, f"connexion impossible ({type(e).__name__})") from None
    try:
        tenu = conn.execute("SELECT pg_try_advisory_lock(%s, %s) AS tenu",
                            (_FAMILLE, cle)).fetchone()["tenu"]
    except BaseException:
        conn.close()
        place.__exit__(None, None, None)
        raise
    if tenu:
        return place, conn
    conn.close()
    place.__exit__(None, None, None)
    return None


def _rendre(cle: int, place, conn) -> None:
    try:
        conn.execute("SELECT pg_advisory_unlock(%s, %s)", (_FAMILLE, cle))
    except psycopg.Error as e:
        log.warning("app %s : verrou non relâché explicitement (%s) — la fermeture de la "
                    "connexion le rend", cle, type(e).__name__)
    finally:
        conn.close()
        place.__exit__(None, None, None)


@contextmanager
def tenir(app_id) -> Iterator[None]:
    """Tient l'app `app_id` le temps du bloc (jugement du standard puis écriture)."""
    from . import apps
    if app_id is None or not apps.standard_exige():
        yield
        return
    cle = int(app_id)
    if cle in _TENUES.get():
        yield
        return
    echeance = time.monotonic() + ATTENTE_S
    with _local(cle, echeance):
        while True:
            tenue = _prendre(cle)
            if tenue is not None:
                break
            if time.monotonic() + _PAUSE_S >= echeance:
                raise _refus(cle, "tenu par un autre processus au-delà de "
                                  f"{ATTENTE_S:g} s")
            time.sleep(_PAUSE_S)
        place, conn = tenue
        jeton = _TENUES.set(_TENUES.get() | {cle})
        try:
            yield
        finally:
            _TENUES.reset(jeton)
            _rendre(cle, place, conn)
