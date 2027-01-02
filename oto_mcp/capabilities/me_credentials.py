"""Credential PERSONNEL d'un connecteur : le poser, en lire l'état, le retirer.

Trois routes écrites à la main jusqu'au 2026-08-27, portées en capacités (ADR 0009)
— mêmes chemins, mêmes codes, même corps sur le fil. Ce qui change est ce que la
surface DIT d'elle-même : c'est par ici que tout le monde branche ses clés, et
l'OpenAPI dérivé n'en décrivait rien (`_legacy`, « forme du corps non dérivable »),
donc un intégrateur ne pouvait pas savoir qu'on pose un second compte avec `account`.

**Pas de face MCP** (`mcp=None`) : un secret brut ne passe jamais en argument d'outil,
il transiterait dans le contexte du modèle. C'est la règle du repo, pas un oubli.

⚠️ **La lecture ne rend plus AUCUNE valeur de champ secret** (décision du 2026-08-31,
oto-backend#671). Elle en rendait jusque-là la valeur ENTIÈRE, en clair, pour tout champ
déclaré `reveal=True` — et c'était le défaut de 55 connecteurs, dont 49 ne l'avaient
jamais décidé. Le cran `reveal` est retiré du registre ; `secret=False` décide seul, et
ce que le front voyait déjà (`auth.fields[].secret`) devient la règle entière.

⚠️ **Le corps du POST est LIBRE par nature** : ses clés sont les `credential_fields`
du connecteur visé (`GET /api/connectors` les publie), plus `account`. Aucun `Input`
statique ne peut les énumérer — d'où `body_field="fields"` : le corps ENTIER devient
la valeur d'un champ déclaré, et la garde « champ inconnu » continue de couvrir la
query string et les paramètres de chemin.
"""
from __future__ import annotations

import logging
from ..journal_erreurs import type_de

logger = logging.getLogger(__name__)

from typing import Literal, NamedTuple, Optional

from pydantic import BaseModel, ConfigDict
from starlette.concurrency import run_in_threadpool

from ..connectors import adresse_de_carte, api_apps, destination_de_carte
from .. import access, providers, credentials_store, db, journal_secrets, roles
from ._authz import SUB_ONLY, _refus_chef_d_equipe, _refus_org_admin
from ._refus_de_pose import REFUS_DE_DESTINATION
from ._avis_de_retrait import avis_de_retrait
from ._retrait_hubspot import REFUS_DE_DESINSTALLATION, desinstaller_avant_retrait
from ._types import (AuthzDenied, Capability, DeclaredError, ResolvedCtx,
                     RestBinding)
from .registry import CAPABILITIES

_PATH = "/api/settings/api-keys/{provider}"


# --- Entrées ----------------------------------------------------------------

class CredentialGetInput(BaseModel):
    provider: str
    # Palier lu — `member` (le tien, défaut), `group` ou `org` ; les deux derniers
    # exigent d'être admin du palier, exactement comme pour le retrait.
    scope: str = "member"
    # Compte NOMMÉ précis ; vide = le compte mono historique.
    account: str = ""
    # ⚠️ **Toujours refusé** (403 `secret_never_revealed`) — et c'est sa seule raison
    # d'être. Ce champ existe pour que « rends-moi la valeur » ait une réponse NOMMÉE,
    # au lieu du `400 unknown_fields` générique de l'adaptateur ou, pire, d'un 200 au
    # corps amputé qu'un appelant lirait « aucune clé posée ». Il ne s'ouvrira pas :
    # la décision du 2026-08-31 (#671) est que la valeur ne sort plus, pour personne.
    reveal: bool = False


class CredentialSetInput(BaseModel):
    provider: str
    # Le corps entier (cf. `body_field`) : les champs déclarés par le connecteur,
    # plus `account` (nom du compte visé, absent = le compte mono historique).
    fields: dict[str, str] = {}


class CredentialClearInput(BaseModel):
    provider: str
    # Niveau de l'instance à retirer — `org`/`group` exigent d'être admin du palier.
    scope: str = "member"
    # Compte NOMMÉ précis ; vide = le compte mono historique.
    account: str = ""


# --- Sorties ----------------------------------------------------------------

