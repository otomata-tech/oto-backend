"""Endpoint MCP + partage navigable par PROJET (ADR 0032, amende #44).

Un projet publié (`mcp_access ∈ {anonymous, secret, org}`, cf. `db.set_project_mcp_publication`)
est servi sur un sous-domaine dédié, **sur deux domaines de même dispatch** (coexistence par
intention) : `<slug>.mcp.oto.cx` = endpoint MCP listé dans l'annuaire (mode `anonymous`, on le
branche comme un outil) ; `<slug>.share.oto.cx` = partage de projet secret **navigable** (UI web
en lecture seule à la racine + `/procedures`/`/data`/`/docs`, le MCP au path dédié `/mcp`). Trois
postures :

- **anonymous** — AUCUN login. Le sous-domaine est servi par la **face anonyme** du
  registre MCP (`anon_visibility.face_anonyme` : le même serveur, monté sans auth —
  oto-backend#534) ; la visibilité y fige l'**allowlist** du preset (`VisibiliteAnonyme`)
  et la résolution de credential tape l'org **propriétaire** du projet (pas de `sub` —
  cf. `access._resolve_credential_anon`). Contourne 100 % du blocage OAuth de #44. LISTÉ
  dans l'annuaire public (`db.list_published_mcp_projects`).
- **secret** — identique à `anonymous` côté serving (même instance, même résolution), mais
  **non listé** dans l'annuaire et **slug non devinable** (généré serveur) : une URL secrète.
  Les deux propriétés vivent côté publication → transparent pour ce dispatch. **En pause**
  (`db.projects.MCP_ACCESS_EN_PAUSE`) : ni publiable ni résolu, comme un slug inconnu.
- **org** — JWT Logto + **épingle l'org** (comme `subdomain_org`, garde d'appartenance en
  aval par `access.current_org`). Servi par l'instance authentifiée canonique.

`HostDispatch` = l'app ASGI racine : résout le Host UNE fois, pose le contexte
(contextvar), puis délègue à l'app anonyme ou authentifiée. Une session MCP ne sert que
l'endpoint qui l'a ouverte (`_session_admise`) ; ailleurs elle est inconnue.
Host canonique → pass-through vers l'authentifiée. Un nom de la zone des projets
(`_nom_de_projet`) n'y va que pour un projet `org` : sans projet servi, 404 sur tous les
chemins, le même que le projet ait existé ou non ; base illisible, 503.
"""
from __future__ import annotations

import contextlib
import contextvars
import json
import logging
import os
import re
import time
from dataclasses import dataclass
from typing import Optional

from starlette.concurrency import run_in_threadpool
from starlette.datastructures import Headers

from . import client_trace, config, journal_secrets, project_exposure, session_org
from .journal_erreurs import type_de

logger = logging.getLogger(__name__)

# Domaines publics par projet — le label avant le suffixe = le slug de projet.
# `.mcp.<D>` = endpoint MCP publié (annuaire, mode anonymous) ; `.share.<D>` = partage de
# projet navigable (mode secret, UI + /mcp). MÊME dispatch, deux intentions. `<D>` =
# `config.project_domain()` (PROD `oto.cx` / PREPROD `oto.ninja`, cutover ADR 0040) — plus
# de domaine figé, sinon les endpoints de projet sont injoignables hors prod.


def _suffixes() -> tuple[str, ...]:
    d = config.project_domain()
    return (f".mcp.{d}", f".share.{d}")


def _org_aud_re() -> "re.Pattern[str]":
    """Motif du resource indicator (audience JWT) d'un endpoint org :
    `https://<slug>.{mcp,share}.<D>/mcp`, `<D>` = domaine de projet courant."""
    d = re.escape(config.project_domain())
    return re.compile(rf"^https://([a-z0-9]([a-z0-9-]*[a-z0-9]))\.(?:mcp|share)\.{d}/mcp/?$")


