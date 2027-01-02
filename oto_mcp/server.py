"""FastMCP server exposing oto-cli connectors as MCP tools.

Transport : `streamable_http` uniquement (défaut) — gated par JWT Logto
(RFC 9728 : la metadata de ressource protégée annonce l'auth server au client).
Le transport `stdio` (local, sans auth) a été **retiré** le 2026-06-13 : oto-mcp
est toujours authentifié → la couche capacité (ADR 0009) suppose un sub résolu.
L'usage local passe par la CLI `oto`.

Wrappers autour des clients oto-cli. État par utilisateur stocké dans la
SQLite locale (cf. `db.py`) — aujourd'hui le cookie LinkedIn. Nouveaux
connecteurs : ajouter un module dans `oto_mcp/tools/` puis l'enregistrer
dans `tools/__init__.py`.

L'API REST `/api/*` (consommée par le frontend oto.ninja pour la page de
gestion de compte) partage le même JWTVerifier que `/mcp`.
"""
from __future__ import annotations

import asyncio
import logging
import os
import sys
import time

from fastmcp import FastMCP
from fastmcp.server.auth import RemoteAuthProvider
from fastmcp.server.auth.auth import AccessToken
from fastmcp.server.auth.providers.jwt import JWTVerifier
from pydantic import AnyHttpUrl
from starlette.concurrency import run_in_threadpool

from . import db, fin_d_appel, instructions, tenancy
from .api import routes as api_routes
from .config import require_env, mcp_audience_alts
from .tools import register_all
from .journal_erreurs import type_de
# Chargé au démarrage : il date le processus (un témoin de relève plus ancien ne vaut rien).
from .lecture_fichiers import releve  # noqa: F401

logger = logging.getLogger("oto_mcp")


class _IatGatedVerifier(JWTVerifier):
    """JWTVerifier qui rejette en plus tout token avec `iat < MIN_TOKEN_IAT`.

    Permet une déco globale "soft" : bumper l'env `MIN_TOKEN_IAT` à `now()`
    invalide tous les tokens en cours sans toucher à Logto. Les clients
    reçoivent un 401 + WWW-Authenticate et re-lancent l'OAuth dance.
    """

    # Registre d'émetteurs (ADR 0052 §3) : `iss → (tenant, verifier)`, le verifier
    # étant `None` pour le primaire — c'est nous. Défaut de CLASSE : une instance
    # construite hors `_build_verifier` (tests du chemin jeton d'API) route sur le
    # primaire, comme avant le registre. Jamais muté.
    _by_issuer: dict = {}

    def __init__(self, *args, min_iat: int = 0,
                 by_issuer: "dict | None" = None,
                 expected_audience: "str | None" = None,
                 alt_audiences: "frozenset[str]" = frozenset(), **kwargs) -> None:
        # Le parent est construit SANS check d'audience (`audience=None`) : on valide
        # l'audience nous-mêmes (canonique OU sous-domaine org publié, ADR 0032 §barreau 4).
        super().__init__(*args, **kwargs)
        self._min_iat = min_iat
        # Le drain `LOGTO_ENDPOINT_ALT` n'est plus un mécanisme à part : il est une
        # ENTRÉE de ce registre, sur le tenant `oto` (deux émetteurs, un tenant).
        self._by_issuer = dict(by_issuer or {})
        self._expected_audience = expected_audience
        # Audiences canoniques SECONDAIRES (coexistence multi-domaine, ex. mcp.oto.cx).
        # Vide = no-op → mcp.oto.ninja inchangé.
        self._alt_audiences = alt_audiences

    def _audience_ok(self, claims, slug: str = "") -> bool:
        """Canonique (`MCP_AUDIENCE`, DB-INDÉPENDANT → l'auth canonique ne casse jamais)
        OU resource indicator d'un endpoint org publié (`<slug>.mcp.oto.cx/mcp`, motif +
        existence en DB, fail-closed). Pas d'audience attendue configurée → pas de check."""
        if not self._expected_audience:
            return True
        aud = (claims or {}).get("aud")
        auds = aud if isinstance(aud, list) else [aud]
        if self._expected_audience in auds:
            return True
        alt = getattr(self, "_alt_audiences", frozenset())
        if alt and any(a in alt for a in auds):
            return True
        # Audience d'un host déclaré par le tenant DE CE JETON (binding strict).
        # ⚠️ `slug` est un PARAMÈTRE, pas un attribut d'instance : ce verifier est
        # unique et partagé par toutes les requêtes. Le porter sur `self` marcherait
        # aujourd'hui (rien n'attend entre la pose et la lecture) et casserait le jour
        # où ce chemin gagne un `await` — deux appels concurrents s'entrelaceraient et
        # une audience serait validée contre le tenant du VOISIN. Un tel bug
        # n'apparaît que sous charge et se lit comme un incident d'authentification.
        if any(_audience_of_declared_tenant(a, slug) for a in auds):
            return True
        from . import subdomain_project
        return any(subdomain_project.valid_org_audience(a) for a in auds)

    async def _verify_api_token(self, token):
        """Jeton d'API oto (`oto_…`, opaque) — la face MCP l'accepte comme la face REST.

        Un runtime NON INTERACTIF (Claude Tag dans Slack, une CI, un script) ne peut
        pas faire l'OAuth dance : sans ce chemin, il lui faut une app Logto dédiée,
        donc un compte machine orphelin, sans email ni dashboard — invisible et
        inconfigurable par son propriétaire. Ce jeton, lui, EST un vrai compte : créé
        et révoqué depuis le dashboard, il porte le `sub` de qui l'a émis.

        Un jeton PORTÉ (`scopes`) est refusé ici : son gate (`token_scopes.authorize`)
        raisonne sur méthode+chemin HTTP, notions absentes d'un appel MCP. L'accepter
        reviendrait à ignorer sa portée en silence — donc à l'élargir. Fail-closed.
        """
        if not token or not token.startswith("oto_"):
            return None
        # DB hors de la loop : un blip DB ne doit jamais geler le serveur mono-loop
        # (même raison que sur la face REST, vécu 2026-07-02).
        row = await run_in_threadpool(db.verify_api_token, token)
        if not row or row.get("scopes") is not None:
            return None
        sub = row["sub"]
        # `token_kind` (`user` / `delegation`) voyage avec le jeton : c'est ce qui dit, au
        # bord du protocole, qu'un appel est un travail du runner et non une personne
        # (`tool_alias.prefix_for` lui sert les noms canoniques de son allowlist).
        # `token_id` avec lui : le journal nomme le jeton employé (`calllog.poser_emetteur`,
        # otomata-tech/oto#187) — il était perdu ici, donc NULL sur 100 % des appels MCP.
        return AccessToken(token=token, client_id="oto_api_token", scopes=[],
                           subject=sub, claims={"sub": sub,
                                                "token_id": row.get("token_id"),
                                                "token_kind": row.get("token_kind"),
                                                # Verrou d'org d'un jeton de délégation,
                                                # posé par `middleware/verrou_org.py`.
                                                "job_id": row.get("job_id"),
                                                "verrou_org": row.get("verrou_org"),
                                                "verrou_org_id": row.get("verrou_org_id"),
                                                # Sa date de création : la garde
                                                # d'identité la juge (`session_revoquee`).
                                                "cree_le": row.get("cree_le")})

    def _route(self, token) -> tuple:
        """`(slug du tenant, verifier)` pour ce jeton — sélection par le claim `iss`,
        **non vérifié** (ADR 0052 §3).

        Le claim ne sert qu'à CHOISIR : le verifier retenu revalide ensuite l'émetteur
        pour de vrai (signature contre SON JWKS + `iss` byte-à-byte). Un jeton forgé
        qui revendique l'émetteur d'un tenant tiers est donc rejeté par le verifier de
        ce tenant, pas accepté par le nôtre. `iss` absent, malformé ou inconnu retombe
        sur le primaire — qui le rejettera aussi.
        """
        entry = self._by_issuer.get(tenancy.unverified_issuer(token) or "")
        return entry if entry is not None else (tenancy.primary_slug(), None)

    def _qualified(self, result, slug: str):
        """Le point où un jeton devient un sub — l'UNIQUE endroit de la chaîne de
        vérification (les faces MCP et REST partagent cette instance).

        Tenant `oto` : le résultat ressort **tel quel**, byte pour byte. Ce n'est pas
        une optimisation — l'AAD du coffre dérive du sub, donc qualifier le sub du
        tenant `oto` rendrait tous les credentials existants indéchiffrables.
        """
        if slug == tenancy.primary_slug():
            return result
        claims = dict(getattr(result, "claims", None) or {})
        sub = claims.get("sub")
        if not isinstance(sub, str) or not sub:
            return result       # pas de sub ⟹ pas d'identité, donc rien à qualifier
        claims["sub"] = tenancy.qualify(slug, sub)
        return result.model_copy(update={"claims": claims, "subject": claims["sub"]})

    async def verify_token(self, token):
        # Jeton d'API `oto_` : son sub sort de la DB, où il a été écrit DÉJÀ qualifié
        # (c'est un vrai compte). Le re-qualifier le préfixerait deux fois.
        api = await self._verify_api_token(token)
        if api is not None:
            return api
        slug, verifier = self._route(token)
        if verifier is None:
            result = await super().verify_token(token)
        else:
            try:
                result = await verifier.verify_token(token)
            except Exception as e:  # noqa: BLE001
                # Toujours un 401 (rien ne passe sur une vérification qui a levé), mais
                # DIT : une panne JWKS de tenant faisait une vague de 401 sans une ligne
                # (#424, verdict C). Le type seul : le message d'une erreur de
                # vérification peut recopier le jeton.
                logger.warning("vérification du jeton du tenant %s en échec (%s) — 401",
                               slug, type_de(e))
                result = None
        if not result:
            return None
        claims = getattr(result, "claims", None) or {}
        # Le tenant retenu voyage jusqu'au check d'audience — il n'est PAS relu du
        # jeton (ce serait déclaratif) : c'est celui dont le verifier vient de valider
        # la signature. Porté par l'appel, jamais par l'instance, qui est partagée.
        if not self._audience_ok(claims, slug):
            logger.info("audience reject aud=%r", claims.get("aud"))
            return None
        if self._min_iat > 0:
            iat = claims.get("iat") or 0
            if iat < self._min_iat:
                logger.info(f"iat-gate reject sub={claims.get('sub')} iat={iat} < min_iat={self._min_iat}")
                return None
        # Qualification EN DERNIER : un jeton recalé par l'audience ou l'iat ne doit
        # jamais avoir produit de sub.
        return self._qualified(result, slug)