class CredentialState(BaseModel):
    """État d'un credential, au palier demandé. **Aucune valeur de champ SECRET n'en
    sort** : seuls les champs non secrets (une URL de base, un email, une région) sont
    rendus. Ce qui reconnaît une clé sans la lire est servi à côté — présence, date de
    pose, auteur, et une empreinte courte non inversible par champ secret renseigné.

    ⚠️ **La clé d'un champ secret est ABSENTE du corps**, jamais `null` ni `""`. Un
    champ vidé se lirait « aucune clé posée » et un appelant continuerait sur du vide ;
    absent, il casse là où il est lu. C'est le mode d'échec qui a décidé de la forme.

    ⚠️ Une clé d'API se relisait jusqu'au 2026-08-31 (#671), et c'était le DÉFAUT de
    55 connecteurs. Elle ne se relit plus **nulle part** : pour en changer, on repose.

    ⚠️ Ce qui rend une modification PARTIELLE praticable n'a jamais été la révélation,
    mais le MERGE côté serveur (#448) : les champs absents du corps du POST sont
    complétés depuis le coffre. Relire la config non secrète continue de marcher ;
    le secret, lui, n'a jamais eu besoin de repasser par le client."""
    model_config = ConfigDict(extra="allow")   # les champs non secrets varient par connecteur
    provider: str
    configured: bool
    # Palier effectivement lu, et compte visé ('' = compte mono).
    # ⚠️ **Préfixés `read_` À DESSEIN.** Ce corps est PLAT et ses autres clés sont
    # celles du connecteur : `http` déclare un champ nommé `scope` (les scopes
    # oauth2). Un `scope:` d'enveloppe l'aurait écrasé — la valeur non secrète serait
    # partie en silence, ou l'enveloppe aurait menti. Toute clé ajoutée ici doit
    # rester impossible à confondre avec un `credential_field` — d'où le préfixe sur
    # les trois clés ajoutées avec #671, y compris celles qui sonnent comme des méta.
    read_scope: str = "member"
    read_account: str = ""
    # Quand la ligne a été posée, et par qui (le `sub` de l'auteur). Ce que « c'est
    # bien la bonne clé » veut dire quand on ne peut plus la lire.
    read_set_at: Optional[str] = None
    read_set_by: Optional[str] = None
    # `{nom du champ secret: 4 caractères}` — un HMAC lié à la ligne du coffre, jamais
    # des caractères du secret (cf. `journal_secrets.fingerprint`). Le front l'affiche
    # `•••• 3f7a`. Un champ secret VIDE n'y figure pas : une empreinte du vide dirait
    # « il y a quelque chose » et serait la même pour tous les champs vides.
    read_fingerprints: dict[str, str] = {}


class CredentialSaved(BaseModel):
    """Credential posé et chiffré. ⚠️ `verified: false` ne veut pas dire « cassé » :
    le connecteur n'a peut-être aucune sonde, ou la pose est volontairement
    incomplète (connexion en deux temps — `pending_action` dit alors quoi faire)."""
    ok: bool
    provider: str
    org_id: int
    # Le compte posé ('' = compte mono). Un connecteur qui ne résout pas les comptes
    # nommés REFUSE un `account` non vide (400 `single_account_connector`).
    account: str
    verified: bool
    pending_action: Optional[str] = None
    # Une partie de la saisie enregistrée ne servira pas (jamais un refus). Absent = rien.
    notice: Optional[str] = None


class CredentialCleared(BaseModel):
    ok: bool
    provider: str
    account: str
    # Le palier EFFECTIF : hors de `_PALIERS`, l'entrée est ramenée à `member` (#437).
    scope: Literal["member", "group", "org"]
    # Ce que ce retrait CASSE, dit à celui qui le fait (oto#59). Le retrait a eu lieu :
    # c'est un avertissement, jamais un refus — retirer sa propre clé est un droit.
    #
    # ⚠️ `None` ne veut pas dire « rien ne dépend de cette clé ». Seules les
    # dépendances DÉCLARÉES sont vues (la liste d'outils d'un déclencheur) ; un agent
    # programmé qui dérive ses outils de sa procédure en dépend sans le déclarer. Cette
    # mesure sous-estime, jamais l'inverse.
    warning: Optional[str] = None


# --- Garde partagée ---------------------------------------------------------

# Les paliers de cette surface, dans l'ordre où on les nomme à l'appelant.
_PALIERS = ("member", "group", "org")

# La surface qui pose une clé d'ORG — citée par le refus de la POSE, qui n'a pas de
# `scope` à proposer. Chemin littéral du binding de `org.secret.set` : un test le
# confronte aux routes réellement servies, pour qu'un remède cité reste atteignable.
_POSE_ORG = "/api/orgs/{id}/secrets/{provider}"


def _palier_accepte(provider: str, scope: str) -> bool:
    """Ce palier accepte-t-il une clé SAISIE pour ce connecteur ? — `byo_user` au
    palier membre, org-partageable aux paliers équipe et org.

    ⚠️ **Lue par la garde ET par son message.** C'est la même fonction qui refuse et
    qui énumère les paliers à proposer : deux lecteurs séparés dériveraient, et le
    refus se remettrait à nommer une cause qui n'est plus la sienne — précisément le
    défaut corrigé le 2026-09-08."""
    return (providers.is_org_shareable(provider) if scope in ("org", "group")
            else providers.is_byo_user(provider))


def _paliers_acceptes(provider: str) -> tuple[str, ...]:
    return tuple(p for p in _PALIERS if _palier_accepte(provider, p))


