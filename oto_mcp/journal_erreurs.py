"""Les traces d'erreur des journaux applicatifs : le TYPE et la pile, jamais le message.

Le message d'une exception peut recopier une donnée d'appel : le corps d'une réponse
amont, la ligne qu'une insertion SQL refuse, le texte d'une transcription. Les journaux
applicatifs, eux, quittent la machine. Toute trace d'exception s'écrit donc sans message :
le type qualifié, la pile, les exceptions enchaînées, rien d'autre.

La règle est tenue par le FORMATEUR des handlers, pas par logger : `poser()` la met sur
les handlers de la racine, où remontent les loggers de ce dépôt et des bibliothèques ;
`config_uvicorn()` la met sur le handler d'uvicorn, dont la configuration de journal
recrée ses handlers au démarrage ; fastmcp, qui pose ses propres handlers (Rich,
`propagate=False`), est ramené vers la racine. Les exceptions qui n'ont pas de logger —
celles d'un thread, du process, les non levables — passent par un logger, donc par la
même règle ; le journal d'asyncio, qui écrit le `repr` d'une tâche, garde sa première
ligne ; un avertissement s'écrit sans son texte. `configurer()` monte le tout pour chaque
process d'oto (serveur, maintenance, migrations, scripts).

Ce module ne couvre que la TRACE : le texte d'un message de journal qui recopierait une
exception (`logger.warning("… %s", e)`) relève de l'appelant.

`verifier_niveau` refuse aussi de démarrer sous le niveau INFO hors préproduction : à ce
niveau, des bibliothèques tierces journalisent le détail des requêtes sortantes.
"""
from __future__ import annotations

import copy
import logging
import os
import sys
import threading
import traceback
import warnings
from typing import Any, Optional

logger = logging.getLogger(__name__)

#: Ce qui remplace le message d'une exception dans une trace.
RETENU = "(message withheld)"

#: Les variables qui règlent un niveau de journal : celle du process, celle de fastmcp.
VARIABLES_DE_NIVEAU = ("LOG_LEVEL", "FASTMCP_LOG_LEVEL")

_CAUSE = "\nThe above exception was the direct cause of the following exception:\n\n"
_CONTEXTE = "\nDuring handling of the above exception, another exception occurred:\n\n"


def type_de(e: BaseException) -> str:
    """Le nom qualifié du type de `e` (`module.Classe`, sans le module des natifs)."""
    t = type(e)
    module = getattr(t, "__module__", "") or ""
    return t.__qualname__ if module in ("builtins", "") else f"{module}.{t.__qualname__}"


def trace_sans_message(e: BaseException) -> str:
    """La trace de `e` comme `traceback.format_exception`, chaque exception de la chaîne
    réduite à son type : la pile et l'enchaînement restent, aucun message."""
    morceaux: list[str] = []
    vus: set[int] = set()

    def ecrire(x: Optional[BaseException]) -> None:
        if x is None or id(x) in vus:
            return
        vus.add(id(x))
        if x.__cause__ is not None:
            ecrire(x.__cause__)
            morceaux.append(_CAUSE)
        elif x.__context__ is not None and not x.__suppress_context__:
            ecrire(x.__context__)
            morceaux.append(_CONTEXTE)
        if x.__traceback__ is not None:
            morceaux.append("Traceback (most recent call last):\n")
            morceaux.extend(traceback.format_tb(x.__traceback__))
        morceaux.append(f"{type_de(x)} {RETENU}\n")
        if isinstance(x, BaseExceptionGroup):
            for i, sous in enumerate(x.exceptions, 1):
                morceaux.append(f"\n+ sub-exception {i}:\n")
                ecrire(sous)

    ecrire(e)
    return "".join(morceaux).rstrip("\n")


class _SansMessage:
    """Mêlé à un `logging.Formatter` : la trace d'exception s'écrit sans message. Une
    trace déjà formatée par un autre handler (`record.exc_text`, message compris) n'est
    jamais reprise."""

    def formatException(self, ei) -> str:  # noqa: N802 — nom de `logging.Formatter`
        e = ei[1] if ei else None
        if e is None:
            return f"{getattr(ei[0], '__name__', 'Exception')} {RETENU}" if ei else ""
        try:
            return trace_sans_message(e)
        # noqa: SILENT — un journal ne casse pas l'appel ; la trace se réduit au type
        except Exception:  # noqa: BLE001
            return f"{type_de(e)} {RETENU}"

    def format(self, record: logging.LogRecord) -> str:
        record.exc_text = None
        return super().format(record)  # type: ignore[misc]


class Format(_SansMessage, logging.Formatter):
    """Le formateur des handlers de la racine."""


_FORMAT_UVICORN: Optional[type] = None


def format_uvicorn(**options: Any) -> logging.Formatter:
    """Fabrique du formateur `default` d'uvicorn (`config_uvicorn`) : le sien, sans
    message dans les traces."""
    global _FORMAT_UVICORN
    if _FORMAT_UVICORN is None:
        from uvicorn.logging import DefaultFormatter
        _FORMAT_UVICORN = type("FormatUvicorn", (_SansMessage, DefaultFormatter), {})
    return _FORMAT_UVICORN(**options)


def config_uvicorn() -> dict:
    """La configuration de journal d'uvicorn (`uvicorn.run(log_config=…)`) : la sienne, au
    formateur `default` près — celui de « Exception in ASGI application »."""
    from uvicorn.config import LOGGING_CONFIG
    conf = copy.deepcopy(LOGGING_CONFIG)
    conf["formatters"]["default"]["()"] = f"{__name__}.format_uvicorn"
    return conf


