"""Lancer le processus qui lit UN fichier, tenir ses bornes, rendre sa réponse.

Le fils (`fils.py`) reçoit le fichier par un descripteur en mémoire (rien n'est écrit sur
disque), répond en JSON sur sa sortie, et disparaît. Son environnement est VIDE : il
n'hérite d'aucun secret du serveur. Il pose lui-même sa limite de mémoire avant d'ouvrir
le fichier ; la durée et la taille de la réponse sont tenues d'ici.

**Appel BLOQUANT** (il attend le fils) : hors de la boucle d'événements, comme tout le
code synchrone du serveur.

Trois échecs, trois suites :

- `LectureIllisible` : une borne est dépassée, ou le fichier fait tomber son lecteur. Le
  même fichier donnera le même résultat : DÉFINITIF ;
- `LecteurEnEchec` : l'imprévu (fils arrêté du dehors, erreur sans nom) : reprenable ;
- `places.LectureOccupee` : pas de place à temps, rien n'a été lu.

Aucun repli : le serveur ne lit jamais lui-même un fichier que le fils n'a pas rendu."""
from __future__ import annotations

import json
import logging
import os
import select
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from . import memoire, places

logger = logging.getLogger(__name__)

MEMOIRE_MAX = 512 * 1024 * 1024
DUREE_MAX_S = 20
ENTREE_MAX = 150 * 1024 * 1024
#: Le texte retenu (2 M de caractères) tient dedans quel que soit son alphabet.
SORTIE_MAX = 16 * 1024 * 1024

_FILS = Path(__file__).resolve().with_name("fils.py")
_BLOC = 64 * 1024
#: Un fils qui meurt ainsi est tombé SUR ce fichier ; un autre signal vient du dehors.
_CHUTES = frozenset({signal.SIGSEGV, signal.SIGABRT, signal.SIGBUS, signal.SIGILL,
                     signal.SIGFPE})


class LectureIllisible(RuntimeError):
    """Ce fichier ne se lit pas ici, et ne se lira pas davantage au prochain essai."""

    def __init__(self, raison: str) -> None:
        super().__init__(f"fichier illisible ici, {raison} : ouvre le fichier d'origine, "
                         "ou fais-en une version plus légère (découpée, réenregistrée)")


class LecteurEnEchec(RuntimeError):
    """Le fils n'a pas rendu de réponse, sans que le fichier soit en cause à coup sûr."""


def _trop_lent() -> LectureIllisible:
    return LectureIllisible(f"sa lecture dépasse {DUREE_MAX_S} s")


def lire(operation: str, data: bytes, *, compte: str, **arguments: Any) -> Any:
    """La réponse du fils pour `operation` (`fils.OPERATIONS`) sur ce fichier, lu pour
    `compte` (`places.py`, `memoire.py`)."""
    if len(data) > ENTREE_MAX:
        raise LectureIllisible(f"il pèse {len(data) // 1048576} Mo et la lecture s'arrête "
                               f"à {ENTREE_MAX // 1048576} Mo")
    demande = json.dumps({"operation": operation, "arguments": arguments}).encode()
    with memoire.fichier_present(compte, len(data)), places.place(compte):
        code, sortie = _jouer(demande, data)
    if code:
        raise _mort(code)
    reponse = json.loads(sortie.decode("utf-8", "surrogatepass"))
    if "memoire" in reponse:
        raise LectureIllisible("sa lecture demande trop de mémoire")
    if "erreur" in reponse:
        raise LecteurEnEchec(reponse["erreur"])
    return reponse["valeur"]


def _mort(code: int) -> RuntimeError:
    logger.warning("lecture de fichier : processus arrêté (code %s)", code)
    if -code == signal.SIGXCPU:
        return _trop_lent()
    if -code in _CHUTES:
        return LectureIllisible("il fait tomber son lecteur")
    return LecteurEnEchec(f"lecteur arrêté (code {code})")


def _jouer(demande: bytes, data: bytes) -> tuple[int, bytearray]:
    """Un fils, du lancement à l'arrêt : `(code de sortie, réponse)`. Il ne survit jamais
    à cet appel. La copie du fichier qu'il reçoit disparaît dès qu'il l'a lue : elle ne
    s'ajoute pas à la mémoire que sa lecture prend ensuite."""
    entree = os.memfd_create("lecture-de-fichier")
    try:
        with open(entree, "wb", buffering=0, closefd=False) as f:
            for morceau in (demande, data):
                reste = memoryview(morceau)
                while reste:
                    reste = reste[f.write(reste):]
        os.lseek(entree, 0, os.SEEK_SET)
        echeance = time.monotonic() + DUREE_MAX_S
        proc = subprocess.Popen(
            [sys.executable, "-I", str(_FILS), str(MEMOIRE_MAX), str(DUREE_MAX_S),
             str(len(demande))],
            stdin=entree, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env={},
            cwd="/")
    finally:
        os.close(entree)
    with proc:
        try:
            sortie = _lire_sortie(proc.stdout.fileno(), echeance)
            return proc.wait(timeout=max(echeance - time.monotonic(), 1)), sortie
        except subprocess.TimeoutExpired:
            raise _trop_lent() from None
        finally:
            proc.kill()


def _lire_sortie(fd: int, echeance: float) -> bytearray:
    """Ce que le fils écrit, jusqu'à sa fin : borné en taille et par l'échéance."""
    sortie = bytearray()
    guet = select.poll()
    guet.register(fd, select.POLLIN)
    while guet.poll(max(echeance - time.monotonic(), 0) * 1000):
        bloc = os.read(fd, _BLOC)
        if not bloc:
            return sortie
        sortie += bloc
        if len(sortie) > SORTIE_MAX:
            raise LectureIllisible("son contenu est trop volumineux")
    raise _trop_lent()
