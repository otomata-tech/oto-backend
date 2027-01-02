"""Journal des appels — middleware MCP inliné (ex-lib `otomata-calllog`) + gestes REST.

Une ligne par `call_tool` reçu : qui (sub du JWT), quel tool, arguments (bornés,
masqués, la coupe déclarée), durée, succès/erreur, taille et forme du résultat. L'écriture part en tâche de fond : zéro latence ajoutée, un
échec de journalisation n'échoue jamais le tool.

Le journal a **un seul domicile** : la table `tool_calls` (`db.insert_tool_call`),
et **un seul module** — ici. `log_rest_call` y ajoute les gestes faits depuis le
dashboard (`kind='rest'`), sous le MÊME vocabulaire de `tool` que la surface MCP
(`data_write`…), pour qu'une lecture de journal voie l'agent ET l'humain.

Historique : lib `otomata-calllog` (extraite d'un projet client 2026-06-12), inlinée ici le
2026-07-23 (otomata-calllog#1) — le backend était son dernier consommateur, et le
**contrat canonique** (schéma de ligne `tool_calls`, dashboards comparables entre
serveurs MCP) vit désormais dans le socle `otomata-mcp` (`logging.py`). Le schéma
local étend ce contrat en OTO-LOCAL : `kind`, `session_id`, `run_id`, `org_id`,
`client_id` (cf. `db/_schema.py`).
"""
from __future__ import annotations

import asyncio
import logging
import re
import time
import uuid
from typing import Any, Awaitable, Callable, Optional

from fastmcp.server.middleware import Middleware

from . import (appels_relayes, contenus_reduits, error_taxonomy, fin_d_appel, geste, journal_messages,
               journal_reglages, journal_secrets, limite_refus_top, session_org, valeurs_secretes)
from .db._hors_boucle import HorsBoucle
from .db.journal_calls import (ARGS_CANCELLED_KEY, ARGS_CLIENT_KEY, ARGS_REFUSED_KEY,
                               ARGS_TRUNCATED_KEY)



def apply_call_trace(row: dict, trace: Optional[dict], traced_args: tuple) -> dict:
    """Verse le relevé d'un appel dans sa ligne de journal — UNE seule copie de la
    règle, pour les deux écrivains d'une ligne `tool_calls` : le sink du middleware
    (`server._calllog_sink`) et le traçage de la cible d'`oto_call`
    (`tools/meta._trace_target_call`). `traced_args` est la liste fermée
    `server._TRACED_ARGS`, passée par l'appelant plutôt que recopiée ici.

    - les clés de `traced_args` rejoignent `args` (entités résolues : l'intention de
      l'agent reste à côté, l'id devient la clé de corrélation) ;
    - `quantity` (items TRAITÉS — métrage/facturation) : sa propre colonne, posée si
      c'est un entier `>= 0`. ⚠️ `>= 0`, pas `> 0` : un zéro TRACÉ (recherche vide)
      n'est pas un appel non tracé, que le consommateur lit comme 1 ;
    - `provider_credits` (crédits déduits par le FOURNISSEUR, dans son unité) : sa
      propre colonne, même règle d'entier `>= 0` — à côté de `quantity`, jamais versé
      dedans : les deux grandeurs ne se confondent pas ;
    - `key_mode` (SOUS QUELLE clé : `user|group|org|tenant|platform`, posé au seul
      résolveur) : sa propre colonne si c'est une chaîne non vide. NULL = aucune clé
      résolue → rien à facturer.

    Le reste du relevé (`resolved_connector`, `resolved_account`…) sert l'ÉCHO rendu à
    l'agent, pas le journal : il n'est pas écrit.

    Hors liste fermée : un appel arrivé sous un ANCIEN nom d'outil (`deprecations.TOOLS`)
    garde `tool` = le nom d'aujourd'hui, et porte `args.deprecated_name` = le nom
    demandé ; un appel dont une valeur dépréciée a été réécrite
    (`deprecations.valeur_canonique`) porte `args.deprecated_value` =
    `"<champ>=<valeur reçue>"`. C'est ce qui compte l'usage d'un alias : son retrait
    n'est ouvert que quand ce compte est nul."""
    traced = {k: v for k, v in (trace or {}).items() if k in traced_args}
    ancien = session_org.nom_deprecie_de_l_appel()
    if ancien:
        traced["deprecated_name"] = ancien
    valeur = (trace or {}).get(session_org.CLE_VALEUR_DEPRECIEE)
    if valeur:
        traced[session_org.CLE_VALEUR_DEPRECIEE] = valeur
    if traced:
        row["args"] = {**(row.get("args") or {}), **traced}
    if not trace:
        return row
    quantity = trace.get("quantity")
    if isinstance(quantity, int) and quantity >= 0:
        row["quantity"] = quantity
    credits = trace.get("provider_credits")
    if isinstance(credits, int) and credits >= 0:
        row["provider_credits"] = credits
    key_mode = trace.get("key_mode")
    if isinstance(key_mode, str) and key_mode:
        row["key_mode"] = key_mode
    return row

logger = logging.getLogger("oto_mcp.calllog")

def emetteur_declare() -> Optional[dict]:
    """Le logiciel client que la session MCP de l'appel en cours a DÉCLARÉ à son
    `initialize` (`clientInfo` : `{"name", "version"}`), ou `None` hors session MCP.

    Le serveur le reçoit à chaque handshake et la ligne `kind='protocol'` le garde ;
    aucun appel ne le portait (otomata-tech/oto#187). Lu ICI, sur la session servie —
    une lecture d'attribut, aucune base, aucun identifiant fourni par l'appel.

    ⚠️ **Déclaré, donc lisible, jamais opposable** : un client écrit ce qu'il veut dans
    `clientInfo`. Télémétrie par SURFACE (runner, CLI d'agent, client web, script),
    jamais une frontière d'autorisation — rien ne doit s'en servir pour refuser."""
    from fastmcp.server.dependencies import get_context
    try:
        # Un contexte sans session (appel interne, banc) n'a pas de client à nommer.
        session = getattr(get_context(), "session", None)
    except RuntimeError:
        # Hors requête MCP (REST, script), ou session pas encore établie.
        return None
    params = getattr(session, "client_params", None)
    info = getattr(params, "client_info", None)
    nom = getattr(info, "name", None)
    if not nom:
        return None
    return {"name": str(nom)[:MAX_FIELD_CHARS],
            "version": (str(info.version)[:MAX_FIELD_CHARS]
                        if getattr(info, "version", None) else None)}