def valid_org_audience(aud: object) -> bool:
    """Un `aud` de token est-il le resource indicator d'un endpoint org PUBLIÉ ?
    (ADR 0032 barreau 4, #44). Vérifie le motif `<slug>.mcp.<D>/mcp` PUIS que le
    projet existe et est en `mcp_access='org'`. **Fail-closed** : toute erreur (DB
    indispo) → False (on rejette plutôt que d'accepter une audience non prouvée)."""
    if not isinstance(aud, str):
        return False
    m = _org_aud_re().match(aud)
    if not m:
        return False
    try:
        from . import db
        proj = db.get_project_by_mcp_slug(m.group(1))
        return bool(proj and proj.get("mcp_access") == "org")
    except Exception as e:  # noqa: BLE001
        logger.warning("valid_org_audience(%s) failed (fail-closed): %s", aud, type_de(e))
        return False


# Tools datastore exposables sur un endpoint `secret` opt-in — visibilité COUPLÉE au
# flag `mcp_expose_datastore` (#193 : le flag rendait le datastore résolvable au CALL
# mais jamais visible au `tools/list`). Lecture par défaut, écriture en opt-in séparé.
DATASTORE_READ_TOOLS = frozenset({"data_list_datastores", "data_rows"})
DATASTORE_WRITE_TOOLS = frozenset({"data_write", "data_set_schema"})

# Pages du projet (`oto_doc` en LECTURE), même couplage flag↔visibilité que le
# datastore : sans l'opt-in `mcp_expose_docs`, le tool est RETIRÉ de la liste au lieu
# d'y figurer et d'échouer à chaque appel (feedback #310).
DOCS_READ_TOOLS = frozenset({"oto_doc"})
# Jamais servis sans `sub`, quoi que porte l'allowlist du preset : `oto_search` balaie
# des sources qui débordent le projet, `oto_doc_app` est une surface de rendu qui n'a
# pas de chemin anonyme. Les laisser listés = un outil qui plante à 100 % chez le
# destinataire (le symptôme même de #310). `oto_call` et `oto_tool_schema` atteignent le
# catalogue entier par son nom : ils exigent un compte, une liste ne les ouvre pas.
NEVER_ANON_TOOLS = frozenset({"oto_search", "oto_doc_app", "oto_call", "oto_tool_schema"})


@dataclass(frozen=True)
class AnonContext:
    """Contexte d'un endpoint MCP anonyme résolu pour la requête courante."""
    project_id: int
    org_id: Optional[int]          # org propriétaire (résolution de credential) ; None si projet user-owned legacy
    tools: frozenset               # allowlist figée du preset (les seuls tools exposés)
    datastore_exposed: bool = False  # opt-in `secret` : data_* LECTURE sous l'org, scopé aux tableaux LIÉS au projet
    datastore_writable: bool = False  # opt-in additionnel : écriture (data_write/data_set_schema)
    docs_exposed: bool = False       # opt-in `secret` : oto_doc en LECTURE, scopé aux pages DU projet


# Contexte anonyme de la REQUÊTE. Le SDK MCP traite chaque message dans le contexte de la
# requête HTTP qui l'apporte, et le threadpool des outils sync le copie : aucun repli par
# session n'est nécessaire.
_CTX: contextvars.ContextVar[Optional[AnonContext]] = contextvars.ContextVar(
    "oto_anon_ctx", default=None)

# Une session MCP ouverte sur l'endpoint d'un projet ne sert que ce projet :
# `Mcp-Session-Id` → id du projet, écrit quand la réponse rend l'identifiant, relu à
# chaque requête (`HostDispatch._http`). Bornée par le plus anciennement servi : une
# entrée évincée est une session inconnue, que le client rouvre.
_PROJET_DE_SESSION: dict[str, int] = {}
_CAP = 100_000


def _lier_session(sid: str, project_id: int) -> None:
    _PROJET_DE_SESSION.pop(sid, None)
    _PROJET_DE_SESSION[sid] = project_id
    while len(_PROJET_DE_SESSION) > _CAP:
        del _PROJET_DE_SESSION[next(iter(_PROJET_DE_SESSION))]