def _audience_of_declared_tenant(aud, slug: str = "") -> bool:
    """L'audience canonique d'un host déclaré par le tenant **DU JETON**.

    Le binding complet est `host → tenant → (AS, audience)`, et il est **STRICT** :
    l'audience d'un partenaire n'est acceptée que si le jeton relève de CE partenaire.
    Un jeton du tenant primaire portant l'audience d'un partenaire est refusé — sinon
    « servi sur son domaine » ne voudrait rien dire de plus que « servi ».

    Trois conditions, toutes nécessaires : le host est réclamé par une ligne `tenants`
    (écrite à la main, jamais devinée) ; le chemin est exactement `/mcp` — déclarer un
    domaine ne consent qu'à son endpoint, pas au domaine entier ; et le tenant de ce
    host est celui du jeton.

    ⚠️ **Ce cran s'active tout seul, sans interrupteur — et c'est voulu.** Il ne peut
    rien accepter tant qu'aucune ligne ne porte de host (l'état d'aujourd'hui), donc il
    est inerte. Et tant que `MCP_AUDIENCE_ALT` porte l'audience d'un partenaire, elle
    est servie à tout le monde **avant** d'arriver ici (`_audience_ok` teste les alts
    en premier) : la transition reste douce. **Le retrait de cette variable EST
    l'activation du cran strict** — pas un drapeau à basculer, pas un second
    déploiement, juste une ligne d'environnement qui disparaît. Un drapeau se serait
    ajouté à la liste des choses à ne pas oublier ; celui-ci s'oublie tout seul.
    """
    if not isinstance(aud, str) or not aud:
        return False
    from urllib.parse import urlparse
    from . import tenancy
    parsed = urlparse(aud.rstrip("/"))
    if parsed.scheme != "https" or parsed.path != "/mcp":
        return False
    host = (parsed.hostname or "").lower()
    if not host:
        return False
    entry = tenancy.current().for_host(host)
    # Le tenant du host DOIT être celui du jeton. `slug` vient de la sélection par
    # `iss` (déjà revalidée par le verifier retenu), donc il n'est pas déclaratif.
    return entry is not None and entry.slug == slug


def _registry_and_issuers() -> "tuple[tenancy.IssuerRegistry, dict]":
    """`(registre, by_issuer)` depuis l'env + la base — la construction PARTAGÉE
    entre le boot (`_build_verifier`) et le rechargement à chaud
    (`reload_tenant_registry`). Une seule écriture de cette logique : un reload qui
    la recopierait divergerait au premier tenant ajouté au boot seulement.
    """
    logto_endpoint = require_env("LOGTO_ENDPOINT").rstrip("/")
    issuer = f"{logto_endpoint}/oidc"
    alt = os.environ.get("LOGTO_ENDPOINT_ALT", "").strip().rstrip("/")
    drains = [f"{alt}/oidc"] if alt else []
    registry = tenancy.IssuerRegistry(
        tenancy.build(issuer, drain_issuers=drains, tenants=tenancy.load_tenants(),
                      primary_tool_prefix=tenancy.load_primary_tool_prefix()))
    by_issuer: dict = {}
    for entry in registry.entries():
        if entry.issuer == issuer:
            by_issuer[entry.issuer] = (entry.slug, None)   # le primaire, c'est nous
            continue
        # audience=None : la validation d'audience reste faite par `_audience_ok`,
        # uniformément sur tous les tenants (le cran par tenant est le lot L3).
        # Logto self-hosted signe en ES384 (vérifié sur /oidc/jwks).
        by_issuer[entry.issuer] = (entry.slug, JWTVerifier(
            jwks_uri=entry.jwks_uri, issuer=entry.issuer,
            audience=None, algorithm="ES384"))
    return registry, by_issuer


# Le verifier VIVANT du process — posé par `_build_verifier`, lu par le reload à
# chaud. None tant que le serveur n'est pas construit (tests, scripts hors serveur).
_VERIFIER: "_IatGatedVerifier | None" = None


def reload_tenant_registry() -> dict:
    """Recharge le registre d'émetteurs depuis la base, SANS redémarrer (ADR 0052 B4,
    la moitié « prise d'effet » du provisionnement — déclarer reste un runbook).

    Deux écritures, dans cet ordre, toutes deux des swaps de référence (atomiques
    sous CPython — aucun lecteur ne voit un état intermédiaire) :

    1. `tenancy.install(registre_neuf)` — classification des subs, hosts, préfixes
       d'outils, découverte OAuth : tout ce qui lit `tenancy.current()` par requête.
    2. `verifier._by_issuer = dict_neuf` — les émetteurs ACCEPTÉS : c'est le swap
       qui éteint le verdict `pending_restart` (les jetons du tenant passent).

    Échec de lecture (base, env) ⟹ l'exception REMONTE et rien n'est écrit : le
    process garde le registre d'avant, entier — jamais un registre à moitié posé.
    """
    registry, by_issuer = _registry_and_issuers()
    tenancy.install(registry)
    verifier_updated = False
    if _VERIFIER is not None:
        _VERIFIER._by_issuer = dict(by_issuer)
        verifier_updated = True
    logger.info("registre d'émetteurs RECHARGÉ : %s (verifier %s)",
                {iss: slug for iss, (slug, _) in by_issuer.items()},
                "mis à jour" if verifier_updated else "absent — process sans serveur")
    return {"tenants": sorted({e.slug for e in registry.entries()}),
            "issuers": len(by_issuer), "verifier_updated": verifier_updated}


def routes_rest(verifier, mcp_instance=None) -> list:
    """Les routes REST que CE processus sert, dans l'ordre de montage — la source unique
    du montage (`main`) et du document que la CI dérive sans serveur pour juger le
    contrat des consommateurs (#966). Deux listes qui divergeraient feraient juger un
    document que personne ne sert.

    En tête, le garde-fou on-demand TLS (ADR 0032) : Caddy appelle
    `/api/mcp/tls-check?domain=` avant d'émettre un cert `<slug>.mcp.oto.cx` → 200
    seulement pour un projet publié. NON authentifié (appel localhost Caddy), avant le
    gate JWT. Puis l'API REST (`api/routes.py`)."""
    from . import subdomain_project
    return [*subdomain_project.make_routes(),
            *api_routes.make_routes(verifier, mcp_instance=mcp_instance)]


def _build_verifier() -> JWTVerifier:
    """JWT verifier partagé entre l'auth MCP et l'API REST — **registre d'émetteurs**
    (ADR 0052 §3).

    L'émetteur primaire vient de l'env (`LOGTO_ENDPOINT`) et porte le tenant `oto` :
    ce chemin est DB-indépendant, l'authentification canonique ne casse jamais sur un
    hoquet de base. `LOGTO_ENDPOINT_ALT` — la fenêtre de drain d'une bascule
    d'instance Logto — n'est plus un mécanisme à côté : c'est une **entrée du
    registre**, sur le même tenant `oto` (deux émetteurs, un tenant, sub nu des deux
    côtés). Les tenants TIERS viennent de la base, avec leur slug et leur JWKS.
    """
    audience = require_env("MCP_AUDIENCE")
    logto_endpoint = require_env("LOGTO_ENDPOINT").rstrip("/")
    issuer = f"{logto_endpoint}/oidc"
    min_iat = int(os.environ.get("MIN_TOKEN_IAT", "0") or "0")
    registry, by_issuer = _registry_and_issuers()
    # Posé pour les consommateurs HORS chemin de vérification : l'attribution du
    # journal REST (`_claimed_sub`, qui décode sans vérifier) et la garde d'alias
    # (`db.users.migrate_sub`). Jamais pour décider d'une autorisation.
    tenancy.install(registry)
    logger.info("registre d'émetteurs : %s",
                {iss: slug for iss, (slug, _) in by_issuer.items()})
    global _VERIFIER
    _VERIFIER = _IatGatedVerifier(
        jwks_uri=f"{issuer}/jwks",
        issuer=issuer,
        audience=None,
        algorithm="ES384",
        min_iat=min_iat,
        by_issuer=by_issuer,
        expected_audience=audience,
        alt_audiences=mcp_audience_alts(),
    )
    return _VERIFIER


class TenantChallengeMiddleware:
    """Le `WWW-Authenticate` d'un 401 pointe le PRM à consulter. Sur un host servi
    POUR un autre tenant, il doit pointer le PRM de CE host (ADR 0052 L3).

    Pourquoi un middleware ASGI et pas un paramètre : le pointeur est figé à la
    construction de `RequireAuthMiddleware` (`resource_metadata_url`), qui ne voit
    pas la requête. Réécrire l'en-tête au vol est le seul endroit où le host est
    connu — et ça garde intact le reste de la chaîne d'auth.

    Deux gardes qui font que ce lot atterrit **inerte** :

    - on ne touche QUE les réponses **401** portant un `resource_metadata=` ;
    - et seulement si le host est **réclamé par un tenant**. Aucune ligne ne porte
      de host aujourd'hui, donc le registre rend `None` et rien n'est réécrit :
      l'octet servi est celui d'avant.

    Ne réécrit jamais l'émetteur annoncé dans le challenge : c'est le PRM pointé qui
    le porte, et lui suit déjà le host (`auth.decouverte`). Une seule source.
    """

    _MARK = "resource_metadata="

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return
        host = ""
        for k, v in scope.get("headers") or ():
            if k == b"host":
                host = v.decode("latin-1").split(":")[0].strip().lower()
                break
        from . import tenancy
        entry = tenancy.current().for_host(host) if host else None
        if entry is None:                      # cas nominal — rien à faire
            await self.app(scope, receive, send)
            return

        async def _send(message):
            if message.get("type") == "http.response.start" and \
                    int(message.get("status") or 0) == 401:
                headers, changed = [], False
                for k, v in message.get("headers") or ():
                    if k.lower() == b"www-authenticate":
                        txt = v.decode("latin-1")
                        if self._MARK in txt:
                            txt = _point_challenge_at_host(txt, host)
                            v = txt.encode("latin-1")
                            changed = True
                    headers.append((k, v))
                if changed:
                    message = {**message, "headers": headers}
            await send(message)

        await self.app(scope, receive, _send)


def _point_challenge_at_host(challenge: str, host: str) -> str:
    """Réécrit l'URL de `resource_metadata=` du challenge sur `host`, en gardant le
    chemin annoncé (il porte le suffixe de la ressource, ex. `.../mcp`) — c'est le
    HOST qui est faux, jamais le chemin."""
    import re as _re

    def _swap(m):
        url = m.group(1)
        path = url.split("://", 1)[-1]
        path = path[path.find("/"):] if "/" in path else ""
        return f'resource_metadata="https://{host}{path}"'

    return _re.sub(r'resource_metadata="([^"]+)"', _swap, challenge)