def poser_emetteur(row: dict) -> dict:
    """Verse l'ÉMETTEUR DÉCLARÉ d'un appel dans sa ligne de journal (otomata-tech/oto#187)
    — UNE règle pour les deux écrivains d'une ligne `kind='mcp'` : le middleware
    (`ToolCallLogger.on_call_tool`) et la cible d'`oto_call` (`tools/meta`).

    - le logiciel client (`emetteur_declare`) sous la clé réservée `args._client`
      (`ARGS_CLIENT_KEY`, exclue des `arg_keys`) : une clé du JSON existant plutôt
      qu'une colonne — le journal a des millions de lignes, et l'émetteur se LIT
      (fiche, liste, export, couverture), il ne se filtre pas sur un chemin chaud ;
    - le jeton NOMMÉ employé (`token_id`, `token_kind` : `user` | `delegation`), déjà
      colonnes, jusqu'ici jamais posées sur la face MCP. Absents = session OAuth
      (aucun jeton nommé : le client porte alors son `client_id`).

    Lectures de contexte seules (session servie, jeton de la requête) : appelable
    depuis la boucle."""
    emetteur = emetteur_declare()
    if emetteur:
        row["args"] = {**(row.get("args") or {}), ARGS_CLIENT_KEY: emetteur}
    from .auth.hooks import current_token_axes
    row.update(current_token_axes())
    return row


def marquer_annule(row: dict) -> dict:
    """Trace, sur la ligne d'un appel dont l'issue est connue, de son annulation par le
    client : la clé réservée `args._cancelled` (exclue des `arg_keys`)."""
    row["args"] = {**(row.get("args") or {}), ARGS_CANCELLED_KEY: True}
    return row


# Borne PAR VALEUR d'argument (oto-backend#413). Décision d'Alexis du 06/09/2026 : le
# journal garde les arguments, et c'est l'ACCÈS qui se restreint (#563) — la coupe à
# 300 caractères rendait un `data_write` refusé impossible à qualifier après coup.
# Ce qui reste de borne est un arbitrage de COÛT DE STOCKAGE, pas de confidentialité :
# `tool_calls` porte des millions de lignes. Mesure de 2026-09-01 sur la trace du
# dispatch universel (non bornée alors) : 111 lignes sur 40 159 avaient une valeur
# au-delà de 300, la plus longue à 4 383 — 4 000 couvre presque tout ce qui dépassait,
# sans ouvrir la porte à un corps de plusieurs centaines de kilo-octets par ligne.
# Toute coupe qui reste se DÉCLARE sur la ligne (`ARGS_TRUNCATED_KEY`).
MAX_ARG_CHARS = 4000
MAX_ERROR_CHARS = 500

# `ARGS_TRUNCATED_KEY` (importée de `db.journal_calls`, qui l'exclut des `arg_keys`) :
# la clé réservée d'`args` qui DÉCLARE une coupe — `{"at": <borne>, "sizes":
# {<argument>: <taille réelle>}}`. Absente quand rien n'a été coupé. Elle ne porte que
# des noms d'arguments et des tailles, jamais une valeur.

# Profondeur de traversée du masquage. Deux niveaux suffisent aujourd'hui (le dispatch
# universel en ajoute un, `smtp_imap` en ajoute un autre) ; la borne existe pour qu'une
# charge pathologique ne fasse pas tomber une journalisation qui est best-effort mais
# pas facultative. Au-delà, la valeur est stringifiée puis coupée comme le reste.
MAX_MASK_DEPTH = 6

Sink = Callable[[dict], Awaitable[None]]

# Les lignes d'appel d'outil en cours d'écriture (`fin_d_appel`, vidées à l'arrêt).
_PENDING = fin_d_appel.EN_COURS


#: Les échelons d'une clé qui n'est ni à la personne, ni à son org (`key_mode`).
CLES_PARTAGEES = frozenset({"tenant", "platform"})


async def ecrire_ligne(row: dict) -> None:
    """L'écriture d'une ligne d'appel d'outil, relevé versé : dans un fil réservé, bornée
    (`fin_d_appel.ecrire`). LÈVE : l'appelant dit et compte la ligne perdue. Un appel annulé
    sous une clé partagée se compte ici, par org et connecteur (`limite_refus_top`)."""
    from . import db, providers
    from .tool_visibility import namespace_of
    if row.get("error_kind") == error_taxonomy.CANCELLED and row.get("key_mode") in CLES_PARTAGEES:
        outil = row.get("tool") or "?"
        con = providers.connector_for_namespace(namespace_of(outil))
        org = row.get("org_id")
        limite_refus_top.noter_appel_annule(
            con.name if con is not None else outil,
            f"org:{org}" if org is not None else f"user:{row.get('sub')}", time.time())
    await fin_d_appel.ecrire(db.insert_tool_call, row)