def _exiger_credentialable(provider: str, scope: str = "member", *,
                           formulaire: bool = True, pose: bool = False):
    """Le connecteur qui accepte un credential SAISI à ce palier — ou un refus qui dit
    LAQUELLE des quatre raisons a mordu, et par où passer.

    Ces quatre-là rendaient un `None` indistinct jusqu'au 2026-09-08, et les trois
    appelants le traduisaient tous en `404 unknown_provider` / « Connecteur inconnu » :

    1. le nom n'est pas au registre — le seul vrai « inconnu » ;
    2. le connecteur DÉLÈGUE sa clé (`credential_of`) : whatsapp, telegram et les
       autres canaux la posent sur `unipile` ;
    3. il n'a aucun champ de saisie : sa connexion passe par un flux dédié (session
       de navigateur, consentement OAuth) — il n'y a pas de formulaire à servir ;
    4. il en a un, mais pas à CE palier — `http`, org-partageable et jamais
       `byo_user`, refusé au palier membre qui est le DÉFAUT.

    ⚠️ **Le coût était dans le TEXTE, pas dans le refus.** Le 2026-09-08, deux
    sessions ont lu « Connecteur inconnu : `http` » et en ont déduit que la production
    tournait une version antérieure au connecteur ; l'une est partie chercher un
    arbitrage de déploiement qui n'existait pas. Un refus qui nomme la mauvaise cause
    envoie chercher au mauvais endroit — c'est plus cher qu'un refus tout court. La
    mesure du 2026-09-08 : **29 des connecteurs du registre** recevaient « inconnu »
    au palier membre.

    C'est le pendant du bug de comportement du 2026-08-27, où ce même chemin évaluait
    l'éligibilité au mauvais palier et faisait échouer tous les ponts clients (ADR
    0003/0037, oto-backend#448). Le comportement avait été corrigé ce jour-là ; le
    message, lui, continuait de désigner le registre.

    `formulaire=False` : le RETRAIT n'exige pas de champ de saisie (on efface aussi une
    session de navigateur, brevo/crunchbase) — et il ne refuse pas non plus un
    connecteur délégué, dont l'effacement est aujourd'hui un no-op accepté.
    `pose=True` : la pose n'a pas de `scope`, son refus cite donc la route d'org.

    ⚠️ **Ce que ce refus décrit est la règle de CETTE surface**, pas celle du coffre :
    `providers.require_credential("group", …)` accepte `org_shareable OU byo_user` là
    où `_palier_accepte` exige `org_shareable`. La divergence est antérieure et n'est
    pas touchée ici (elle change ce qui est LU, pas ce qui est DIT) — mais elle est
    la raison pour laquelle le texte ci-dessous dit « cette surface », jamais
    « nulle part »."""
    c = providers.connector_for_provider(provider)
    if c is None:
        raise AuthzDenied(
            404, "unknown_provider",
            f"Connecteur inconnu : `{provider}` n'est pas au registre "
            f"(`GET /api/connectors` liste les noms servis)."
            + providers.refus_renomme(provider))
    porteur = providers.credential_provider(provider)
    if formulaire and porteur != provider:
        raise AuthzDenied(
            400, "credential_delegated",
            f"`{provider}` ne porte pas de clé à lui : elle se pose sur `{porteur}`, "
            f"un seul compte fournisseur pour toutes ses connexions. Rejoue sur "
            f"`{porteur}`.")
    if formulaire and not c.secret_fields:
        raise AuthzDenied(
            400, "no_credential_form",
            f"`{provider}` est au registre, mais il n'a aucun champ de credential à "
            f"saisir : sa connexion passe par un flux dédié — session de navigateur "
            f"hébergée ou consentement OAuth — depuis sa carte de connecteur "
            f"(`GET /api/connectors`).")
    if not _palier_accepte(provider, scope):
        raise AuthzDenied(400, "wrong_credential_scope",
                          _refus_de_palier(provider, scope, pose=pose))
    return c


def _refus_de_palier(provider: str, scope: str, *, pose: bool = False) -> str:
    """Le texte du refus de palier : la cause, puis la DESTINATION. Nommer la cause ne
    suffit pas — « ce connecteur ne se pose qu'au palier organisation » dit quoi faire,
    « connecteur inconnu » envoie chercher ailleurs."""
    acceptes = _paliers_acceptes(provider)
    debut = (f"`{provider}` est bien au registre, mais cette surface n'y sert pas de "
             f"credential au palier `{scope}`")
    if not acceptes:
        return (f"{debut} : il n'accepte aucune clé apportée, à aucun palier — il est "
                f"servi par la clé de la plateforme, il n'y a rien à poser.")
    liste = " et ".join(f"`{p}`" for p in acceptes)
    palier = ("palier " if len(acceptes) == 1 else "paliers ") + liste
    if pose:
        # La pose écrit TOUJOURS au palier membre (ADR 0033) : lui proposer un `scope`
        # serait un remède inatteignable depuis sa propre face. On cite la surface qui,
        # elle, pose la clé du palier visé.
        return (f"{debut} : elle pose TA clé (palier `member`), et ce connecteur se "
                f"pose au {palier}. Une clé d'org se pose par "
                f"`PUT {_POSE_ORG}` (admin d'org requis).")
    vise = "org" if "org" in acceptes else acceptes[0]
    return (f"{debut} : il se pose au {palier}. Rejoue avec `scope={vise}`.")


