"""Un geste qui juge le standard de sécurité d'une app puis écrit, l'un après l'autre.

Le standard (`apps.exiger_le_standard`) se juge sur ce que le geste LAISSE : partager en
Utiliser lit le manifeste en ligne, écrire le manifeste lit les partages. Deux gestes
simultanés sur la même app se jugeraient chacun sur l'état d'avant l'autre. Ils se
SÉRIALISENT donc par app : `tenir(app_id)` le temps du jugement et de l'écriture.

**Deux étages** :
1. dans le processus, un verrou par app (`threading.Lock`), attendu au plus `ATTENTE_S`
   (3 s), sans connexion ;
2. entre processus, un verrou consultatif PostgreSQL de SESSION, pris par
   `pg_try_advisory_lock` sur la connexion PORTE-VERROUS du processus : UNE connexion
   dédiée, hors pool, en autocommit, qui tient les verrous de toutes les apps tenues
   par le processus. Ses appels passent sous un mutex. Elle ne prend aucune place du
   plafond hors pool (`db._conn._place_hors_pool`, laissé au DDL à chaud). Un verrou
   tenu par un autre processus : l'essai reprend toutes les `_PAUSE_S` jusqu'à
   l'échéance.

**Connexion perdue.** Ses verrous meurent avec elle. Le prochain appel la rouvre et
REPREND chaque verrou que le processus croit tenir ; un verrou qu'un autre processus a
pris entre-temps est marqué perdu. `confirmer()`, appelé au jugement du standard
(`apps.exiger_le_standard`, juste avant l'écriture), sonde la connexion : un verrou
perdu du geste en cours rend 409 `conflict`, avant que rien ne soit écrit. Relâcher un
verrou perdu ne fait rien de plus que le journaliser.

Toute échéance dépassée — verrou local, connexion (`connect_timeout`), verrou tenu
ailleurs — rend 409 `conflict` sans rien écrire, journalisé « verrou refusé » avec sa
raison : pour le client, « rejoue dans un instant » (pas un 503, qu'un proxy ou une
sonde lirait comme une panne du service). Réentrant dans un même contexte. Pris APRÈS
le contrôle d'accès du geste. Ce qui n'a pas à attendre l'écriture des autres (un
courriel) passe par `apres` : exécuté une fois le verrou rendu.

Pris seulement quand l'instance EXIGE le standard (`apps.standard_exige`) : éteint, rien
ne se refuse, il n'y a pas de course à fermer — et aucune connexion de plus. La clé
PostgreSQL (`_FAMILLE`, numéro d'app) sert aussi au verrou de TRANSACTION
d'`apps-lecteurs-actifs --appliquer`, qui entre en conflit avec celui-ci.
"""
from __future__ import annotations

import logging
import os
import threading
import time
from contextlib import ExitStack, contextmanager
from contextvars import ContextVar
from typing import Callable, Iterator, Optional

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
_APRES: ContextVar[Optional[list]] = ContextVar("apps_verrou_apres", default=None)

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
                           connect_timeout=max(1, int(ATTENTE_S)),
                           keepalives=1, keepalives_idle=30, keepalives_interval=10,
                           keepalives_count=3)


def _refus(cle: int, pourquoi: str) -> AuthzDenied:
    log.warning("app %s : verrou refusé (%s)", cle, pourquoi)
    return AuthzDenied(409, "conflict", _OCCUPEE)


