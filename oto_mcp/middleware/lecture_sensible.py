"""La garde des lectures SENSIBLES sur l'appel MCP direct (`lectures_sensibles/garde.py`).

Inerte pour un outil non marqué (un dictionnaire lu, rien d'autre). Pour un outil
marqué : la garde AVANT l'appel (direct, membre de l'org de l'appel, patient
désigné), l'appel sous `en_cours` (Sentry n'emporte rien), puis le journal écrit et
validé AVANT de rendre — sous le `call_uid` de la ligne `tool_calls` de l'appel (le geste
posé par `ToolCallLogger`, plus externe).

Sa place (`server._build_mcp`) : SOUS `ToolCallLogger` (qui écrit l'appel refusé avec
son code, jamais ses arguments masqués ni son résultat) et `CompatMiddleware` (la garde
lit les arguments que l'outil recevra), AU-DESSUS du délai d'outil et de Sentry (un appel
coupé n'écrit rien ; Sentry capture sous `en_cours`). Le contexte de l'appel (org, axes)
est posé plus haut, par `CallContextMiddleware`.
"""
from __future__ import annotations

from fastmcp.server.middleware import Middleware

from .. import geste
from ..lectures_sensibles import garde, marque


class LectureSensibleMiddleware(Middleware):

    async def on_call_tool(self, context, call_next):
        name = getattr(context.message, "name", "") or ""
        if not marque.est_marque(name):
            return await call_next(context)
        args = getattr(context.message, "arguments", None) or {}
        try:
            appel = await garde.avant(name, args, direct=True)
        except garde.RefusLectureSensible as e:
            raise garde.vers_mcp(e) from None
        with garde.en_cours(name):
            result = await call_next(context)
        g = geste.courant()
        try:
            await garde.apres(appel, result,
                              g.geste_id if g is not None else geste.nouvel_identifiant())
        except garde.RefusLectureSensible as e:
            raise garde.vers_mcp(e) from None
        return result
