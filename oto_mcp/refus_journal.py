"""Un refus attendu d'outil tient sur UNE ligne de journal, pas dans un cadre de trace.

Mesuré le 14/09/2026 sur une heure du journal de production : 258 lignes « Error calling
tool », dont 230 pour `serper_scrape`, chacune suivie d'un cadre de trace complet — 398
cadres au total. Ce n'étaient pas des plantages : des refus levés exprès et nommés
(« Scrape impossible… cette page n'existe pas »), que fastmcp journalise par
`logger.exception` parce qu'une `McpError` n'est pas une de ses erreurs à lui. Le bruit
gonflait le compte d'erreurs du backend et noyait les vraies traces.

Le critère n'est pas réécrit ici : c'est celui qui écarte déjà ces refus de Sentry
(`error_taxonomy._is_user_input_error` — une `McpError` de code INVALID_PARAMS ou
INVALID_REQUEST dans la chaîne). Le refus reste JOURNALISÉ au niveau INFO, par son CODE :
son message, rédigé par l'outil, peut recopier une donnée d'appel et n'est pas écrit
(#2067, `journal_erreurs`) ; le client, lui, le reçoit. Toute autre exception garde sa
trace et son niveau.

Rien ne change pour le client : le filtre agit sur l'enregistrement de journal, jamais
sur l'exception, qui poursuit son chemin telle quelle.

⚠️ **Une vraie panne habillée en refus garde son nom au journal.** Environ 180 sites lèvent
une `McpError` INVALID_* dans un `except` : sans `from e`, Python y attache quand même
l'exception d'origine en `__context__`, et le critère la classe en refus. Elle échappe
déjà à Sentry ; sans trace, le journal brut était son dernier filet. La ligne nomme donc
le TYPE de la cause chaînée (`— cause : KeyError`), jamais son message : elle reste une
ligne, et une panne mal classée reste repérable.
"""
from __future__ import annotations

import logging
from typing import Optional

from mcp.types import INVALID_PARAMS, INVALID_REQUEST

from .error_taxonomy import _USER_INPUT_CODES, _chain, _is_user_input_error
from .journal_erreurs import type_de
from .mcp_errors import McpError

#: Le journal où fastmcp écrit « Error calling tool » (`server/server.py`).
JOURNAL_FASTMCP = "fastmcp.server.server"

#: Le nom d'un code de refus, tel qu'il s'écrit au journal.
_NOMS_DES_CODES = {INVALID_PARAMS: "INVALID_PARAMS", INVALID_REQUEST: "INVALID_REQUEST"}


def _refus_et_cause(exc: BaseException) -> tuple[Optional[McpError], Optional[BaseException]]:
    """Le refus de la chaîne, et l'exception qu'il enveloppe (`__cause__`, sinon
    `__context__`) s'il y en a une."""
    chaine = list(_chain(exc))
    for i, e in enumerate(chaine):
        if isinstance(e, McpError) and getattr(e.error, "code", None) in _USER_INPUT_CODES:
            return e, (chaine[i + 1] if i + 1 < len(chaine) else None)
    return None, None


class RefusSurUneLigne(logging.Filter):
    """Retire la trace d'un refus explicite et le rabaisse en INFO : son code, le type de
    sa cause, jamais un message."""

    def filter(self, record: logging.LogRecord) -> bool:
        exc = record.exc_info[1] if record.exc_info else None
        if exc is None or not _is_user_input_error(exc):
            return True
        refus, cause = _refus_et_cause(exc)
        code = getattr(getattr(refus, "error", None), "code", None)
        record.msg = f"{record.getMessage()} — refus : {_NOMS_DES_CODES.get(code, code)}"
        if cause is not None:
            record.msg += f" — cause : {type_de(cause)}"
        record.args = None
        record.exc_info = None
        record.exc_text = None
        record.levelno, record.levelname = logging.INFO, "INFO"
        return True


#: La ligne que fastmcp écrit sur des arguments d'outil invalides (`server/server.py`) :
#: le nom de l'outil, puis le détail de validation, qui recopie la valeur reçue.
ARGUMENTS_INVALIDES = "Invalid arguments for tool %r: %s"


def _emplacements(detail) -> str:
    """D'un détail de validation pydantic (`errors()`), l'emplacement et le type de
    chaque erreur ; jamais la valeur reçue ni le message."""
    if not isinstance(detail, (list, tuple)):
        return "détail retiré"
    return "; ".join(
        f"{'.'.join(str(p) for p in (e.get('loc') or ()))}: {e.get('type')}"
        for e in detail if isinstance(e, dict)) or "détail retiré"


class ArgumentsSansValeur(logging.Filter):
    """La ligne « arguments invalides » de fastmcp ne garde, pour chaque erreur de
    validation, que son emplacement et son type."""

    def filter(self, record: logging.LogRecord) -> bool:
        if record.msg != ARGUMENTS_INVALIDES or not isinstance(record.args, tuple) \
                or len(record.args) != 2:
            return True
        record.args = (record.args[0], _emplacements(record.args[1]))
        return True


def installer() -> None:
    """Pose les filtres sur le journal de fastmcp — une fois, même rappelé."""
    journal = logging.getLogger(JOURNAL_FASTMCP)
    for filtre in (RefusSurUneLigne, ArgumentsSansValeur):
        if not any(isinstance(f, filtre) for f in journal.filters):
            journal.addFilter(filtre())
