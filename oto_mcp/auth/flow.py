"""Fabrique d'acquisition OAuth2 — la danse `authorization_code`, écrite UNE fois.

Le registre de connecteurs sait déclarer un credential (`providers/`), le coffre
le chiffrer, la cascade le résoudre. Mais rien ne savait l'**ACQUÉRIR** : chaque
connecteur OAuth réécrivait le flux de bout en bout. Mesuré le 2026-07-28 :
`verify_state` ×6, `exchange_code` ×5, `build_auth_url` ×5, `_state_secret` ×5 —
cinq modules, ~1200 lignes, la même mécanique. Chaque copie a re-découvert les
mêmes pièges (secrets en query string, TTL, erreurs opaques).

Ce module porte le noyau réellement commun et stable :

- **state signé** — HMAC-SHA256, base64url, TTL ;
- **échange du code** — POST form-encodé, erreurs rédigées ;
- **URI de redirection** — dérivée de l'URL publique du serveur.

Ce qui reste au connecteur : l'URL d'autorisation (ses paramètres varient), ses
scopes, et le rangement du credential obtenu. C'est le bon partage : le mécanisme
ici, la politique là-bas.

**AUDIENCE — la correction de fond.** Les implémentations séparées signaient toutes
avec le MÊME secret d'env, au même format, sans discriminant : un `state` émis pour
un flux était structurellement valide sur le callback d'un autre (`folk` et
`atlassian` partageaient jusqu'à la forme exacte du payload). Ici le state est
**lié à son audience** et `read_state` rejette celui d'un autre flux — un rejeu
inter-connecteurs devient impossible par construction, pas par convention.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import os
import secrets
import time
from dataclasses import dataclass
from typing import Any, Callable, Iterable, Mapping, NoReturn, Optional
from urllib.parse import urlencode

import requests
from .. import config, links, quota_dns
from ..journal_erreurs import type_de

logger = logging.getLogger(__name__)

DEFAULT_STATE_TTL = 600   # 10 min — le temps de lire un écran de consentement


class OAuthFlowError(ValueError):
    """Échec d'acquisition. Le message est SÛR à afficher : jamais de secret, jamais
    l'URL de la requête (cf. l'incident #284 — des credentials en query string se
    retrouvaient dans les messages d'erreur)."""


class OAuthExchangeRefused(OAuthFlowError):
    """Le serveur d'autorisation a REFUSÉ l'échange — condition d'entrée/config de
    l'utilisateur, jamais un bug backend : code expiré ou déjà consommé, verifier PKCE
    qui ne correspond pas, client_id/secret faux, scopes absents, callback URL
    divergente, appel bloqué par une restriction IP.

    Sous-classe distincte parce que `OAuthFlowError` couvre aussi de VRAIS bugs de
    notre côté (`OTO_MCP_OAUTH_STATE_SECRET` absent) : les deux ne doivent pas partir
    au même endroit. Celle-ci est droppée de Sentry (`error_taxonomy`), l'autre non —
    sinon une misconfiguration serveur disparaîtrait derrière le bruit des refus
    normaux (2026-07-31 : 3 events de refus de grant Salesforce en tête du tableau,
    alors qu'ils décrivaient une Connected App mal réglée côté client)."""


# --- state signé --------------------------------------------------------------

