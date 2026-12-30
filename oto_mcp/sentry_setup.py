"""Error tracking Sentry (SaaS) — init + capture des exceptions de tools MCP.

Deux surfaces d'erreur, deux mécanismes :
- **Routes REST `/api/*`** : l'intégration Starlette du SDK (auto-activée par
  `sentry-sdk[starlette]`) capture les 500 ASGI avec traceback complet. Rien à
  câbler ici — il suffit que `init_sentry()` tourne AVANT `mcp.http_app()`.
- **Tools MCP** : une exception de tool devient une erreur JSON-RPC en HTTP 200 →
  l'intégration Starlette ne la voit pas. `SentryToolErrorMiddleware` la capture là
  où l'exception est vivante (vrai traceback), puis re-raise (comportement inchangé).

Gaté par `OTO_SENTRY_DSN` : absent → `sentry_sdk` n'est jamais initialisé, tout
`capture_exception` est un no-op. Le serveur boote normalement sans Sentry.

RGPD : `send_default_pii=False` (pas d'IP/cookies/headers auto-collectés) et on
n'attache JAMAIS les arguments d'appel (emails, données entreprise) à l'event —
seulement le nom du tool + le `sub` Logto (id opaque pseudonyme, utile au debug).

Sentry = défauts du CODE. Un **refus client amont** (4xx d'une API tierce : input
rejeté, credential invalide, cible absente) n'en est pas un — c'est une *erreur de
connecteur gérée*, déjà tracée dans le backlog `tool_calls` (calllog) et renvoyée à
l'agent en `ToolError`. On la classe **par type** (`UpstreamHTTPError` d'oto-core,
ou `httpx`/`requests` HTTPError, ou erreur connecteur typée portant un statut) et on
ne la reporte pas. Deux chemins de capture à neutraliser : le middleware explicite
(qui ne capture pas) et la LoggingIntegration sur le `logger.error` de fastmcp (le
`before_send` la droppe). Les 5xx et les vraies exceptions code restent reportées.

**Panne amont** (5xx d'une API tierce, ou timeout RÉSEAU vers elle) : reportée,
mais en `warning` et regroupée par outil (`upstream_level`) — une issue par
outil et nature de panne, pas une issue par message. Groupée, pas muette : une
panne qui DURE (`compter_panne`) remonte en `error` « panne durable », avec son
compte, et au journal. Un timeout de NOTRE code (base, boucle), un 5xx levé par
nos propres exceptions, ou un défaut de code levé en traitant la panne restent
des erreurs.
"""
from __future__ import annotations

import logging
import os
import re
import time
from collections import deque
from contextvars import ContextVar
from typing import Optional

import anyio
import sentry_sdk
from fastmcp.server.middleware import Middleware
from sentry_sdk.integrations.logging import ignore_logger
from sentry_sdk.integrations import DidNotEnable
from sentry_sdk.tracing_utils import PropagationContext
from starlette.concurrency import run_in_threadpool

from .adresses import RETIREE, hote_seul, sans_partage
from .auth.hooks import current_client_id_from_token, current_user_sub_from_token

# `MCPIntegration` du SDK se coupe (oto-backend#869, `init_sentry`). Sous mcp 2.x, le
# module lève `DidNotEnable` à l'import (il cherche `request_ctx`, retiré par le SDK MCP) :
# l'intégration ne peut alors pas s'activer d'elle-même, et il n'y a rien à couper.
try:
    from sentry_sdk.integrations.mcp import MCPIntegration
    INTEGRATIONS_COUPEES = [MCPIntegration()]
except DidNotEnable:
    INTEGRATIONS_COUPEES = []
# Classifieurs partagés (D2, #124) : source unique de la taxonomie d'exceptions,
# consommée aussi par `ErrorEnvelopeMiddleware`. Ré-exportés ici (les tests et le
# reste du module les référencent via `sentry_setup`).
from .error_taxonomy import (  # noqa: F401
    _USER_INPUT_CODES,
    _is_arg_validation_error,
    _is_client_disconnect,
    _is_expected_error,
    _is_managed_connector_error,
    _is_user_input_error,
    _upstream_status,
    _chain,
)

logger = logging.getLogger("oto_mcp")