def _session_admise(sid: str, project_id: Optional[int]) -> bool:
    """La session `sid` a-t-elle été ouverte sur l'endpoint de ce projet ? `None` = un hôte
    qui n'est pas celui d'un projet publié : toute session y passe, sauf celle d'un projet."""
    lie = _PROJET_DE_SESSION.get(sid)
    if lie != project_id:
        logger.warning("session MCP refusée : ouverte pour le projet %s, présentée pour le "
                       "projet %s (session %s)", lie, project_id, journal_secrets.mask(sid))
        return False
    if lie is not None:
        _lier_session(sid, lie)     # la plus récemment servie, évincée en dernier
    return True


def _liant_la_session(send, project_id: int):
    """`send` qui retient l'identifiant de session que la réponse d'ouverture rend."""
    async def _send(message):
        if message["type"] == "http.response.start":
            sid = Headers(raw=message.get("headers") or []).get("mcp-session-id")
            if sid:
                _lier_session(sid, project_id)
        await send(message)
    return _send


# ── Rate-limit anti-abus (endpoint anonyme public, ADR 0032 barreau 3) ───────
# Un endpoint anonyme est ouvert au monde et consomme le quota/les clés de l'org
# propriétaire → token-bucket in-memory par (IP, projet). Pas une barrière de sécu
# (contournable par rotation d'IP) mais un garde-fou contre le hammering trivial ;
# le vrai plafond de coût reste le quota de la clé d'org. Défauts généreux (une
# session MCP = plusieurs requêtes : initialize + list + N calls). Tunables par env.
def _rate_per_min() -> float:
    try:
        return float(os.environ.get("OTO_ANON_RATE_PER_MIN", "120"))
    except ValueError:
        return 120.0


def _rate_burst() -> float:
    try:
        return float(os.environ.get("OTO_ANON_RATE_BURST", "60"))
    except ValueError:
        return 60.0


# key (ip, project_id) -> (tokens, last_ts). Borné (éviction du plus ancien).
_BUCKETS: dict[tuple[str, int], tuple[float, float]] = {}
_BUCKETS_CAP = 50_000


def _check_bucket(key: tuple[str, int], now: float) -> bool:
    """True = requête autorisée (jette un jeton). Refill continu au taux `per_min`,
    plafonné à `burst`. Now injecté → testable sans horloge réelle."""
    per_sec = _rate_per_min() / 60.0
    burst = _rate_burst()
    tokens, last = _BUCKETS.get(key, (burst, now))
    tokens = min(burst, tokens + (now - last) * per_sec)
    if tokens < 1.0:
        _BUCKETS[key] = (tokens, now)
        return False
    _BUCKETS[key] = (tokens - 1.0, now)
    while len(_BUCKETS) > _BUCKETS_CAP:
        del _BUCKETS[next(iter(_BUCKETS))]
    return True


def _client_ip(scope, headers: dict) -> str:
    """IP réelle du client derrière Cloudflare/Caddy, pour la clé de rate-limit.

    La RÈGLE (proxies de confiance, ordre des en-têtes) vit dans `client_trace.pick_ip`
    — partagée avec la trace de consentement et le relais d'autorisation, qui répondent
    à la même question depuis un autre transport.
    Ici on ne fait que traduire les en-têtes ASGI (octets) et donner à l'absence son
    nom local : `"unknown"`, une clé de seau comme une autre, jamais `None`.
    """
    def _texte(nom: bytes):
        brut = headers.get(nom)
        return brut.decode("latin-1") if brut else None

    client = scope.get("client")
    return client_trace.pick_ip(_texte(b"cf-connecting-ip"),
                                _texte(b"x-forwarded-for"),
                                client[0] if client else None) or "unknown"


