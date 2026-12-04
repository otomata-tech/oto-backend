"""Journaux applicatifs : la trace d'une erreur levée pendant un appel garde le TYPE et la
pile, jamais le message (#2067, `oto_mcp/journal_erreurs.py`).

Ce que ce fichier verrouille :
- `trace_sans_message` : la pile et l'enchaînement restent, aucun message ;
- une fois `poser()` passé, tout logger qui remonte à la racine écrit sans message une
  erreur amont, SQL ou quelconque, même si un autre handler l'a déjà formatée ;
- fastmcp est ramené vers la racine ; de bout en bout, un outil en échec servi par
  fastmcp ne laisse son message ni au journal ni sur la sortie d'erreur ;
- une tâche asyncio orpheline et une exception de thread non plus ; uvicorn a la règle ;
- la dictée ne journalise pas le message d'une transcription en échec ;
- hors préproduction, aucun niveau sous INFO.

Toutes les valeurs sont factices.
"""
from __future__ import annotations

import asyncio
import io
import logging
import sys
import threading
import warnings

import pytest

from oto_mcp import journal_erreurs

SENTINELLE = "SENTINELLE-2067"


@pytest.fixture
def racine():
    """La racine telle que `server.main` la monte (`logging.basicConfig`, un handler au
    format du process), puis `poser()` : ce qui s'écrit sur ce handler est lu."""
    flux = io.StringIO()
    handler = logging.StreamHandler(flux)
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    fastmcp, aio = logging.getLogger("fastmcp"), logging.getLogger("asyncio")
    avant = (list(logging.root.handlers), logging.root.level, list(fastmcp.handlers),
             fastmcp.propagate, threading.excepthook, sys.excepthook, sys.unraisablehook,
             warnings.showwarning, list(aio.filters))
    logging.root.addHandler(handler)
    logging.root.setLevel(logging.INFO)
    journal_erreurs.poser()
    yield flux
    logging.root.handlers[:] = avant[0]
    logging.root.setLevel(avant[1])
    fastmcp.handlers[:] = avant[2]
    fastmcp.propagate = avant[3]
    threading.excepthook, sys.excepthook, sys.unraisablehook = avant[4], avant[5], avant[6]
    warnings.showwarning = avant[7]
    aio.filters[:] = avant[8]


def _amont():
    from oto.tools.common.errors import UpstreamHTTPError
    return UpstreamHTTPError(400, {"detail": SENTINELLE})


def _sql():
    import psycopg
    return psycopg.errors.NotNullViolation(f"null value in column, row ({SENTINELLE})")


def _quelconque():
    return RuntimeError(SENTINELLE)


def test_the_trace_keeps_the_stack_and_the_chain_never_the_message():
    def profond():
        raise ValueError(SENTINELLE)

    try:
        try:
            profond()
        except ValueError as e:
            raise KeyError(SENTINELLE) from e
    except KeyError as e:
        trace = journal_erreurs.trace_sans_message(e)
    assert SENTINELLE not in trace
    assert "profond" in trace and "ValueError (message withheld)" in trace
    assert "KeyError (message withheld)" in trace and "direct cause" in trace


@pytest.mark.parametrize("nom", ["fastmcp.server.server", "fastmcp.tools.base",
                                 "mcp.server.streamable_http", "asyncio", "oto_mcp.calllog",
                                 "oto_mcp.connectors.flow", "un.logger.quelconque"])
@pytest.mark.parametrize("erreur", [_amont, _sql, _quelconque])
def test_every_logger_writes_the_type_never_the_message(racine, nom, erreur):
    try:
        raise erreur()
    except Exception:
        logging.getLogger(nom).exception("en échec")
    texte = racine.getvalue()
    # asyncio ne garde qu'un libellé fixe (`PremiereLigne`), jamais le texte reçu
    libelle = journal_erreurs.LIBELLE_ASYNCIO_INCONNU if nom == "asyncio" else "en échec"
    assert libelle in texte and "(message withheld)" in texte
    assert SENTINELLE not in texte