# Event Sentry capturé pour l'appel EN COURS (extension OTO-LOCALE) : posé par
# `SentryToolErrorMiddleware` (innermost), relu par le sink calllog (plus externe,
# même tâche → la ContextVar mutée ici lui est visible) qui le stampe sur la ligne
# `tool_calls`. Ferme le détour « erreur au journal → chercher à la main dans Sentry
# par user.id » : la ligne d'audit porte le lien vers le traceback.
_LAST_EVENT_ID: ContextVar[Optional[str]] = ContextVar("oto_sentry_event_id", default=None)


def current_tool_event_id() -> Optional[str]:
    """Event id Sentry de l'appel courant, ou None (nominal / Sentry off)."""
    try:
        return _LAST_EVENT_ID.get()
    # noqa: SILENT — hors contexte de requête : pas d'event_id à corréler
    except Exception:
        return None


# Timeouts RÉSEAU vers un tiers, reconnus par TYPE (nom + module) : un
# `TimeoutError` nu ou un timeout de base (psycopg) reste un défaut de code.
_NETWORK_TIMEOUT_MODULES = ("requests", "httpx", "urllib3", "httpcore")

# Les exceptions de NOTRE code : le statut 5xx qu'elles portent est le nôtre
# (`MediaError(500, "unknown_prefix")`, `AuthzDenied(503, "encryption_unavailable")`),
# pas celui d'un tiers. Une erreur à nous qui enveloppe une vraie panne amont la garde :
# la panne est lue plus bas dans la chaîne, sur l'exception du client HTTP.
_NOS_MODULES = ("oto_mcp", "starlette", "fastapi")

# Un défaut de programmation dans la chaîne AU-DESSUS de la panne : notre code a cassé en
# la traitant (un `KeyError` levé dans un `except HTTPError` a la panne pour `__context__`).
# C'est notre bug, il reste une erreur.
_DEFAUTS_DE_CODE = (AttributeError, LookupError, TypeError, NameError, AssertionError,
                    ArithmeticError, ImportError, NotImplementedError, RecursionError)


def _du_module(e, prefixes) -> bool:
    mod = type(e).__module__ or ""
    return any(mod == p or mod.startswith(p + ".") for p in prefixes)


def upstream_level(exc) -> Optional[str]:
    """`upstream_5xx` / `upstream_timeout` quand l'erreur est une panne d'un
    fournisseur tiers (reportée en warning, regroupée), sinon None.

    La chaîne se lit de haut en bas, et le premier verdict gagne : un défaut de
    code rencontré d'abord ⟹ None ; une exception de notre code est traversée sans
    que son statut compte ; le premier statut d'un tiers décide (5xx = panne, autre
    = pas une panne) ; un timeout réseau d'un client HTTP = panne."""
    for e in _chain(exc):
        if isinstance(e, _DEFAUTS_DE_CODE):
            return None
        if _du_module(e, _NOS_MODULES):
            continue
        sc = _upstream_status(e)
        if sc is not None:
            if 500 <= sc < 600:
                return "upstream_timeout" if sc == 504 else "upstream_5xx"
            return None
        if "Timeout" in type(e).__name__ and _du_module(e, _NETWORK_TIMEOUT_MODULES):
            return "upstream_timeout"
    return None


# Une panne groupée n'est pas muette. Chaque échec reste un événement `warning` de
# l'issue de son outil (Sentry en tient le compte) ; et une panne qui DURE —
# `_SEUIL_PANNE_DURABLE` échecs du même outil, de même nature, dans la fenêtre —
# envoie un événement `error` (« panne durable », son compte en extra) et une ligne
# au journal, au plus une fois par fenêtre et tant qu'elle dure. Compte par
# processus : deux instances comptent chacune les leurs.
_FENETRE_PANNE_S = 900.0
_SEUIL_PANNE_DURABLE = 10
_horloge = time.monotonic
_PANNES: dict[tuple[str, str], deque] = {}
_ESCALADEES: dict[tuple[str, str], float] = {}