async def _send_html(send, body: str, status: int = 200) -> None:
    data = body.encode("utf-8")
    # max-age court : l'UI navigable reflète des données live (datastore/docs) → pas de
    # cache long qui montrerait du périmé. Private + Referrer-Policy : la page porte l'URL
    # du projet (qui peut inclure un slug secret) et un jeton, ne doit pas être cachée
    # en cache partagé ni laisser fuir le Referer. nosniff + X-Frame-Options : aucun
    # front (nôtre ou d'un tenant) n'embarque cette page en iframe — vérifié (oto-backend#565).
    # CSP : ce que `share_ui` charge, et rien d'autre (`entetes_securite`).
    from .entetes_securite import CSP_PROJET_PUBLIE
    await send({"type": "http.response.start", "status": status,
                "headers": [(b"content-type", b"text/html; charset=utf-8"),
                            (b"cache-control", b"private, max-age=60"),
                            (b"referrer-policy", b"no-referrer"),
                            (b"x-content-type-options", b"nosniff"),
                            (b"x-frame-options", b"DENY"),
                            (b"content-security-policy",
                             CSP_PROJET_PUBLIE.encode("ascii"))]})
    await send({"type": "http.response.body", "body": data})


def _offset_from_query(scope) -> int:
    """Offset de pagination (`?offset=`) d'une page de tableau. Défensif → 0 sur absence/erreur."""
    from urllib.parse import parse_qs
    try:
        vals = parse_qs((scope.get("query_string") or b"").decode("latin-1")).get("offset", ["0"])
        return max(0, int(vals[0]))
    except (ValueError, IndexError):
        return 0


async def _send_suspendu(send) -> None:
    """L'org qui publie le projet est SUSPENDUE (`org_suspension`) : l'endpoint n'est
    plus servi, ni le MCP ni l'UI navigable. Le porteur est un tiers sans compte : ni
    le motif ni le chemin de levée ne lui sont dus."""
    from . import org_suspension
    body = json.dumps({"error": org_suspension.CODE,
                       "message": "Ce projet publié n'est plus servi : l'espace qui le "
                                  "publie est suspendu."}).encode()
    await send({"type": "http.response.start", "status": 403,
                "headers": [(b"content-type", b"application/json"),
                            (b"cache-control", b"no-store")]})
    await send({"type": "http.response.body", "body": body})


async def _send_session_inconnue(send) -> None:
    """La réponse du SDK MCP à un `Mcp-Session-Id` qu'il ne connaît pas, à l'octet près :
    le client rouvre une session."""
    body = (b'{"jsonrpc":"2.0","id":null,'
            b'"error":{"code":-32600,"message":"Session not found"}}')
    await send({"type": "http.response.start", "status": 404,
                "headers": [(b"content-type", b"application/json"),
                            (b"content-length", str(len(body)).encode("ascii"))]})
    await send({"type": "http.response.body", "body": body})


async def _send_non_publie(send) -> None:
    """Aucun projet servi à cette adresse — la même réponse que le nom soit inconnu,
    dépublié, archivé ou d'un mode en pause."""
    body = json.dumps({"error": "not_found",
                       "message": "Aucun projet publié à cette adresse."}).encode()
    await send({"type": "http.response.start", "status": 404,
                "headers": [(b"content-type", b"application/json"),
                            (b"cache-control", b"no-store")]})
    await send({"type": "http.response.body", "body": body})


async def _send_indisponible(send) -> None:
    body = json.dumps({"error": "unavailable",
                       "message": "Service momentanément indisponible. Réessaie."}).encode()
    await send({"type": "http.response.start", "status": 503,
                "headers": [(b"content-type", b"application/json"),
                            (b"cache-control", b"no-store"), (b"retry-after", b"5")]})
    await send({"type": "http.response.body", "body": body})


async def _send_429(send) -> None:
    body = json.dumps({"error": "rate_limited",
                       "message": "Trop de requêtes sur cet endpoint anonyme. Réessaie plus tard."}).encode()
    await send({"type": "http.response.start", "status": 429,
                "headers": [(b"content-type", b"application/json"),
                            (b"retry-after", b"30")]})
    await send({"type": "http.response.body", "body": body})