def test_a_trace_already_formatted_elsewhere_is_not_reused(racine):
    """Un autre handler a déjà formaté la trace (message compris) : elle n'est pas reprise."""
    try:
        raise _quelconque()
    except Exception:
        enregistrement = logging.getLogger("x").makeRecord(
            "x", logging.ERROR, __file__, 1, "en échec", (), sys.exc_info())
    logging.Formatter().format(enregistrement)
    assert SENTINELLE in enregistrement.exc_text
    texte = logging.root.handlers[-1].format(enregistrement)
    assert SENTINELLE not in texte and "(message withheld)" in texte


def test_fastmcp_is_brought_back_to_the_root(racine):
    """fastmcp pose ses handlers Rich (`propagate=False`), qui refont la trace depuis
    l'exception : ils sont retirés, fastmcp remonte à la racine."""
    journal = logging.getLogger("fastmcp")
    assert journal.handlers == [] and journal.propagate is True


def test_a_failing_tool_served_by_fastmcp_leaves_no_message(racine, capfd):
    """De bout en bout, par les handlers réels : ni la racine ni la sortie d'erreur."""
    from fastmcp import Client, FastMCP

    m = FastMCP("t")

    @m.tool()
    def en_echec() -> dict:
        raise _amont()

    async def appel():
        async with Client(m) as c:
            return await c.call_tool("en_echec", {}, raise_on_error=False)

    asyncio.run(appel())
    texte = racine.getvalue()
    assert "Error calling tool" in texte and "UpstreamHTTPError (message withheld)" in texte
    assert SENTINELLE not in texte + capfd.readouterr().err


def test_an_orphan_asyncio_task_leaves_no_message(racine):
    """Le gestionnaire PAR DÉFAUT de la boucle (celui de toute boucle, threads compris)
    écrit le `repr` de la tâche : seule la première ligne reste."""
    async def orpheline(secret):
        raise _quelconque()

    async def boucle():
        t = asyncio.get_running_loop().create_task(orpheline(SENTINELLE))
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        asyncio.get_running_loop().call_exception_handler(
            {"message": "Task exception was never retrieved", "exception": t.exception(),
             "future": t})

    asyncio.run(boucle())
    texte = racine.getvalue()
    assert "Task exception was never retrieved" in texte and "(message withheld)" in texte
    assert SENTINELLE not in texte


@pytest.mark.parametrize("texte,attendu", [
    ("Exception in callback rappel(SENTINELLE)\nhandle: <Handle SENTINELLE>",
     "Exception in callback"),
    ("Future exception was never retrieved\nfuture: <Future SENTINELLE>",
     "Future exception was never retrieved"),
    ("Un message inconnu SENTINELLE", journal_erreurs.LIBELLE_ASYNCIO_INCONNU),
])
def test_the_asyncio_log_keeps_a_fixed_label_only(racine, texte, attendu):
    """Le premier libellé d'asyncio peut lui-même recopier un `repr` (`Exception in
    callback <rappel et ses arguments>`) : seul un libellé fixe reste."""
    logging.getLogger("asyncio").error(texte)
    ligne = racine.getvalue()
    assert ligne.rstrip().endswith(attendu) and SENTINELLE not in ligne


def test_an_exception_group_keeps_the_types_of_its_members():
    try:
        raise ExceptionGroup("groupe", [ValueError(SENTINELLE), KeyError(SENTINELLE)])
    except ExceptionGroup as e:
        trace = journal_erreurs.trace_sans_message(e)
    assert SENTINELLE not in trace
    assert "ValueError (message withheld)" in trace and "KeyError (message withheld)" in trace


