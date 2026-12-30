"""Les APPLICATIONS de Custom API : une définition par org et par outil, servie à toutes
les clés qui lui sont liées, quel que soit leur palier (`docs/connector-vault.md` § Les
applications de Custom API).

Avant elles, un connecteur personnalisé ÉTAIT une ligne du coffre : son adresse, son mode
d'authentification et ses actions vivaient sur la clé (champs chiffrés + `config` de son
instance). Une clé personnelle ou d'équipe était donc un autre connecteur, sans actions,
et un outil sans clé d'org ne pouvait pas exister. L'application sépare les deux :

- **l'application** (`db/api_apps`) porte ce qui est NON secret et commun — la
  connexion (`CONNECTION_FIELDS`) et la définition (`custom_ops_definition`). Elle
  appartient à l'org ; seul un admin de l'org la crée, la modifie, la retire ;
- **ses clés** restent des lignes ordinaires du coffre (membre, équipe, org), sous le nom
  de compte de l'application, posées par les surfaces de toujours. À la pose, une clé du
  nom d'une application vivante de l'org reçoit la connexion de l'application
  (`completer_la_pose` : un champ de connexion qui diffère est REFUSÉ, jamais écrasé en
  silence) et le lien `meta.api_app = <id>`. Ce lien, et lui seul, fait d'une clé une clé
  de l'application : une clé posée avant, qui porte le même nom, reste ce qu'elle était —
  à sa création comme à chacune de ses REPOSES (faire tourner son secret ne la lie
  jamais : son secret part vers l'hôte pour lequel elle a été posée, pas vers celui de
  l'application). Elle sert alors à la place de l'application du même nom, et la liste
  le dit (`masked_by`) ;
- **à l'appel**, la cascade résout la clé comme avant ; `servie` compose la clé servie :
  ses secrets, la connexion de l'application, sa définition. Une clé liée dont
  l'application a été retirée, ou dont l'adresse ou le mode ont changé depuis la pose,
  REFUSE en le nommant (`api_app_removed`, `api_app_key_stale`) : son secret ne part
  jamais vers un hôte pour lequel personne ne l'a posé. En `oauth2_user`, la connexion
  d'un membre vaut pour le client et le point de jeton de sa connexion : un autre client
  la rend périmée de même, et le membre est invité à se reconnecter.

Qui accède à une application = qui détient une clé qui se résout pour lui : sa clé
personnelle, la clé de son équipe ACTIVE, la clé de l'org. Pas d'autre liste d'accès ici
— les règles de comptes (#1499) la porteront.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any, Callable, Optional
from urllib.parse import urlsplit

from .. import credentials_store, custom_ops, custom_ops_definition, egress, group_store
from ..db import api_apps as store
from ..providers import api as api_card
from . import adresse_de_carte, api_session
from . import health as connector_health

logger = logging.getLogger(__name__)

CONNECTOR = store.CONNECTOR
#: Ce que l'application fixe pour toutes ses clés : l'adresse et la façon de s'y
#: authentifier, jamais un secret.
CONNECTION_FIELDS = ("base_url", "auth_mode", "header_name", "query_param", "doc_path",
                     "token_url", "scope", "session", "authorize_url", "oauth_client_id",
                     "resource", "protocol", api_card.CALLER_FIELD)
#: Ce qu'une clé apporte : ses secrets, et l'identifiant qui va avec (le login d'un
#: couple basic, le client d'un oauth2 client-credentials). En `oauth2_user`, le jeton de
#: renouvellement du MEMBRE, posé par le flux « Connecter » (`auth/api_oauth.py`).
KEY_FIELDS = ("token", "username", "password", "client_id", "client_secret",
              "refresh_token")
#: Le mode où chaque membre se connecte lui-même au serveur d'autorisation de l'API.
OAUTH_USER = "oauth2_user"
#: Dans la connexion d'une application : les champs que la découverte MCP a remplis
#: (`auth/mcp_discovery.complete_app`), donc annoncés par le serveur distant et non
#: saisis par l'admin. Posé par la découverte seule (hors `CONNECTION_FIELDS`, aucune
#: route ne l'écrit) ; un champ que l'admin change ou vide en sort.
DECOUVERTS = "discovered"
#: Dans la connexion, posés par la découverte MCP seule (comme `DECOUVERTS`) : l'émetteur
#: annoncé par le serveur d'autorisation (RFC 8414 `issuer`) et s'il renvoie `iss` au
#: retour (RFC 9207). Ils tombent dès que l'adresse du serveur ou un point OAuth change.
ISSUER = "issuer"
ISS_ANNONCE = "iss_parameter_supported"
_DECOUVERTE_AS = (ISSUER, ISS_ANNONCE)


def est_decouvert(conn: dict, name: str) -> bool:
    """`name` de cette connexion a été annoncé par le serveur distant."""
    return name in (conn.get(DECOUVERTS) or [])


_ACCOUNT_MAX = 80


def ressource_canonique(url: str) -> str:
    """L'URI canonique d'un serveur MCP comme ressource (RFC 8707, spécification
    d'autorisation MCP) : schéma et hôte en minuscules, port omis quand c'est celui du
    schéma, chemin sans `/` final, ni requête ni fragment."""
    p = urlsplit((url or "").strip())
    schema, hote = (p.scheme or "").lower(), (p.hostname or "").lower()
    if ":" in hote:
        hote = f"[{hote}]"
    port = p.port
    if port is not None and port != {"https": 443, "http": 80}.get(schema):
        hote = f"{hote}:{port}"
    return f"{schema}://{hote}{p.path.rstrip('/')}"


def est_mcp_par_membre(conn: dict) -> bool:
    return (conn.get("protocol") or "") == "mcp" and \
        (conn.get("auth_mode") or "") == OAUTH_USER


def refus_d_origine(conn: dict) -> Optional[str]:
    """Pourquoi les points OAuth de cette connexion ne sont pas sur UNE origine — ou None.

    Le navigateur du membre va à `authorize_url`, son code et son verifier partent à
    `token_url`, son jeton de renouvellement aussi : les deux doivent être le même service
    d'autorisation (schéma, hôte, port), celui de l'émetteur découvert quand la découverte
    l'a lu (`ISSUER`), sinon celui que l'admin a déclaré par `authorize_url`. Une
    `resource` déclarée désigne l'API elle-même : en mode MCP l'adresse du serveur
    (`ressource_canonique`), en http une URI de l'origine de `base_url`."""
    a, t = (conn.get("authorize_url") or "").strip(), (conn.get("token_url") or "").strip()
    if a and t and _origine(a) != _origine(t):
        return (f"`authorize_url` ({_origine(a)}) and `token_url` ({_origine(t)}) must be "
                "on the same origin (scheme, host, port): one sign-in server.")
    emetteur = (conn.get(ISSUER) or "").strip()
    if emetteur:
        for name, v in (("authorize_url", a), ("token_url", t)):
            if v and _origine(v) != _origine(emetteur):
                return (f"`{name}` ({_origine(v)}) is not on the origin of the sign-in "
                        f"server's issuer ({_origine(emetteur)}).")
    ressource = (conn.get("resource") or "").strip()
    if ressource and est_mcp_par_membre(conn) and ressource_canonique(ressource) != \
            ressource_canonique(conn.get("base_url") or ""):
        return ("`resource` of an MCP server is its own address "
                f"({ressource_canonique(conn.get('base_url') or '')}): another value is "
                "refused.")
    if ressource and not est_mcp_par_membre(conn) and \
            _origine(ressource) != _origine(conn.get("base_url") or ""):
        return (f"`resource` ({_origine(ressource)}) must be on the API's own origin "
                f"({_origine(conn.get('base_url') or '')}): a token is asked for the API "
                "it is sent to, never for another one.")
    return None


class AppRefused(ValueError):
    """Un refus nommé (`code`) — traduit en 4xx par la REST, en erreur d'outil par MCP."""

    def __init__(self, status: int, code: str, message: str,
                 errors: Optional[list[str]] = None):
        super().__init__(message)
        self.code, self.message, self.status = code, message, status
        self.errors = errors or []


# ── La connexion : validée une fois, à l'écriture de l'application ──────────────────

def _champs() -> dict:
    return {f.name: f for f in api_card.CONNECTOR.credential_fields}


def valider_connexion(given: dict, *, titulaire: tuple,
                      base: Optional[dict] = None) -> dict:
    """La connexion normalisée (`base` complétée par `given`, un champ vide l'efface),
    ou `AppRefused` nommant le premier problème. Mêmes règles que la carte : un mode du
    jeu fermé, les champs que le mode rend pertinents et requis, `base_url` et
    `token_url` sous la garde d'egress."""
    unknown = sorted(set(given) - set(CONNECTION_FIELDS))
    if unknown:
        raise AppRefused(400, "invalid_app_connection",
                         f"unknown connection field(s): {', '.join(unknown)} — an app "
                         f"holds {', '.join(CONNECTION_FIELDS)}; keys hold the secrets.")
    out = dict(base or {})
    avant = dict(base or {})
    try:
        given = adresse_de_carte.reprendre(CONNECTOR, given, avant)
    except credentials_store.CredentialFieldsInvalid as e:
        raise AppRefused(400, "invalid_app_connection", e.message) from None
    for k, v in given.items():
        v = "" if v is None else str(v)
        if k != "session":
            v = v.strip()
        if v:
            out[k] = v.rstrip("/") if k == "base_url" else v
        else:
            out.pop(k, None)
    garde = [k for k in (avant.get(DECOUVERTS) or [])
             if out.get(k) and out.get(k) == avant.get(k)]
    if garde:
        out[DECOUVERTS] = garde
    else:
        out.pop(DECOUVERTS, None)
    # L'émetteur découvert ne vaut que pour l'adresse et les points d'où il a été lu.
    if any((out.get(k) or "") != (avant.get(k) or "")
           for k in ("base_url", "authorize_url", "token_url")):
        for k in _DECOUVERTE_AS:
            out.pop(k, None)
    mode = out.get("auth_mode", "")
    if mode not in api_card.AUTH_MODES:
        raise AppRefused(400, "invalid_app_connection",
                         f"`auth_mode` must be one of {', '.join(api_card.AUTH_MODES)}.")
    champs = _champs()
    choix = champs[api_card.CALLER_FIELD].choices
    if out.get(api_card.CALLER_FIELD, "off") not in choix:
        raise AppRefused(400, "invalid_app_connection",
                         f"`{api_card.CALLER_FIELD}` must be one of {', '.join(choix)}.")
    if api_card.is_caller_header(out.get("header_name")):
        raise AppRefused(400, "invalid_app_connection",
                         f"`header_name`: `{api_card.CALLER_HEADER}` is reserved, oto sets "
                         "it itself.")
    # An MCP server in `oauth2_user` mode SAYS where to sign in: what discovery finds
    # (`auth/mcp_discovery.py`) may be left empty here, filled at the first Connect.
    decouvrable = (set(("authorize_url", "token_url", "oauth_client_id"))
                   if mode == OAUTH_USER and out.get("protocol") == "mcp" else set())
    for name in CONNECTION_FIELDS:
        f = champs[name]
        relevant = not f.when or mode in f.when
        if not relevant:
            out.pop(name, None)
        elif f.required and not out.get(name) and name not in decouvrable:
            raise AppRefused(400, "invalid_app_connection",
                             f"`{name}` is required in `{mode}` mode.")
    p = urlsplit(out["base_url"])
    if p.scheme not in ("http", "https") or not p.hostname or p.username or p.password \
            or p.query or p.fragment:
        raise AppRefused(400, "invalid_app_connection",
                         "`base_url` is the API root (https://host/path): no user, no "
                         "`?query`, no `#`.")
    if mode == OAUTH_USER:
        for name in ("authorize_url", "token_url"):
            if name in decouvrable and not out.get(name):
                continue
            q = urlsplit(out.get(name, ""))
            if q.scheme != "https" or not q.hostname or q.username or q.password \
                    or q.fragment:
                raise AppRefused(400, "invalid_app_connection",
                                 f"`{name}` must be an https address of the sign-in "
                                 "server (no user, no `#`).")
        if out.get("resource") and "://" not in out["resource"] \
                and not out["resource"].startswith("urn:"):
            raise AppRefused(400, "invalid_app_connection",
                             "`resource` is an absolute URI (RFC 8707), e.g. "
                             "https://api.example.com.")
        refus = refus_d_origine(out)
        if refus:
            raise AppRefused(400, "invalid_app_connection", refus)
    for name in ("base_url", "token_url"):
        if out.get(name):
            try:
                egress.check_url(api_session.without_identifiers(out, name)[0],
                                 connector=CONNECTOR, field=name, titulaire=titulaire)
            except egress.EgressRefused as e:
                raise AppRefused(400, "egress_refused", str(e))
    return out


def valider_nom(account: str) -> str:
    """Le nom de compte de l'application — celui sous lequel ses clés se posent. Les
    cartes d'avant se nomment souvent comme elles s'affichent (« Acme Payroll ») : tout
    nom que le coffre accepte l'est ici, sauf `/` (le nom est un segment de route) et les
    caractères de contrôle."""
    a = (account or "").strip()
    if not a or len(a) > _ACCOUNT_MAX or "/" in a or any(ord(c) < 32 for c in a):
        raise AppRefused(400, "invalid_app_account",
                         f"`account` is the app's name, the one its keys are set under: "
                         f"1 to {_ACCOUNT_MAX} characters, no `/` (e.g. `crm_admin`).")
    return a


def valider_definition(given: dict, connection: dict, *, saved: Optional[dict]) -> dict:
    """`saved` : la définition que celle-ci remplace (None à la création)."""
    auth_header = connection.get("header_name") if connection.get("auth_mode") == "header" \
        else None
    try:
        return custom_ops_definition.validate_definition(
            given, auth_header=auth_header, saved=(saved or {}).get("operations") or [])
    except custom_ops.OperationsInvalid as e:
        raise AppRefused(400, "invalid_operations", f"{len(e.errors)} problem(s): {e}",
                         errors=list(e.errors))


# ── La pose d'une clé ───────────────────────────────────────────────────────────────

def org_de(entity_type: str, entity_id: str) -> Optional[int]:
    """L'org d'une ligne de coffre partageable : la sienne (org), celle de l'équipe,
    celle du couple (org, sub) d'une clé membre. None pour les autres paliers."""
    try:
        if entity_type == credentials_store.ORG:
            return int(entity_id)
        if entity_type == credentials_store.MEMBER:
            return int(str(entity_id).split(":", 1)[0])
        if entity_type == "group":
            g = group_store.get_group(int(entity_id))
            return int(g["org_id"]) if g else None
    except (TypeError, ValueError):
        return None
    return None


def refuser_le_jeton_hors_membre(entity_type: str, fields: Optional[dict]) -> None:
    """Le `refresh_token` du mode `oauth2_user` est la connexion d'UNE personne : il ne
    se pose qu'au palier membre. Une clé d'équipe ou d'org qui le porterait ferait
    parler toute l'équipe sous le nom de qui l'a obtenu."""
    if entity_type != credentials_store.MEMBER and \
            str((fields or {}).get("refresh_token") or "").strip():
        raise AppRefused(400, "refresh_token_member_only", (
            "`refresh_token` is a member's own sign-in (`oauth2_user` mode): it is set "
            "by that member's « Connect », never on a team or org key."))


def completer_la_pose(entity_type: str, entity_id: str, connector: str, account: str,
                      api_key: Optional[str],
                      fields: Optional[dict]) -> tuple[Optional[str], Optional[dict], dict]:
    """`(api_key, fields, meta)` d'une pose — inchangés, `meta` vide, quand ce n'est pas
    la clé d'une application vivante de l'org. Sinon les champs de connexion sont ceux de
    l'application (un champ envoyé qui DIFFÈRE est refusé, `api_app_field_fixed`), le nom
    affiché est le sien, et `meta` lie la clé à l'application (`api_app`).

    Une ligne EXISTANTE non liée (une carte posée avant l'application, du même nom) n'est
    JAMAIS liée par le nom : sa repose, partielle (le seul secret) ou complète, reste la
    repose d'une carte — elle garde sa destination. La lier ici ferait partir son nouveau
    secret vers l'hôte de l'application, que son porteur n'a jamais choisi ; la refuser
    l'empêcherait de faire tourner une clé peut-être compromise. Pour rejoindre
    l'application, son porteur retire sa carte puis pose sa clé sur celle de
    l'application."""
    if connector == CONNECTOR:
        refuser_le_jeton_hors_membre(entity_type, fields)
    if connector != CONNECTOR or not (account or "").strip():
        return api_key, fields, {}
    org = org_de(entity_type, entity_id)
    app = store.vivante(org, account.strip()) if org is not None else None
    if app is None:
        return api_key, fields, {}
    existante = store.ligne(entity_type, entity_id, account.strip())
    if existante is not None and existante["app_id"] is None:
        return api_key, fields, {}
    given = dict(fields or {})
    if (api_key or "").strip() and not given.get("token"):
        given["token"] = api_key.strip()
    conn = app["connection"] or {}
    for name in (*CONNECTION_FIELDS, "label"):
        sent = str(given.get(name) or "").strip()
        fixed = str((conn.get(name) if name != "label" else _label(app)) or "").strip()
        if name == "base_url":
            sent, fixed = sent.rstrip("/"), fixed.rstrip("/")
        lue = adresse_de_carte.masquer_champs(CONNECTOR, {name: fixed})[name]
        if sent and sent not in (fixed, lue):
            raise AppRefused(400, "api_app_field_fixed", (
                f"`{name}` is set by the app `{app['account']}` for all its keys "
                f"({lue or 'empty'}): send only the key's own fields "
                f"({', '.join(KEY_FIELDS)}). An org admin changes the app itself."))
        given.pop(name, None)
    # Sans les identifiants d'une adresse : la clé est servie avec la connexion de
    # l'application (`servie`), qui reste seule à les porter.
    given.update(adresse_de_carte.retirer_champs(
        CONNECTOR, {k: v for k, v in conn.items() if k in CONNECTION_FIELDS and v}))
    given["label"] = _label(app)
    return None, given, {store.META_KEY: int(app["id"])}


# ── L'appel : la clé servie ────────────────────────────────────────────────────────

@dataclass(frozen=True)
class CleServie:
    """La clé que les outils `api*` utilisent : la ligne gagnante de la cascade (son
    propriétaire, son compte, ses secrets), composée avec son application quand elle y
    est liée. Les champs ne sortent jamais par `repr` (#564)."""
    entity_type: str
    entity_id: str
    account: str
    fields: dict = field(repr=False)
    app: Optional[dict] = field(default=None, repr=False)


def _origine(url: str) -> str:
    """`scheme://hôte:port` — ce qui désigne QUI reçoit la requête. Le chemin, lui, peut
    changer sans que le secret change de destinataire."""
    p = urlsplit((url or "").strip())
    port = p.port or {"https": 443, "http": 80}.get((p.scheme or "").lower())
    return f"{(p.scheme or '').lower()}://{(p.hostname or '').lower()}:{port}"


def destination(conn: dict) -> tuple:
    """Tout ce qui décide OÙ partent les secrets d'une clé, pour une connexion donnée :
    l'origine de `base_url`, le mode, l'origine de `token_url` (oauth2 : le secret client
    y est posté) et les étapes de connexion (session, visitor : leurs hôtes reçoivent le
    mot de passe ou les cookies). En `oauth2_user`, aussi le client (`oauth_client_id`)
    et le point de jeton ENTIER : le jeton de renouvellement d'un membre a été émis pour
    CE client par CE serveur, et ne vaut pas pour un autre — l'envoyer avec un autre
    client échoue à chaque appel. Deux connexions de même destination servent la même
    clé ; sinon la clé posée pour l'une ne part pas vers l'autre. Le secret client n'en
    est pas : le faire tourner ne périme aucune connexion."""
    mode = (conn.get("auth_mode") or "").strip()
    return (_origine(conn.get("base_url", "")), mode,
            _origine(conn.get("token_url", "")) if mode in ("oauth2", OAUTH_USER) else "",
            (conn.get("session") or "") if mode in ("session", "visitor") else "",
            ((conn.get("oauth_client_id") or "").strip(),
             _point_de_jeton(conn.get("token_url") or "")) if mode == OAUTH_USER else ())


def inviter_a_reconnecter(account: str) -> str:
    """Ce qu'un membre fait quand sa connexion `oauth2_user` ne sert plus."""
    return (f"click « Connect » again on the Custom API app « {account} » "
            "(your connectors page)")


def raison_perimee(app: dict) -> str:
    """Pourquoi une clé liée à `app` ne sert plus depuis que sa destination a changé —
    la marque posée sur chacune (`health_reason`), lue par la liste du membre."""
    conn = app.get("connection") or {}
    if (conn.get("auth_mode") or "") == OAUTH_USER:
        return ("The app's sign-in (client or sign-in server) changed since this "
                f"connection was made: {inviter_a_reconnecter(app['account'])}.")
    return (f"The app `{app['account']}` now sends its keys to "
            f"{_origine(conn.get('base_url', ''))} (`{conn.get('auth_mode')}` mode): set "
            "the key again on the app's card.")


def servie(rc) -> CleServie:
    """La clé servie pour `rc` (une `ResolvedCredential` de `api`). Une clé non liée
    passe inchangée — le comportement d'avant les applications."""
    et, eid, account = rc.entity_type, str(rc.entity_id), rc.account
    app_id = store.lien(et, eid, account)
    if app_id is None:
        return CleServie(et, eid, account, rc.fields)
    app = store.get(app_id)
    if app is None or app["archived_at"] is not None or org_de(et, eid) != app["org_id"]:
        raise AppRefused(409, "api_app_removed", (
            f"the Custom API app `{account}` this key belongs to was removed by an org "
            "admin: ask them, or remove the key."))
    fields = rc.fields
    conn = app["connection"] or {}
    if destination(fields) != destination(conn):
        # The member's list reads this mark (`acces_par_app`). The change of the app
        # marks every key it makes stale; this marks one made stale before that existed.
        connector_health.mark_rejected(et, eid, CONNECTOR, account, raison_perimee(app))
        if (conn.get("auth_mode") or "") == OAUTH_USER and \
                (fields.get("auth_mode") or "") == OAUTH_USER:
            raise AppRefused(409, "api_app_key_stale", (
                f"the app `{account}` now signs its members in with another client or "
                "sign-in server than the one this connection was made with: it is not "
                f"used — {inviter_a_reconnecter(account)}."))
        raise AppRefused(409, "api_app_key_stale", (
            f"the app `{account}` now sends its keys to "
            f"{_origine(conn.get('base_url', ''))} (`{conn.get('auth_mode')}` mode), and "
            f"this key was set for {_origine(fields.get('base_url', ''))} "
            f"(`{fields.get('auth_mode')}` mode, same token URL and sign-in steps "
            "required): it is not sent there. Set the key again on the app's card."))
    merged = {**{k: v for k, v in fields.items() if k not in CONNECTION_FIELDS},
              **{k: v for k, v in conn.items() if k in CONNECTION_FIELDS}}
    return CleServie(et, eid, account, merged, app)


# ── Le secret CLIENT d'une application `oauth2_user` ───────────────────────────────
#
# Un serveur de connexion qui n'accepte qu'un client CONFIDENTIEL refuse l'échange d'un
# client public (`invalid_client`). L'admin pose alors, avec `oauth_client_id`, le secret
# de ce client : rangé au coffre hors cascade (`credentials_store.set_api_app_client`),
# avec ce pour quoi il a été posé — le client, l'origine de l'API, celle du point de
# jeton quand elle était connue. Il ne part QUE vers ce point de jeton-là : une
# application dont le client ou une origine a changé depuis le refuse en le nommant
# (`api_app_client_secret_stale`), et un admin qui change l'un d'eux sans reposer le
# secret le retire (`secret_client_perime`).

def _point_de_jeton(url: str) -> str:
    """Le point de jeton tel qu'il est lié au secret : l'URL ENTIÈRE (origine + chemin,
    sans `/` final ni requête) — un même hôte sert plusieurs serveurs (un tenant, un
    realm par chemin), et le secret de l'un ne part pas vers l'autre."""
    url = (url or "").strip()
    if not url:
        return ""
    return _origine(url) + urlsplit(url).path.rstrip("/")


def _lien_du_secret(conn: dict) -> dict:
    return {"client_id": (conn.get("oauth_client_id") or "").strip(),
            "base_origin": _origine(conn.get("base_url", "")),
            "token_endpoint": _point_de_jeton(conn.get("token_url") or "")}


def exiger_secret_client_admissible(conn: dict) -> None:
    """`AppRefused` quand cette connexion ne peut pas recevoir de secret client."""
    if (conn.get("auth_mode") or "") != OAUTH_USER:
        raise AppRefused(400, "invalid_app_connection", (
            "`oauth_client_secret` serves only an app in `oauth2_user` mode (its "
            "members' sign-in): other modes hold their secrets in their keys."))
    if not (conn.get("oauth_client_id") or "").strip():
        raise AppRefused(400, "invalid_app_connection", (
            "`oauth_client_secret` goes with the client it belongs to: set "
            "`oauth_client_id` too."))


def poser_secret_client(app: dict, secret: str, by: Optional[str]) -> None:
    """Pose le secret client de l'application, lié à sa connexion ACTUELLE."""
    conn = app.get("connection") or {}
    exiger_secret_client_admissible(conn)
    lien = _lien_du_secret(conn)
    credentials_store.set_api_app_client(int(app["org_id"]), int(app["id"]),
                                         {"client_secret": secret.strip(), **lien},
                                         set_by=by)


def retirer_secret_client(app: dict) -> bool:
    return credentials_store.clear_api_app_client(int(app["org_id"]), int(app["id"]))


def secret_client_pose(app: dict) -> bool:
    return credentials_store.api_app_client_set(int(app["org_id"]), int(app["id"]))


def secret_client_perime(avant: dict, apres: dict) -> bool:
    """Après un changement de la connexion par un ADMIN : le secret posé pour `avant`
    n'appartient plus à `apres` (autre mode, autre client, autre API, autre point de
    jeton — y compris un point de jeton SAISI là où il n'y en avait pas : seule la
    découverte peut remplir un point vide sans retirer le secret, `lier_au_point_decouvert`)."""
    if (apres.get("auth_mode") or "") != OAUTH_USER:
        return True
    return _lien_du_secret(avant) != _lien_du_secret(apres)


def lier_au_point_decouvert(app: dict) -> None:
    """Après la découverte MCP (`auth/mcp_discovery.complete_app`) : un secret posé
    quand le point de jeton n'était pas encore connu est lié au point découvert — tenu à
    l'origine de l'émetteur que le serveur annonce — et à lui seul désormais."""
    blob = credentials_store.get_api_app_client(int(app["org_id"]), int(app["id"]))
    if not blob or blob.get("token_endpoint"):
        return
    lien = _lien_du_secret(app.get("connection") or {})
    if not lien["token_endpoint"] or blob.get("client_id") != lien["client_id"] or \
            blob.get("base_origin") != lien["base_origin"]:
        return
    credentials_store.set_api_app_client(int(app["org_id"]), int(app["id"]),
                                         {**blob, **lien}, set_by=None)


def secret_client(app: dict, *, envoi: Optional[dict] = None) -> Optional[str]:
    """Le secret client à envoyer au point de jeton de l'application, None quand aucun
    n'est posé (client public). `AppRefused` (`api_app_client_secret_stale`) quand il a
    été posé pour un autre client ou une autre destination : il ne part pas. `envoi` =
    ce qui part RÉELLEMENT (`oauth_client_id`, `token_url`), jugé à la place de la
    connexion de l'application pour ces champs."""
    try:
        blob = credentials_store.get_api_app_client(int(app["org_id"]), int(app["id"]))
    except credentials_store.SecretUnpackError:
        raise AppRefused(409, "api_app_client_secret_unreadable", (
            f"The client secret of the Custom API app `{app.get('account')}` cannot be "
            "read: an org admin sets it again on the app."))
    if not blob or not (blob.get("client_secret") or "").strip():
        return None
    courant = _lien_du_secret({**(app.get("connection") or {}), **(envoi or {})})
    # A secret set before an MCP server's discovery has no endpoint yet: it is bound at
    # discovery (`lier_au_point_decouvert`); until then it is NOT sent.
    if (blob.get("client_id") != courant["client_id"]
            or blob.get("base_origin") != courant["base_origin"]
            or (blob.get("token_endpoint") or "") != courant["token_endpoint"]):
        raise AppRefused(409, "api_app_client_secret_stale", (
            f"The client secret of the Custom API app `{app.get('account')}` was set "
            "for another client or sign-in server: it is not sent. An org admin sets it "
            "again on the app."))
    return blob["client_secret"]


def definition(app: dict) -> dict:
    """La définition d'une application, chaque clé présente (même forme que celle d'une
    instance, `api_operations.definition_of`)."""
    d = app.get("definition") or {}
    ops = d.get("operations")
    return {"label": _label(app), "description": d.get("description"),
            "logo_domain": d.get("logo_domain"), "headers": d.get("headers") or {},
            "variables": d.get("variables") or {},
            "operations": ops if isinstance(ops, list) else [],
            "mcp_tools": d.get("mcp_tools") or []}


def _label(app: dict) -> str:
    return ((app.get("definition") or {}).get("label") or app["account"]).strip()


# ── Ce que voit un membre ───────────────────────────────────────────────────────────

def candidates(org_id: int, sub: Optional[str],
               group_id: Optional[int]) -> list[tuple[str, str]]:
    """Les lignes du coffre qui pourraient servir `sub`, dans l'ordre de la cascade :
    la sienne dans l'org, celle de son équipe active, celle de l'org."""
    out = []
    if sub:
        out.append((credentials_store.MEMBER, credentials_store.member_id(org_id, sub)))
    if group_id is not None:
        out.append(("group", str(group_id)))
    out.append((credentials_store.ORG, str(org_id)))
    return out


#: L'état connu de la clé qui sert (`Acces.health`) : elle va bien, elle est marquée
#: refusée (grant mort, client refusé, destination changée, sonde en échec — à reposer ou
#: à reconnecter), ou son compte est à sec.
SANTE_OK, SANTE_REJETEE, SANTE_A_SEC = "ok", "rejected", "no_quota"


@dataclass(frozen=True)
class Acces:
    """Ce qui servirait `sub` pour une application. `access` = le palier de SA clé liée
    qui la servirait (None = aucune). `masked_by` = le palier d'une clé du MÊME nom qui
    gagne la cascade sans être une clé de cette application (une carte non liée, ou la
    clé d'une application retirée) : c'est elle qui sert, pas l'application — `access`
    est alors None, quoi que portent les paliers en dessous. `health` = l'état CONNU de
    cette clé (`SANTE_*`, lu dans sa marque de santé, sans appel réseau ; None sans
    clé), `issue` = la raison de la marque quand elle ne va pas."""
    access: Optional[str] = None
    masked_by: Optional[str] = None
    health: Optional[str] = None
    issue: Optional[str] = None


def _sante(r: dict) -> tuple[str, Optional[str]]:
    """`(health, issue)` d'une ligne de `store.cles_de` — même lecture que
    `credentials_store.credential_health` : une marque sans motif reste une marque."""
    if r.get("health_ko") != "true":
        return SANTE_OK, None
    why = r.get("health_reason") or "Rejected at the last check (reason not kept)."
    if r.get("health_verdict") == credentials_store.NO_QUOTA_VERDICT:
        return SANTE_A_SEC, why
    return SANTE_REJETEE, why


def acces_par_app(org_id: int, sub: Optional[str], group_id: Optional[int],
                  apps: list[dict]) -> dict[int, Acces]:
    """`{id d'application: Acces}` pour ces applications de l'org, d'après la PREMIÈRE
    clé de leur nom dans l'ordre de la cascade (membre, équipe active, org) — celle qui
    servirait. UNE requête pour toutes, par le préfixe de la clé primaire du coffre
    (jamais un balayage de `meta`)."""
    cands = candidates(org_id, sub, group_id)
    rang = {c: i for i, c in enumerate(cands)}
    premiere: dict[str, dict] = {}
    for r in sorted(store.cles_de(cands),
                    key=lambda r: rang[(r["entity_type"], str(r["entity_id"]))]):
        premiere.setdefault(r["account"], r)
    out: dict[int, Acces] = {}
    for a in apps:
        r = premiere.get(a["account"])
        if r is None:
            out[int(a["id"])] = Acces()
            continue
        niveau = "member" if r["entity_type"] == credentials_store.MEMBER else r["entity_type"]
        if r["app_id"] == int(a["id"]):
            sante, raison = _sante(r)
            out[int(a["id"])] = Acces(access=niveau, health=sante, issue=raison)
        else:
            out[int(a["id"])] = Acces(masked_by=niveau)
    return out


def acces(app: dict, org_id: int, sub: Optional[str],
          group_id: Optional[int]) -> Acces:
    """Ce qui servirait `sub` pour CETTE application."""
    return acces_par_app(org_id, sub, group_id, [app])[int(app["id"])]


def resume(app: dict, *, access: Optional[str], masked_by: Optional[str] = None) -> dict:
    d = definition(app)
    return {"account": app["account"], "label": d["label"],
            "description": d["description"], "logo_domain": d["logo_domain"],
            "actions_count": len(d["operations"]), "scope": "app", "access": access,
            "masked_by": masked_by, "operations": d["operations"],
            **({"protocol": "mcp"}
               if (app.get("connection") or {}).get("protocol") == "mcp" else {})}


def sante_d_acces(servi: Acces) -> dict:
    """Ce qu'une vue d'application dit de l'état CONNU de la clé qui sert le membre :
    `access_health` (`SANTE_*`, None sans clé) et `access_issue` (la raison de la
    marque)."""
    return {"access_health": servi.health, "access_issue": servi.issue}


def equipe_active(sub: str, org_id: int) -> Optional[int]:
    """L'équipe dont la clé servirait les agents de `sub` dans cette org : celle de
    l'appel (`access.current_group`), sinon son équipe ACTIVE si elle est de l'org. Une
    page du tableau de bord consulte l'org (`X-Oto-Org`) sans désigner d'équipe — le
    niveau org pour la cascade d'un appel REST ; mais ses agents, eux, appellent depuis
    son équipe active, et c'est ce que la page doit dire."""
    from .. import access
    g = access.current_group(sub)
    if g is not None:
        return g
    ag = group_store.get_active_group(sub)
    if ag is not None and (group_store.get_group(ag) or {}).get("org_id") == int(org_id):
        return ag
    return None


def pour_membre(org_id: int, sub: Optional[str],
                group_id: Optional[int] = None, *,
                avec: Optional[Callable[[dict], dict]] = None) -> list[dict]:
    """Les applications de l'org vues par `sub` : chacune avec le palier de la clé qui
    le servirait (`access`, None = pas de clé pour lui) et, quand une clé du même nom
    qui n'est pas la sienne sert à sa place, son palier (`masked_by`). `group_id` = son
    équipe ACTIVE, lue ici quand elle n'est pas donnée. `avec(app)` = des champs de plus
    par application, tirés de l'application déjà lue. Fail-open, journalisé : une liste
    qui tombe ne doit pas emporter celle des connecteurs d'avant."""
    try:
        apps = store.lister(org_id)
        if not apps:
            return []
        if group_id is None and sub:
            group_id = equipe_active(sub, org_id)
        servies = acces_par_app(org_id, sub, group_id, apps)
        return [{**resume(a, access=servies[int(a["id"])].access,
                          masked_by=servies[int(a["id"])].masked_by),
                 **sante_d_acces(servies[int(a["id"])]), **(avec(a) if avec else {})}
                for a in apps]
    except Exception:
        logger.warning("api_apps : applications de l'org %s illisibles (omises)", org_id,
                       exc_info=True)
        return []


def _iso(v) -> Optional[str]:
    return v if isinstance(v, (str, type(None))) else v.isoformat()


def apercu(app: dict, *, avec_cles: bool) -> dict[str, Any]:
    """Ce qu'on lit d'une application : sa connexion (non secrète), sa définition — et,
    `avec_cles` (un admin de l'org), le palier de chacune de ses clés. Jamais un secret.
    ⚠️ `avec_cles` lit `cles_liees`, que rien n'indexe : réservé à la page d'un admin."""
    out = {**resume(app, access=None), "id": int(app["id"]),
           "connection": adresse_de_carte.masquer_champs(CONNECTOR, app["connection"] or {}),
           "definition": definition(app)}
    if avec_cles:
        out["keys"] = [_cle(c) for c in store.cles_liees(int(app["id"]))]
    return out


def _cle(c: dict) -> dict:
    membre = c["entity_type"] == credentials_store.MEMBER
    return {"level": "member" if membre else c["entity_type"],
            "owner": str(c["entity_id"]).split(":", 1)[-1] if membre else str(c["entity_id"]),
            "set_at": _iso(c["set_at"]), "set_by": c["set_by"]}