def _build_auth(verifier: JWTVerifier) -> RemoteAuthProvider:
    """Valider les JWTs Logto, et annoncer Logto LUI-MÊME comme serveur d'autorisation
    (`auth.decouverte`) : le client s'y inscrit par CIMD et y obtient ses jetons. Les
    routes de PRM sensibles au host masquent celles-ci (montées avant, cf. `main`) ;
    ces valeurs-ci ne restent servies que derrière elles."""
    from .auth import decouverte
    from .auth.entree_mcp import FournisseurOto
    # `FournisseurOto` : le `RemoteAuthProvider` de fastmcp, dont le backend lit l'état
    # d'entrée du compte sur `POST /mcp` et rend le 401 d'un jeton émis avant la
    # fermeture des sessions de son compte (`auth.entree_mcp`).
    return FournisseurOto(
        token_verifier=verifier,
        authorization_servers=[AnyHttpUrl(decouverte.emetteur_primaire())],
        base_url=require_env("OTO_MCP_PUBLIC_URL").rstrip("/"),
        scopes_supported=decouverte.SCOPES,
        resource_name=decouverte.RESOURCE_NAME,
    )


# Plus de bootstrap SOPS→platform_keys au boot (oto-mcp#12) : la DB (coffre
# `platform_keys`) est la SEULE source des clés plateforme. Poser/roter une clé =
# surface admin (REST `/api/admin/platform-keys` ou meta-tool MCP), jamais SOPS.
# La lib de connecteurs ne lit aucun secret (oto-core v1.148.0) : chaque clé lui est
# passée par le serveur.

_SERVER_INSTRUCTIONS = instructions.render()

# Clés du relevé d'appel (`session_org.note_call_trace`) versées dans les args du
# journal. Liste FERMÉE : le relevé est un seam de service interne, il ne doit pas
# devenir une porte par laquelle n'importe quel état de résolution finit journalisé.
#
# Les deux clés ajoutées le 12/08 sont l'EMPREINTE d'un run (chantier du run, lot J2 ;
# ADR 0055-D10 / 0058-D1 : « le gel des versions EST l'empreinte du run ») — ce qui
# manquait pour qu'un déroulé soit reproductible :
#   • `doctrine_version` — la VERSION de la procédure exécutée, résolue par `run_start`
#     (`runs.doctrine` ne porte qu'un slug, or les procédures sont versionnées) ;
#   • `instance` — le ref de l'instance de connecteur RÉSOLUE pour l'appel
#     (`instance_refs`), c'est-à-dire quel credential a réellement servi. Le journal
#     enregistre l'appel, pas ce qu'il a résolu : `_instance=`/`_account=` sont retirés
#     des args par `CallContextMiddleware` (le plus externe) AVANT que `ToolCallLogger`
#     ne journalise, et une résolution sans jeton ne laisse aucune trace du tout.
#     ⚠️ **Aucun seam ne l'alimente encore** : le point d'écriture est la sortie de
#     `access.resolve_credential` (le résolveur unique, ADR 0024) — une ligne
#     `session_org.note_call_trace(instance=<ref de la ligne gagnante>)`. Tant qu'elle
#     n'y est pas, cette clé n'apparaît dans AUCUNE ligne de journal : ne rien bâtir
#     dessus sans avoir vérifié qu'elle se remplit.
#
# `readonly_forced` (#658, 02/09/2026) — les colonnes VERROUILLÉES qu'un appel a
# remplacées de force, avec la ligne et la valeur d'avant. C'est la SEULE trace du
# geste, tranchée comme telle : pas de colonne de plus sur la ligne. ⚠️ Le journal ne
# remonte qu'à ~35 jours, donc la trace disparaît alors que la valeur forcée reste —
# la question a été posée et fermée en connaissance de cause. Le « qui » n'est pas
# répété ici : le sink stampe déjà `sub` et `org_id`.
# `readonly_forced_bilan` (oto#139) — présent SEULEMENT quand le relevé ci-dessus est
# écrêté : `{relevees, total, plancher, geste_id?, historique}`. Sa présence dit que le
# compte des entrées est un plancher, et où lire le reste (`data_row_history`).
#
# `quantity` (21/08, facturation du partenaire) utilise le MÊME seam (`note_call_trace`) mais
# N'EST PAS dans cette liste : elle a SA PROPRE colonne (`tool_calls.quantity`),
# posée directement par `_calllog_sink` ci-dessous — voir ce bloc, pas ici. Même chose
# pour `provider_credits` (crédits déduits par le fournisseur, dans son unité) : sa
# colonne `tool_calls.provider_credits`, à côté de `quantity`, jamais dedans.
#
# `found_work_emails` / `found_personal_emails` / `found_phones` (11/09/2026, facturation
# du partenaire) — sur un relevé FullEnrich TERMINÉ, le nombre de CONTACTS du job où au moins
# une valeur de chaque sorte a été trouvée. Trois entiers, pas une colonne chacun : le
# métrage les lit par `org.usage.calls` (`found`, liste fermée
# `db.usage.BILLABLE_FOUND_ARGS`), aucune requête chaude ne les somme. Versés ici, ils
# rejoignent `args` APRÈS `truncated_args` — un entier n'y est de toute façon ni
# stringifié ni coupé. Ils facturent : `tools/meta._BILLING_TRACE_KEYS` les garde sur
# la ligne CIBLE d'un `oto_call`, jamais sur l'enveloppe.
#
# `apify_run_id` (11/10/2026, facturation du partenaire) — le run Apify dont l'appel
# relève le coût FINAL (`tools/apify.py`). C'est l'identité du JOB de la ligne : un run
# terminé relevé N fois trace N fois le même coût, et la lentille la sert comme
# `job_id` (liste fermée `db.usage.BILLABLE_JOB_ARGS`) pour qu'il ne se compte qu'une
# fois. Elle passe par le relevé et non par l'argument de l'appel, comme le fait
# FullEnrich (`enrichment_id`), parce que l'argument s'appelle `run_id` — un nom que
# d'autres outils portent pour tout autre chose (le run d'oto de `run_finish`, un run
# de CI…), et que la lentille servirait alors comme un job. Elle facture : même règle
# que `found_*`, gardée sur la ligne CIBLE par `tools/meta._BILLING_TRACE_KEYS`.
#
# `higgsfield_request_id` (02/11/2026, facturation du partenaire) — le travail
# Higgsfield dont la lecture ABOUTIE trace le prix (`tools/higgsfield.py`), même rôle et
# même raison que `apify_run_id` : l'argument s'appelle `request_id`, un nom trop commun
# pour que la lentille le serve comme un job.
#
# `guide_scope` (#1156, 14/10/2026) — le PALIER de la procédure qu'exécute un run
# (`user`|`org`|`group`), posé par `run_start` à côté de sa version. Deux paliers
# portent le même slug : sans lui, la version ne disait pas de quelle copie elle était,
# et l'empreinte lisait l'org quand le run exécutait la copie perso qui la masquait.
#
# `db.usage._ARG_PROCEDURE` (#1340, 26/10/2026) — le SLUG de la procédure qu'un run
# déroule, sous LA clé que lisent la reconstruction des runs et l'inertie de l'audit de
# projet. `run_start` la pose lui-même : l'agent passe `guide=` (le nom documenté), et
# le journal, qui garde les arguments tels que passés, n'écrivait jamais la clé lue —
# la procédure passait pour « jamais déroulée ». Même clé que la face REST.
#
# `ref_kind` (17/11/2026) — la FORME sous laquelle l'appel a désigné un tableau
# (`number`|`slot`|`name`, `session_org.noter_forme_tableau`), jamais le nom : `ns_id`
# cite le tableau résolu, il ne dit pas si l'agent l'a nommé. C'est ce qui compte
# les désignations par nom, refusées depuis le retrait (`datastore_by_name`).
# Même clé sur la ligne de route REST (`api.routes.RestCallLogger`).
_TRACED_ARGS = ("ns_id", "doctrine_version", "instance", "readonly_forced",
                "readonly_forced_bilan", "found_work_emails", "found_personal_emails", "found_phones",
                "apify_run_id", "higgsfield_request_id", "apollo_reveal_request_id", "guide_scope",
                db.usage._ARG_PROCEDURE, "recipe_bridge_refusals",
                "ref_kind")


_PREPARED = False
"""Vrai dès que `_prepare_database` a tourné DANS CE PROCESS. Garde par PROCESS et
non par base : sur la base partagée prod/preprod, « déjà fait » n'est pas une
propriété de la base (une autre instance a pu la migrer entre-temps, et le boot
suivant doit quand même pouvoir la réparer) — c'est une propriété de CE démarrage."""


def _timed(label: str):
    """Chronomètre une étape du démarrage et la journalise. La première chose que
    l'ADR 0065 demande d'instrumenter : « on décide sur mesure, pas sur intuition »."""
    import contextlib

    @contextlib.contextmanager
    def _cm():
        debut = time.monotonic()
        try:
            yield
        finally:
            logger.info("boot: %s %.0f ms", label, (time.monotonic() - debut) * 1000)
    return _cm()