def truncated_args(arguments: dict | None, max_chars: int = MAX_ARG_CHARS,
                   *, tool: str | None = None) -> dict | None:
    """Arguments journalisables : scalaires gardés tels quels, le reste
    stringifié, et coupé au-delà de `max_chars` seulement (#413).

    Une coupe n'est jamais silencieuse : la ligne porte alors
    `args[ARGS_TRUNCATED_KEY] = {"at": max_chars, "sizes": {<argument>: <taille>}}`,
    de quoi lire « tronqué à N, taille réelle M » sur la fiche d'appel.

    `tool` sert le MASQUAGE (#558) : un argument dont le nom est déclaré secret
    pour CET outil (`journal_secrets.secret_arg_names`) part en empreinte, jamais
    en clair. C'est la même propriété que pour les routes, sur l'autre face : le
    jeton d'invitation arrive aussi par `oto_org op=accept_invite`. Sans `tool`,
    rien n'est masqué — un appelant qui ne sait pas de quel outil il parle ne peut
    pas décider, et masquer par le NOM seul cacherait des `code` métier qui n'ont
    rien de secret. Ce qui porte un message (`journal_messages`) part en empreinte et taille
    si l'installation réduit les contenus gardés (`contenus_reduits`).

    Un appel qui vise les RÉGLAGES d'un connecteur suit la règle inverse : tout est masqué
    sauf ce qui est reconnu (`journal_reglages`).
    """
    if not arguments:
        return None
    reglage = journal_reglages.arguments_reduits(tool, arguments)
    if reglage is not None:
        return reglage
    # Un appel relayé (ADR 0036) range les arguments de l'outil VISÉ un niveau plus bas,
    # en objet ou en texte JSON : c'est la déclaration de cet outil qui vaut.
    caches = appels_relayes.noms_secrets(tool, arguments)
    arguments = journal_messages.au_journal(tool, arguments,
                                            appels_relayes.masquer(tool, arguments))
    # Avant la mise en texte ci-dessous : l'adresse d'une source de fichier se
    # reconnaît à sa STRUCTURE (`{kind: "url", url}`), que `str(v)` effacerait.
    # `db.insert_tool_call` repasse le même masque (idempotent) pour les écrivains
    # qui n'empruntent pas ce chemin.
    arguments = journal_secrets.masquer_urls_des_valeurs(arguments)
    out: dict[str, Any] = {}
    tailles: dict[str, int] = {}
    for k, v in arguments.items():
        if k in caches and v is not None:
            out[k] = journal_secrets.mask(v)
            continue
        if caches:
            v = appels_relayes.masque_en_profondeur(v, caches, MAX_MASK_DEPTH)
        if not (v is None or isinstance(v, (int, float, bool))):
            v = str(v)
            if len(v) > max_chars:
                tailles[k] = len(v)
                v = v[:max_chars] + "…"
        out[k] = v
    if tailles:
        out[ARGS_TRUNCATED_KEY] = {"at": max_chars, "sizes": tailles}
    return out


MAX_FIELDS = 50
MAX_FIELD_CHARS = 64

# Références fortes sur les écritures REST en tâche de fond (anti-GC asyncio).
_REST_PENDING: set = set()


def _outil_vise(tool: Optional[str], arguments: Any = None) -> Optional[str]:
    """L'outil que l'appel exécute : la CIBLE d'un appel relayé, sinon l'outil lui-même."""
    return appels_relayes.outil_vise(tool, arguments)


def _cible_sensible(tool: Optional[str], arguments: Any = None) -> bool:
    """L'appel ne laisse pas son message d'erreur : l'outil visé est une lecture
    sensible, ou d'un connecteur déclaré `erreurs_tues` (`lectures_sensibles.garde.
    erreur_tue`) ; ou l'appel attribue son écriture (`via=`) à un outil servi sans
    conservation — le message d'une écriture refusée, d'une validation d'arguments
    comprise, recopie les valeurs qu'elle portait (`journal_secrets.args_attribues`) ; ou
    l'appel vise les réglages d'un connecteur (`journal_reglages.concerne`) ; ou il porte
    ou envoie un message (`_message_tu`), ou a lancé un appel qui en porte un et a échoué."""
    if (journal_reglages.concerne(tool, arguments) or _message_tu(tool, arguments)
            or (session_org.current_call_trace() or {}).get(_MESSAGE_DE_LA_CIBLE)):
        return True
    from .lectures_sensibles import garde
    return (garde.erreur_tue(_outil_vise(tool, arguments))
            or bool(journal_secrets.args_attribues(tool, arguments)))


def _message_tu(tool: Optional[str], arguments: Any, *, relaye: bool = False) -> bool:
    """L'appel, direct ou relayé, porte ou envoie un message (`journal_messages`), et son
    erreur se tait : toujours si l'installation réduit les contenus gardés ; sinon, seulement
    quand un secret voyage dans un appel relayé ou cité. `relaye` : `tool` est la cible."""
    vise = _outil_vise(tool, arguments)
    if not journal_messages.tait_l_erreur(
            vise, arguments.get("arguments") if vise != tool else arguments):
        return False
    if contenus_reduits.actif():
        return True
    if relaye or vise != tool:
        return not appels_relayes.sans_secret(tool, arguments)
    return appels_relayes.masquer(tool, arguments) != arguments


def _message_garde(tool: Optional[str], arguments: Any) -> bool:
    """L'installation garde les messages entiers, et l'appel vise un outil de messagerie, ou
    en cite un, sans porter aucun secret : son erreur se garde telle quelle."""
    return (not contenus_reduits.actif()
            and (bool(journal_messages.champs(_outil_vise(tool, arguments)))
                 or journal_messages.porte_un_message(tool, arguments))
            and appels_relayes.sans_secret(tool, arguments))