def current_anon_context() -> Optional[AnonContext]:
    """Contexte anonyme de la requête courante, ou None (endpoint authentifié)."""
    return _CTX.get()


def current_anon_org() -> Optional[int]:
    """Org propriétaire de l'endpoint anonyme courant (seam pour `access.current_org(None)`)."""
    ctx = current_anon_context()
    return ctx.org_id if ctx else None


def current_allowlist() -> Optional[frozenset]:
    """Allowlist figée du preset anonyme courant, ou None (pas d'endpoint anonyme).

    Quand le datastore est exposé (opt-in `secret`), les tools data_* de LECTURE — et
    d'ÉCRITURE si l'opt-in write est posé — sont ajoutés à l'allowlist : sinon le flag
    rendait le datastore RÉSOLVABLE au call mais jamais VISIBLE au `tools/list`
    (découplage corrigé, #193)."""
    ctx = current_anon_context()
    if ctx is None:
        return None
    allow = ctx.tools - NEVER_ANON_TOOLS
    if ctx.datastore_exposed and ctx.org_id is not None:
        allow = allow | DATASTORE_READ_TOOLS
        if ctx.datastore_writable:
            allow = allow | DATASTORE_WRITE_TOOLS
    allow = (allow | DOCS_READ_TOOLS) if ctx.docs_exposed else (allow - DOCS_READ_TOOLS)
    return allow


def current_anon_datastore_exposed() -> bool:
    """L'endpoint anonyme/secret courant expose-t-il le datastore de l'org (opt-in) ?
    False hors endpoint anonyme (seam pour les tools data_*)."""
    ctx = current_anon_context()
    return bool(ctx and ctx.datastore_exposed and ctx.org_id is not None)


def current_anon_docs_exposed() -> bool:
    """L'endpoint anonyme/secret courant expose-t-il les PAGES du projet (opt-in) ?
    False hors endpoint anonyme (seam pour la capacité `oto_doc`)."""
    ctx = current_anon_context()
    return bool(ctx and ctx.docs_exposed)


def current_anon_datastore_writable() -> bool:
    """L'endpoint courant autorise-t-il l'ÉCRITURE du datastore (opt-in séparé de la
    lecture, #193) ? Toujours False si le datastore n'est pas exposé."""
    ctx = current_anon_context()
    return bool(ctx and ctx.datastore_exposed and ctx.datastore_writable
                and ctx.org_id is not None)


def current_anon_project_id() -> Optional[int]:
    """Projet de l'endpoint anonyme courant — seam pour scoper le datastore exposé aux
    tableaux LIÉS au projet (jamais tout le datastore de l'org). None hors endpoint anonyme."""
    ctx = current_anon_context()
    return ctx.project_id if ctx else None


def _nom_d_hote(host: str) -> str:
    """Le nom seul : minuscules, sans port ni point final."""
    return (host or "").split(":")[0].strip().lower().rstrip(".")


def _nom_de_projet(host: str) -> bool:
    """Ce Host est-il dans la zone des projets (`*.{mcp,share}.<D>`), quel que soit le
    nombre d'étiquettes ? Structurel, sans lecture en base."""
    return _nom_d_hote(host).endswith(_suffixes())


def hote_de_projet(host: str) -> Optional[str]:
    """L'hôte normalisé (minuscules, sans port) s'il a la FORME d'un endpoint de projet
    (`<slug>.{mcp,share}.<D>`, slug au motif de `_org_aud_re`), sinon None. Purement
    structurel — ne lit pas la base : c'est `HostDispatch` qui prouve le projet."""
    h = _nom_d_hote(host)
    return h if _org_aud_re().match(f"https://{h}/mcp") else None


def _slug_from_host(host: str) -> Optional[str]:
    h = _nom_d_hote(host)
    for suffix in _suffixes():
        if h.endswith(suffix):
            slug = h[: -len(suffix)]
            # Un seul label (pas de point) : `x.y.mcp.<D>` n'est pas un slug de projet.
            return slug if slug and "." not in slug else None
    return None