class _PorteVerrous:
    """La connexion du processus qui tient les verrous de session des apps. Tout passe
    sous `garde` : une connexion psycopg n'exécute qu'une requête à la fois, et l'état
    (`tenus`, `perdus`) suit la connexion."""

    def __init__(self) -> None:
        self.garde = threading.Lock()
        self.conn: Optional[psycopg.Connection] = None
        self.tenus: set[int] = set()
        self.perdus: set[int] = set()
        self.pid = os.getpid()

    def _vivante(self) -> psycopg.Connection:
        """La connexion, rouverte si elle est tombée, chaque verrou tenu REPRIS dessus
        (ceux qu'un autre processus a pris entre-temps passent à `perdus`). Après un
        `fork`, l'enfant n'hérite ni de la connexion ni des verrous du parent."""
        if self.pid != os.getpid():
            self.conn, self.tenus, self.perdus, self.pid = None, set(), set(), os.getpid()
        if self.conn is not None and not self.conn.closed and not self.conn.broken:
            return self.conn
        if self.conn is not None:
            try:
                self.conn.close()
            except psycopg.Error:
                pass
            self.conn = None
            log.warning("verrous d'app : connexion porte-verrous perdue, %d verrou(s) à "
                        "reprendre", len(self.tenus))
        conn = _connexion()
        for cle in sorted(self.tenus):
            if not conn.execute("SELECT pg_try_advisory_lock(%s, %s) AS tenu",
                                (_FAMILLE, cle)).fetchone()["tenu"]:
                self.tenus.discard(cle)
                self.perdus.add(cle)
                log.error("app %s : verrou perdu avec la connexion, repris par un autre "
                          "processus", cle)
        self.conn = conn
        return conn

    def _executer(self, sql: str, params: tuple):
        """Une requête sur la connexion vivante ; tombée en route, rouverte UNE fois."""
        try:
            return self._vivante().execute(sql, params).fetchone()
        except psycopg.OperationalError:
            if self.conn is not None and not self.conn.broken and not self.conn.closed:
                raise
            return self._vivante().execute(sql, params).fetchone()

    def essayer(self, cle: int) -> bool:
        with self.garde:
            if self._executer("SELECT pg_try_advisory_lock(%s, %s) AS tenu",
                              (_FAMILLE, cle))["tenu"]:
                self.tenus.add(cle)
                self.perdus.discard(cle)
                return True
            return False

    def rendre(self, cle: int) -> None:
        with self.garde:
            if cle in self.perdus:
                self.perdus.discard(cle)
                log.error("app %s : verrou rendu après avoir été perdu", cle)
                return
            self.tenus.discard(cle)
            try:
                if self.conn is not None and not self.conn.closed:
                    self.conn.execute("SELECT pg_advisory_unlock(%s, %s)", (_FAMILLE, cle))
            except psycopg.Error as e:
                # Connexion tombée : le verrou est mort avec elle, rien à rendre.
                log.warning("app %s : verrou non relâché explicitement (%s)", cle,
                            type(e).__name__)

    def confirmer(self, cles: frozenset) -> set[int]:
        """Sonde la connexion (reprise au besoin) : les clés de `cles` perdues."""
        with self.garde:
            self._executer("SELECT 1 AS un", ())
            return {c for c in cles if c in self.perdus}


_PORTE = _PorteVerrous()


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


def _prendre(cle: int, echeance: float) -> None:
    """Le verrou PostgreSQL de `cle` sur la connexion porte-verrous, réessayé jusqu'à
    l'échéance ; sinon 409."""
    while True:
        try:
            if _PORTE.essayer(cle):
                return
        except psycopg.OperationalError as e:
            raise _refus(cle, f"connexion porte-verrous impossible ({type(e).__name__})") \
                from None
        if time.monotonic() + _PAUSE_S >= echeance:
            raise _refus(cle, f"tenu par un autre processus au-delà de {ATTENTE_S:g} s")
        time.sleep(_PAUSE_S)


def confirmer() -> None:
    """Les verrous du geste en cours sont-ils toujours tenus ? Sinon 409 `conflict`,
    avant toute écriture (appelé au jugement du standard)."""
    cles = _TENUES.get()
    if not cles:
        return
    try:
        perdus = _PORTE.confirmer(cles)
    except psycopg.OperationalError as e:
        raise _refus(min(cles), f"connexion porte-verrous impossible ({type(e).__name__})") \
            from None
    if perdus:
        raise _refus(min(perdus), "verrou perdu avec la connexion porte-verrous")


def apres(fn: Callable[[], object]) -> None:
    """`fn` une fois le verrou rendu (un courriel, un avis) ; tout de suite hors verrou."""
    file = _APRES.get()
    if file is None:
        fn()
    else:
        file.append(fn)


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
    file: list = []
    externe = _APRES.get() is None
    try:
        with ExitStack() as pile:
            pile.enter_context(_local(cle, echeance))
            _prendre(cle, echeance)
            pile.callback(_PORTE.rendre, cle)          # rendu quoi qu'il arrive
            jeton = _TENUES.set(_TENUES.get() | {cle})
            pile.callback(_TENUES.reset, jeton)
            if externe:
                jeton_apres = _APRES.set(file)
                pile.callback(_APRES.reset, jeton_apres)
            yield
    finally:
        # Hors de tout verrou : ce qui a été écrit est écrit, on prévient.
        for fn in file:
            try:
                fn()
            except Exception as e:  # best-effort
                log.warning("app %s : action après le verrou en échec (%s)", cle,
                            type(e).__name__, exc_info=True)