def erreur_journalisable(tool: Optional[str], e: BaseException,
                         arguments: Any = None, *, relaye: bool = False) -> str:
    """Le texte d'erreur que le journal garde d'un appel : le message, borné — sauf pour
    une LECTURE SENSIBLE (#2029), un outil d'un connecteur qui tait ses erreurs, ou une
    écriture attribuée à un outil servi sans conservation, dont le
    journal ne garde que la NATURE de l'erreur (son code nommé, ou le type de
    l'exception et le statut HTTP du fournisseur) : le message d'un amont peut recopier
    le contenu d'un dossier ou le nom d'une personne.

    Un refus d'ÉCRITURE dans un tableau garde sa trace (`datastore/trace.py` : la colonne,
    l'attendu, le type reçu), pas son message, qui cite la valeur refusée.

    `relaye` : `tool` est la cible d'un appel relayé (`_message_tu`)."""
    sensible = _cible_sensible(tool, arguments) or _message_tu(tool, arguments, relaye=relaye)
    code = _code_nomme(e, sensible=sensible)
    if not sensible:
        secretes = valeurs_secretes.valeurs(tool, arguments)
        refus = _trace_d_un_refus(_outil_vise(tool, arguments), e, code)
        if refus is not None:
            return _sans_valeur(refus, secretes, code)
        texte = _sans_les_valeurs(str(e), e, tool, arguments)
        # Un refus NOMMÉ garde son code en tête : son message seul ne permet pas de dire
        # lequel (`invalid_params`, `recipe_timeout`… d'une capacité, #2218). EN TÊTE, et
        # non « quelque part » : le texte de la `ToolError` de FastMCP commence par
        # « Error calling tool … », et un message qui cite son code le perdait. Un refus
        # sans message (son texte EST le code) n'est pas doublé.
        if code and texte != code and not texte.startswith(f"{code}:"):
            texte = f"{code}: {texte}"
        return _sans_valeur(texte, secretes, code)
    nature = code or type(e).__name__
    if code is None or _message_tu(tool, arguments, relaye=relaye):
        statut = error_taxonomy.upstream_status_in_chain(e)
        nature += f" HTTP {statut}" if statut else ""
    return f"{_nature_tue(tool, arguments)}: {nature} (message withheld)"


def _sans_valeur(texte: str, secretes: Optional[dict], code: Optional[str]) -> str:
    """`texte` borné, les valeurs `secretes` masquées ; retenu en entier (trop de valeurs à
    chercher), il garde le code du refus."""
    garde = valeurs_secretes.masquer(texte, secretes)
    if code and garde == valeurs_secretes.RETENU:
        garde = f"{code}: {garde}"
    return garde[:MAX_ERROR_CHARS]


def _nature_seule(e: BaseException) -> str:
    """Le code nommé d'une erreur à nous, sinon son type."""
    return f"withheld: {_code_nomme(e, sensible=True) or type(e).__name__} (message withheld)"


def _sans_les_valeurs(texte: str, e: BaseException, tool: Optional[str],
                      arguments: Any) -> str:
    """`texte`, le détail d'une validation d'arguments réduit à l'emplacement, au message et
    au type de chaque erreur : pydantic y recopie la valeur reçue, que la ligne porte déjà,
    masquée, dans `args`. Le message d'une règle à nous peut la citer aussi : il tombe quand
    l'appel est relayé ou porte des arguments secrets."""
    texte = appels_relayes.sans_le_nom_illisible(texte, tool, arguments)
    if _message_garde(tool, arguments):
        return texte
    refus = error_taxonomy.validation_error_in_chain(e)
    if refus is None or (detail := str(refus)) not in texte:
        return texte
    secrets = (tool in appels_relayes.RELAIS
               or bool(appels_relayes.noms_secrets(tool, arguments)))
    lignes = [f"{refus.error_count()} validation error(s) for {refus.title}"]
    for d in refus.errors(include_url=False, include_context=False, include_input=False):
        libre = secrets and d["type"] in ("value_error", "assertion_error",
                                          "union_tag_invalid")
        lignes.append(".".join(str(p) for p in d["loc"]))
        lignes.append(f"  [type={d['type']}]" if libre
                      else f"  {d['msg']} [type={d['type']}]")
    return texte.replace(detail, "\n".join(lignes))


def _est_un_outil_de_tableau(tool: Optional[str]) -> bool:
    return bool(tool) and str(tool).startswith("data_")


def _trace_d_un_refus(tool: Optional[str], e: BaseException,
                      code: Optional[str]) -> Optional[str]:
    """Ce qui se garde d'un refus de tableau : la trace que l'exception porte
    (`trace_de_refus`), quel que soit l'outil qui écrivait. Un outil `data_*` dont le refus
    n'en porte pas ne garde que son code, ou le type de l'exception d'origine. None : le
    message se garde comme celui de tout autre outil."""
    from .error_taxonomy import _chain
    chaine = list(_chain(e))
    trace = next((t for x in chaine
                  if isinstance(t := getattr(x, "trace_de_refus", None), str)), None)
    if trace is not None:
        return trace if not code or trace.startswith(code) else f"{code}: {trace}"
    if not _est_un_outil_de_tableau(tool):
        return None
    from fastmcp.exceptions import ToolError

    from .mcp_errors import ErreurAmont
    nature = next((type(x).__name__ for x in chaine
                   if not isinstance(x, (ToolError, ErreurAmont))), type(e).__name__)
    return f"withheld: {code or nature} (message withheld)"


def poser_refus(row: dict, tool: Optional[str], e: Optional[BaseException],
                arguments: Any = None) -> dict:
    """Verse dans la ligne d'une écriture refusée les colonnes qui l'ont bloquée
    (`colonnes_refusees` de l'exception), sous la clé réservée `args._refused` — rien pour
    un appel dont le message ne se garde pas."""
    if e is None or _cible_sensible(tool, arguments):
        return row
    from .error_taxonomy import _chain
    colonnes = next((c for x in _chain(e) if (c := getattr(x, "colonnes_refusees", None))), None)
    if colonnes:
        row["args"] = {**(row.get("args") or {}), ARGS_REFUSED_KEY: colonnes}
    return row


#: La clé du relevé d'une cible d'`oto_call` qui porte ce qui se garde de son refus ; elle
#: remonte au relevé de l'enveloppe, et n'est jamais versée au journal sous ce nom.
_REFUS_DE_LA_CIBLE = "refus_de_la_cible"


#: La clé qui dit qu'une cible a échoué sur un appel qui porte un message : ce qui l'a
#: lancée (`oto_call`, une recette, une fonction) recopie son erreur.
_MESSAGE_DE_LA_CIBLE = "message_de_la_cible"


def noter_refus_de_la_cible(releve: dict, tool: str, e: BaseException,
                            arguments: Any = None) -> None:
    """La cible d'un `oto_call` a échoué sur `e` : sa réponse, que l'enveloppe relit, cite
    la valeur refusée. L'enveloppe gardera la trace que garde la ligne de la cible (None :
    ce n'est pas un refus de tableau, le message se garde). Si la cible porte un message,
    rien de ce qui l'a lancée ne garde le texte de l'erreur."""
    if _message_tu(tool, arguments, relaye=True):
        releve[_MESSAGE_DE_LA_CIBLE] = True
    releve[_REFUS_DE_LA_CIBLE] = _trace_d_un_refus(tool, e, _code_nomme(e, sensible=False))