def _scoped_entity(ctx: ResolvedCtx, scope: str, org_id) -> tuple[str, str]:
    """L'entité du coffre visée par un palier, et le droit qu'elle exige.

    Source unique de la lecture et du retrait : `member` (soi, aucune condition
    au-delà du contexte d'org), `group` (admin de l'équipe ACTIVE), `org` (admin
    de l'org de contexte). L'org_admin subsume l'admin d'équipe (`can_admin_group`)."""
    if scope == "org":
        if org_id is None:
            raise AuthzDenied(400, "no_org_context", "Aucune org de contexte.")
        if not roles.is_org_admin(ctx.sub, org_id):
            raise _refus_org_admin(org_id, sub=ctx.sub)
        return credentials_store.ORG, str(org_id)
    if scope == "group":
        group_id = access.current_group(ctx.sub)
        if group_id is None:
            raise AuthzDenied(400, "no_group_context", "Aucune équipe de contexte.")
        if not roles.can_admin_group(ctx.sub, group_id):
            raise _refus_chef_d_equipe(group_id, sub=ctx.sub)
        return "group", str(group_id)
    if org_id is None:
        raise AuthzDenied(400, "no_org_context", "Aucune org de contexte.")
    return credentials_store.MEMBER, credentials_store.member_id(org_id, ctx.sub)


def _org_of(sub: str) -> int:
    org_id = access.current_org(sub)
    if org_id is None:
        raise AuthzDenied(400, "no_org_context", "Aucune org de contexte.")
    return org_id


# --- Handlers ---------------------------------------------------------------

_NOT_CONFIGURED = {
    "member": "Aucun credential posé pour toi.",
    "group": "Aucun credential posé pour ton équipe active.",
    "org": "Aucun credential posé pour ton org.",
}


def _get(ctx: ResolvedCtx, inp: CredentialGetInput) -> dict:
    """L'état d'un credential à n'importe quel palier — **jamais la valeur d'un secret**.

    Ce qui sort : les champs NON secrets tels quels, plus de quoi reconnaître la clé
    sans la lire (posée ou non, quand, par qui, et une empreinte par champ secret
    renseigné). Ce qui ne sort plus, depuis le 2026-08-31 (#671) : la valeur des champs
    `secret=True`, que le cran `reveal` rendait en clair — par DÉFAUT, sur 55
    connecteurs dont 49 ne l'avaient jamais déclaré.

    Le palier ne change que l'entité lue et le droit exigé. Jusqu'au 2026-08-27,
    l'entité était `MEMBER` EN DUR — un credential d'équipe ou d'org n'avait donc
    aucune surface capable d'en rendre la `base_url` (oto-backend#448). Le formulaire
    vide n'était pas un choix d'UI : le backend n'avait rien à servir."""
    scope = (inp.scope or "member").strip() or "member"
    c = _exiger_credentialable(inp.provider, scope)
    # Le refus AVANT toute lecture du coffre : demander la valeur n'est pas une requête
    # qu'on sert à moitié. Un 200 amputé se lirait « aucune clé posée ».
    if inp.reveal:
        raise AuthzDenied(
            403, "secret_never_revealed",
            "La valeur d'un credential ne se relit pas, à aucun palier et pour "
            "personne. Cette réponse porte de quoi la reconnaître — `configured`, "
            "`read_set_at`, `read_set_by`, `read_fingerprints` — et pour la changer, "
            "on la repose (POST : les champs absents sont conservés).")
    org_id = access.current_org(ctx.sub)
    if org_id is None and scope == "member":
        # Historique : sans org de contexte, la lecture de SA clé dit « rien de posé »
        # plutôt que de refuser — on ne change pas cette réponse-là.
        raise AuthzDenied(404, "not_configured", _NOT_CONFIGURED["member"])
    entity_type, entity_id = _scoped_entity(ctx, scope, org_id)
    account = (inp.account or "").strip()
    # UN aller-retour : le secret (à déchiffrer pour empreindre et pour servir les
    # champs non secrets) et la traçabilité de la pose viennent de la même ligne.
    row = credentials_store.get_credential_with_meta(
        entity_type, entity_id, inp.provider, account=account)
    if not row or not row.get("secret"):
        raise AuthzDenied(404, "not_configured", _NOT_CONFIGURED.get(scope, _NOT_CONFIGURED["member"]))
    fields = credentials_store.unpack_secret(inp.provider, row["secret"])
    # Un champ `in_meta` ne vit pas dans le chiffré : sa valeur se lit dans `meta`.
    fields.update(credentials_store.meta_fields(inp.provider, row.get("meta") or {}))
    # Les identifiants qu'une adresse porte sont un secret dans un champ qui ne l'est pas.
    fields = adresse_de_carte.masquer_champs(inp.provider, fields)
    out: dict = {"provider": inp.provider, "configured": True}
    empreintes: dict = {}
    for f in c.secret_fields:
        if not f.secret:
            out[f.name] = fields.get(f.name)
            continue
        # Champ SECRET : sa clé reste absente du corps, et son empreinte le nomme.
        # La ligne du coffre entre dans le HMAC — sans elle, la même clé posée à deux
        # endroits rendrait la même empreinte, et un lecteur d'empreintes disposerait
        # d'un oracle de confirmation (cf. `journal_secrets.fingerprint`).
        valeur = fields.get(f.name)
        if valeur:
            empreintes[f.name] = journal_secrets.fingerprint(
                entity_type, entity_id, inp.provider, account, f.name, valeur)
    # Après les champs du connecteur, et sous des noms qui ne peuvent pas en être
    # un — cf. la note de `CredentialState`.
    out["read_scope"], out["read_account"] = scope, account
    set_at = row.get("set_at")
    out["read_set_at"] = set_at if isinstance(set_at, (str, type(None))) else set_at.isoformat()
    out["read_set_by"] = row.get("set_by")
    out["read_fingerprints"] = empreintes
    return out