def _prepare_database() -> None:
    """Le schéma et les backfills one-shot — **une seule fois par process**.

    Avant l'ADR 0065 lot 0, ce bloc vivait en tête de `_build_mcp`, appelé DEUX fois
    (l'instance anonyme au niveau module, puis l'authentifiée dans `main`), plus un
    `db.init_db()` nu dans `main` : **3 `init_db` et 2 tours de backfills par boot**.
    Mesuré le 2026-08-28 sur la base servie (RTT 3,14 ms/ordre) : 2,8 s pour les trois
    `init_db`, 1,2 s pour les deux `backfill_personal_orgs` (82 users × 2 allers-retours
    chacun) — ~4,5 s rendus à la fenêtre du healthcheck, qui est finie (120 s).

    La garde est ICI et pas dans `db.init_db` à dessein : `init_db()` doit rester
    rejouable, c'est ainsi que les tests prouvent son idempotence (`init_db(); init_db()`
    = no-op). Ce qui ne doit pas se rejouer, c'est le CHEMIN DU BOOT — et il est ici.

    Fail-open, étape par étape : un backfill qui casse ne doit pas empêcher le serveur
    de répondre. **Sauf le schéma.** `init_db` n'est pas un rattrapage : s'il échoue, le
    process sert des erreurs à chaque appel en ayant démarré vert. Il remonte donc, et
    le boot s'arrête — en bleu/vert, l'ancienne couleur continue de servir, ce qui est
    le bon résultat. L'ADR 0070 en fait une règle : un défaut doit devenir un refus de
    démarrer, jamais un démarrage vert sur un socle incomplet.
    """
    global _PREPARED
    if _PREPARED:
        return
    _PREPARED = True
    debut = time.monotonic()
    # L'URL du propriétaire n'entre jamais dans le service, quel que soit le régime
    # (docs/role-applicatif.md) : refus avant tout ordre.
    # Puis le rôle : déclaré, il doit être un rôle applicatif et avoir tous les droits de
    # sa table ; sinon refus de démarrer, l'ancienne couleur continue de servir.
    from . import role_applicatif
    role_applicatif.refuser_l_url_des_migrations()
    role_applicatif.controler_le_demarrage()
    if role_applicatif.role_declare() is None:
        # Régime d'avant la bascule : init_db idempotent — utile pour que les tables
        # existent avant que le middleware (per-user disabled_tools) ne les interroge.
        # Pas de filet ici, et c'est la seule étape qui n'en a pas : sans schéma, il n'y
        # a rien à servir. Voir le banc `tests/test_boot_schema_refuse.py`.
        db.init_db()
    else:
        # Rôle applicatif déclaré : aucun DDL au démarrage. Le schéma a été joué par
        # l'étape des migrations de la livraison (`oto-mcp base preparer`), sous le
        # propriétaire, avant que cette couleur ne démarre.
        logger.info("boot: schéma non joué — %s posée, la livraison l'a préparé "
                    "(oto-mcp base preparer)", role_applicatif.REGIME)
    # Suppression du perso : tout user existant sans org reçoit son espace maison
    # (one-shot idempotent, no-op aux boots suivants).
    try:
        from . import org_store
        with _timed("backfill_personal_orgs"):
            org_store.backfill_personal_orgs()
    except Exception as e:
        logger.warning("backfill_personal_orgs at boot failed: %s", type_de(e))
    # Orgs nées à NULL avant que `create_org` ne dérive le front lui-même (console
    # admin, orgs perso) → front de leur tenant. One-shot idempotent.
    try:
        with _timed("backfill_org_front"):
            org_store.backfill_org_front()
    except Exception as e:
        logger.warning("backfill_org_front at boot failed: %s", type_de(e))
    # ADR 0033 : credentials per-user (hors oauth) → scope membre (sub, org maison).
    # Re-chiffrement (l'AAD change) — APRÈS backfill_personal_orgs (org maison garantie).
    # One-shot idempotent, no-op aux boots suivants.
    try:
        from . import credentials_store
        with _timed("backfill_member_scope"):
            credentials_store.backfill_member_scope()
    except Exception as e:
        logger.warning("backfill_member_scope at boot failed: %s", type_de(e))
    # Les copies du coffre des connecteurs renommés (`sharepoint` → porteur `microsoft`,
    # `http` → `api`) : COPIES re-chiffrées, additives — la base est partagée, le code
    # servi d'avant lit encore l'ancien nom. Idempotentes par marque
    # (`credentials_store.copy_connector_rows`), après backfill_member_scope (lignes au
    # scope membre). UNE liste, `maintenance.copies_declarees` : la porte d'une cible,
    # qui migre AVANT de démarrer, la joue avant la migration (`oto-mcp maintenance
    # copies-du-coffre`) — une révision de renommage lit ces copies.
    from .maintenance import copies_declarees
    for nom, copier in copies_declarees():
        try:
            with _timed(nom):
                copier()
        except Exception as e:
            logger.warning("%s at boot failed: %s", nom, type_de(e))
    # (Le backfill ADR 0044 §F R2 — clés plateforme legacy → instances scope PLATFORM —
    # a été RETIRÉ le 2026-07-28 : la fenêtre R2→R4 est close, `platform_keys` est droppée
    # par les migrations (`db/_init.py`) et les lectures passent par le coffre unifié. Il
    # ne migrait donc plus rien : il levait « relation platform_keys does not exist » à
    # CHAQUE boot, allongeant d'autant la fenêtre pendant laquelle le service ne répond pas.)
    # ADR 0033 B4 : unipile_accounts au grain (sub, org, provider) — org de contexte
    # NOT NULL + platform_seat + PK composite. Même fenêtre (org maison garantie).
    try:
        with _timed("backfill_unipile_member_scope"):
            db.backfill_unipile_member_scope()
    except Exception as e:
        logger.warning("backfill_unipile_member_scope at boot failed: %s", type_de(e))
    # (La reprise des droits déclarés au démarrage — `reprise_droits` — est RETIRÉE
    # avec la réconciliation interne (#1097) : oto-commerce pose seul les droits de
    # `org_entitlements`, par l'API de service. Le cœur n'en écrit plus aucun.)
    # Seed des blocs plateforme A/B (#50) s'ils n'existent pas (idempotent).
    try:
        instructions.seed_platform_blocks()
    except Exception as e:
        logger.warning("seed_platform_blocks at boot failed: %s", type_de(e))
    # Seed des guides plateforme on-demand depuis les fichiers `guides/*.md`
    # (idempotent — la DB est la source de vérité éditable, ADR 0042 tout-DB).
    try:
        from . import guide_store
        with _timed("seed_platform_guides"):
            guide_store.seed_platform_guides()
    except Exception as e:
        logger.warning("seed_platform_guides at boot failed: %s", type_de(e))
    # Surcharges de propriétés de connecteur (L6 pièce 2 c2) : LECTURE, pas travail —
    # une poignée de lignes, chargées en mémoire pour que le chemin chaud n'ait jamais
    # à les demander (la cardinalité est consultée jusqu'à 4× par appel d'outil, sur un
    # serveur mono-loop). Ici plutôt qu'à la première résolution : au boot l'échec est
    # journalisé et le process retombe sur les défauts du registre, c'est-à-dire le
    # comportement d'avant le lot. ⚠️ PAR PROCESS — cf. `reload` de la capacité admin.
    try:
        from .connectors import cardinality
        with _timed("load_connector_settings"):
            cardinality.reload()
    except Exception as e:
        logger.warning("load_connector_settings at boot failed: %s", type_de(e))
    logger.info("boot: préparation de la base %.0f ms (une seule fois par process)",
                (time.monotonic() - debut) * 1000)


async def _calllog_identity() -> dict:
    """L'identité d'une ligne du journal d'appels (`ToolCallLogger`), résolue HORS de la
    boucle : sous drain d'alias, `current_user_sub_from_token` lit la base (`resolve_sub` +
    `upsert_user`) dès que la portée d'identité du message est vide — pré-résolution en
    échec, refus non mémorisé (`CompteEnPause`…). Même geste que le lot 1 de décharge
    (`docs/event-loop-perf.md`). La portée voyage avec le contexte copié dans le thread."""
    from .auth import hooks
    return {"sub": await run_in_threadpool(hooks.current_user_sub_from_token)}