def _erreur_de_l_enveloppe(error: str, arguments: Any) -> str:
    """Ce que la ligne d'enveloppe garde de l'échec que sa cible a rendu en donnée."""
    if _cible_sensible("oto_call", arguments):
        # La cible tait ses erreurs : son message ne se garde pas.
        return f"{_nature_tue('oto_call', arguments)}: target error (message withheld)"
    secretes = valeurs_secretes.valeurs("oto_call", arguments)
    refus = (session_org.current_call_trace() or {}).get(_REFUS_DE_LA_CIBLE)
    if refus:
        return valeurs_secretes.masquer(refus, secretes)[:MAX_ERROR_CHARS]
    if _est_un_outil_de_tableau(_outil_vise("oto_call", arguments)):
        return "withheld: target error (message withheld)"
    return valeurs_secretes.masquer(error, secretes)[:MAX_ERROR_CHARS]


#: La forme d'un code nommé : un jeton court, jamais une phrase.
_CODE_NOMME = re.compile(r"^[a-z][a-z0-9_]{0,63}$")


def _code_nomme(e: BaseException, *, sensible: bool) -> Optional[str]:
    """Le code d'un refus nommé (`data.code` d'une erreur MCP), s'il a la forme d'un
    jeton (`_CODE_NOMME`), sinon None.

    Le code se lit sous `data.code` ou sous `data.oto.code`, la forme du contrat
    d'erreur que posent aussi des refus levés avant l'outil
    (`connectors/activation_gate`).

    Hors appel sensible : la première erreur MCP de la chaîne qui en porte un (celle
    qu'enveloppe le `ToolError` de FastMCP comprise) — le message est gardé de toute
    façon. Appel SENSIBLE, dont le journal tait le message : seulement une erreur à nous,
    l'erreur elle-même (`McpError`) ou, plus bas dans la chaîne, le refus de
    l'adaptateur des capacités (`RefusDeCapacite`). Jamais une erreur amont, dont le
    `data.code` peut être du texte libre.

    Import local, même raison qu'`error_kind` (ce module est chargé très tôt)."""
    from .error_taxonomy import _chain
    from .mcp_errors import McpError, RefusDeCapacite
    for rang, x in enumerate(_chain(e)):
        if sensible and not (isinstance(x, RefusDeCapacite)
                             or (rang == 0 and isinstance(x, McpError))):
            continue
        code = _code_des_donnees(getattr(getattr(x, "error", None), "data", None))
        if code is None:
            continue
        return code if isinstance(code, str) and _CODE_NOMME.fullmatch(code) else None
    return None


def _code_des_donnees(data: Any) -> Any:
    """Le code porté par les données d'une erreur MCP : `data.code`, sinon
    `data.oto.code`. Rendu tel quel — sa forme est jugée par l'appelant."""
    if not isinstance(data, dict):
        return None
    code = data.get("code")
    if code is None and isinstance(data.get("oto"), dict):
        code = data["oto"].get("code")
    return code


def _nature_tue(tool: Optional[str], arguments: Any = None) -> str:
    """Le préfixe d'une erreur tue : `sensitive_read` pour une lecture sensible marquée,
    `withheld` pour un autre outil d'un connecteur qui tait ses erreurs, ou pour une
    écriture attribuée à un outil servi sans conservation."""
    from .lectures_sensibles import marque
    return "sensitive_read" if marque.est_marque(_outil_vise(tool, arguments)) else "withheld"


def _fields_list(fields: Any) -> list[str]:
    """Champs touchés par l'écriture, bornés — gardés comme un VRAI tableau JSON
    (`truncated_args` stringifierait la liste, et le journal ne serait plus
    exploitable colonne par colonne)."""
    if not fields:
        return []
    return [str(f)[:MAX_FIELD_CHARS] for f in list(fields)[:MAX_FIELDS]]