def _vers_racine(journal: logging.Logger) -> None:
    """Retire les handlers propres de `journal` et le fait remonter à la racine."""
    for h in list(journal.handlers):
        journal.removeHandler(h)
    journal.propagate = True


def _exception_de_thread(args: threading.ExceptHookArgs) -> None:
    if args.exc_type is SystemExit:
        return
    nom = args.thread.name if args.thread is not None else "?"
    logger.error("exception non rattrapée dans le thread %s", nom,
                 exc_info=(args.exc_type, args.exc_value, args.exc_traceback))


def _exception_du_process(exc_type, exc_value, exc_traceback) -> None:
    logger.critical("exception non rattrapée", exc_info=(exc_type, exc_value, exc_traceback))


def _exception_non_levable(u) -> None:
    """`sys.unraisablehook` : le type et la pile, jamais l'objet en cause (son `repr`)."""
    e = u.exc_value
    logger.error("exception non levable",
                 exc_info=(u.exc_type, e, u.exc_traceback) if e is not None else None)


#: Les libellés du gestionnaire d'exception d'asyncio dont le texte ne recopie rien :
#: un message qui commence par l'un d'eux est réduit à lui (`Exception in callback`
#: est suivi du `repr` du rappel et de ses arguments).
LIBELLES_ASYNCIO = (
    "Task exception was never retrieved", "Future exception was never retrieved",
    "Task was destroyed but it is pending!", "Exception in callback",
    "Unhandled error in exception handler", "unhandled exception during asyncio.run() shutdown",
    "Unhandled exception in client_connected_cb", "Error on reading from the event loop self pipe",
    "Accept failed on a socket", "socket.accept() out of system resource",
    "protocol.pause_writing() failed", "protocol.resume_writing() failed",
    "SSL handshake failed", "Unknown exception in SIGCHLD handler",
    "an error occurred during closing of",
)
#: Le libellé d'un message d'asyncio qui n'est pas dans la liste.
LIBELLE_ASYNCIO_INCONNU = "asyncio : exception de boucle"


class PremiereLigne(logging.Filter):
    """Le journal d'asyncio (gestionnaire d'exception par défaut, de TOUTE boucle) écrit
    un message de contexte puis le `repr` de la tâche et de ses arguments : seul un
    libellé fixe reste (`LIBELLES_ASYNCIO`, sinon `LIBELLE_ASYNCIO_INCONNU`) ; la trace,
    elle, passe par le formateur."""

    def filter(self, record: logging.LogRecord) -> bool:
        texte = str(record.msg)
        record.msg = next((l for l in LIBELLES_ASYNCIO if texte.startswith(l)),
                          LIBELLE_ASYNCIO_INCONNU)
        record.args = None
        return True


def _avertissement(message, category, filename, lineno, file=None, line=None) -> None:
    """`warnings.showwarning` : la catégorie et l'emplacement, jamais le texte (un
    avertissement de sérialisation y recopie la valeur)."""
    logging.getLogger("py.warnings").warning("%s at %s:%s", category.__name__, filename,
                                             lineno)


def poser() -> None:
    """Pose la règle : formateur des handlers de la racine, fastmcp ramené vers la
    racine, journal d'asyncio réduit à sa première ligne, exceptions de thread, de
    process et non levables, avertissements. Rappelable (`server.main` la rappelle une
    fois fastmcp importé)."""
    for h in logging.root.handlers:
        if not isinstance(h.formatter, _SansMessage):
            f = h.formatter or logging.Formatter()
            h.setFormatter(Format(f._fmt, f.datefmt))
    _vers_racine(logging.getLogger("fastmcp"))
    journal_asyncio = logging.getLogger("asyncio")
    if not any(isinstance(f, PremiereLigne) for f in journal_asyncio.filters):
        journal_asyncio.addFilter(PremiereLigne())
    threading.excepthook = _exception_de_thread
    sys.excepthook = _exception_du_process
    sys.unraisablehook = _exception_non_levable
    warnings.showwarning = _avertissement


#: Le format des journaux d'un process d'oto.
FORMAT = "%(asctime)s %(levelname)s %(name)s: %(message)s"


def configurer(format: str = FORMAT) -> None:
    """Le journal d'un process d'oto (serveur, maintenance, migrations, scripts) : refuse
    un niveau sous INFO hors préproduction, pose les handlers de la racine au niveau
    `LOG_LEVEL`, puis la règle (`poser`). À appeler AVANT tout import qui journalise."""
    verifier_niveau()
    logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"), format=format)
    poser()


class NiveauInterdit(RuntimeError):
    """Le process ne démarre pas sous le niveau INFO hors préproduction."""


def verifier_niveau() -> None:
    """Refuse de démarrer sous le niveau INFO (`LOG_LEVEL`, `FASTMCP_LOG_LEVEL`) hors
    préproduction : à ce niveau, des bibliothèques tierces journalisent le détail des
    requêtes sortantes. Sans `OTO_ENV`, le process est jugé comme la production ; un poste
    qui veut DEBUG déclare `OTO_ENV=preprod`. Un niveau inconnu est refusé."""
    from . import config
    if config.origine_du_process() == config.PREPROD:
        return
    for variable in VARIABLES_DE_NIVEAU:
        valeur = (os.environ.get(variable) or "").strip().upper()
        if not valeur:
            continue
        niveau = logging.getLevelName(valeur)
        if not isinstance(niveau, int) or niveau < logging.INFO:
            raise NiveauInterdit(
                f"{variable}={valeur} refusé hors préproduction : sous INFO, le détail des "
                "requêtes sortantes part au journal. INFO ou au-dessus, ou OTO_ENV=preprod.")