def compter_panne(outil: str, nature: str) -> tuple[int, bool]:
    """Compte un échec amont de `outil` : (échecs dans la fenêtre, escalader ?)."""
    t = _horloge()
    cle = (outil, nature)
    vus = _PANNES.setdefault(cle, deque(maxlen=10_000))
    while vus and t - vus[0] > _FENETRE_PANNE_S:
        vus.popleft()
    vus.append(t)
    n = len(vus)
    derniere = _ESCALADEES.get(cle)
    escalader = n >= _SEUIL_PANNE_DURABLE and (derniere is None
                                               or t - derniere > _FENETRE_PANNE_S)
    if escalader:
        _ESCALADEES[cle] = t
    return n, escalader


def _before_send(event, hint):
    """Droppe les erreurs gérées — couvre aussi la copie LoggingIntegration.

    Deux familles, deux raisons : l'erreur GÉRÉE (`_is_expected_error` : 4xx amont,
    refus d'entrée…) n'est pas un bug ; la DÉCONNEXION CLIENT n'est même pas une
    erreur — le client a raccroché pendant qu'on lui répondait. Cette seconde
    famille est traitée ici et pas dans `_is_expected_error` parce qu'elle ne
    concerne que Sentry : elle n'atteint aucun agent (cf. `_is_client_disconnect`).
    """
    exc_info = (hint or {}).get("exc_info")
    if exc_info and (_is_expected_error(exc_info[1]) or _is_client_disconnect(exc_info[1])):
        return None
    _retirer_le_contenu(event)
    _redact_secret_path(event)
    _redact_hook_request(event)
    _redact_urls_in_messages(event)
    _taire_lecture_sensible(event)
    _modele_de_route(event)
    _reduire_les_partages(event)
    return event


def _before_breadcrumb(crumb, hint):
    """Aucune miette n'est enregistrée pendant l'appel d'un outil qui tait ses erreurs
    (`lectures_sensibles/garde.en_cours`) : l'URL d'une requête à l'amont peut porter une
    recherche par nom, et une miette reste sur la portée après l'appel."""
    from .lectures_sensibles import garde
    return None if garde.outil_en_cours() is not None else _sans_adresse(crumb)


#: Les parties d'une adresse que le SDK range à part.
_PARTIES_D_ADRESSE = frozenset({"http.query", "http.fragment", "url.query", "url.fragment",
                                "url.path"})


def _hote_seul(texte: str) -> str:
    """`texte`, chaque adresse réduite à son hôte, et celui d'un partage à son domaine."""
    return sans_partage(hote_seul(texte))


def _reduire_les_partages(event) -> None:
    """L'adresse reçue et le nom de la transaction ; les textes passent par `_hote_seul`."""
    if not isinstance(event, dict):
        return
    for porteur, champ in ((event.get("request"), "url"), (event, "transaction")):
        if isinstance(porteur, dict) and isinstance(porteur.get(champ), str):
            porteur[champ] = sans_partage(porteur[champ])


#: D'où vient un nom de transaction écrit dans le code ; les autres (`url`) sont reçus.
_NOMS_DU_CODE = frozenset({"route", "component", "custom", "task", "view"})


def _modele_de_route(event) -> None:
    """Le modèle de la route (`/api/x/{id}`) à la place du chemin reçu, et comme nom du
    rapport. Sans modèle (aucune route, ou une application montée), reste l'hôte. Le SDK pose
    l'adresse et ce nom ensemble : sans nom, le rapport n'est pas celui d'une requête."""
    from urllib.parse import urlsplit
    if not isinstance(event, dict) or "transaction" not in event:
        return
    nom, info = event["transaction"], event.get("transaction_info")
    source = info.get("source") if isinstance(info, dict) else None
    if not isinstance(nom, str) or source not in _NOMS_DU_CODE:
        nom = event["transaction"] = "unmatched route"
    requete = event.get("request")
    if isinstance(requete, dict) and requete.get("url"):
        parts = urlsplit(requete["url"])
        chemin = nom if source == "route" and nom.startswith("/") else f"/{RETIREE}"
        requete["url"] = f"{parts.scheme}://{parts.netloc}{chemin}" if parts.netloc else chemin