def log_rest_call(tool: str, *, sub: str | None, args: dict | None = None,
                  fields: Any = None, forced: Any = None, forced_bilan: Any = None,
                  ok: bool = True,
                  error: str | None = None,
                  org_id: int | None = None, duration_ms: int | None = None) -> None:
    """Journalise un GESTE fait depuis le dashboard (REST) dans le flux unifié.

    Même table, même fonction d'insertion et même discipline que le middleware MCP :
    **best-effort** (l'écriture part en tâche de fond, un échec se log en warning et
    n'échoue JAMAIS la requête métier) et arguments passés à `truncated_args` (bornés
    et masqués, la coupe déclarée).

    `tool` doit nommer le geste dans le vocabulaire de la surface MCP (`data_write`,
    `data_delete_row`, `data_release`) : les lectures du journal (parcours d'une
    ligne, activité d'un tableau) filtrent là-dessus, pas sur la route HTTP.
    `forced` (#658) = les colonnes verrouillées remplacées de force. Comme `fields`,
    il rejoint la ligne APRÈS `truncated_args` et reste un VRAI tableau JSON : passé
    dans `args`, il repartirait stringifié (et coupé au-delà de `MAX_ARG_CHARS`), donc
    illisible colonne par colonne — exactement ce que `_fields_list` existe pour éviter. Absent
    quand rien n'a été forcé : un forçage se cherche par la PRÉSENCE de la clé.

    ⚠️ Distinct de la ligne de route posée par `api.routes.RestCallLogger`
    (`tool='PATCH /api/…'`, dont les `args` ne portent QUE l'empreinte des jetons
    du chemin, #558) : celle-là est de la télémétrie de surface, celle-ci porte le
    SENS du geste (quelle ligne, quels champs, quel état avant/après).
    """
    row: dict[str, Any] = {
        "server": "oto",
        "kind": "rest",
        "sub": sub,
        "tool": tool,
        "args": {**(truncated_args(args, tool=tool) or {}),
                 "fields": _fields_list(fields),
                 **({"readonly_forced": list(forced)} if forced else {}),
                 # Le relevé écrêté se DIT : sans cette clé, le compte d'un lecteur du
                 # journal passerait pour un total (oto#139).
                 **({"readonly_forced_bilan": forced_bilan} if forced_bilan else {})},
        "ok": bool(ok),
        "error": (str(error)[:MAX_ERROR_CHARS] if error else None),
        "org_id": org_id,
        "duration_ms": duration_ms,
    }
    # Le geste de la requête (oto#273) : la ligne de route (`RestCallLogger`) le porte
    # déjà en `call_uid`, celle-ci le porte aussi. C'est elle que lit le parcours d'une
    # ligne, qui y rattache par lui les révisions que la requête a écrites.
    en_cours = geste.courant()
    if en_cours is not None:
        row["call_uid"] = en_cours.geste_id
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        # Appelé hors event loop : on insère EN DIRECT, même chemin d'insertion — le
        # journal reste best-effort, pas de file d'attente.
        #
        # ⚠️ Ce `try` n'est pas décoratif, et il manquait. Les deux branches promettent
        # la même chose (« un échec se log en warning et n'échoue JAMAIS la requête
        # métier ») mais une seule la tenait : la branche asynchrone est gardée par
        # `_emit_rest`, celle-ci ne l'était que par les gardes INTERNES d'`_insert_rest`
        # — donc pas du tout dès que le sink lui-même défaille. L'asymétrie était
        # invisible tant que ce chemin ne servait qu'en CLI et en test ; depuis que les
        # handlers de capacité tournent en threadpool (incident du 2026-09-01), c'est
        # le chemin de PRODUCTION de toute écriture datastore faite en REST.
        try:
            _insert_rest(row)
        except Exception:  # noqa: BLE001 — le journal ne casse jamais le service
            logger.warning("journalisation rest en échec (%s)", row.get("tool"),
                           exc_info=True)
        return
    task = loop.create_task(_emit_rest(row))
    _REST_PENDING.add(task)
    task.add_done_callback(_REST_PENDING.discard)


async def _emit_rest(row: dict) -> None:
    """Écrit hors event loop (`to_thread` : l'INSERT psycopg est sync)."""
    try:
        await asyncio.to_thread(_insert_rest, row)
    except Exception:  # noqa: BLE001 — le journal ne casse jamais le service
        logger.warning("journalisation rest en échec (%s)", row.get("tool"), exc_info=True)


def _insert_rest(row: dict) -> None:
    """Stampe l'org de l'acteur (scope d'audit, comme le sink MCP) puis insère."""
    try:
        if row.get("org_id") is None and row.get("sub"):
            from . import access
            row["org_id"] = access.current_org(row["sub"])
    except Exception:  # noqa: BLE001 — org indisponible ⇒ ligne non scopée, pas d'échec
        logger.debug("org de journalisation rest indisponible", exc_info=True)
    try:
        from . import db
        db.insert_tool_call(row)
    except Exception:  # noqa: BLE001
        logger.warning("insert tool_call rest en échec (%s)", row.get("tool"), exc_info=True)


def error_kind(exc: BaseException) -> Optional[str]:
    """Résultat de la taxonomie (`error_taxonomy.classify(exc).code`) pour la colonne
    `tool_calls.error_kind` (oto#25 lot b1) : un refus d'authentification amont
    (ex. `not_authorized`) devient un FAIT structuré, en plus du texte tronqué déjà
    porté par `error`. Appelé sur l'exception CAPTURÉE, avant que
    `ErrorEnvelopeMiddleware` ne la normalise pour l'agent (calllog voit toujours le
    brut, comme Sentry). Public : la ligne de la cible d'`oto_call`
    (`tools/meta._trace_target_call`), écrite hors de ce middleware, prend la même
    catégorie par cette même fonction (oto-backend#2216).
    """
    try:
        return error_taxonomy.classify(exc).code
    # noqa: SILENT — best-effort de journal, error_kind reste absent plutôt que de risquer l'appel
    except Exception:
        return None


def taille_servie(result) -> Optional[int]:
    """Le nombre de caractères de TEXTE servis à l'appelant (oto-backend#340).

    ⚠️ **Ce qu'elle mesure, et ce qu'elle ne mesure pas.** Elle additionne les blocs
    de `content` — ce que tout client reçoit, quel que soit son support des résultats
    structurés. Elle ne sérialise PAS `structured_content` : le faire coûterait un
    `json.dumps` complet sur le chemin de CHAQUE appel, pour une charge que `content`
    porte déjà sous forme de texte. Une mesure qui ralentit ce qu'elle observe finit
    par être retirée.

    ⚠️ Rend `None` — jamais 0 — dès qu'elle ne sait pas lire la forme. `0` doit rester
    la réponse réellement vide : les confondre ferait compter un outil muet comme un
    outil gratuit, l'inverse exact de ce qu'on cherche.

    Jamais bloquante : appelée sur le chemin de chaque appel, une mesure qui casse le
    service qu'elle observe n'a aucune valeur.
    """
    try:
        blocs = getattr(result, "content", None)
        if blocs is None:
            return None
        total = 0
        for b in blocs:
            texte = getattr(b, "text", None)
            if isinstance(texte, str):
                total += len(texte)
        return total
    except Exception:  # noqa: SILENT — une mesure ne casse jamais l'appel qu'elle observe ; forme illisible = `None`, lu « non mesurée »
        return None


# La FORME de ce qui a été servi (oto-backend#644) : un vocabulaire FERMÉ, jamais le
# contenu. Elle sépare ce que `result_size` laisse ambigu — un 0 ne dit pas « liste
# vide » plutôt que « refus rendu poliment », un non-zéro ne dit pas « résultat »
# plutôt que « `{"error": …}` rendu sous `ok=true` ».
RESULT_SHAPE_EMPTY = "empty"
RESULT_SHAPE_NON_EMPTY = "non_empty"
# `refused(<code>)` : le code est un identifiant (`not_found`, `identity_unavailable`),
# jamais un message. Lettres minuscules et `_` seulement, 40 au plus : un texte libre
# (« TypeError: … », « domaine invalide ») ou une valeur à chiffres — un identifiant
# technique, une empreinte — ne passe pas, et le refus s'écrit `refused(unnamed)`.
_CODE_DE_REFUS = re.compile(r"[a-z][a-z_]{0,39}")
_REFUS_SANS_CODE = "unnamed"
_TEXTES_VIDES = frozenset({"", "[]", "{}", "null"})