def _build_mcp(transport: str, verifier: JWTVerifier | None = None) -> FastMCP:
    """Construit le catalogue. Ne prépare PAS la base.

    Construire n'est pas démarrer : un test, un script ou un outil qui veut le
    catalogue n'a rien à payer pour l'obtenir. ⚠️ Le paramètre `include_mounts`
    a disparu avec la fédération MCP (2026-09-09, ADR 0069) — plus aucun montage
    ne va chercher le catalogue d'un tiers au démarrage, donc plus rien à
    différer (le motif d'oto-backend#892 n'a plus d'objet).
    """
    kwargs: dict = {}
    if transport in ("http", "streamable_http") and verifier is not None:
        kwargs["auth"] = _build_auth(verifier)
    from .middleware.outils_d_interface import SansOutilsDInterface
    instance = SansOutilsDInterface("oto", instructions=_SERVER_INSTRUCTIONS, **kwargs)
    # Lier l'instance pour que les handlers de capacité (guide) résolvent le
    # manifeste « referenced_tools » sans se faire passer l'instance.
    from . import tool_registry
    tool_registry.bind(instance)
    # Le poste le plus lourd du démarrage (ADR 0065, « mesurer d'abord ») : payé UNE
    # fois par boot depuis oto-backend#534 — les deux faces servent ce registre.
    with _timed(f"register_all[{transport}]"):
        register_all(instance)

    # Couche capacité (ADR 0009) : monte un tool par capacité déclarée
    # (no-op tant que le registre est vide — canari). Après register_all pour
    # que le test d'unicité voie les deux mondes (legacy + capacités).
    from .capabilities import _mcp_adapter
    from .capabilities import registry as _cap_registry
    with _timed(f"capability_adapter[{transport}]"):
        _mcp_adapter.register(instance, _cap_registry.CAPABILITIES)

    # Après le DERNIER montage : le schéma de sortie que FastMCP DÉDUIT d'un `-> dict`
    # (« un objet, tout est permis ») est effacé de chaque outil — un canal structuré
    # se mérite par un vrai `Output`, il ne se déduit pas. Ce qui garde un schéma
    # (les enveloppes `x-fastmcp-wrap-result`) est nommé dans une dette qui ne peut
    # que décroître. Cf. `middleware/un_seul_canal.py`.
    from .middleware.un_seul_canal import UnSeulCanalMiddleware, retirer_les_schemas_vides
    retirer_les_schemas_vides(instance)
    # Après le DERNIER montage, lui aussi : chaque outil porte son TITRE (`title` et
    # `annotations.title`), dérivé du libellé de son connecteur — l'annuaire des
    # connecteurs d'Anthropic refuse un outil sans. Un outil sans libellé, ou deux
    # outils au même titre, font LEVER la construction (`tool_alias.poser_les_titres`).
    from . import tool_alias
    tool_alias.poser_les_titres(instance)
    # Après le DERNIER montage, lui aussi : chaque outil sérialise son résultat sans
    # lever sur un surrogate isolé venu d'un amont (remplacé par U+FFFD) — la conversion
    # d'un dict en texte casse DANS l'outil, avant tout middleware.
    from .middleware.sans_surrogate import SansSurrogateMiddleware, poser_le_serialiseur
    poser_le_serialiseur(instance)

    # oto-backend#534 : chronomètre TOUTE la chaîne de middlewares ci-dessous, sans
    # toucher un seul de ses appels ni leur ordre (contrat figé, cf. les commentaires
    # ORDRE qui suivent) — début ici, fin juste avant `return instance`.
    _debut_middlewares = time.monotonic()

    # ⚠️ ORDRE : fastmcp exécute les middlewares dans l'ordre d'ajout — le PREMIER
    # ajouté est le plus EXTERNE (vérifié empiriquement, `_run_middleware` wrap en
    # reversed()). Les commentaires historiques « ajouté en dernier = outermost »
    # étaient FAUX : rédaction et contexte d'appel tournaient au plus INTERNE, donc
    # `_CALL_ORG` était reset AVANT que la rédaction et le calllog (plus externes) ne
    # relisent `current_org` → un appel épinglé `_org=` était rédigé/audité sous l'org
    # MAISON. Corrigé 2026-08-02 : l'ordre d'ajout ci-dessous EST l'ordre extern→interne.

    # -1. Mémoire d'identité du message — LE PLUS EXTERNE DES NÔTRES (fastmcp pose le
    # sien dans son constructeur, avant tout enregistrement ; il ne lit aucune identité),
    # y compris au-dessus de `ToolAlias`. Il ne lit ni ne réécrit aucun nom, aucun argument, aucun résultat :
    # il ouvre une portée où la canonicalisation du `sub` (un SELECT + un INSERT … ON
    # CONFLICT, donc un COMMIT) se résout UNE fois, hors boucle, au lieu d'être
    # repayée par chacun des sept intermédiaires qui redemandent la même identité dans
    # le même appel. Il est au-dessus d'`alias` parce qu'`alias` est le premier à la
    # demander. Mesuré sur cette chaîne : 10 allers-retours PG par `tools/call` avant,
    # 0 dans la boucle après.
    # -3. L'ère MCP 2026-07-28 reste fermée tant que l'instance ne l'ouvre pas
    # (`OTO_MCP_PROTOCOLE_2026`) : un client récent retombe sur le handshake, comme avant
    # FastMCP 4. LE PLUS EXTERNE : aucun autre middleware ne voit une requête refusée.
    from .middleware.protocole_moderne import ProtocoleModerneMiddleware
    instance.add_middleware(ProtocoleModerneMiddleware())

    # -2. Une exception d'outil part en résultat `isError`, comme sous l'SDK mcp 1.x
    # (FastMCP 4 la ferait partir en erreur JSON-RPC) : LE PLUS EXTERNE, pour que tout
    # ce qui est au-dessous — journal, Sentry, enveloppe — voie encore l'exception.
    from .middleware.erreur_en_resultat import ErreurEnResultatMiddleware
    instance.add_middleware(ErreurEnResultatMiddleware())

    # -1 ter. Un outil réservé à un écran d'app ne s'appelle pas par son nom simple
    # (FastMCP 4 l'accepterait) ; l'écran l'appelle par son nom haché. Hors de la liste,
    # il l'est déjà (`SansOutilsDInterface`).
    from .middleware.outils_d_interface import OutilsDInterfaceMiddleware
    instance.add_middleware(OutilsDInterfaceMiddleware())

    from .middleware.identity_scope import IdentityScopeMiddleware
    instance.add_middleware(IdentityScopeMiddleware())

    # -1 bis. Aucun surrogate isolé ne part au transport : le PLUS EXTERNE de ce qui
    # touche au RÉSULTAT, donc le dernier à le voir au retour — plus interne, un
    # middleware au-dessus pourrait encore porter le caractère que l'encodage UTF-8 de
    # la réponse refuse. Il ne lit ni nom ni identité. Son jumeau, le sérialiseur posé
    # sur chaque outil (`poser_le_serialiseur`, plus haut), couvre la conversion d'un
    # dict en texte, qui casse AVANT tout middleware.
    instance.add_middleware(SansSurrogateMiddleware())

    # 0. Nom des outils au nom du PRODUIT du tenant (ADR 0052) — OUTERMOST de tout ce
    # qui touche au NOM (la portée d'identité au-dessus n'en lit aucun) :
    # il rétablit le nom CANONIQUE avant que le reste de la chaîne ne le lise (gates
    # `_org=`, rédaction par namespace, visibilité, journal), et renomme la liste
    # servie en dernier, après le filtrage de visibilité. Inerte pour le tenant `oto`
    # et pour tout tenant qui ne déclare pas de préfixe (cf. `tool_alias`).
    from .middleware.alias import ToolAliasMiddleware
    instance.add_middleware(ToolAliasMiddleware())

    # 0 ter. UN SEUL CANAL porte la donnée : `structuredContent` est retiré des outils
    # sans schéma de sortie. Mesuré le 10/09/2026 : Claude Code et oto-runner donnent
    # au modèle le canal structuré À LA PLACE du texte — tout ce que la chaîne fait au
    # texte (vide en phrase, rédaction, TOON) partait à un canal que ces clients ne
    # lisent pas. Juste sous `ToolAlias` (nom canonique), donc plus EXTERNE que tout ce
    # qui réémet le résultat sur les deux canaux : plus interne, l'un d'eux rétablirait
    # le canal qu'on vient de retirer.
    instance.add_middleware(UnSeulCanalMiddleware())

    # 0 bis. Compte en PAUSE : refus de TOUTE requête, avant tout le reste. Sous
    # `ToolAlias` seulement parce que celui-ci se déclare outermost absolu et
    # rétablit un nom en entrée — nom que ce refus ne lit pas, donc l'ordre entre
    # eux est sans conséquence. Il est en revanche AU-DESSUS du contexte d'appel,
    # de la rédaction, de la visibilité et du journal : rien de tout cela n'a de
    # raison de tourner pour une requête qu'on refuse, et un compte neutralisé ne
    # doit pas non plus RECEVOIR les instructions d'org du handshake.
    from .middleware.account_suspended import AccountSuspendedMiddleware
    instance.add_middleware(AccountSuspendedMiddleware())

    # 0 bis bis. Le VERROU D'ORG d'un jeton de délégation, posé pour TOUTE la requête
    # avant le contexte d'appel, qui résout l'org et ses jetons (`verrou_org.py`).
    from .middleware.verrou_org import VerrouOrgMiddleware
    instance.add_middleware(VerrouOrgMiddleware())

    # 0 quater. Rappel du CONTEXTE D'ORG en tête de la réponse (oto-backend#1041) :
    # tant que l'appelant n'a pas lu `oto_context` depuis la dernière modification du
    # README de l'org de l'appel. Plus EXTERNE que le rendu du vide et le corps
    # markdown, qui remplacent tout le canal texte (plus interne, la ligne serait
    # effacée) ; sous `UnSeulCanal`, qui garde le contenu tel quel. Le verdict, lui, se
    # prend dans la portée du contexte d'appel (`ConstatContexte`, sous lui).
    from .middleware.rappel_contexte import (ConstatContexteMiddleware,
                                             RappelContexteMiddleware)
    instance.add_middleware(RappelContexteMiddleware())

    # 1. Rendu du VIDE en PHRASE (otomata-tech/oto#32) : un résultat sans aucun
    # résultat ne part JAMAIS en structure nue dans le canal texte, qui fait dégénérer
    # le décodage du modèle. Plus EXTERNE que la rédaction et que l'écho de compte,
    # qui réémettent le payload en JSON — tourner avant eux rétablirait la structure
    # qu'on vient d'en retirer ; sous `ToolAlias`, dont il lui faut le nom canonique
    # pour trouver le gabarit de l'outil.
    from .middleware.empty_result import EmptyResultMiddleware
    instance.add_middleware(EmptyResultMiddleware())

    # ⚠️ Il y a EU ici un « filet de contexte » (v1.155.0, quelques heures le
    # 2026-08-28) : le bloc de l'org livré dans la première réponse d'outil d'une
    # session qui ne l'avait pas chargé, avec un registre mémoire « déjà servi » à
    # fenêtre de 30 min. RETIRÉ le jour même : ce registre est un état de session
    # côté serveur, interdit par ADR 0038 — et la conception d'origine (projet oto
    # 180, page 481 §11.3) l'excluait déjà : « l'assemblage doit tenir dans une
    # requête ordinaire, SANS ÉTAT CONSERVÉ ENTRE APPELS ». Le symptôme mesuré en
    # prod (livraison dépendante de qui a appelé en dernier, sous un jeton partagé)
    # était la conséquence directe de cet état. Son successeur SANS ÉTAT est le
    # rappel ci-dessus (0 quater, oto-backend#1041) : une ligne, pas le bloc, et un
    # verdict lu dans la base (date du README contre journal des lectures).

    # 1b. Un corps markdown se sert en markdown, pas en JSON échappé (+4 à +7 % de
    # jetons mesurés sur le même texte) — sous `EmptyResult` (une fiche n'est jamais
    # vide), plus externe que l'écho de compte et la rédaction, qui réémettent les
    # deux canaux en JSON et rétabliraient sinon ce qu'on vient de remplacer.
    from .middleware.markdown_body import MarkdownBodyMiddleware
    instance.add_middleware(MarkdownBodyMiddleware())

    # 1c. Une grosse liste se sert UNE FICHE PAR LIGNE (JSON toujours valide) : un
    # client qui range un gros résultat dans un fichier (Claude Code) ne le relit que
    # par morceaux de lignes — une ligne unique y est illisible. Sous `MarkdownBody`,
    # plus externe que l'écho de compte et la rédaction, qui rétabliraient la ligne
    # unique.
    from .middleware.une_fiche_par_ligne import UneFicheParLigneMiddleware
    instance.add_middleware(UneFicheParLigneMiddleware())

    # 2. Contexte d'appel (`_org=`, modèle sans état de session, #108/#112) : pose la
    # ContextVar `_CALL_ORG` AVANT le reste de la chaîne et la reset APRÈS, pour que
    # le handler ET les hooks post-tool (rédaction, calllog) lisent la MÊME org que
    # l'appel. Garde d'appartenance au point d'entrée.
    from .middleware.call_context import CallContextMiddleware
    instance.add_middleware(CallContextMiddleware())
    # 2 bis. Le verdict du rappel de contexte (0 quater) — DANS la portée du contexte
    # d'appel, qui porte l'org de l'appel (`_org=`, projet, run), et hors boucle.
    instance.add_middleware(ConstatContexteMiddleware())

    # 3. Rédaction des champs sensibles du RÉSULTAT des tools (ADR 0009/0015) selon la
    # politique de l'org active — sous le contexte d'appel (lit la bonne org), au-dessus
    # de tout le reste (retouche le résultat final en sortie).
    from .middleware.field_redaction import FieldRedactionMiddleware
    instance.add_middleware(FieldRedactionMiddleware())

    # 4. Contrat d'erreur uniforme rendu à l'agent (D2, #124) : réécrit toute exception
    # de tool en McpError scrubbée + data {code, retryable, hint}. Plus externe que
    # Sentry et le calllog → eux voient l'erreur BRUTE, l'enveloppe normalise en dernier.
    from .middleware.error_envelope import ErrorEnvelopeMiddleware
    instance.add_middleware(ErrorEnvelopeMiddleware())

    # 5. Filtrage per-user des tools (toggle individuel sur /account) — au-dessus du
    # calllog : un refus de gate (tool_not_mounted) n'est pas journalisé (inchangé).
    from .middleware.disabled_tools import UserDisabledToolsMiddleware
    from .middleware.dynamic_instructions import DynamicInstructionsMiddleware
    instance.add_middleware(UserDisabledToolsMiddleware())
    # Injection du guide de base de l'org dans les instructions du `initialize`
    # (par-(sub,org) — otomata-private#49, amende ADR 0014 ; ⚠️ livraison NON garantie
    # côté client, #478 : le bloc A est un socle-résumé qui pointe le guide `notice`).
    instance.add_middleware(DynamicInstructionsMiddleware())
    # Journalisation des appels MCP (middleware inliné `calllog.py`, table tool_calls,
    # lue par /api/admin/monitoring/*). Identité via auth_hooks (auth Logto custom —
    # le get_access_token fastmcp par défaut ne la voit pas).
    from .calllog import ToolCallLogger, ecrire_ligne

    from .auth.hooks import current_user_sub_from_token

    async def _calllog_sink(row: dict) -> None:
        # Corrélation (ADR 0017) : stampe session_id (session mcp) + run_id (déroulé
        # de guide actif) AVANT l'insert. Best-effort — un contexte absent
        # (ex. pas de session) ne casse jamais la journalisation.
        try:
            from fastmcp.server.dependencies import get_context

            from . import guide_run

            ctx = get_context()
            row["session_id"] = ctx.session_id
            # #117 — l'identifiant de la requête entrante. `session_id` désigne une
            # conversation entière : il ne distingue pas deux appels concurrents de la
            # même session, qui est précisément le cas suspecté.
            row["request_id"] = str(ctx.request_id) if ctx.request_id is not None else None
            # run_id de l'appel : axe explicite `_run_id=` EN PRIORITÉ (modèle sans état
            # de session, #108 — la pile session-scopée ne survit pas au renouvellement
            # du Mcp-Session-Id), repli sur la pile session de `guide_run`.
            from . import session_org
            row["run_id"] = session_org.current_call_run() or await guide_run.active_run_id(ctx)
            # Org de l'appel (#67) : seam current_org du caller dans CE contexte de
            # session → scope exact du journal d'audit org. NULL hors org.
            from . import access
            row["org_id"] = access.current_org(row.get("sub"))
            # Application cliente porteuse du grant (`azp` — claude.ai, Claude Code,
            # ChatGPT…) : axe télémétrie par surface. Contexte copié par create_task
            # → le token est lisible ici comme dans le handler.
            from .auth.hooks import current_client_id_from_token
            row["client_id"] = current_client_id_from_token()
            # #117 — le compte relu APRÈS exécution du handler, là où `row["sub"]` est
            # celui capturé à l'ENTRÉE (middleware, avant `call_next`). Les deux DOIVENT
            # être égaux : une divergence signifie que l'appel a été servi sous une autre
            # identité que celle qui l'a demandé. C'est le seul champ qui puisse trahir
            # une réponse partie à la mauvaise requête — et la seule façon de trancher
            # une hypothèse ouverte depuis le 06/07 autrement qu'en la supposant.
            # Écrit TOUJOURS (pas seulement en cas d'écart) : une colonne qui ne se
            # remplit qu'en cas de bug ne se distingue pas d'une colonne qui ne marche
            # pas — et on ne saurait pas lire son silence.
            effective = current_user_sub_from_token()
            row["effective_sub"] = effective
            if effective != row.get("sub"):
                # Cri immédiat : la ligne de journal suffit à l'analyse a posteriori,
                # pas à réagir. Rare par construction ⟹ aucun risque de bruit.
                logger.error(
                    "IDENTITÉ DIVERGENTE sur %s — demandée=%r effective=%r "
                    "(call_uid=%s request_id=%s session=%s)",
                    row.get("tool"), row.get("sub"), effective,
                    row.get("call_uid"), row.get("request_id"), row.get("session_id"))
            # Lien journal → traceback : l'event Sentry capturé pour CET appel par
            # `SentryToolErrorMiddleware` (innermost → il a déjà tourné quand on écrit).
            # None sur le chemin nominal, sur une erreur GÉRÉE (4xx amont) et sans DSN.
            from .sentry_setup import current_tool_event_id
            row["sentry_event_id"] = current_tool_event_id()
            # Entités résolues pendant l'appel (relevé rempli par les seams, ex.
            # `DatastorePg._resolve` → ns_id). Versées DANS les args, à côté de ce que
            # l'agent a tapé : `namespace` reste l'intention, `ns_id` devient la clé de
            # corrélation exacte des lectures du journal. Le contexte est copié par
            # create_task → le holder est le même objet que celui muté par le handler.
            trace = session_org.current_call_trace()
            # Règle UNIQUE partagée avec le traçage de la cible d'`oto_call`
            # (`calllog.apply_call_trace`) : entités résolues dans `args`, `quantity`
            # et `provider_credits` (entiers >= 0, un zéro tracé n'est pas un appel non
            # tracé) et `key_mode` dans leurs propres colonnes. Le contexte est copié par create_task → le
            # holder est le même objet que celui muté par le handler.
            from .calllog import apply_call_trace
            apply_call_trace(row, trace, _TRACED_ARGS)
        # noqa: SILENT — dette déclarée : tout l'enrichissement du journal tombe d'un bloc (#424, verdict C)
        except Exception:
            pass
        # Hors de la boucle (l'INSERT psycopg est sync), dans un fil réservé.
        await ecrire_ligne(row)

    instance.add_middleware(
        ToolCallLogger(_calllog_sink, server="oto", identity=_calllog_identity)
    )

    # Les LECTURES SENSIBLES (#2029, `lectures_sensibles/garde.py`) : la garde avant
    # l'appel d'un outil marqué (direct, admin de l'org de l'appel) et le journal écrit
    # AVANT de rendre. Sous le journal d'appels (le refus y a sa ligne, le `call_uid`
    # du geste relie les deux journaux) ; au-dessus du délai et de Sentry (un appel
    # coupé n'écrit rien, Sentry capture sous la marque). Inerte pour un outil non marqué.
    from .middleware.lecture_sensible import LectureSensibleMiddleware
    instance.add_middleware(LectureSensibleMiddleware())

    # 8. Capture des exceptions de tools vers Sentry (no-op si OTO_SENTRY_DSN absent) —
    # INNERMOST des appels d'outil :
    # au plus près du handler, capture le vrai traceback AVANT le calllog
    # (qui pourra stamper l'event_id) et l'enveloppe (qui scrubbe). Les erreurs de tool
    # sont des erreurs JSON-RPC en HTTP 200 → invisibles à l'intégration Starlette.
    # 7 bis. Le DÉLAI d'un appel d'outil (#1232, lot 4) : une borne GLOBALE, la même pour
    # tous les outils, mesurée par défaut (`bornes_processus`). Sous le journal d'appels
    # (qui écrit l'appel coupé avec son erreur) et sous l'enveloppe (qui la rend à
    # l'agent : `tool_timeout`), au-dessus de Sentry — une annulation ne lui apprend rien.
    from .middleware.delai_outil import DelaiOutilMiddleware
    instance.add_middleware(DelaiOutilMiddleware())

    from .sentry_setup import SentryToolErrorMiddleware
    instance.add_middleware(SentryToolErrorMiddleware())

    # 9. Visibilité de la FACE ANONYME (ADR 0032, oto-backend#534) — un registre, deux
    # faces : sur `face_anonyme`, l'allowlist du projet publié, relue à chaque requête ;
    # ailleurs elle ne masque rien. Une TRANSFORMATION du registre, pas un middleware :
    # le listage et l'appel résolvent l'outil par elle, un seul contrôle pour les deux.
    from .anon_visibility import VisibiliteAnonyme
    instance.add_transform(VisibiliteAnonyme())

    logger.info("boot: middleware_chain[%s] %.0f ms", transport,
                (time.monotonic() - _debut_middlewares) * 1000)

    return instance