def _sans_adresse(trace: dict) -> dict:
    """Une miette, ou un appel sortant d'une transaction, ne garde d'une adresse que son
    hôte. Rend une copie : le SDK partage `data` entre les deux."""
    trace = dict(trace)
    for champ in ("message", "description"):
        if isinstance(trace.get(champ), str):
            trace[champ] = _hote_seul(trace[champ])
    if isinstance(trace.get("data"), dict):
        trace["data"] = {k: _hote_seul(v) if isinstance(v, str) else v
                         for k, v in trace["data"].items() if k not in _PARTIES_D_ADRESSE}
    return trace


#: Ce qui remplace tout texte d'un événement né pendant une lecture sensible.
TU = "[sensitive read: withheld]"


def _requete_de_reglage(event) -> bool:
    """L'événement naît-il sur la route des réglages d'un connecteur ?"""
    from urllib.parse import urlsplit

    from .journal_reglages import ROUTE
    req = event.get("request")
    if not isinstance(req, dict):
        return False
    return urlsplit(str(req.get("url") or "")).path.rstrip("/") == ROUTE


def _taire_lecture_sensible(event) -> None:
    """Un événement né PENDANT l'appel d'un outil marqué lecture sensible (#2029,
    `lectures_sensibles/garde.en_cours`, ou le tag `mcp.tool` d'un outil marqué) ne
    part qu'avec sa FORME : le type de l'exception et la pile (les variables locales
    ne partent déjà jamais), sans aucun message, miette, extra ni corps de requête —
    le message d'un amont peut recopier le contenu d'un dossier. De même pour les réglages
    d'un connecteur, par l'outil (`garde.erreur_tue`) comme par la route REST."""
    from .lectures_sensibles import garde, marque
    if not isinstance(event, dict):
        return
    outil = (event.get("tags") or {}).get("mcp.tool") if isinstance(
        event.get("tags"), dict) else None
    if (garde.outil_en_cours() is None and not garde.erreur_tue(outil)
            and not _requete_de_reglage(event)):
        return
    for exc in ((event.get("exception") or {}).get("values") or []):
        if isinstance(exc, dict) and exc.get("value"):
            exc["value"] = TU
    if isinstance(event.get("logentry"), dict):
        event["logentry"] = {"message": TU}
    if event.get("message"):
        event["message"] = TU
    event.pop("breadcrumbs", None)
    event.pop("extra", None)


def _redact_urls_in_messages(event) -> None:
    """Le message d'une exception (et d'une ligne de journal relayée) peut recopier
    une URL avec sa clé — Playwright y écrit la `connectUrl` Browserbase
    `?apiKey=…` (F-049). Même masque que `tool_calls.error`
    (`journal_secrets.masquer_urls`), puis l'hôte seul (`_hote_seul`)."""
    from .journal_secrets import masquer_urls

    if not isinstance(event, dict):
        return
    logentry = event.get("logentry")
    textes = [(exc, "value") for exc in ((event.get("exception") or {}).get("values") or [])]
    textes += [(logentry, "message"), (logentry, "formatted"), (event, "message")]
    for porteur, champ in textes:
        if isinstance(porteur, dict) and isinstance(porteur.get(champ), str):
            porteur[champ] = _hote_seul(masquer_urls(porteur[champ]))


def _retirer_le_contenu(event) -> None:
    """D'une requête, un rapport ne garde que la méthode et l'adresse sans ses paramètres :
    ni corps, ni en-tête, ni cookie. D'une ligne de log, son modèle et son texte, dont les
    adresses sont masquées, sans ses arguments. Une partie illisible part vide."""
    if not isinstance(event, dict):
        return
    for partie, gardes in (("request", ("method", "url")), ("logentry", ("message", "formatted"))):
        if partie in event:
            lue = event[partie] if isinstance(event[partie], dict) else {}
            event[partie] = {champ: lue[champ] for champ in gardes
                             if isinstance(lue.get(champ), str)}
    requete = event.get("request") or {}
    if "url" in requete:
        requete["url"] = re.split(r"[?#]", requete["url"], maxsplit=1)[0]


def _before_send_transaction(event, hint):
    _retirer_le_contenu(event)
    if event.get("spans"):
        event["spans"] = [_sans_adresse(s) for s in event["spans"]]
    _redact_secret_path(event)
    _redact_hook_request(event)
    _modele_de_route(event)
    _reduire_les_partages(event)
    return event