class _PoseCredentielle(NamedTuple):
    """Ce que la phase de LECTURE d'une pose passe à la vérification puis à l'écriture."""
    account: str
    org_id: Optional[int]
    eid: object
    fields: dict
    st: object
    pending: bool
    # Le lien à une application de Custom API (`meta.api_app`), vide sinon.
    meta_app: dict = {}


def _set_preparer(ctx: ResolvedCtx, inp: CredentialSetInput) -> _PoseCredentielle:
    """Tout ce qui LIT la base avant la vérification (rôles, coffre, garde de pose).

    Synchrone : `_set` l'exécute dans le threadpool. La vérification, elle, parle à un
    service tiers et s'attend dans la boucle (`connector_verify.run` est asynchrone)."""
    from .. import status_hints

    c = _exiger_credentialable(inp.provider, pose=True)

    body = inp.fields
    db.upsert_user(ctx.sub)
    account = (body.get("account") or "").strip()
    # Scope MEMBRE (ADR 0033) : la clé est posée DANS l'org de contexte — poser en
    # consultant une org, c'est scoper cette org.
    org_id = _org_of(ctx.sub)
    # L'org peut interdire la clé perso pour ce connecteur (#1239) : la poser ne
    # servirait jamais, la résolution la saute. Refus nommé, avant toute écriture.
    from ..connectors import cle_perso
    if cle_perso.interdite(org_id, inp.provider):
        raise AuthzDenied(403, "personal_key_forbidden", cle_perso.texte_refus(
            org_id, inp.provider, cle_perso.A_LA_CONNEXION))
    eid = credentials_store.member_id(org_id, ctx.sub)
    # La clé d'une APPLICATION de Custom API : la connexion est celle de l'application,
    # et la clé lui est liée (`connectors/api_apps.completer_la_pose`).
    try:
        _, body, lien_app = api_apps.completer_la_pose(
            credentials_store.MEMBER, eid, inp.provider, account, None, body)
    except api_apps.AppRefused as e:
        raise AuthzDenied(e.status, e.code, e.message)
    # Écriture PARTIELLE (#448) : les champs absents du corps sont complétés par le
    # coffre, côté serveur. Un champ envoyé vide reste vide — c'est un effacement
    # explicite, et le formulaire du dashboard, qui poste tous ses champs, ne change
    # pas de comportement.
    # Validation de saisie — SOURCE UNIQUE des trois paliers (membre ici, équipe et
    # org via `secret_from_input`) : jeu fermé des valeurs, champs que le
    # discriminant rend pertinents, `required` non vides parmi eux. Un champ
    # facultatif (connecteur « ET/OU » type slack) reste omissible, mais il faut au
    # moins un champ au total.
    try:
        merged = credentials_store.merge_with_existing(
            credentials_store.MEMBER, eid, inp.provider, account, body)
        fields = credentials_store.validate_fields(inp.provider, merged)
    except ValueError as e:
        raise AuthzDenied(400, getattr(e, "code", str(e)),
                          getattr(e, "message", "Credential incomplet ou vide."))
    # Garde de pose (#409, source unique des trois surfaces déclaratives) : cohérence
    # des noms si le connecteur est multi-compte, refus nommé s'il est mono.
    try:
        credentials_store.guard_account_write(
            credentials_store.MEMBER, eid, inp.provider, account, org=org_id)
    except credentials_store.NamedAccountRequired as e:
        raise AuthzDenied(409, "account_required", str(e))
    except credentials_store.SingleAccountConnector as e:
        raise AuthzDenied(400, "single_account_connector", str(e))

    # Connexion en DEUX temps : le formulaire ne collecte que les PRÉREQUIS, le champ
    # décisif (refresh_token) arrive par le consentement. Sans reprise, une simple
    # correction de champ après connexion repackerait un blob SANS lui — l'UI dirait
    # « enregistré » et le connecteur casserait au 1er appel d'outil.
    if status_hints.credential_state(inp.provider, fields) is not None:
        declared = {f.name for f in c.secret_fields}
        prior = credentials_store.get_credential_with_meta(
            credentials_store.MEMBER, eid, inp.provider, account=account) or {}
        if prior.get("secret"):
            avant = credentials_store.unpack_secret(inp.provider, prior["secret"])
            # Le consentement vaut pour la destination où il a été donné : à une autre, il
            # se redonne (l'état de la carte le demande).
            if not destination_de_carte.champs_changes(inp.provider, avant, fields):
                fields = {**{k: v for k, v in avant.items() if k not in declared and v},
                          **fields}

    # Verify-avant-persist (#106) : un credential qui n'authentifie pas n'est jamais
    # persisté — l'erreur remonte à la SAISIE, pas au premier appel d'outil.
    # ⚠️ SAUF pose volontairement incomplète (l'app OAuth posée, le consentement à
    # venir) : la sonde échouerait PAR CONSTRUCTION et créerait un blocage circulaire
    # (vécu 28/07, six poses Zoho rejetées sans chemin de sortie).
    st = status_hints.credential_state(inp.provider, fields)
    pending = st is not None and not st.complete
    return _PoseCredentielle(account=account, org_id=org_id, eid=eid, fields=fields,
                             st=st, pending=pending, meta_app=lien_app)