# ⚠️ PAS d'instance construite ici. Une construction au niveau module s'exécute à
# l'IMPORT — donc à la collecte de tout test qui touche ce module — et elle
# entraînait avec elle la préparation de la base et le chargement des catalogues
# distants, c'est-à-dire deux attentes sans délai maximal (oto-backend#892).
# Un import doit définir, pas travailler. `main()` construit ; les tests qui ont
# besoin du catalogue local le demandent par `tests/_mcp_app.static_mcp()`.
mcp: FastMCP | None = None


def build_root_app(app, anon_app):
    """L'app ASGI servie par uvicorn, de l'intérieur vers l'extérieur.

    1. **dispatch par Host** (ADR 0032) : `<slug>.mcp.oto.cx` publié anonyme → face
       anonyme ; publié `org` → authentifiée + org épinglée ; sinon (host canonique ou
       slug inconnu) → authentifiée. Compose les lifespans des deux faces du registre MCP.
    2. **étiquetage du charset** (#472) : `text/event-stream` et `application/json`
       partent complétés d'un `charset=utf-8`. Posée SOUS la garde mais AU-DESSUS du
       dispatch, donc elle couvre les deux faces (canonique et anonyme) et toute
       la face REST d'un seul geste. Cf. `response_charset` pour le pourquoi.
    3. **étiquette de version** (oto#33) : chaque réponse part avec `X-Oto-Version`,
       de sorte qu'un journal d'appels DÉJÀ écrit permette de dater rétrospectivement
       un changement de comportement. Posée au-dessus du charset et du dispatch pour
       la même raison que lui — elle couvre les deux faces MCP et toute la
       face REST d'un seul geste. Cf. `version_header`.
    4. **compteur des refus du transport** : une requête refusée par le transport du
       SDK `mcp` l'est AVANT tout dispatch de session — elle ne traverse aucun
       middleware FastMCP, donc ni `tool_calls`, ni Sentry, ni rien. ~2,2 % des
       `POST /mcp` de production, en régime permanent, sans qu'on sache ce qu'on
       refuse. Posé au-dessus du dispatch pour couvrir les deux faces MCP
       d'un seul geste, et SOUS la garde de déconnexion pour ne pas compter la
       réponse que celle-ci synthétise. Cf. `transport_refusals` pour les trois
       garanties qui le rendent acceptable sur le chemin du transport.
    5. **limite de débit** (F-025) : une classe par requête (jeton porté, anonyme,
       route à secret ou d'authentification, webhook), un seau par clé, plus un budget
       d'échecs d'authentification par adresse ; refus `429` décidé AVANT la suite,
       rien n'est mis en tampon. AU-DESSUS du compteur des refus du transport (un 429
       de débit n'est pas un refus du transport), SOUS la garde de déconnexion.
       Cf. `limite_debit`.
    5 bis. **bornes globales du processus** (#1232, lot 4, `bornes_processus`), sous la
       limite de débit (une requête refusée pour son débit ne lit pas son corps) et
       au-dessus du compteur des refus du transport : la TAILLE DU CORPS (`borne_corps`,
       routes d'upload reconnues à leur contrat dans la table vivante de `app`), puis
       l'INACTIVITÉ des sessions MCP (`borne_session`, qui arme aussi, en application,
       le gestionnaire de session des deux faces au démarrage).
       Mode mesure par défaut, sous le même interrupteur que la limite de débit.
    6. **garde de déconnexion client** (#352), la couche la plus EXTERNE — entre uvicorn
       et tout le reste. Un POST `/mcp` dont le client est parti en cours de route
       laissait une réponse ASGI incomplète ; uvicorn fermait alors le transport, et
       Caddy rendait des 502 sur cette connexion **et sur les requêtes voisines** qui
       héritaient de la connexion empoisonnée dans son pool keep-alive. La garde
       complète la réponse à la place du client parti, et n'attrape QUE cette classe
       (toute autre exception traverse). Elle ne touche NI la chaîne de middlewares
       FastMCP (leur ordre est un contrat, cf. `tests/middleware/test_middleware_order.py`) NI la
       lib `mcp`.

    Fonction séparée de `main` pour que l'assemblage soit VÉRIFIABLE : `main` démarre
    uvicorn, donc une garde posée là ne serait couverte par aucun test — et une garde
    qu'on peut retirer sans faire rougir la suite n'est pas une garde
    (`tests/test_client_disconnect_guard.py`)."""
    from . import subdomain_project
    from .borne_corps import BorneCorps
    from .borne_session import BorneSession
    from .client_disconnect_guard import ClientDisconnectGuard
    from .limite_debit import LimiteDebit
    from .response_charset import ResponseCharset
    from .transport_refusals import TransportRefusalCounter
    from .version_header import VersionHeader
    routes = getattr(getattr(app, "router", None), "routes", None) or ()
    return ClientDisconnectGuard(
        LimiteDebit(
            BorneCorps(
                BorneSession(
                    TransportRefusalCounter(
                        VersionHeader(
                            ResponseCharset(
                                subdomain_project.HostDispatch(app, anon_app)))),
                    faces=(app, anon_app)),
                routes=routes)))