def _redact_secret_path(event) -> None:
    """Le segment d'un paramètre de route SECRET masqué dans l'adresse de la requête —
    `/api/files/<jeton>`, `/api/upload/<jeton>`… —, comme au journal d'accès
    (`journal_secrets.chemin_pour_journal_acces`, dérivé de la table servie).
    `send_default_pii=False` ne couvre pas le chemin, et un lien de fichier de
    l'instance s'ouvre jusqu'à son échéance avec ce seul segment."""
    from urllib.parse import urlsplit, urlunsplit

    from .journal_secrets import chemin_pour_journal_acces
    req = (event or {}).get("request") if isinstance(event, dict) else None
    if not isinstance(req, dict):
        return
    url = str(req.get("url") or "")
    if not url:
        return
    parts = urlsplit(url)
    chemin = chemin_pour_journal_acces(parts.path)
    if chemin != parts.path:
        req["url"] = urlunsplit((parts.scheme, parts.netloc, chemin, parts.query,
                                 parts.fragment))


def _redact_hook_request(event) -> None:
    """L'ADRESSE d'un webhook ne part jamais entière vers Sentry : elle est le credential
    d'un agent sans preuve (`hook_auth=none`)."""
    from urllib.parse import urlsplit

    req = (event or {}).get("request") if isinstance(event, dict) else None
    if not isinstance(req, dict):
        return
    parts = urlsplit(str(req.get("url") or ""))
    if not parts.path.startswith("/api/hooks/"):
        return
    req["url"] = f"{parts.scheme}://{parts.netloc}/api/hooks/[redacted]" if parts.netloc \
        else "/api/hooks/[redacted]"


def _release() -> Optional[str]:
    """`OTO_SENTRY_RELEASE` s'il est posé ; sinon l'étiquette de la version servie
    (`v1.2.3+6d5bf16b`, `version.etiquette`) — la même que `/api/version` et
    `X-Oto-Version`, pour qu'un événement Sentry se rapproche d'un déploiement sans
    que l'exploitant ait à recopier le tag dans une variable. Inconnue : None (pas
    de release), plutôt qu'une étiquette `unknown` qui regrouperait tout."""
    posee = (os.environ.get("OTO_SENTRY_RELEASE") or "").strip()
    if posee:
        return posee
    try:
        from . import version
        ref, commit, _at, _source = version._coordonnees()
        etiquette = version.etiquette(ref, commit)
    except Exception as e:  # noqa: SILENT — une release manquante ne doit pas empêcher Sentry de démarrer
        logger.warning("Sentry : version servie illisible, pas de release (%s)", type(e).__name__)
        return None
    return None if etiquette == version.INCONNU else etiquette


def _commencer_la_trace_ici() -> None:
    """Les mesures suivent le taux de l'instance : une trace commence chez nous, une requête
    reçue n'en continue pas une autre et ne décide pas de la mesure. Le SDK n'a pas de réglage
    pour cela."""
    PropagationContext.from_incoming_data = classmethod(lambda cls, incoming_data: cls())