def _is_share_host(host: str) -> bool:
    """True si le Host est sur le domaine de PARTAGE navigable (`.share.<D>`) — la racine
    y sert l'UI et le MCP vit au path `/mcp` ; sur `.mcp.<D>` le MCP est à la racine."""
    return _nom_d_hote(host).endswith(f".share.{config.project_domain()}")


def _connect_url(host: str) -> str:
    """URL à brancher dans Claude. `.share.<D>` = path `/mcp` explicite (la racine est
    l'UI navigable) ; `.mcp.<D>` = URL nue (MCP servi à la racine, rétro-compat)."""
    base = f"https://{host}"
    return f"{base}/mcp" if _is_share_host(host) else base


def _org_suspendue(org_id: int) -> bool:
    from . import org_suspension
    return bool(org_suspension.etat(org_id))


def resolve_project(host: str) -> Optional[dict]:
    """Projet publié pour ce Host, ou None (host canonique / slug inconnu / dé-publié).
    Pas de cache : la requête est indexée et le trafic anonyme faible ; une dé-publication
    (unpublish) prend effet immédiatement (pas de fuite d'un endpoint retiré). Base
    illisible → l'erreur remonte : elle ne se confond pas avec un slug inconnu."""
    slug = _slug_from_host(host)
    if slug is None:
        return None
    from . import db
    return db.get_project_by_mcp_slug(slug)


async def resolve_project_async(host: str) -> Optional[dict]:
    """`resolve_project` hors de la boucle — appelé sur CHAQUE requête HTTP (`HostDispatch`),
    donc jamais un SQL synchrone dans la boucle. Un host sans slug (le canonique, le cas
    le plus courant) ne lit rien : il ne paie pas le saut de thread."""
    if _slug_from_host(host) is None:
        return None
    return await run_in_threadpool(resolve_project, host)


def _root_to_mcp(scope: dict) -> dict:
    """Réécrit le chemin RACINE `/` (ou vide) vers `/mcp` — le MCP d'un sous-domaine
    dédié est servi à la racine. Copie le scope (jamais de mutation partagée). Les
    chemins propres (OAuth, well-known, /mcp) ne matchent pas `/` → renvoyés tels quels."""
    if scope.get("path") in ("", "/"):
        return {**scope, "path": "/mcp", "raw_path": b"/mcp"}
    return scope


