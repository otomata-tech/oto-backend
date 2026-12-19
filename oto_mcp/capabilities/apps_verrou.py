"""Un geste qui juge le standard de sécurité d'une app puis écrit, l'un après l'autre.

Le standard (`apps.exiger_le_standard`) se juge sur ce que le geste LAISSE : partager en
Utiliser lit le manifeste en ligne, écrire le manifeste lit les partages. Deux gestes
simultanés sur la même app — un partage Utiliser et une mise à jour hors standard —
se jugeraient chacun sur l'état d'avant l'autre, et passeraient tous deux. Ils se
SÉRIALISENT donc par app : `tenir(app_id)` le temps du jugement et de l'écriture.

**Verrou consultatif PostgreSQL de SESSION, sur une connexion dédiée, hors pool, en
autocommit** (comme `db/verrou_de_boucle.py`) : le jugement et l'écriture passent par
plusieurs connexions (`ownership.grant`, `db.apps.update`…), qu'un verrou de
transaction ne couvrirait pas. Bloquant, borné par `lock_timeout` (`ATTENTE`, 3 s) :
au-delà, 409 `conflict`, le geste n'a rien écrit et se rejoue. Réentrant dans un même
contexte (un geste qui en appelle un autre sur la même app ne s'attend pas lui-même).
Pris APRÈS le contrôle d'accès du geste : qui n'atteint pas l'app ne tient rien.

**Connexions plafonnées par processus** (`PLACES`, sémaphore non bloquant) : la base
borne ses connexions, et chaque prise en ouvre une hors pool. Au-delà, 409 `conflict`
aussi, sans attendre ni ouvrir de connexion : pour le client, c'est le même « rien
d'écrit, rejoue » qu'une app occupée (pas un 503, qu'un proxy ou une sonde lirait comme
une panne du service, et qui inviterait à rejouer sans délai).

Pris seulement quand l'instance EXIGE le standard (`apps.standard_exige`) : éteint, rien
ne se refuse, il n'y a pas de course à fermer — et pas de connexion de plus par geste.
Coût, allumé : une connexion PostgreSQL le temps du geste.
"""
from __future__ import annotations

import logging
import threading
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Iterator

import psycopg

from ._types import AuthzDenied

log = logging.getLogger(__name__)

# Famille de verrous propre aux apps (premier entier de la clé), à côté de celles des
# boucles (0x0704_0B0C) et des campagnes (0x0704_0C41).
_FAMILLE = 0x0704_0A99   # « oto app »
ATTENTE = "3s"
# Les connexions de verrou qu'un processus tient à la fois, au plus.
PLACES = 4
_PLACES = threading.BoundedSemaphore(PLACES)
_OCCUPEE = ("Another change to this app's manifest or sharing is in progress: nothing "
            "was written, retry in a moment.")

_TENUES: ContextVar[frozenset] = ContextVar("apps_verrou_tenues", default=frozenset())


def _connexion() -> psycopg.Connection:
    from ..db import _hors_boucle
    from ..db._conn import _connect_options, _database_url, _str_dict_row
    _hors_boucle.verifier()
    return psycopg.connect(_database_url(), options=_connect_options(borne_par_defaut=False),
                           row_factory=_str_dict_row, autocommit=True)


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
    if not _PLACES.acquire(blocking=False):
        log.warning("app %s : verrou refusé, %s connexions de verrou déjà tenues par ce "
                    "processus", cle, PLACES)
        raise AuthzDenied(409, "conflict", _OCCUPEE)
    try:
        with _tenue(cle):
            yield
    finally:
        _PLACES.release()


@contextmanager
def _tenue(cle: int) -> Iterator[None]:
    conn = _connexion()
    try:
        conn.execute(f"SET lock_timeout = '{ATTENTE}'")
        try:
            conn.execute("SELECT pg_advisory_lock(%s, %s)", (_FAMILLE, cle))
        except psycopg.errors.LockNotAvailable:
            raise AuthzDenied(409, "conflict", _OCCUPEE) from None
        jeton = _TENUES.set(_TENUES.get() | {cle})
        try:
            yield
        finally:
            _TENUES.reset(jeton)
            try:
                conn.execute("SELECT pg_advisory_unlock(%s, %s)", (_FAMILLE, cle))
            except psycopg.Error as e:
                log.warning("app %s : verrou non relâché explicitement (%s) — la fermeture "
                            "de la connexion le rend", cle, type(e).__name__)
    finally:
        conn.close()