def init_sentry() -> bool:
    """Initialise Sentry si `OTO_SENTRY_DSN` est posé. Retourne True si actif."""
    dsn = os.environ.get("OTO_SENTRY_DSN", "").strip()
    if not dsn:
        logger.info("Sentry désactivé (OTO_SENTRY_DSN absent)")
        return False
    _commencer_la_trace_ici()
    sentry_sdk.init(
        dsn=dsn,
        # oto-backend#968 : jamais deviné — un défaut "production" ici aurait pu
        # étiqueter un process preprod/tiers comme prod si l'exploitant oublie la
        # variable, faussant ses alertes. Cohérent avec config.py (même variable,
        # même défaut vide) ; `verifier_repli_identite_dev`-like : la cohérence
        # avec `OTO_ENV`, quand les deux sont posées, reste vérifiée ailleurs
        # (config.py:152-156).
        environment=os.environ.get("OTO_SENTRY_ENV", ""),
        release=_release(),
        # RGPD : pas d'IP / cookies / headers auto-collectés.
        send_default_pii=False,
        # Le contenu des requêtes n'est jamais joint (`_retirer_le_contenu` : seconde
        # barrière).
        max_request_body_size="never",
        # ⚠️ NE PAS RETIRER — le défaut du SDK est `True` (vérifié sentry-sdk 2.63.0),
        # et `send_default_pii=False` ne couvre PAS le contenu des frames : chaque
        # exception repartait avec les variables locales de toute la pile, dont
        # celles du chemin de résolution de credential, qui tiennent le secret
        # DÉCHIFFRÉ (#564). Le réglage, pas une liste à scruber : une liste redevient
        # fausse au premier renommage. Ce qu'on perd au diagnostic est mince — type,
        # message et pile restent. Cliquet : `tests/test_journal_no_plaintext_secret.py`.
        include_local_variables=False,
        # Tracing de perf désactivé par défaut (on cible l'error tracking).
        traces_sample_rate=float(os.environ.get("OTO_SENTRY_TRACES_SAMPLE_RATE", "0") or "0"),
        # Ne pas reporter les erreurs gérées (4xx amont + refus d'entrée/config
        # user McpError) : pas des bugs backend.
        before_send=_before_send,
        # Pendant l'appel d'un outil qui tait ses erreurs, aucune miette.
        before_breadcrumb=_before_breadcrumb,
        # Une transaction (si le traçage est activé) porte aussi l'URL de la requête.
        before_send_transaction=_before_send_transaction,
        # Aucun en-tête de suivi vers un tiers : une trace reste chez nous.
        trace_propagation_targets=[],
        # oto-backend#869 — le SDK AUTO-ACTIVE `MCPIntegration` dès `mcp>=1.15.0`
        # (nous sommes en mcp 1.27.2) : elle capture la MÊME `McpError` que
        # `SentryToolErrorMiddleware` ci-dessous, SANS le tag `mcp.tool` ni
        # l'utilisateur, et sans passer par `_before_send` côté taxonomie — d'où
        # l'issue Sentry au titre trompeur « Erreur interne du serveur » et un
        # triplet d'événements par erreur (mesuré : 528/528/528, 293/293/293).
        # Coupée ici : zéro perte d'information, le middleware reste le SEUL
        # capteur, celui qui étiquette.
        disabled_integrations=INTEGRATIONS_COUPEES,
    )
    # oto-backend#869 — la 2ᵉ copie du triplet : la LoggingIntegration du SDK relaie
    # `logger.exception(f"Error calling tool {name!r}")` de fastmcp
    # (`fastmcp/server/server.py`, logger `fastmcp.server.server`) vers Sentry. Le
    # `before_send` la droppe déjà si l'erreur est gérée, mais sur une erreur RÉELLE
    # elle double `SentryToolErrorMiddleware` sans rien ajouter (pas de tag, pas
    # d'utilisateur) — l'événement du middleware suffit.
    ignore_logger("fastmcp.server.server")
    logger.info("Sentry actif (env=%s)", os.environ.get("OTO_SENTRY_ENV", "") or "(non déclaré)")
    return True


async def _nom_de_l_outil(context) -> str:
    """Le nom de l'outil appelé ; celui d'un outil inconnu est un texte reçu."""
    from . import outils_connus
    connus = await outils_connus.catalogue(context, context.message.name)
    if connus is not None and connus.inconnu(context.message.name):
        return "unknown_tool"
    return context.message.name