async def _set(ctx: ResolvedCtx, inp: CredentialSetInput) -> dict:
    from ..mcp_errors import ErreurAmont
    from ..connectors import verify as connector_verify

    # Le SQL avant et après la vérification part au threadpool (le serveur est mono-loop :
    # `docs/event-loop-perf.md`) ; seule la sonde du connecteur, asynchrone, reste ici.
    pose = await run_in_threadpool(_set_preparer, ctx, inp)
    fields, pending = pose.fields, pose.pending
    verified = False
    if connector_verify.supports(inp.provider) and not pending:
        try:
            await connector_verify.run(inp.provider, fields)
        except ErreurAmont as e:
            raise AuthzDenied(400, "verify_failed", e.error.message)
        except Exception as e:  # noqa: BLE001 — l'échec d'auth EST le résultat
            raise AuthzDenied(400, "verify_failed", str(e))
        verified = True

    return await run_in_threadpool(_set_ecrire, ctx, inp, pose, verified)


def _set_ecrire(ctx: ResolvedCtx, inp: CredentialSetInput, pose: _PoseCredentielle,
                verified: bool) -> dict:
    """L'écriture du secret dans le coffre, après vérification. Synchrone (SQL)."""
    fields, account, org_id, eid = pose.fields, pose.account, pose.org_id, pose.eid
    st, pending = pose.st, pose.pending
    secret = credentials_store.pack_secret(inp.provider, fields)
    meta = None
    if verified:
        from datetime import datetime, timezone
        meta = {"verified_at": datetime.now(timezone.utc).isoformat()}
    # Les champs rangés dans `meta` (`in_meta`) : `pack_secret` les a laissés hors du chiffré.
    meta = {**(meta or {}), **credentials_store.meta_fields(inp.provider, fields),
            **pose.meta_app} or None
    # Pose faite par un opérateur en « voir en tant que » (écriture acceptée) : la clé
    # est celle de la cible (`set_by` = elle), mais on garde QUI l'a saisie.
    from .. import session_org
    operateur = session_org.current_view_as_operator()
    if operateur:
        meta = {**(meta or {}), "set_by_operator": operateur}
    credentials_store.set_credential(
        credentials_store.MEMBER, eid, inp.provider, secret, set_by=ctx.sub,
        account=account, meta=meta)
    return {"ok": True, "provider": inp.provider, "org_id": org_id, "account": account,
            "verified": verified,
            "pending_action": st.next_action if pending else None,
            **adresse_de_carte.avis_de_pose(inp.provider, fields)}


def _clear(ctx: ResolvedCtx, inp: CredentialClearInput) -> dict:
    # Effacer est générique : tout connecteur `byo_user`, y compris une session
    # navigateur sans champ de saisie (brevo/crunchbase) — on ne dépend donc PAS de
    # `secret_fields` comme la lecture et la pose, d'où `formulaire=False`.
    #
    # ⚠️ L'éligibilité était RECOPIÉE ici jusqu'au 2026-09-08, et le refus avec elle :
    # le même « Connecteur inconnu » mensonger vivait donc en double, et une correction
    # d'un seul côté en aurait laissé un. Elle est maintenant lue par la fonction
    # partagée — un palier qui change, change aux trois surfaces d'un coup.
    scope = (inp.scope or "member").strip() or "member"
    if scope not in _PALIERS:
        scope = "member"
    _exiger_credentialable(inp.provider, scope, formulaire=False)
    org_id = _org_of(ctx.sub)
    account = (inp.account or "").strip()
    entity_type, entity_id = _scoped_entity(ctx, scope, org_id)
    desinstaller_avant_retrait(inp.provider, entity_type, entity_id, account)
    avis = avis_de_retrait(inp.provider, entity_type, entity_id, account)
    credentials_store.clear_credential(entity_type, entity_id, inp.provider,
                                       account=account)
    # `warning` TOUJOURS présent, `None` = rien à signaler : c'est ce qui distingue
    # « aucun agent programmé n'en dépend » d'un serveur trop vieux pour le savoir.
    out = {"ok": True, "provider": inp.provider, "account": account, "scope": scope,
           "warning": avis}
    # ⚠️ DIRE ce que ce retrait casse, tout de suite et à celui qui le fait (oto#59).
    # Le 03/09/2026, une clé a disparu et une douzaine de passages programmés ont
    # tourné à l'aveugle pendant 36 h. Personne n'avait rien fait de mal : rien ne
    # signalait que des agents programmés en dépendaient, et le canal qui aurait
    # annoncé la panne tournait sur le credential tombé — la panne était donc
    # **silencieuse par construction**. Le seul moment où quelqu'un est là pour
    # entendre est CELUI-CI.
    #
    # ⚠️ Best-effort, et jamais bloquant : retirer sa propre clé est un droit, pas une
    # demande d'autorisation. On informe, on n'empêche pas.
    if org_id:
        try:
            casses = db.triggers_actifs_utilisant(int(org_id), inp.provider)
            if casses:
                noms = ", ".join(f"`{t.get('label') or t.get('procedure')}`"
                                 for t in casses[:5])
                reste = len(casses) - 5
                out["warning"] = (f"{avis} " if avis else "") + (
                    f"{len(casses)} agent(s) programmé(s) de cette org utilisent "
                    f"`{inp.provider}` : {noms}" + (f", et {reste} de plus" if reste > 0 else "")
                    + ". Ils continueront de partir à l'heure et échoueront en vol, "
                    "sans que personne en soit averti — coupe-les, ou repose une clé.")
                # Et on l'ENREGISTRE, parce que celui qui lit cette réponse n'est pas
                # forcément celui que ça concerne — ni celui qui sera là demain. Le
                # drain hors bande (`maintenance alertes_credential`) préviendra le
                # titulaire de l'org par le courrier de PLATEFORME, le seul canal qui
                # ne meurt pas avec la clé retirée (oto#59).
                from ..db import alertes_credential
                alertes_credential.enregistrer(
                    org_id=int(org_id), connector=inp.provider, account=account,
                    acteur_sub=ctx.sub,
                    agents=[t.get("label") or t.get("procedure") for t in casses])
        except Exception as e:  # noqa: BLE001
            # noqa: SILENT — l'avertissement est un service rendu, pas une garde : son
            # échec n'a pas à faire échouer un retrait légitime, déjà effectué.
            logger.warning("retrait %s : dépendances de déclencheurs illisibles (%s)",
                           inp.provider, type_de(e))
    return out