def _code_de_refus(sc: dict) -> str:
    erreur = sc.get("error")
    for candidat in (sc.get("code"), sc.get("error_code"),
                     erreur.get("code") if isinstance(erreur, dict) else erreur):
        if isinstance(candidat, str) and _CODE_DE_REFUS.fullmatch(candidat):
            return candidat
    return _REFUS_SANS_CODE


def forme_servie(result) -> Optional[str]:
    """`empty` | `non_empty` | `refused(<code>)` — la forme du résultat servi (#644).

    Lue sur `structured_content` quand il existe (la donnée de l'outil ; fastmcp range
    une sortie non-objet sous `{"result": …}`, qu'on déballe) :
    - `empty` : `None`, `[]`, `{}`, `""` ;
    - `refused(<code>)` : un objet qui porte `ok: false` ou une clé `error` non vide
      à la racine — le refus applicatif rendu sous un appel réussi ;
    - `non_empty` : tout le reste.
    Sans `structured_content`, sur les blocs de `content` : aucun bloc, ou des textes
    tous vides (`""`, `[]`, `{}`, `null`) → `empty` ; sinon `non_empty` (un refus rendu
    en texte seul n'est pas reconnu : ce serait parser le texte sur chaque appel).

    Même contrat que `taille_servie` : `None` — non mesurée — dès que la forme est
    illisible, et jamais bloquante. Un test de clés, pas une sérialisation : le coût
    est constant, quelle que soit la taille du résultat."""
    try:
        sc = getattr(result, "structured_content", None)
        if sc is None:
            blocs = getattr(result, "content", None)
            if blocs is None:
                return None
            textes = [getattr(b, "text", None) for b in blocs]
            if all(isinstance(t, str) and t.strip() in _TEXTES_VIDES for t in textes):
                return RESULT_SHAPE_EMPTY
            return RESULT_SHAPE_NON_EMPTY
        if isinstance(sc, dict) and sc.keys() == {"result"}:
            sc = sc["result"]
        if sc is None or (isinstance(sc, (dict, list, str)) and not sc):
            return RESULT_SHAPE_EMPTY
        if isinstance(sc, dict) and (sc.get("ok") is False or sc.get("error")):
            return f"refused({_code_de_refus(sc)})"
        return RESULT_SHAPE_NON_EMPTY
    except Exception:  # noqa: SILENT — une mesure ne casse jamais l'appel qu'elle observe ; forme illisible = `None`, lu « non mesurée »
        return None


def _oto_call_outcome(result) -> tuple[bool, Optional[str]]:
    """`(ok, error)` de la cible RELAYÉE par `oto_call` (oto-backend#784) — lu dans
    `structured_content`, la forme `{"tool": ..., "ok": bool, "error": str}` que
    `tools/meta.py` rend en donnée sur l'échec d'une cible dispatchée.

    Fail-open comme `taille_servie` : une forme illisible (résultat qui ne vient pas
    de `oto_call`, ou dont le contrat change) rend `(True, None)` — le comportement
    D'AVANT ce lot — plutôt que de faire mentir la mesure dans l'autre sens."""
    try:
        sc = getattr(result, "structured_content", None)
        if not isinstance(sc, dict) or "ok" not in sc:
            return True, None
        ok = bool(sc["ok"])
        error = None if ok else str(sc.get("error") or "")
        return ok, error
    except Exception:  # noqa: SILENT — une mesure ne casse jamais l'appel qu'elle observe ; forme illisible = comportement d'avant
        return True, None


async def _sans_identite() -> dict:
    return {}


def _outil_ecrivant(name: Optional[str], arguments: Any) -> Optional[str]:
    """L'outil que le journal des révisions nomme pour les lignes écrites pendant
    l'appel : `oto_call` déplié vers sa cible (c'est elle qui écrit), sinon l'outil."""
    if name == "oto_call" and isinstance(arguments, dict):
        cible = arguments.get("name")
        if isinstance(cible, str) and cible.strip():
            return cible.strip()[:128]
    return name or None