def main():
    # Convoi du GIL (oto-backend#980, mesuré 16/09/2026) : une lecture paginée
    # complète du datastore (8 910 lignes) prend 3,3 s seule, mais 15 à 24 s dès
    # qu'un SEUL thread de calcul tourne à côté avec l'intervalle de bascule par
    # défaut (5 ms) — deux threads Python se disputent le GIL bien plus que ne le
    # justifierait le travail réel. Reproduit sur la box, contre la vraie base,
    # hors du serveur, dans un script isolé. À 1 ms, la lecture retombe à 8,1-8,4 s ;
    # à 0,5 ms, plus aucun gain (le plancher ×2 est déjà atteint). Posé ICI, au tout
    # début du démarrage RÉEL — jamais au niveau module (`test_server_construction.py`
    # interdit tout travail à l'import), et avant tout thread applicatif (threadpool
    # DB, sondes de connecteur) pour qu'aucun ne parte avec l'intervalle par défaut.
    # Lot minimal (Alexis, 16/09) : ce seul réglage ; les pistes structurelles
    # (lecture en `data::text`, multi-processus) restent sur l'issue pour plus tard.
    sys.setswitchinterval(0.001)

    # Hors préproduction, pas de niveau sous INFO ; toute trace d'exception sans son
    # message (#2067). Déjà fait par `cli` avant l'import : rappelé ici, fastmcp importé.
    from . import journal_erreurs
    journal_erreurs.configurer()
    # Les clients HTTP écrivent une ligne INFO par requête (« HTTP Request: POST … 200 ») :
    # ~6 300 par heure pour le seul worker d'indexation le 23/11/2026, de quoi faire
    # tourner le journal système. Leurs avertissements et erreurs restent. `urllib3`
    # (sous `requests`) écrit le chemin des requêtes sortantes en DEBUG : plafonné pareil.
    for bavard in ("httpx", "httpcore", "urllib3"):
        logging.getLogger(bavard).setLevel(logging.WARNING)

    # Garde-fou (revue de sécurité 2026-08-29, oto-backend#572) : refuse de démarrer
    # si le repli d'identité dev (`OTO_MCP_DEV_SUB`) est posé en même temps qu'un
    # émetteur Logto réel (`LOGTO_ENDPOINT`) — AVANT tout autre sous-système, rien
    # n'a encore tourné. Cf. `config.verifier_repli_identite_dev`.
    from .config import verifier_repli_identite_dev
    verifier_repli_identite_dev()

    from .config import verifier_anciens_domaines
    verifier_anciens_domaines()

    # Durée et contenu des copies gardées (`OTO_CONTENUS_REDUITS`) : illisible, refus ici ;
    # l'état retenu s'écrit au journal.
    from . import contenus_reduits
    contenus_reduits.verifier_reglage()

    # Error tracking Sentry — AVANT tout build d'app : l'intégration Starlette
    # patche au moment de l'init. No-op si OTO_SENTRY_DSN absent.
    from .sentry_setup import init_sentry
    init_sentry()

    # Un refus attendu d'outil (McpError INVALID_PARAMS/INVALID_REQUEST) tient sur une
    # ligne de journal au lieu d'un cadre de trace. Cf. `refus_journal`.
    from . import refus_journal
    refus_journal.installer()

    # Surveillance des gels d'event loop (serveur mono-loop) : chaque callback
    # bloquant ≥1s est attribué dans le journal, ≥10s → event Sentry. AVANT le
    # démarrage de la loop (patch global de Handle._run). Cf. loop_watch.
    from . import loop_watch
    loop_watch.enable()

    # stdio retiré (2026-06-13) : oto-mcp ne se sert plus qu'en streamable_http
    # (toujours authentifié Logto). Conséquence voulue — plus de chemin local
    # sans login → la couche capacité (ADR 0009) peut supposer un sub résolu,
    # le cas-limite sub=None disparaît. L'usage local passe par la CLI `oto`.
    transport = os.environ.get("MCP_TRANSPORT", "streamable_http")

    # Proxies de confiance (#1232) : lus UNE fois ici ; un réglage illisible refuse de
    # démarrer — jamais des en-têtes d'adresse crus (ou ignorés) sans décision.
    from . import client_trace
    client_trace.verifier_configuration()
    # Bornes globales du processus (#1232, lot 4) : corps, délai d'outil,
    # `statement_timeout`, inactivité des sessions — un réglage illisible refuse ici.
    from . import bornes_processus
    bornes_processus.verifier_configuration()
    # Tours simultanés de l'agent intégré dans Slack : un réglage illisible refuse ici.
    from . import slack_copilot_places
    slack_copilot_places.verifier_configuration()
    # Réponses dans un fil Slack sans mention (`db/slack_reglage.py`) : illisible, refus ici.
    from .db import slack_reglage
    slack_reglage.verifier_configuration()
    # Les comptes d'un lot d'app réunis (`OTO_APPS_LOT_SANS_FUSION`) : illisible, refus ici.
    from .capabilities import apps_fusion
    apps_fusion.verifier_reglages()
    # Exécutions simultanées du bac à sable (`functions/places.py`) : illisible, refus ici.
    from .functions import places
    places.verifier_configuration()
    # Inscriptions libres ou sur invitation (`OTO_SIGNUPS_INVITE_ONLY`) : illisible,
    # refus ici.
    from . import inscriptions
    inscriptions.verifier_reglages()
    # Durée des invitations (réglage d'instance, en heures) : illisible, ou l'ancien
    # réglage en jours encore défini, refus ici.
    from .config import verifier_duree_invitation
    verifier_duree_invitation()
    # Le journal d'accès d'uvicorn n'écrit en clair ni un jeton porté DANS le chemin
    # (`{token}`, `{code}` des routes servies : leur masque), ni la valeur d'une clé de
    # query secrète (`code`/`state` d'un retour OAuth, `*token*`, `key`… : `***`), sur
    # toute route ; les clients HTTP (httpx, httpcore, urllib3) non plus pour les
    # requêtes SORTANTES. Posé AVANT `uvicorn.run`, dont la configuration de journal
    # garde les filtres.
    from . import journal_secrets
    journal_secrets.installer_masques_du_journal()

    # Droits déclarés (ADR 0070 §7, #1066) : l'instance déclare la valeur de chaque droit
    # du catalogue pour qui n'en a aucun posé. Une clé sans défaut déclaré refuse le
    # démarrage ICI, avant d'avoir rien écrit — jamais un 0 silencieux au premier usage.
    from . import access
    access.verifier_defauts()
    # Équité des clés plateforme (F-051) : un réglage illisible refuse le démarrage ici,
    # jamais lu « défaut » en silence. Cf. `access/platform_rate.verifier_reglages`.
    from .access import platform_rate
    platform_rate.verifier_reglages()
    # Ère MCP 2026-07-28 (`OTO_MCP_PROTOCOLE_2026`) : même garde.
    from .middleware import protocole_moderne
    protocole_moderne.verifier_reglages()
    # Budget d'unités : même garde (`access/credits.verifier_reglages`).
    from .access import credits as budget
    budget.verifier_reglages()
    # Budget d'opérations Google Ads (`OTO_GOOGLE_ADS_DAILY_OPS`) : même garde.
    from .tools import google_ads as google_ads_outils
    google_ads_outils.verifier_reglages()
    # Plafond par org des reveals de téléphone Apollo sur la clé plateforme
    # (`OTO_MCP_APOLLO_PHONE_REVEALS_PER_ORG_DAILY`) : même garde.
    from .tools import apollo as apollo_outils
    apollo_outils.verifier_reglages()
    # Travaux à la fois par abonnement (`OTO_ABONNEMENT_RUNS_PAR_COMPTE`) : même garde.
    # Sans elle, une valeur illisible ferait échouer chaque réservation d'abonnement.
    from .db import runner_jobs as file_des_travaux
    file_des_travaux.runs_par_compte()
    # Chemins des liens de l'instance (`OTO_DASHBOARD_LINK_PATHS`) : une déclaration
    # illisible ou un type de lien inconnu refuse le démarrage ici, jamais nos chemins
    # par défaut en silence. Cf. `links.verifier_reglages`.
    from . import links
    links.verifier_reglages()
    # Charte des emails du tenant primaire (`OTO_BRAND_CHARTE`) : posée mais illisible,
    # elle refuse le démarrage ici, jamais la charte du code en silence.
    # Cf. `email_brand.verifier_reglages`.
    from . import email_brand
    email_brand.verifier_reglages()
    # Modèles de l'agent intégré (`OTO_COPILOT_MODEL`, `OTO_COPILOT_MODEL_UP`) : un modèle
    # sans prix connu refuse le démarrage ici, jamais le défaut en silence.
    # Cf. `capabilities/copilot/palier.verifier_reglages`.
    from .capabilities.copilot import palier as copilot_palier
    copilot_palier.verifier_reglages()

    # Identité de l'instance (#968, décision du 28/09/2026) : adresses, email, marque,
    # contrats — tout ce qui pointerait chez quelqu'un d'autre sans déclaration. Un
    # manque refuse le démarrage ICI, en nommant tout ce qui manque, avant d'avoir rien
    # écrit. Cf. `identite_instance`.
    from . import identite_instance
    identite_instance.verifier()

    # Les exceptions de la garde d'egress (`OTO_EGRESS_ALLOW`) : une entrée mal formée
    # refuse le démarrage ici, jamais un repli sur une liste partielle. Cf.
    # `egress.verifier_reglages`.
    from . import egress
    egress.verifier_reglages()

    # Le tableau de bord de l'instance (`OTO_DASHBOARD_CLIENT_IDS`) : non déclaré, les
    # gestes qui lui sont réservés sont refusés — dit ici, au démarrage.
    from . import session_tableau_de_bord
    session_tableau_de_bord.avertir()

    # L'ancienne clé de signature (`OTO_MCP_OAUTH_STATE_SECRET_PREVIOUS`), posée le temps
    # d'une rotation : égale à la clé courante, elle refuse le démarrage ici, jamais une
    # rotation qui n'en est pas une en silence. Cf. `cle_de_signature`.
    from . import cle_de_signature
    cle_de_signature.verifier_reglages()

    # Le trousseau du coffre : les modes de clé sont DÉCLARÉS (plate, Key Manager) ; une
    # déclaration incohérente, aucune clé, ou Key Manager injoignable refuse le démarrage
    # ICI, avant d'avoir rien écrit. Les clés enveloppées sont ouvertes une fois, en RAM ;
    # le journal nomme chaque `key_ref` et son empreinte, jamais la clé. Cf. `crypto`.
    from . import crypto
    crypto.charger_trousseau()

    # Les boucles de fond, composées AVANT de préparer la base : un process qui ne sait
    # pas s'il est la production refuse de démarrer ICI, sans avoir rien écrit (plus
    # loin, un démarrage avorté a déjà joué init_db et les backfills). Hors production,
    # les boucles qui agissent sur un tiers (prélèvement, email) ne sont pas composées :
    # la base est partagée. Cf. `boucles_de_fond`.
    from . import boucles_de_fond
    _bg_loops = (boucles_de_fond.composer()
                 if transport in ("http", "streamable_http") else [])

    # Le schéma et les backfills, UNE fois par process. Cet appel vivait dans
    # `_build_mcp`, donc à l'import du module ; il est ici parce que préparer une
    # base est un geste de DÉMARRAGE, et que `main` est le seul endroit qui
    # démarre. Fail-open étape par étape, inchangé : un backfill qui casse ne
    # doit pas empêcher le serveur de répondre — mais il le dit dans le journal.
    _prepare_database()

    # Les pièces jointes temporaires qu'un arrêt brutal a laissées sur le disque. Au
    # démarrage et pas dans la maintenance quotidienne : son unité a un dossier temporaire
    # à elle (`PrivateTmp`), elle ne verrait pas celui du service. Ne lève jamais.
    from .tools import gmail
    gmail.purge_orphan_attachments()

    global mcp
    if transport in ("http", "streamable_http"):
        host = os.environ.get("HOST", "127.0.0.1")
        port = int(os.environ.get("PORT", "9103"))

        # UN registre, deux faces (oto-backend#534) : `register_all` et le montage des
        # capacités se paient UNE fois. La face authentifiée est `mcp.http_app()` ; la
        # face ANONYME (ADR 0032, `<slug>.mcp.oto.cx` / `<slug>.share.oto.cx`) sert le
        # MÊME serveur sans auth, restreint à l'allowlist du projet publié
        # (`anon_visibility`). Elle était une seconde instance, construite par un
        # second `_build_mcp` : la moitié de la construction MCP du boot.
        verifier = _build_verifier()
        mcp = _build_mcp(transport, verifier)
        from .anon_visibility import face_anonyme
        anon_app = face_anonyme(mcp)

        # (Le `db.init_db()` qui était ici a été RETIRÉ — ADR 0065 lot 0. C'était le
        # TROISIÈME du boot : `_build_mcp` l'appelait déjà, deux fois, et il rejouait
        # 297 ordres SQL sur une base managée pour un résultat déjà obtenu. La
        # préparation de la base est désormais gardée par process, cf.
        # `_prepare_database`.)
        app = mcp.http_app()
        # API REST (`routes_rest`), insérée avant les routes FastMCP pour qu'elle matche
        # /api/* en priorité.
        for route in reversed(routes_rest(verifier, mcp_instance=mcp)):
            app.router.routes.insert(0, route)
        # Une exception non gérée sous /api/* répond en JSON AVEC son CORS (sinon le
        # navigateur ne lit qu'un « Failed to fetch »), puis est relevée pour rester
        # journalisée. Premier ajouté → le plus INTÉRIEUR : le journal REST voit le 500.
        from .api.erreur_interne import ErreurInterneAvecCors
        app.add_middleware(ErreurInterneAvecCors)

        # Découverte (RFC 9728) sensible au host : le PRM annonce l'émetteur Logto qui
        # sert ce host (le nôtre, ou celui d'un tenant) ; l'inscription du client se fait
        # chez Logto, par CIMD (`auth.decouverte`, `docs/auth-logto.md`).
        from .auth import decouverte
        for route in reversed(decouverte.make_routes(require_env("OTO_MCP_PUBLIC_URL"))):
            app.router.routes.insert(0, route)
        # Inscription dynamique (RFC 7591) des clients sans CIMD : la description de Logto
        # + `registration_endpoint`, et `/oauth/register`. Servies sous le domaine de
        # l'émetteur, dont le proxy mène ces trois chemins ici (`auth.inscription_dynamique`).
        # Un `client_id` d'assistant mal formé lève ici : le serveur ne démarre pas.
        from .auth import inscription_dynamique
        for route in reversed(inscription_dynamique.make_routes()):
            app.router.routes.insert(0, route)

        # Le 401 de `/mcp` dit ce qu'est oto et comment s'y connecter (#1071) : corps
        # seulement, statut et `WWW-Authenticate` intacts, hôte principal d'oto
        # seulement. Cf. `mcp_accueil`.
        from .mcp_accueil import McpAccueilMiddleware
        app.add_middleware(McpAccueilMiddleware)

        # Découverte sensible au host (ADR 0052 L3) : sur un host réclamé par un
        # tenant tiers, le 401 doit pointer SON PRM, pas le nôtre. Pass-through total
        # tant qu'aucun tenant ne déclare de host — l'état d'aujourd'hui.
        app.add_middleware(TenantChallengeMiddleware)

        # View-as (ADR 0023) : middleware ASGI brut, n'intervient que sur /api/* avec
        # le header X-Oto-Org (pass-through total sinon → n'altère pas le streaming /mcp).
        app.add_middleware(api_routes.ViewAsMiddleware, verifier=verifier)

        # Endpoint scopé par org (« 1 oto par org ») : épingle l'org depuis le Host
        # `<slug>--mcp.oto.ninja` (pass-through sur le host canonique). Ajouté APRÈS
        # → outermost, pose le candidat avant le reste de la chaîne.
        from . import subdomain_org
        app.add_middleware(subdomain_org.SubdomainOrgMiddleware)

        # Routes LOURDES (#1141, infra#9) : débit par jeton et concurrence par route,
        # pour les seules routes déclarées (`api.routes_lourdes.ROUTES_LOURDES`). Juste
        # sous le journal REST : un refus part avant ViewAs, Subdomain et
        # l'authentification, et le journal le voit quand même.
        from .api.routes_lourdes import GardeRoutesLourdes
        app.add_middleware(GardeRoutesLourdes)

        # Monitoring REST (ADR 0017, kind='rest') : journalise chaque /api/* dans le
        # flux unifié. Ajouté EN DERNIER → outermost : chronomètre toute la requête
        # (y compris ViewAs/Subdomain). Pass-through total hors /api/* (n'altère pas /mcp).
        app.add_middleware(api_routes.RestCallLogger)

        # Boucles de fond (composées en tête de `main`, cf. `boucles_de_fond`) :
        # démarrées au boot en composant le lifespan FastMCP existant (mono-process →
        # une tâche par boucle, chacune isolée en thread).
        import contextlib
        _prev_lifespan = app.router.lifespan_context

        @contextlib.asynccontextmanager
        async def _lifespan(app_):
            # Réchauffe le registre d'outils HORS de tout contexte de session
            # (visibilité non filtrée) → le manifeste `referenced_tools` reflète le
            # registre boot, pas la visibilité de la session courante (#75).
            from . import tool_registry
            try:
                await tool_registry.warm_registry(mcp)
            except Exception as e:
                logger.warning("warm_registry at boot failed: %s", type_de(e))
            tasks = [asyncio.create_task(f()) for f in _bg_loops]
            try:
                async with _prev_lifespan(app_):
                    yield
            finally:
                for t in tasks:
                    t.cancel()
                for t in tasks:
                    with contextlib.suppress(asyncio.CancelledError):
                        await t
                # Les règlements et les lignes de journal des appels en cours : après la
                # sortie du transport (les deux faces), qui annule ce qui reste.
                await fin_d_appel.vider()
                # Le client HTTP partagé de l'embedding de requête (créé à la 1ʳᵉ
                # recherche, sur cette boucle) : ses connexions se ferment ici.
                from . import embeddings
                try:
                    await embeddings.fermer_client()
                except Exception as e:
                    logger.warning("embeddings client close at shutdown failed: %s", type_de(e))
                from .lecture_fichiers import pool as pool_fichiers
                pool_fichiers.fermer()

        app.router.lifespan_context = _lifespan

        root_app = build_root_app(app, anon_app)

        import uvicorn
        logger.info("HTTP MCP server on %s:%d (+ anonymous <slug>.mcp.oto.cx)", host, port)
        uvicorn.run(
            root_app,
            host=host,
            port=port,
            log_level=os.environ.get("LOG_LEVEL", "info").lower(),
            # Le formateur d'uvicorn, sans message dans les traces (#2067).
            log_config=journal_erreurs.config_uvicorn(),
            # Revue de sécurité 2026-08-29 (oto-backend#572, point informatif n°9) :
            # ne pas annoncer la pile en clair sur chaque réponse anonyme.
            server_header=False,
            # Sur SIGTERM (fin de vidange bleu/vert, arrêt de l'unité) : les requêtes en
            # cours finissent, au plus ce délai — cf. `bornes_processus.ARRET_GRACIEUX_S`.
            timeout_graceful_shutdown=bornes_processus.ARRET_GRACIEUX_S,
        )
        return

    raise ValueError(
        f"MCP_TRANSPORT={transport!r} non supporté. Le transport stdio a été "
        f"retiré (2026-06-13) — seul streamable_http est servi."
    )


if __name__ == "__main__":
    main()