_DOC_SET = (
    "Pose (ou met à jour) TON credential pour un connecteur, dans l'org de contexte. "
    "Les champs ABSENTS du corps sont complétés par ce qui est déjà au coffre, côté "
    "serveur — corriger un chemin ou un libellé sans repasser la clé est un geste d'un "
    "champ. Un champ envoyé VIDE est un effacement explicite, pas une omission. Quand "
    "l'hôte, la région, le mode de connexion ou les étapes de session changent, la clé se "
    "saisit à nouveau (400 `secret_to_reenter`, rien n'est écrit). "
    "Le corps est un objet plat dont les clés sont les `credential_fields` du "
    "connecteur — publiés par `GET /api/connectors` — plus, optionnellement, "
    "`account` : le NOM du compte visé quand le connecteur en porte plusieurs (un "
    "workspace Slack, une organisation Zoho ; le mot d'usage est dans "
    "`auth.account_noun`). Sans `account`, c'est le compte unique. Au premier compte "
    "nommé, le compte anonyme existant est renommé ; ensuite une pose anonyme est "
    "refusée (409 `account_required`), et un compte nommé sur un connecteur "
    "mono-compte l'est aussi (400 `single_account_connector`). Le credential est "
    "testé AVANT d'être écrit quand le connecteur expose une sonde."
)
_DOC_GET = (
    "L'état d'un credential pour un connecteur. **La valeur d'un champ secret n'est "
    "jamais rendue** — sa clé est ABSENTE du corps, pas vide : depuis le 2026-08-31, "
    "une clé d'API ne se relit plus, à aucun palier et pour personne (demander sa "
    "valeur rend `403 secret_never_revealed`). Ce qui sort : les champs NON secrets "
    "tels quels (une URL de base à corriger, une région, un email), et de quoi "
    "reconnaître la clé sans la lire — `configured`, `read_set_at`, `read_set_by`, "
    "et `read_fingerprints` : quatre caractères non réversibles par champ secret "
    "renseigné (une empreinte, jamais un morceau du secret). Pour changer une clé, on "
    "la repose : le POST conserve les champs qu'il ne reçoit pas. `scope` : `member` "
    "(le tien, défaut), `group` ou `org` — ces deux-là exigent d'être admin du palier, "
    "comme pour le retrait. `account` cible un compte nommé précis ; vide = le compte "
    "unique."
)
_DOC_CLEAR = (
    "Retire un credential. `scope` : `member` (le tien, défaut), `org` ou `group` — "
    "ces deux-là exigent d'être admin du palier. `account` cible un compte nommé "
    "précis ; vide = le compte unique."
)

# Les refus du PALIER : les trois capacités résolvent `scope` par la même fonction,
# donc les mêmes trois réponses. Déclarés une fois, épissés dans chacune — recopier
# trois listes, c'est en laisser une derrière au premier changement.
_REFUS_DE_PALIER = (
    DeclaredError(400, "no_org_context",
                  "`scope=org` alors qu'aucune org n'est le contexte de l'appel"),
    DeclaredError(400, "no_group_context",
                  "`scope=group` alors qu'aucune équipe n'est active"),
    DeclaredError(403, "forbidden",
                  "`scope=org` ou `group` sans être admin de ce palier — un membre "
                  "ne lit ni ne retire la clé partagée d'un autre. Le refus dit le rôle "
                  "et le niveau requis et, à un membre de l'org, QUI les détient "
                  "(`details.holders`)"),
)
# Les quatre refus de CONNECTEUR, un par cause. Ils n'en faisaient qu'un jusqu'au
# 2026-09-08 — `unknown_provider` pour les quatre — et le document promettait donc
# « inconnu » à 29 connecteurs du registre. Un code par cause, parce qu'un client
# généré s'y branche et qu'un agent n'a que ça pour choisir son geste suivant.
_CONNECTEUR_INCONNU = DeclaredError(
    404, "unknown_provider", "aucun connecteur de ce nom au registre — le seul cas où "
    "chercher un nom ailleurs a un sens")