class ToolCallLogger(Middleware):
    """Middleware FastMCP : journalise chaque on_call_tool via le sink fourni.

    Sous-classe `fastmcp.server.middleware.Middleware` : son `__call__` dispatche
    vers nos hooks `on_*`. Un simple duck-typing (juste `on_call_tool`) ne suffit
    pas — fastmcp ≥3 appelle le middleware comme un callable et lèverait
    « 'ToolCallLogger' object is not callable », cassant le handshake MCP.

    `identity` = coroutine → {"sub": …, "email": …} (auth Logto custom d'oto :
    le `get_access_token` fastmcp par défaut ne la voit pas). ASYNCHRONE par contrat :
    résoudre l'identité peut lire la base (drain d'alias), et ce middleware tourne SUR la
    boucle — c'est à la coroutine fournie de faire son SQL hors d'elle
    (`server._calllog_identity`, `docs/event-loop-perf.md`).
    """

    def __init__(self, sink: Sink, server: str,
                 identity: Callable[[], Awaitable[dict]] | None = None):
        self.sink = sink
        self.server = server
        self.identity = identity or _sans_identite

    async def _poser_identite(self, row: dict) -> None:
        """Verse `sub`/`email` dans la ligne. Le journal ne casse pas le service : un échec
        d'identité laisse la ligne anonyme — sauf une violation de la garde d'exécution
        (tests), qui n'est pas un échec du journal mais un gel de la boucle à signaler."""
        try:
            row.update({k: v for k, v in (await self.identity()).items()
                        if k in ("sub", "email")})
        except HorsBoucle:
            raise
        # noqa: SILENT — dette déclarée : le journal ne casse pas le service, mais l'échec devrait se voir (#424)
        except Exception:
            pass

    async def on_initialize(self, context, call_next):
        """Journalise le HANDSHAKE lui-même (`kind='protocol'`, ADR 0017 « un seul flux »).

        Pourquoi : deux mécanismes centraux sont calculés à l'`initialize` — la règle
        de visibilité des tools (`SessionVisibilityMiddleware`) et l'injection des
        blocs A/C (`DynamicInstructionsMiddleware`) — donc « une fois par session ».
        Or la cadence RÉELLE de re-handshake des clients n'a jamais été mesurée :
        « Claude rehandshake par conversation » est une croyance de docstring, pas
        une observation. Le sink stampe déjà `session_id` et `client_id` (`azp` :
        claude.ai, Claude Code, ChatGPT…) → une ligne par handshake suffit à trancher,
        par client, sur du trafic réel.

        Isolé du monitoring d'outils : toutes ses lectures filtrent `kind='mcp'`.
        """
        # ⚠️ ASYMÉTRIE fastmcp : `on_initialize` reçoit un `InitializeRequest` ENTIER
        # (params sous `.params`), là où `on_call_tool` reçoit directement les params.
        # Le repli sur `msg` couvre une éventuelle normalisation amont.
        params = getattr(context.message, "params", None) or context.message
        info = getattr(params, "client_info", None)
        row: dict[str, Any] = {
            "server": self.server,
            "kind": "protocol",
            "sub": None,
            "email": None,
            "tool": "initialize",
            "args": {
                "client_name": getattr(info, "name", None),
                "client_version": getattr(info, "version", None),
                "protocol_version": getattr(params, "protocol_version", None),
            },
        }
        await self._poser_identite(row)
        t0 = time.monotonic()
        try:
            result = await call_next(context)
        except Exception as e:
            self._record({**row, "ok": False, "error": str(e)[:MAX_ERROR_CHARS],
                          "error_kind": error_kind(e)}, t0)
            raise
        self._record({**row, "ok": True, "error": None}, t0)
        return result

    async def on_call_tool(self, context, call_next):
        row: dict[str, Any] = {
            "server": self.server,
            "sub": None,
            "email": None,
            "tool": context.message.name,
            "args": truncated_args(context.message.arguments,
                                   tool=context.message.name),
            # #117 — frappé ICI, au point le plus EXTERNE du chemin d'appel (ce
            # middleware est le premier ajouté après ceux du contexte), et avant
            # `call_next`. C'est ce qui en fait un discriminant : il naît dans la pile
            # de CETTE requête, sans dépendre d'un identifiant fourni par le client.
            "call_uid": uuid.uuid4().hex,
        }
        # Un outil qui n'existe pas ne déclare rien : ni valeur, ni message (`outils_connus`).
        from . import outils_connus
        inconnu = await outils_connus.reduire(context)
        if inconnu is not None:
            row["tool"], row["args"] = inconnu.outil, inconnu.arguments
        poser_emetteur(row)
        await self._poser_identite(row)
        # Le GESTE de l'appel (oto#273) : ce que le journal des révisions de ligne
        # estampille sur toute ligne écrite pendant l'appel. Son identifiant EST
        # `call_uid` — une révision se relie à SA ligne `tool_calls` sans heuristique.
        jeton_geste = geste.poser(geste.AGENT, row.get("sub"), row["call_uid"],
                                  outil=_outil_ecrivant(context.message.name,
                                                        context.message.arguments))
        t0 = time.monotonic()
        try:
            result = await call_next(context)
        except asyncio.CancelledError:
            # Coupé en vol : l'issue est inconnue. Un outil allé au bout malgré
            # l'annulation, lui, a rendu ou levé : sa ligne le dit, ci-dessous.
            self._record({**row, "ok": False, "error": error_taxonomy.CANCELLED_TEXT,
                          "error_kind": error_taxonomy.CANCELLED}, t0)
            raise
        except Exception as e:
            fin_d_appel.noter_issue(e)
            poser_refus(row, context.message.name, e, context.message.arguments)
            self._record({**row, "ok": False,
                          "error": (inconnu.erreur or _nature_seule(e) if inconnu is not None
                                    else erreur_journalisable(context.message.name, e,
                                                              context.message.arguments)),
                          "error_kind": error_kind(e)}, t0)
            raise
        finally:
            geste.retirer(jeton_geste)
        fin_d_appel.noter_issue(None)
        ok, error = True, None
        if context.message.name == "oto_call":
            # `oto_call` (ADR 0036) ne lève JAMAIS sur l'échec de sa cible — il le
            # rend en DONNÉE (`{"ok": False, "error": ...}`), donc sans ce rappel la
            # ligne d'ENVELOPPE marquait `ok: true` même quand la cible avait échoué.
            # Un filtre « erreurs » posé sur `oto_call` ne voyait alors rien de
            # l'échec relayé (oto-backend#784). `ok` suit désormais la cible : c'est
            # la lecture qu'un lecteur du journal suppose.
            ok, error = _oto_call_outcome(result)
            if error:
                error = (inconnu.erreur or "withheld: target error (message withheld)"
                         if inconnu is not None
                         else _erreur_de_l_enveloppe(error, context.message.arguments))
        self._record({**row, "ok": ok, "error": error,
                      "result_size": taille_servie(result),
                      "result_shape": forme_servie(result)}, t0)
        return result

    def _record(self, row: dict, t0: float) -> None:
        row["duration_ms"] = int((time.monotonic() - t0) * 1000)
        if row.get("error_kind") != error_taxonomy.CANCELLED and fin_d_appel.annule():
            marquer_annule(row)
        fin_d_appel.lancer(self._insert(row))

    async def _insert(self, row: dict) -> None:
        try:
            await self.sink(row)
        except Exception:
            logger.exception("journalisation tool_call en échec (%s)", row.get("tool"))
            limite_refus_top.noter_ligne_perdue(row.get("tool") or "?", time.time())