def test_an_unraisable_exception_leaves_no_message(racine):
    class Fuit:
        def __del__(self):
            raise RuntimeError(SENTINELLE)

    Fuit()
    texte = racine.getvalue()
    assert "exception non levable" in texte and "(message withheld)" in texte
    assert SENTINELLE not in texte


def test_a_warning_is_written_without_its_text(racine, capfd):
    warnings.warn(f"valeur inattendue {SENTINELLE}", UserWarning, stacklevel=1)
    texte = racine.getvalue()
    assert "UserWarning at" in texte
    assert SENTINELLE not in texte + capfd.readouterr().err


def test_a_thread_exception_leaves_no_message(racine, capfd):
    def corps():
        raise _quelconque()

    t = threading.Thread(target=corps, name="t-2067")
    t.start()
    t.join()
    texte = racine.getvalue()
    assert "t-2067" in texte and "(message withheld)" in texte
    assert SENTINELLE not in texte + capfd.readouterr().err


def test_uvicorn_gets_the_same_rule():
    import logging.config
    conf = journal_erreurs.config_uvicorn()
    formateur = logging.config.DictConfigurator(conf).configure_formatter(
        conf["formatters"]["default"])
    try:
        raise _sql()
    except Exception:
        enregistrement = logging.getLogger("uvicorn.error").makeRecord(
            "uvicorn.error", logging.ERROR, __file__, 1, "Exception in ASGI application",
            (), sys.exc_info())
    texte = formateur.format(enregistrement)
    assert "NotNullViolation (message withheld)" in texte and SENTINELLE not in texte


def test_a_failed_transcription_is_not_logged_with_its_message(monkeypatch, caplog):
    from types import SimpleNamespace

    from oto_mcp.capabilities.copilot import dictee

    async def outil():
        return object()

    async def executer(*a, **k):
        return SimpleNamespace(ok=False, donnees={"error": f"cannot transcribe {SENTINELLE}"},
                               texte="")

    monkeypatch.setattr(dictee, "_outil", outil)
    monkeypatch.setattr(dictee, "_deposer", lambda sub, data, mime: {"ref": "r"})
    monkeypatch.setattr(dictee, "_supprimer", lambda sub, source: None)
    monkeypatch.setattr(dictee, "executer", executer)
    with caplog.at_level(logging.WARNING, logger=dictee.logger.name):
        out = asyncio.run(dictee.transcrire("sub-1", 7, b"x", "audio/webm", 1.0, None))
    assert out["ok"] is False and SENTINELLE in out["message"]   # rendu à la personne
    assert "non transcrite" in caplog.text and SENTINELLE not in caplog.text


@pytest.mark.parametrize("env,variable,niveau,refuse", [
    ("prod", "LOG_LEVEL", "DEBUG", True), ("prod", "LOG_LEVEL", "debug", True),
    ("prod", "LOG_LEVEL", "NOTSET", True), ("prod", "LOG_LEVEL", "BAVARD", True),
    ("prod", "FASTMCP_LOG_LEVEL", "DEBUG", True), (None, "LOG_LEVEL", "DEBUG", True),
    ("prod", "LOG_LEVEL", "INFO", False), ("prod", "LOG_LEVEL", "WARNING", False),
    ("prod", "LOG_LEVEL", None, False), ("preprod", "LOG_LEVEL", "DEBUG", False),
    ("preprod", "FASTMCP_LOG_LEVEL", "DEBUG", False),
])
def test_no_level_below_info_outside_preproduction(monkeypatch, env, variable, niveau, refuse):
    for nom in ("OTO_ENV", *journal_erreurs.VARIABLES_DE_NIVEAU):
        monkeypatch.delenv(nom, raising=False)
    if env is not None:
        monkeypatch.setenv("OTO_ENV", env)
    if niveau is not None:
        monkeypatch.setenv(variable, niveau)
    if refuse:
        with pytest.raises(journal_erreurs.NiveauInterdit):
            journal_erreurs.verifier_niveau()
    else:
        journal_erreurs.verifier_niveau()