# ── App ASGI racine : dispatch par Host (anonyme vs authentifié) ─────────────
class HostDispatch:
    """App ASGI racine. Compose les lifespans des DEUX faces du registre MCP (chacune
    a son session-manager streamable_http à démarrer ; fastmcp compte les entrées dans
    le lifespan du serveur qu'elles partagent) et route chaque requête HTTP par
    Host. Lit le Host sans consommer le body → n'altère jamais le streaming /mcp."""

    def __init__(self, authed_app, anon_app):
        self.authed = authed_app
        self.anon = anon_app

    async def __call__(self, scope, receive, send):
        t = scope.get("type")
        if t == "lifespan":
            return await self._lifespan(scope, receive, send)
        if t != "http":
            return await self.authed(scope, receive, send)
        return await self._http(scope, receive, send)

    async def _lifespan(self, scope, receive, send):
        """Compose les lifespans des deux apps (pattern ASGI standard) : entre dans
        les deux `lifespan_context` au startup, en sort au shutdown."""
        async with contextlib.AsyncExitStack() as stack:
            message = await receive()
            assert message["type"] == "lifespan.startup"
            try:
                await stack.enter_async_context(
                    self.authed.router.lifespan_context(self.authed))
                await stack.enter_async_context(
                    self.anon.router.lifespan_context(self.anon))
            except Exception as e:  # noqa: BLE001
                await send({"type": "lifespan.startup.failed", "message": str(e)})
                raise
            await send({"type": "lifespan.startup.complete"})
            message = await receive()
            assert message["type"] == "lifespan.shutdown"
        await send({"type": "lifespan.shutdown.complete"})

    async def _http(self, scope, receive, send):
        headers = dict(scope.get("headers") or [])
        host = headers.get(b"host", b"").decode("latin-1")
        try:
            proj = await resolve_project_async(host)
        except Exception as e:  # noqa: BLE001 — base illisible : refusé, jamais aiguillé
            logger.warning("résolution du projet publié impossible : %s", type_de(e))
            return await _send_indisponible(send)
        if proj is None and _nom_de_projet(host):
            return await _send_non_publie(send)
        # Lu comme le SDK le lit (la PREMIÈRE valeur d'un en-tête répété) : la session
        # vérifiée ici est celle qu'il sert.
        sid = Headers(scope=scope).get("mcp-session-id")
        if sid and not _session_admise(sid, int(proj["id"]) if proj else None):
            return await _send_session_inconnue(send)
        if proj is None:
            return await self.authed(scope, receive, send)
        send = _liant_la_session(send, int(proj["id"]))
        access_mode = proj.get("mcp_access")
        org_id = int(proj["owner_id"]) if proj.get("owner_type") == "org" else None

        if access_mode in ("anonymous", "secret"):
            # Garde-fou anti-abus : token-bucket par (IP, projet) — AVANT TOUT TRAVAIL, y
            # compris le rendu HTML ci-dessous (`share_ui.build_page`, le chemin le plus
            # coûteux : plusieurs lectures DB SYNCHRONES en threadpool sur un serveur
            # mono-loop). Vécu (oto-backend#561) : posée APRÈS la branche HTML, la garde ne
            # couvrait pas le chemin qu'elle existe pour couvrir — un ordre d'instructions,
            # pas une intention.
            if not _check_bucket((_client_ip(scope, headers), int(proj["id"])), time.monotonic()):
                return await _send_429(send)
            # Org SUSPENDUE (`org_suspension` ; un tenant désactivé suspend toutes ses
            # orgs) : ici aucun `sub`, donc aucune des gardes d'appel ne la verrait —
            # `activation_gate` laisse passer un appel sans compte, et l'UI lit la base
            # en direct. Tout l'endpoint se ferme, avant le moindre travail. Lecture en
            # threadpool : la liste en mémoire peut se relire en base. Une panne de
            # première lecture remonte (fail-closed, comme toutes les gardes).
            if org_id is not None and await run_in_threadpool(_org_suspendue, org_id):
                return await _send_suspendu(send)
            # `secret` = même chemin sans login que `anonymous` (aucun sub, credential de
            # l'org propriétaire) ; il n'en diffère QUE par l'annuaire (non listé) et un slug
            # non devinable — deux propriétés portées côté publication, transparentes ici.
            # Opt-ins d'exposition : UNE seule lecture du consentement du propriétaire,
            # dans `project_exposure` — le MÊME module que consulte la face web
            # (`share_ui.build_page`) plus bas. Les deux faces sont servies par cette
            # méthode, elles ne peuvent pas diverger sans que le seam le montre (#557).
            ds_exposed = project_exposure.datastore_exposed(proj)
            ds_writable = project_exposure.datastore_writable(proj)
            docs_exposed = project_exposure.docs_exposed(proj)
            ctx = AnonContext(int(proj["id"]), org_id,
                              frozenset(proj.get("mcp_tools") or []),
                              # opt-in datastore : honoré uniquement en `secret` (jamais
                              # `anonymous` public) — cf. set_project_mcp_publication.
                              datastore_exposed=ds_exposed,
                              datastore_writable=ds_writable,
                              docs_exposed=docs_exposed)
            # Le contexte est posé AVANT la face web : elle lit sous l'org propriétaire,
            # comme la face MCP (la politique de rédaction de cette org s'y applique, cf.
            # `share_ui._lignes_servies`). Rendue avant lui, la page lisait sans org et
            # servait en clair ce que l'org fait retirer.
            tok = _CTX.set(ctx)
            try:
                # Navigateur (GET, Accept: text/html) → UI NAVIGABLE server-side (lecture
                # seule) : la MÊME URL sert l'UI (racine + /procedures//data//docs) ET le
                # serveur MCP. `build_page` fait des lectures DB SYNC → threadpool (serveur
                # mono-loop ; le contexte y est copié). Il rend `(None, 0)` pour un path
                # non-UI (ex. GET /mcp) → on retombe sur le MCP ci-dessous.
                if (scope.get("method") == "GET"
                        and b"text/html" in headers.get(b"accept", b"").lower()):
                    from . import share_ui
                    html_out, status = await run_in_threadpool(
                        share_ui.build_page, proj, scope.get("path") or "/",
                        offset=_offset_from_query(scope), connect_url=_connect_url(host))
                    if html_out is not None:
                        return await _send_html(send, html_out, status)
                # Sur un sous-domaine DÉDIÉ, le MCP est servi à la RACINE : claude.ai/
                # Mistral POSTent l'initialize sur l'URL nue (`…mcp.oto.cx`, sans `/mcp`)
                # → on réécrit `/`→`/mcp`. Les routes OAuth/well-known (chemins propres)
                # ne sont pas `/` → intactes ; `/mcp` explicite marche toujours.
                return await self.anon(_root_to_mcp(scope), receive, send)
            finally:
                _CTX.reset(tok)

        if access_mode == "org" and org_id is not None:
            # Épingle l'org (réemploi du seam sous-domaine → garde d'appartenance
            # dans access.current_org). Servi par l'app AUTHENTIFIÉE (JWT requis).
            tok = session_org.set_subdomain_cv(org_id)
            try:
                return await self.authed(scope, receive, send)
            finally:
                session_org.reset_subdomain_cv(tok)

        return await self.authed(scope, receive, send)