class SentryToolErrorMiddleware(Middleware):
    """Capture les exceptions des tools MCP vers Sentry, puis re-raise.

    No-op si Sentry n'est pas initialisé (`capture_exception` ne fait rien). Sur le
    chemin nominal, ce middleware ne fait que déléguer — aucun surcoût. Une **erreur
    gérée** (4xx amont OU refus d'entrée/config user) n'est PAS capturée (cf. module).

    ⚠️ **`capture_exception` hors boucle (2026-09-14/15)** : `on_call_tool` est
    `async def`, donc tout ce qu'il fait nûment tourne sur le thread mono-loop du
    serveur (docs/event-loop-perf.md, mode n°2). `capture_exception` construit
    l'event EN ENTIER (extraction de la pile, filtrage in-app, lecture du contexte
    source de chaque frame via `linecache` — de la lecture DISQUE, synchrone) avant
    de le mettre en file pour le transport (qui, lui, envoie déjà en tâche de fond,
    hors sujet ici). Diagnostiqué sur `linkedin_aiark_person` : 30 timeouts
    urllib3/requests en production, 30 `sentry_event_id` posés (donc 30 captures
    dans la boucle), mais seulement 5 ont mesuré un gel ≥1 s au même moment — le
    coût VARIE (mesuré : médiane ~5-9 ms, une capture « à froid » jusqu'à ~70 ms
    sur `tests/test_sentry_capture_hors_boucle.py`, premier appel après boot —
    `linecache` lit chaque fichier source une fois). Ce n'est à soi seul ni la
    cause unique ni systématique des gels ≥1 s observés (l'ordre de grandeur mesuré
    est trop petit pour ça isolément) — mais c'est bien de l'I/O sync nu dans la
    boucle, sur le chemin d'erreur de CHAQUE appel d'outil : la règle mono-loop
    s'applique, indépendamment du chiffre moyen.

    Seul `capture_exception` part en `run_in_threadpool` — la création du scope et
    la pose des tags/user restent dans le contexte ASYNC, `run_in_threadpool`
    (anyio) exécute sur une COPIE de ce contexte : le scope Sentry est porté par
    une ContextVar interne au SDK, donc les tags posés avant l'entrée dans le
    thread sont bien présents sur l'event capturé DEDANS (vérifié empiriquement,
    event réel à transport collecteur —
    `tests/test_sentry_capture_hors_boucle.py::test_le_tag_pose_avant_le_thread_est_sur_levent_capture_dans_le_thread`).
    `_LAST_EVENT_ID.set(...)` (la ContextVar OTO, pas celle du SDK) reste dans le
    contexte ASYNC, posée APRÈS le retour du thread — une écriture faite depuis le
    thread ne remonterait pas à l'appelant (même piège que documenté pour
    `session_visibility.py` le 14/09/2026)."""

    async def on_call_tool(self, context, call_next):
        # Remise à zéro par appel : sans elle, un event capturé plus tôt dans la même
        # tâche serait stampé sur la ligne d'un appel suivant, sain.
        _LAST_EVENT_ID.set(None)
        try:
            return await call_next(context)
        except Exception as e:
            if not _is_expected_error(e):
                try:
                    with sentry_sdk.new_scope() as scope:
                        outil = await _nom_de_l_outil(context)
                        scope.set_tag("mcp.tool", outil)
                        try:
                            sub = current_user_sub_from_token()
                        # noqa: SILENT — sans sub, la trace reste anonyme plutôt que fausse
                        except Exception:
                            sub = None
                        if sub:
                            scope.set_user({"id": sub})
                        # Surface cliente (`azp` : claude.ai, Claude Code…) — où
                        # l'erreur se produit, pas qui l'a causée.
                        client = current_client_id_from_token()
                        if client:
                            scope.set_tag("mcp.client", client)
                        panne = upstream_level(e)
                        if panne:
                            n, durable = compter_panne(outil, panne)
                            scope.set_tag("upstream", panne)
                            scope.set_extra("upstream.failures_in_window", n)
                            if durable:
                                scope.set_level("error")
                                scope.set_tag("upstream.durable", "true")
                                scope.fingerprint = ["upstream-durable", outil, panne]
                                logger.warning(
                                    "panne amont durable : %s (%s), %d échecs en %d min",
                                    outil, panne, n, int(_FENETRE_PANNE_S // 60))
                            else:
                                scope.set_level("warning")
                                scope.fingerprint = ["upstream", outil, panne]
                        # Hors boucle : construction de l'event (pile, in-app,
                        # linecache) sur un thread du pool. L'id retourné (None si
                        # Sentry est off ou l'event droppé par `before_send`)
                        # devient le lien journal → traceback. À l'abri de l'annulation
                        # de l'appel : elle prendrait ici la place de l'erreur de l'outil.
                        with anyio.CancelScope(shield=True):
                            event_id = await run_in_threadpool(sentry_sdk.capture_exception, e)
                        _LAST_EVENT_ID.set(event_id)
                # noqa: SILENT — la capture ne doit jamais masquer l'erreur d'origine
                except Exception:
                    # La capture ne doit jamais masquer l'erreur d'origine.
                    pass
            raise
