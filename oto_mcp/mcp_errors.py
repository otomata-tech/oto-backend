"""L'erreur de protocole MCP, sous un nom qui ne bouge pas.

Le SDK amont a renommé sa classe d'erreur `McpError` → `MCPError`. Deux noms, aucun
recouvrement : la version d'avant n'expose que l'ancien, celle d'après que le nouveau.
213 fichiers l'importaient en direct — donc le renommage a cassé le CI d'un coup, sur
toutes les branches à la fois, pendant que les environnements de développement plus
anciens restaient verts. La divergence était invisible là où on travaille et totale là
où on vérifie.

**Ce module est le seul endroit du dépôt qui nomme la classe amont.** Le reste importe
`McpError` d'ici et ne sait pas — ne doit pas savoir — comment elle s'appelle en face.

Pourquoi pas simplement épingler la version : `mcp` n'est même pas une dépendance
déclarée, elle arrive derrière `fastmcp`. La contraindre nous rendrait responsables de
sa compatibilité avec un paquet qu'on ne choisit pas, et repousserait le problème au
prochain renommage. Ici, les deux noms marchent, et le troisième se traitera en une
ligne — à un seul endroit.

⚠️ **L'ordre d'essai n'est pas neutre** : le nom RÉCENT d'abord. Une version qui
porterait les deux (alias de transition) doit nous voir prendre celui qui reste, pas
celui qui part.
"""
from __future__ import annotations

from typing import Any

from mcp.types import ErrorData

try:                                  # SDK récent
    from mcp.shared.exceptions import MCPError as _ErreurAmont
except ImportError:                   # SDK d'avant le renommage
    from mcp.shared.exceptions import McpError    # noqa: F401
    _ErreurAmont = McpError

# L'erreur qui DOIT partir en erreur JSON-RPC (-32042 : le client ouvre l'URL demandée).
from mcp.shared.exceptions import UrlElicitationRequiredError  # noqa: E402


class McpError(_ErreurAmont):
    """L'erreur MCP d'ici, construite comme avant : `McpError(ErrorData(...))`.

    mcp 2.x a changé le constructeur (`MCPError(code, message, data)`), et le dépôt
    construit ses erreurs ~400 fois sous l'ancienne forme. Les deux formes passent ici,
    et l'objet EST une erreur du SDK (`.error`, `.code`, `.message`, `.data`), que le
    transport sérialise comme la sienne.

    ⚠️ `except McpError` n'attrape que NOS erreurs : une erreur levée par le SDK ou par
    FastMCP est une `ErreurAmont`, la base. Qui doit attraper les deux écrit
    `except ErreurAmont`.
    """

    def __init__(self, error: ErrorData | int, message: str | None = None,
                 data: Any = None):
        if isinstance(error, ErrorData):
            code, message, data = error.code, error.message, error.data
        else:
            code = error
        try:
            super().__init__(code, message, data)
        except TypeError:             # SDK d'avant : un seul argument, l'`ErrorData`
            donnees = (ErrorData(code=code, message=message, data=data)
                       if data is not None else ErrorData(code=code, message=message))
            super().__init__(donnees)


ErreurAmont = _ErreurAmont

__all__ = ["McpError", "ErreurAmont", "UrlElicitationRequiredError"]