# ── Garde-fou on-demand TLS (Caddy `ask`) ────────────────────────────────────
# Caddy émet un cert on-demand pour `<slug>.mcp.oto.cx` UNIQUEMENT si ce endpoint
# répond 200 → borne l'émission aux slugs de projets PUBLIÉS (anti-abus du rate-limit
# Let's Encrypt : un tiers qui martèle `random.mcp.oto.cx` ne déclenche aucun cert).
# Route NON authentifiée (appelée par Caddy en localhost), montée avant le gate JWT.
def make_routes():
    from starlette.responses import JSONResponse, PlainTextResponse
    from starlette.routing import Route

    async def _tls_check(request):
        domain = request.query_params.get("domain", "")
        try:
            proj = await resolve_project_async(domain)
        except Exception as e:  # noqa: BLE001 — base illisible : pas de certificat
            logger.warning("contrôle de certificat impossible : %s", type_de(e))
            return PlainTextResponse("unavailable", status_code=503)
        return (PlainTextResponse("ok") if proj is not None
                else PlainTextResponse("not published", status_code=404))

    async def _public_mcp_projects(request):
        """Annuaire PUBLIC des endpoints MCP anonymes (consommé par oto-websites,
        cross-origin → CORS *). Sans auth, sans donnée sensible (projets déjà publics)."""
        from . import db
        out = []
        try:
            for p in await run_in_threadpool(db.list_published_mcp_projects):
                slug = p.get("mcp_slug")
                if not slug:
                    continue
                out.append({"slug": slug, "name": p.get("name"),
                            "brief": (p.get("brief_md") or "")[:400],
                            "tools": list(p.get("mcp_tools") or []),
                            "url": f"https://{slug}.mcp.{config.project_domain()}"})
        except Exception as e:  # noqa: BLE001
            logger.warning("public mcp-projects list failed: %s", type_de(e))
        return JSONResponse({"projects": out},
                            headers={"Access-Control-Allow-Origin": "*",
                                     "Cache-Control": "public, max-age=120"})

    return [
        Route("/api/mcp/tls-check", _tls_check, methods=["GET"]),
        Route("/api/public/mcp-projects", _public_mcp_projects, methods=["GET"]),
    ]