_REFUS_DE_CONNECTEUR = (
    _CONNECTEUR_INCONNU,
    DeclaredError(400, "credential_delegated",
                  "le connecteur existe mais ne porte pas de clé à lui : le refus "
                  "nomme le connecteur porteur (un canal unipile → `unipile`)"),
    DeclaredError(400, "no_credential_form",
                  "le connecteur existe mais n'a aucun champ de credential : sa "
                  "connexion passe par un flux dédié, pas par un formulaire"),
    DeclaredError(400, "wrong_credential_scope",
                  "le connecteur existe et prend bien une clé, mais pas au palier "
                  "demandé — le refus nomme le ou les paliers qui l'acceptent"),
)


CAPABILITIES += [
    Capability(
        key="me.credential.get", handler=_get, Input=CredentialGetInput,
        authz=SUB_ONLY, Output=CredentialState, description=_DOC_GET,
        mcp=None,   # un secret ne passe pas en argument d'outil
        errors=(*_REFUS_DE_PALIER, *_REFUS_DE_CONNECTEUR,
                DeclaredError(403, "secret_never_revealed",
                              "`reveal=true` — la valeur d'un credential ne se relit "
                              "à aucun palier ; la réponse porte de quoi la "
                              "reconnaître, jamais de quoi la lire"),
                DeclaredError(404, "not_configured",
                              "aucune clé posée à ce palier pour ce connecteur")),
        rest=RestBinding("GET", _PATH),
    ),
    Capability(
        key="me.credential.set", handler=_set, Input=CredentialSetInput,
        authz=SUB_ONLY, Output=CredentialSaved, description=_DOC_SET,
        mcp=None,
        # ⚠️ Pas les trois refus de palier : cette capacité n'a pas de `scope`, elle
        # écrit TOUJOURS au palier membre (ADR 0033) — donc ni admin d'équipe, ni
        # admin d'org à exiger. **Mais `no_org_context` reste**, et c'est le piège :
        # la clé membre est posée DANS l'org de contexte, que le handler résout. Je
        # l'avais retiré le 01/09 sur la déduction « pas de scope ⟹ pas de contexte
        # d'org » ; le graphe d'appel dit l'inverse, et il a raison.
        errors=(DeclaredError(400, "api_app_field_fixed",
                              "la clé d'une application de Custom API ne porte que ses "
                              "secrets : un champ de connexion qui diffère de "
                              "l'application est refusé"),
                *_REFUS_DE_CONNECTEUR, _REFUS_DE_PALIER[0],
                DeclaredError(400, "single_account_connector",
                              "un `account` nommé sur un connecteur qui n'en gère "
                              "qu'un — la clé écraserait l'unique"),
                DeclaredError(400, "verify_failed",
                              "la clé a été refusée par le service : elle n'est PAS "
                              "enregistrée, il n'y a rien à retirer"),
                DeclaredError(403, "personal_key_forbidden",
                              "l'org interdit la clé perso pour ce connecteur : seule "
                              "une clé d'équipe, d'org ou la clé incluse y sert"),
                DeclaredError(409, "account_required",
                              "connecteur multi-compte sans `account` : il faut "
                              "nommer le compte, sans quoi la pose est ambiguë"),
                # Les deux refus de SAISIE, levés par le coffre et relayés tels quels.
                # Ils étaient servis sans être déclarables : le garde-fou exigeait un
                # code levé dans CE module, et l'a assoupli le 01/09 (#792) — il juge
                # désormais l'atteignabilité par le chemin, ce qui les couvre.
                DeclaredError(400, "invalid_field_value",
                              "un champ à jeu fermé reçoit une valeur hors liste — "
                              "refusé à la pose plutôt qu'au premier appel réel"),
                REFUS_DE_DESTINATION,
                DeclaredError(400, "missing_credentials",
                              "aucun champ renseigné : il n'y a rien à poser")),
        rest=RestBinding("POST", _PATH, body_field="fields"),
    ),
    Capability(
        key="me.credential.clear", handler=_clear, Input=CredentialClearInput,
        authz=SUB_ONLY, Output=CredentialCleared, description=_DOC_CLEAR,
        mcp=None,
        # Ni `credential_delegated` ni `no_credential_form` : le retrait passe
        # `formulaire=False` — il efface aussi une session de navigateur, et il
        # n'oppose rien à un canal délégué (effacement no-op, inchangé).
        errors=(*_REFUS_DE_PALIER, _CONNECTEUR_INCONNU,
                _REFUS_DE_CONNECTEUR[3], REFUS_DE_DESINSTALLATION),
        rest=RestBinding("DELETE", _PATH),
    ),
]