def _secret() -> bytes:
    v = os.environ.get("OTO_MCP_OAUTH_STATE_SECRET")
    if not v:
        raise OAuthFlowError("OTO_MCP_OAUTH_STATE_SECRET env var manquante")
    return v.encode()


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _b64url_decode(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def sign_state(audience: str, payload: dict) -> str:
    """`<b64(payload)>.<b64(hmac)>`. `audience` (ex. « zoho », « google ») est
    INCLUS dans le payload signé : un state d'un flux ne vaut que pour ce flux."""
    body = json.dumps({**payload, "aud": audience, "ts": int(time.time())},
                      separators=(",", ":"), sort_keys=True).encode()
    sig = hmac.new(_secret(), body, hashlib.sha256).digest()
    return f"{_b64url(body)}.{_b64url(sig)}"


def read_state(audience: str, state: Optional[str], *,
               ttl: int = DEFAULT_STATE_TTL) -> Optional[dict]:
    """Payload si la signature est valide, l'audience correspond et le TTL tient.
    `None` sinon — un callback ne doit jamais distinguer les causes d'un refus."""
    if not state or "." not in state:
        return None
    b64_body, b64_sig = state.split(".", 1)
    try:
        body, sig = _b64url_decode(b64_body), _b64url_decode(b64_sig)
    # noqa: SILENT — fail-closed : un callback ne distingue jamais les causes d'un refus
    except Exception:  # noqa: BLE001
        return None
    if not hmac.compare_digest(sig, hmac.new(_secret(), body, hashlib.sha256).digest()):
        return None
    try:
        data = json.loads(body)
    # noqa: SILENT — fail-closed : un callback ne distingue jamais les causes d'un refus
    except Exception:  # noqa: BLE001
        return None
    if not isinstance(data, dict) or data.get("aud") != audience:
        return None            # state d'un AUTRE flux → refus (anti-rejeu)
    if int(time.time()) - int(data.get("ts", 0)) > ttl:
        return None
    return data


def new_jti() -> str:
    """Identifiant d'un state à usage unique (cf. `consume_state`)."""
    return secrets.token_urlsafe(16)


def consume_state(audience: str, data: dict) -> bool:
    """Usage unique d'un state lu par `read_state` : True la PREMIÈRE fois que son
    `jti` est présenté, False ensuite (et sans `jti`). Synchrone (SQL) — l'appelant
    l'exécute hors boucle.

    Tout retour qui range un credential consomme son state à la complétion
    (`complete`) : une connexion ne se termine qu'une fois."""
    from .. import db
    jti = data.get("jti") if isinstance(data, dict) else None
    if not isinstance(jti, str) or not jti:
        return False
    return db.consume_state_jti(audience, jti)


# --- URI de redirection --------------------------------------------------------

def redirect_uri(path: str, *, host: Optional[str] = None) -> str:
    """URL publique + `path`. À enregistrer AU BYTE PRÈS chez le fournisseur — donc
    jamais devinée : `config.public_base_url()` lève plutôt que de rendre un défaut.

    `host` : le rappel est posé sur CE host (toujours en https) plutôt que sur
    l'adresse publique de l'instance — le host d'un TENANT, quand c'est l'app OAuth du
    tenant qui demande le consentement (`google_oauth.app_for`). Un client OAuth
    n'accepte que les domaines de son propriétaire : l'app d'un tenant ne peut pas
    rappeler chez nous, et la nôtre ne rappelle pas chez lui. Sans `host`, l'état
    d'avant à l'octet près."""
    if host:
        return f"https://{host.strip().lower().rstrip('/')}/{path.lstrip('/')}"
    return f"{config.public_base_url()}/{path.lstrip('/')}"


# --- retour vers le front qui a demandé la connexion ----------------------------

# Le callback (`/api/<connecteur>/oauth/callback`) est appelé PAR LE FOURNISSEUR
# (Salesforce/Zoho/…) — à ce stade il n'y a plus d'Origin utile à lire. Le SEUL
# moment où on sait QUEL front a demandé la connexion, c'est `/start` : la capacité
# REST peut recevoir une clé d'app explicite du client (`app=`), portée ensuite dans
# le state signé jusqu'au retour (même mécanique que `org`/`group` côté Salesforce).
# Pas de sniff d'Origin ici : les capacités sont transport-agnostiques par construction
# (ADR 0009, aucune Request ne descend jusqu'au handler) — un champ déclaré par le
# client est la seule donnée disponible à ce niveau, et elle ne vaut de toute façon
# que ce que `resolve_return_app` en valide.
#
# Gabarit de CHEMIN par app — le connecteur fournit lui-même son SUFFIXE (la query
# string `?connector=x&x=connected` ne change pas d'un front à l'autre, seul le
# chemin avant le `?` diffère). `{org}` substitué depuis le state, déjà porté pour
# scoper le credential (cf. `salesforce_oauth.make_state`).
RETURN_APPS: dict[str, tuple[str, str]] = {
    # ⚠️ Le CHEMIN suit les routes du front, pas nos souvenirs : `/network/[orgId]`
    # a été renommé `/org/[orgId]` (front tiers, commit 6921521) et le
    # segment `/network` n'existe plus du tout. Tant que ce patron est resté
    # périmé, un retour d'OAuth « réussi » déposait la personne sur un 404 —
    # panne silencieuse, puisque le consentement, lui, avait bien eu lieu.
    # noqa: CLIENT — coordonnées FONCTIONNELLES d'un front tiers : les déplacer
    # casse une redirection OAuth réelle. Leur relocalisation vers la config privée
    # est le second volet de oto-private#85, pas le lot du garde-fou.
    "tulina": ("https://app.tulina.ai", "/org/{org}/connectors"),  # noqa: CLIENT — cf. ci-dessus
    "tulina-preprod": ("https://preprod.tulina.ai", "/org/{org}/connectors"),  # noqa: CLIENT — cf. ci-dessus
}

# Défaut historique (oto-dashboard) — byte-à-byte ce que chaque `_app_url()` de
# route callback faisait seul avant ce module.
_DEFAULT_RETURN_BASE_ENV = "OTO_APP_URL"
_DEFAULT_RETURN_PATH = "/connectors"


def resolve_return_app(app: Optional[str]) -> str:
    """Clé à ranger dans le state signé (`make_state`-side). Une valeur absente ou
    hors de `RETURN_APPS` devient chaîne vide, qui fait retomber `return_url` sur
    le défaut oto-dashboard : on ne fait JAMAIS confiance à une valeur de client
    au-delà d'un lookup dans une liste fermée — jamais une origine prise telle
    quelle (ce serait un open redirect)."""
    return app if app in RETURN_APPS else ""


def return_url(app: Optional[str], suffix: str, *, org: Optional[int] = None,
               org_in_path: bool = True) -> str:
    """URL de retour après consentement : base + chemin de l'app portée par le state
    (vide/inconnue → `OTO_APP_URL`/dashboard de l'instance), suivi de `suffix` — la
    query string propre au connecteur (ex. `?connector=salesforce&salesforce=connected`),
    inchangée d'un front à l'autre.

    L'org du state accompagne le retour, sans quoi le front retombe sur l'org par
    défaut de la personne : dans le chemin quand le motif sait la porter, sinon en tête
    de query (`orgId=`). `org_in_path=False` quand le navigateur qui revient n'est pas
    connu (réponse d'un administrateur, qui peut ne pas être membre de l'org) : on ne
    l'envoie pas sur une page d'org qui lui serait refusée."""
    if app in RETURN_APPS:
        base, path_tmpl = RETURN_APPS[app]
        path = path_tmpl.format(org=org if org is not None else "")
        porte_l_org = "{org}" in path_tmpl
    else:
        # Une redirection doit TOUJOURS aboutir : sans patron chez le tenant, on
        # sert la nôtre (cf. `links.redirect_for`) — `dashboard_url()` porte déjà la
        # cascade complète (dont `OTO_APP_URL`), résolue ICI (pas à l'import, #968 :
        # sans elle NULLE PART déclarée, le premier retour de consentement lève
        # nommé plutôt que de deviner).
        base = os.environ.get(_DEFAULT_RETURN_BASE_ENV) or config.dashboard_url()
        base = base.rstrip("/")
        path, porte_l_org = _chemin_de_l_instance(org if org_in_path else None)
    if org is not None and not porte_l_org and suffix.startswith("?"):
        suffix = f"?orgId={org}&{suffix[1:]}"
    if "?" in path and suffix.startswith("?"):
        suffix = f"&{suffix[1:]}"
    return f"{base}{path}{suffix}"


def _chemin_de_l_instance(org: Optional[int]) -> tuple[str, bool]:
    """La page des connecteurs du dashboard de l'instance, et si elle porte l'org.

    Rien de déclaré (`OTO_DASHBOARD_LINK_PATHS`) : notre dashboard, qui lit l'org dans
    le préfixe `/o/{org}`. Un motif déclaré fait foi : `{org}` y est substitué ; sans
    lui, on ne préfixe rien, faute de connaître les routes de ce front."""
    chemins = links.instance_paths()
    motif = chemins["connectors"]
    if org is not None and chemins is links.DEFAULT_PATHS:
        return f"/o/{org}{motif}", True
    if "{org}" in motif:
        if org is None:
            return _DEFAULT_RETURN_PATH, False
        return motif.format(org=org), True
    return motif, False


# --- LA convention unique de retour OAuth (oto-backend#670) --------------------
#
# Avant ce fabricant, chaque callback (`api/salesforce.py`, `api/zoho.py`,
# `api/atlassian.py`, `api/folk.py`, `api/datastore.py`) composait SA propre
# query string de retour, à la main : cinq formes différentes, dont deux replis
# cassés (une f-string à accolades doublées qui rendait une chaîne littérale au
# lieu d'une URL). La forme salesforce — `?connector=<nom>&connect=<etat>`,
# `etat ∈ {connected, error, forbidden, denied}` — devient LA convention, fabriquée ici
# une fois plutôt que recopiée cinq fois.
#
# Le vocabulaire s'étend pour Microsoft (2026-10-08), lu par le dashboard sur la carte :
# `admin_required` (l'organisation de la personne exige l'approbation d'un
# administrateur), `admin_approved` / `admin_refused` (réponse d'un administrateur au
# lien d'approbation, `auth/microsoft.admin_consent_url`).
#
# Et pour TOUS les retours qui rangent un credential (Google le 22/11/2026, les autres
# avec oto-backend#1908) : `confirm` — rien n'est encore rangé ; le code et le state sont
# dans le FRAGMENT de l'URL, et le front termine avec son jeton
# (`POST /api/me/connectors/{carte}/complete`, ou `POST /api/google/oauth/complete`
# pour une carte Google), qui vérifie que le state est le sien. Cf. « retour d'un
# consentement » plus bas.
#
# Trois échecs, trois causes, trois mots (oto-app#11) — jamais l'un pour l'autre :
# - `denied` : le fournisseur a refusé l'autorisation (`error=access_denied`, ou
#   l'équivalent documenté du fournisseur) — rien n'a été échangé ni rangé ;
# - `forbidden` : c'est OTO qui refuse — la personne n'a plus le droit d'écrire au
#   niveau demandé au départ (rôle perdu, org quittée, connecteur coupé entre-temps) ;
# - `error` : une vraie panne (state illisible ou rejoué, échange en échec, code absent
#   sans motif, toute autre erreur du fournisseur).

#: RFC 6749 §4.1.2.1 : « the resource owner OR the authorization server denied the
#: request ». Les deux à la fois, et c'est voulu : le fournisseur peut refuser pour la
#: personne (une app non publiée chez Meta, par exemple) sans qu'on puisse le distinguer.
REFUS_FOURNISSEUR = "access_denied"


def etat_sans_code(erreur: Optional[str]) -> str:
    """L'état d'un retour de consentement arrivé SANS code : `denied` si le fournisseur
    dit avoir refusé (`error=access_denied`), `error` pour tout le reste — une autre
    erreur, ou ni code ni motif. Le motif n'entre jamais dans l'URL : il va au journal."""
    return "denied" if erreur == REFUS_FOURNISSEUR else "error"


def connector_return_suffix(connector: str, etat: str) -> str:
    """`?connector=<connector>&connect=<etat>`.

    Retiré le 17/09/2026 (oto-backend#670) : l'ancienne forme doublée
    (`?zoho=connected`/`?google=connected`) n'a plus aucun lecteur mesuré — le
    dashboard lit `connect=` depuis le 04/09 (v1.55.0), et aucun compte ni
    aucune org n'a de connexion Zoho ou Google chez le seul partenaire qui
    aurait pu en dépendre (mesuré à zéro). Décision d'Alexis : retrait
    sans préavis plutôt que d'entretenir un doublage sans lecteur."""
    return f"?connector={connector}&connect={etat}"


def connector_return_url(app: Optional[str], connector: str, etat: str, *,
                         org: Optional[int] = None, org_in_path: bool = True) -> str:
    """URL de retour complète : base+chemin de `return_url` (app tierce connue,
    sinon défaut oto-dashboard) + `connector_return_suffix`. Le point d'entrée pour
    un connecteur dont le retour suit déjà le gabarit `return_url`/`RETURN_APPS`
    (salesforce, zoho, google) ; atlassian/folk résolvaient leur base autrement
    (`links.link_for`, patron par tenant) et utilisent `avec_connect` à la place."""
    return return_url(app, connector_return_suffix(connector, etat), org=org,
                      org_in_path=org_in_path)


def avec_connect(url: str, etat: str) -> str:
    """Ajoute `connect=<etat>` à une URL de retour qui porte déjà `connector=`
    (le patron `links.connector_return`, qu'utilisaient atlassian/folk) — jamais une
    seconde redirection, le même paramètre rejoint la même URL, qu'elle ait ou non
    déjà une query string."""
    sep = "&" if "?" in url else "?"
    return f"{url}{sep}connect={etat}"


# --- retour d'un consentement : le callback remet, le front termine -----------
#
# Règle commune à tous les retours qui rangent un credential (oto-backend#1908) : une
# connexion n'aboutit que pour la personne qui l'a démarrée, et une seule fois.
#
# - Le CALLBACK (`callback_endpoint`) est appelé par le navigateur, sans identité : il
#   lit le state pour savoir où renvoyer, n'échange rien et ne range rien. Il renvoie
#   le front sur `?connector=<carte>&connect=confirm`, le code et le state dans le
#   FRAGMENT (`#code=…&state=…`) : un fragment ne part vers aucun serveur et n'entre
#   dans aucun Referer.
# - Le FRONT termine avec le jeton de la personne connectée (`complete`) : le state se
#   lit, son `sub` doit être celui du porteur, il se consomme une fois, PUIS le
#   connecteur échange et range (`OAuthReturn.finish`).
#
# Un fournisseur = une déclaration (`declare_return`, appelée depuis son module
# `auth/<x>.py`) ; un seul fabricant de callback, un seul cœur de complétion. Ce qui
# reste au connecteur : lire son state, et son geste de fin (droits, app, échange,
# rangement).


@dataclass(frozen=True)
class ReturnState:
    """Ce que le cœur lit d'un state valide, quel que soit le connecteur. `data` = la
    forme propre au connecteur, rendue telle quelle à son `finish`."""
    sub: str
    org: int
    app: str            # front de retour, déjà passé par `resolve_return_app`
    connector: str      # la carte qui a demandé la connexion
    jti: str
    data: Any


class CompletionRefused(Exception):
    """Refus NOMMÉ d'une complétion : `status` HTTP, `code` stable, message sûr à
    afficher, `details` structurés éventuels. La capacité le rend tel quel."""

    def __init__(self, status: int, code: str, message: str,
                 details: Optional[dict] = None):
        super().__init__(message)
        self.status, self.code, self.message, self.details = status, code, message, details


def not_allowed(message: str) -> NoReturn:
    """Lève 403 `not_allowed` : la personne n'a plus le droit d'écrire au niveau demandé
    au départ (rôle perdu, org quittée, connecteur coupé entre le clic et le retour)."""
    raise CompletionRefused(403, "not_allowed", message)


@dataclass(frozen=True)
class OAuthReturn:
    """Le retour d'un fournisseur, déclaré une fois.

    - `read(state)` → `ReturnState` ou None : signature, audience, TTL, `jti` et
      invariants propres au connecteur ;
    - `finish(data, code)` → `{"account": str|None, "scope": str, "warning"?, "details"?}` :
      synchrone (SQL + HTTP), revérifie les droits, échange et range. Un refus nommé
      lève `CompletionRefused` ; toute autre exception devient 502 `exchange_failed` ;
    - `cards()` : les cartes que ce retour sert (le `{name}` de la route de complétion) ;
    - `refusal(query)` : l'état d'un retour arrivé sans code (défaut `etat_sans_code`) ;
    - `code(query)` : ce que le callback remet comme `code` (défaut : le `code` reçu) ;
    - `side_return(query)` : un retour qui ne range rien et se tranche au callback
      (l'approbation d'un administrateur Microsoft) — l'URL de retour, ou None.
      Synchrone (il peut consommer un state)."""
    audience: str
    callback_path: str
    label: str
    default_card: str
    read: Callable[[Optional[str]], Optional[ReturnState]]
    finish: Callable[[Any, str], dict]
    cards: Callable[[], Iterable[str]]
    refusal: Optional[Callable[[Mapping], str]] = None
    code: Optional[Callable[[Mapping, ReturnState], Optional[str]]] = None
    side_return: Optional[Callable[[Mapping], Optional[str]]] = None


_RETURNS: dict[str, OAuthReturn] = {}


def declare_return(retour: OAuthReturn) -> None:
    """Un fournisseur déclare son retour depuis son module. Une audience = un retour."""
    _RETURNS[retour.audience] = retour


def load_returns() -> dict[str, OAuthReturn]:
    """Les retours déclarés, une fois chargés les modules qui les déclarent — quel que
    soit l'ordre d'import du processus (serveur, test, script)."""
    from . import (api_oauth, google, hubspot, instagram_meta, jefacture,  # noqa: F401
                   linkedin_ads, mento, meta_ads, microsoft, posthog, salesforce, sellsy,
                   slack, stripe, ubersuggest, wordpress, zoho)
    return dict(_RETURNS)


def return_for_card(card: str) -> Optional[OAuthReturn]:
    """Le retour qui sert cette carte, ou None."""
    for r in load_returns().values():
        if card in tuple(r.cards()):
            return r
    return None


def callback_url(retour: OAuthReturn, query: Mapping) -> str:
    """Où le callback renvoie le navigateur. Synchrone (un `side_return` peut lire la
    base) : l'appelant l'exécute hors boucle."""
    if retour.side_return is not None:
        ailleurs = retour.side_return(query)
        if ailleurs is not None:
            return ailleurs
    state = query.get("state")
    rs = retour.read(state)
    if rs is None:
        logger.info("%s: retour de consentement sans state lisible", retour.audience)
        return connector_return_url("", retour.default_card, "error")
    code = (retour.code(query, rs) if retour.code is not None else query.get("code"))
    if query.get("error") or not code:
        etat = (retour.refusal(query) if retour.refusal is not None
                else etat_sans_code(query.get("error")))
        logger.info("%s: consentement non abouti (sub=%s, carte=%s, etat=%s)",
                    retour.audience, rs.sub, rs.connector, etat)
        return connector_return_url(rs.app, rs.connector, etat, org=rs.org)
    # Ni le code ni le state au journal : qui, où, pour quelle carte.
    logger.info("%s: retour de consentement reçu, remis au front (sub=%s, org=%s, "
                "carte=%s)", retour.audience, rs.sub, rs.org, rs.connector)
    remise = urlencode({"code": code, "state": state})
    return f"{connector_return_url(rs.app, rs.connector, 'confirm', org=rs.org)}#{remise}"


def complete(retour: OAuthReturn, sub: Optional[str], code: str, state: str, *,
             card: Optional[str] = None) -> dict:
    """Termine une connexion pour le PORTEUR (`sub`). Synchrone (SQL + HTTP).

    L'ordre est le contrat :
    1. le state se lit (`invalid_state`) ; `card`, quand elle est donnée, doit être
       celle que le state porte ;
    2. son `sub` doit être celui du porteur, comparé en temps constant
       (`state_not_yours`) — rien n'est consommé ni échangé ;
    3. il se consomme (usage unique, `state_used`) AVANT l'échange ;
    4. seulement alors le connecteur échange et range (`finish`).

    Le code et le state ne sont jamais journalisés."""
    label = retour.label
    rs = retour.read(state)
    if rs is None or (card is not None and rs.connector != card):
        raise CompletionRefused(
            400, "invalid_state",
            f"This {label} connection link is invalid or has expired. "
            "Start the connection again.")
    if not hmac.compare_digest(rs.sub.encode(), (sub or "").encode()):
        logger.warning("%s: complétion refusée, state d'une autre personne (porteur=%s)",
                       retour.audience, sub)
        raise CompletionRefused(
            403, "state_not_yours",
            f"This {label} connection was started by another account. "
            "Start it again from your own session.")
    if not consume_state(retour.audience, {"jti": rs.jti}):
        raise CompletionRefused(
            409, "state_used",
            f"This {label} connection link has already been used. "
            "Start the connection again.")
    try:
        # L'échange se résout sous le quota DNS de l'org du state (`quota_dns`).
        with quota_dns.portee(rs.org, rs.sub):
            fin = retour.finish(rs.data, code) or {}
    except CompletionRefused:
        raise
    except Exception as e:  # noqa: BLE001 — le diagnostic au journal, un refus nommé à l'appelant
        if isinstance(e, OAuthExchangeRefused):
            # Un refus du serveur d'autorisation (code expiré, app mal réglée) : une
            # condition d'entrée, journalisée sans trace.
            logger.info("%s: échange refusé (sub=%s org=%s carte=%s) : %s",
                        retour.audience, rs.sub, rs.org, rs.connector, type_de(e))
        else:
            logger.exception("%s: complétion en échec (sub=%s org=%s carte=%s)",
                             retour.audience, rs.sub, rs.org, rs.connector)
        raise CompletionRefused(
            502, "exchange_failed",
            f"{label} did not complete the connection. Start it again.")
    logger.info("%s: connexion terminée (sub=%s, org=%s, carte=%s, palier=%s)",
                retour.audience, rs.sub, rs.org, rs.connector,
                fin.get("scope") or "member")
    out = {"ok": True, "connector": rs.connector, "account": fin.get("account"),
           "scope": fin.get("scope") or "member"}
    for cle in ("warning", "details"):
        if fin.get(cle):
            out[cle] = fin[cle]
    return out


# --- un credential remis sans code : scellé, lié à son state --------------------
#
# Un fournisseur qui renvoie le credential LUI-MÊME au callback (WordPress : son mot de
# passe d'application, en query) n'a pas de code à remettre au front. Le callback le
# scelle dans un `code` opaque : AES-GCM sous une clé dérivée du secret de state, lié à
# l'audience et au `jti` de son state (AAD), et borné à la durée de vie du state. Le
# front ne lit rien de ce code ; il le poste tel quel, et seul ce serveur l'ouvre.

def _cle_de_scelle() -> bytes:
    return hmac.new(_secret(), b"oto-oauth-code-seal", hashlib.sha256).digest()


def _aad_de_scelle(audience: str, jti: str) -> str:
    return f"oauth-code:{audience}:{jti}"


def seal_code(audience: str, jti: str, payload: dict, *,
              ttl: int = DEFAULT_STATE_TTL) -> str:
    """`payload` scellé pour ce state seulement, valable `ttl` secondes."""
    from .. import crypto
    corps = json.dumps({"p": payload, "exp": int(time.time()) + ttl},
                       separators=(",", ":")).encode()
    return _b64url(crypto.seal(_cle_de_scelle(), corps, _aad_de_scelle(audience, jti)))


def unseal_code(audience: str, jti: str, code: str) -> Optional[dict]:
    """Le `payload` d'un code scellé pour CE state et non expiré, sinon None."""
    from .. import crypto
    try:
        corps = crypto.unseal(_cle_de_scelle(), _b64url_decode(code),
                              _aad_de_scelle(audience, jti))
        data = json.loads(corps)
    # noqa: SILENT — fail-closed : un code qui ne s'ouvre pas est refusé, sans détail
    except Exception:  # noqa: BLE001
        return None
    if not isinstance(data, dict) or int(data.get("exp", 0)) < int(time.time()):
        return None
    p = data.get("p")
    return p if isinstance(p, dict) else None


# --- échange du code -----------------------------------------------------------

def exchange_code(token_url: str, *, code: str, client_id: str, client_secret: str,
                  redirect: str, extra: Optional[dict] = None,
                  timeout: int = 30, session: Optional[requests.Session] = None) -> dict:
    """Code éphémère → tokens.

    `session` : la session par laquelle l'échange sort. Un fournisseur dont le serveur
    de jetons vient d'un CREDENTIAL (Salesforce et son `login_url`) passe une session
    gardée (`egress_transport`) : la garde d'egress tient alors à la connexion. Absent,
    `requests` nu, comme avant — les autres fournisseurs ont un hôte fixe.

    ⚠️ Les credentials partent en **`data=`** (corps form-encodé, RFC 6749 §2.3.1),
    JAMAIS en `params=` : en query string ils entrent dans l'URL, donc dans le
    message de toute exception `requests`, dans les logs et chez le fournisseur.
    Et pas de `raise_for_status()` — son message embarque l'URL. On construit
    l'erreur nous-mêmes.
    """
    payload = {"grant_type": "authorization_code", "code": code,
               "client_id": client_id, "client_secret": client_secret,
               "redirect_uri": redirect, **(extra or {})}
    r = (session or requests).post(token_url, data=payload, timeout=timeout)
    host = (token_url or "").split("//")[-1].split("/")[0]
    try:
        body = r.json()
    except ValueError:
        raise OAuthExchangeRefused(
            f"Réponse illisible du serveur d'autorisation ({host}, HTTP {r.status_code}).")
    # Beaucoup de fournisseurs (Zoho…) répondent HTTP 200 avec l'erreur dans le corps.
    if r.status_code >= 400 or "error" in body:
        # `error` seul ne suffit PAS à diagnostiquer : `invalid_grant` est le code
        # fourre-tout d'OAuth 2 (code expiré, déjà consommé, verifier PKCE qui ne
        # correspond pas, appel depuis une IP non autorisée, jeton révoqué…). Le
        # fournisseur dit lequel dans `error_description` ; le jeter obligeait à
        # deviner à la main, une hypothèse à la fois. Vécu le 31/07 sur Salesforce.
        detail = " : ".join(str(v).strip() for v in (
            body.get("error") or body.get("message") or f"HTTP {r.status_code}",
            body.get("error_description"),
        ) if v)
        raise OAuthExchangeRefused(f"Échec de l'échange OAuth ({host}) : {detail}.")
    return body


# --- le grant est-il MORT, ou est-ce ma config qui est fausse ? ----------------

def grant_is_dead(status_code: int, body_text: str) -> bool:
    """`True` seulement si le serveur d'autorisation dit que le GRANT est mort
    (`invalid_grant`, RFC 6749 §5.2) — donc qu'une ré-autorisation est requise.

    ⚠️ Cette distinction garde une opération DESTRUCTRICE. Les appelants purgent le
    credential sur « réauth requise » ; or un AS répond 400 aussi pour `invalid_client`,
    `invalid_request`, `unauthorized_client` — c'est-à-dire pour une CONFIG fausse. Tant
    que tout 400/401 valait « grant mort », un client_secret mal saisi effaçait
    irréversiblement un refresh_token parfaitement valide, et l'utilisateur devait tout
    reconnecter pour une faute de frappe. Un incident de configuration doit remonter,
    pas détruire.

    Le corps prime sur le code : c'est lui qui porte le verdict de l'AS."""
    low = (body_text or "").lower()
    if "invalid_grant" in low:
        return True
    # Un 401 NU (sans corps exploitable) reste un rejet d'identifiants côté grant :
    # les AS qui ne renvoient pas de corps sur refresh révoqué existent. Un 400 nu,
    # lui, est trop ambigu pour justifier une purge.
    return status_code == 401 and not low.strip()
