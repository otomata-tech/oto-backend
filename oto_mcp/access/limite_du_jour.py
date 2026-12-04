"""Limite de dépense du jour : appliquer la liste que pousse le commerce.

Un admin d'org fixe des limites de dépense quotidiennes — pour l'org, une équipe, une
personne — chez le COMMERCE, qui tient les crédits et compte la dépense du jour. Quand
une limite est atteinte, le commerce pousse un blocage (`service.org.spend_blocks.put`)
jusqu'à la remise à zéro. Le cœur ne compte RIEN et ne connaît aucune limite : il refuse
seulement, à une personne bloquée (ou à toute une org bloquée), les appels payés par une
clé que l'opérateur refacture — clé de plateforme, ou clé refacturée du tenant primaire.
La clé de l'org ou de la personne reste servie : elle ne consomme pas de crédits
(`docs/limites-de-depense.md`). La messagerie hébergée aussi (`facture_a_l_appel`) :
le commerce la facture au siège et au mois, jamais à l'appel.

**Les portes**, toutes sur ce module (`refus`, `blocage`) :
- l'outil : le résolveur, au moment où une clé refacturée gagne (`access/resolve.py`
  appelle `reserver`, qui refuse AVANT de réserver au budget d'unités) ;
- l'outil appelé par l'endpoint ANONYME d'un projet publié (`access/resolve_anon.py`
  appelle `exiger_a_l_appel`, sans personne : le blocage de l'org propriétaire) ;
- le tour de modèle d'un agent hébergé : sa réservation (`runner_jobs._reserver_un_tour`)
  — l'agent compte pour la PERSONNE sous le compte de laquelle il tourne
  (`runner_jobs.sub` : le propriétaire pour un déclenchement à l'heure, la personne qui
  clique pour « Run now », le membre qui parle pour Slack) ;
- l'agent intégré : avant d'ouvrir le flux (`copilot/routes._limite_du_jour`, 429), puis
  à chaque appel au modèle (`copilot/cle.reserver`, un événement `error` dans le flux).

**Aucune lecture de base par appel** : la liste des blocages en cours est gardée en
mémoire et relue toutes les `TTL_S` secondes, comme celle des orgs suspendues
(`org_suspension`). Un blocage a sa fin (`until`) : passé cet instant, il ne bloque
plus, même si le commerce ne l'a pas retiré — une journée finie se rouvre seule.

**Un blocage porte sa CAUSE**, posée par le commerce qui le pousse, et le refus la dit
— code, statut et message distincts, déclarés au contrat :
- `daily_limit` (défaut : un blocage poussé sans cause) : une limite de dépense du jour
  fixée par un admin de l'org est atteinte → `daily_spend_limit`, 429 ;
- `credits_exhausted` : les crédits qui paient ces appels sont épuisés →
  `spend_credits_exhausted`, 402 (un code à lui : `credits_exhausted` est déjà le refus
  d'un connecteur décrit dont le compte chez le fournisseur est à sec).

**Une liste illisible**, deux cas :
- **déjà lue** au moins une fois par ce processus (classe `relecture_illisible`) : la
  dernière liste connue reste servie, relue toutes les `RETRY_S` secondes ;
- **jamais lue** depuis le démarrage (classe `jamais_lue`) : ce processus ne sait pas qui
  est bloqué, donc il REFUSE les appels payants — tout appel qu'une porte de ce module
  examine, dans une org — d'un refus à lui, `spend_blocks_unavailable` (503, à
  réessayer), distinct de celui d'un blocage, jusqu'à la première lecture réussie. Le
  démarrage n'en dépend pas : la liste se lit au premier appel payant, pas au boot.

Dans les deux cas, la lecture manquée ne passe pas inaperçue : un événement Sentry de
niveau `error` (étiquette `oto.limite_du_jour`, au plus un par `ALERTE_S` et par
processus, sans donnée personnelle) et un compteur, le palmarès `spend_blocks` de
`limite_refus_top` (lu par `oto_admin_monitoring op=transport`, `rate_limit_top`), qui
compte chaque lecture manquée.
"""
from __future__ import annotations

import logging
import threading
import time
from datetime import datetime, timezone
from typing import Optional

from mcp.types import INVALID_PARAMS, ErrorData

from .. import limite_refus_top
from ..db import spend_blocks
from . import credits, quotas
from ..mcp_errors import McpError
from ..journal_erreurs import type_de

logger = logging.getLogger(__name__)

CODE = "daily_spend_limit"
#: Le refus d'un blocage pour crédits épuisés (`spend_blocks.CREDITS_EPUISES`).
CODE_CREDITS = "spend_credits_exhausted"
#: La cause d'un blocage → le code et le statut HTTP de son refus. Les capacités qui
#: lèvent le refus l'écrivent en LITTÉRAL (le contrat les lit ainsi) : une garde
#: confronte les deux (`tests/test_limites_du_jour.py`).
#: La « cause » d'un refus qui n'est pas un blocage posé : ce processus n'a encore jamais
#: lu la liste des blocages (jamais une valeur de `spend_blocks.CAUSES`).
LISTE_INCONNUE = "unread_list"
#: Son refus : à réessayer, la liste se relit toutes les `RETRY_S` secondes.
CODE_LISTE_INCONNUE = "spend_blocks_unavailable"
REFUS = {spend_blocks.LIMITE_DU_JOUR: (CODE, 429),
         spend_blocks.CREDITS_EPUISES: (CODE_CREDITS, 402),
         LISTE_INCONNUE: (CODE_LISTE_INCONNUE, 503)}

TTL_S = 30.0
RETRY_S = 5.0
#: Au plus une alerte Sentry par processus et par fenêtre, tant que la liste reste
#: illisible (le compteur, lui, compte chaque lecture manquée).
ALERTE_S = 300.0

_verrou = threading.Lock()
#: `{org_id: {sub: blocage}}` ; `sub == spend_blocks.TOUTE_L_ORG` = toute l'org.
#: `lue` : une liste a été lue au moins une fois par ce processus.
#: `alerte_a` : l'instant de la dernière alerte d'un épisode de liste illisible.
_cache: dict = {"par_org": {}, "lu_a": None, "lue": False, "alerte_a": None}


def _maintenant() -> datetime:
    return datetime.now(timezone.utc)


def _liste() -> dict:
    """La liste en mémoire, relue au plus toutes les `TTL_S` secondes."""
    lu_a = _cache["lu_a"]
    if lu_a is not None and time.monotonic() - lu_a < TTL_S:
        return _cache["par_org"]
    with _verrou:
        lu_a = _cache["lu_a"]
        if lu_a is not None and time.monotonic() - lu_a < TTL_S:
            return _cache["par_org"]
        try:
            par_org: dict = {}
            for b in spend_blocks.actifs():
                par_org.setdefault(int(b["org_id"]), {})[b["sub"]] = b
        except Exception as e:
            # La dernière liste connue, relue bientôt ; jamais lue : `blocage` refuse les
            # appels payants. Au journal, au compteur et à Sentry (`_signaler_illisible`).
            logger.warning("limites du jour : liste des blocages illisible, %s — %s",
                           "dernière liste servie" if _cache["lue"] else
                           "appels payants REFUSÉS (aucune liste lue depuis le démarrage)",
                           type_de(e))
            _signaler_illisible(e)
            _cache["lu_a"] = time.monotonic() - TTL_S + RETRY_S
            return _cache["par_org"]
        if _cache["alerte_a"] is not None:
            logger.warning("limites du jour : liste des blocages relue, l'épisode "
                           "d'illisibilité est clos")
        _cache.update(par_org=par_org, lu_a=time.monotonic(), lue=True, alerte_a=None)
        return par_org


def _signaler_illisible(e: Exception) -> None:
    """Une lecture manquée de la liste : au compteur, et à Sentry (une fois par
    `ALERTE_S`). Sous `_verrou`. Ni le texte de l'erreur (une adresse de base, un
    fragment de requête) ni aucun identifiant ne part à Sentry : la classe, le type
    d'erreur."""
    classe = "relecture_illisible" if _cache["lue"] else "jamais_lue"
    servie = ("dernière liste servie" if _cache["lue"]
              else "appels payants refusés (aucune liste lue depuis le démarrage)")
    limite_refus_top.noter_blocages_illisibles(classe, time.time())
    maintenant = time.monotonic()
    if _cache["alerte_a"] is not None and maintenant - _cache["alerte_a"] < ALERTE_S:
        return
    _cache["alerte_a"] = maintenant
    try:
        import sentry_sdk
        # Une portée VIERGE : ni la personne de la requête en cours (l'utilisateur que le
        # middleware étiquette), ni ses miettes — dont la ligne de journal de `_liste`,
        # qui porte le texte de l'erreur — ne partent avec l'alerte.
        with sentry_sdk.isolation_scope() as isolee, sentry_sdk.new_scope() as portee:
            isolee.clear()
            portee.clear()
            # Clé de recherche stable (`oto.limite_du_jour:liste_illisible`) ; une issue
            # par classe, le message ne porte que la classe.
            portee.set_tag("oto.limite_du_jour", "liste_illisible")
            portee.set_tag("oto.limite_du_jour.classe", classe)
            portee.set_tag("oto.limite_du_jour.erreur", type(e).__name__)
            sentry_sdk.capture_message(
                f"limites de dépense : liste des blocages illisible ({classe}) — "
                f"{servie}", level="error")
    # noqa: SILENT — le suivi d'erreurs indisponible ne casse pas la porte (déjà au journal)
    except Exception:
        pass


def invalider() -> None:
    """Relire la liste au prochain appel — après un geste du commerce dans CE processus."""
    with _verrou:
        if _cache["lu_a"] is not None:
            _cache["lu_a"] = time.monotonic() - TTL_S


def blocage(sub: Optional[str], org_id: Optional[int]) -> Optional[dict]:
    """Le blocage en cours qui touche `sub` agissant dans `org_id`, ou `None`. Celui de la
    personne (limite personnelle ou d'une de ses équipes) passe avant celui de l'org.

    Tant que ce processus n'a JAMAIS lu la liste, un blocage de cause `LISTE_INCONNUE` :
    il ne sait pas qui est bloqué. Sans org, aucun blocage ne peut viser l'appel : rien."""
    if not org_id:
        return None
    par_org = _liste()
    if not _cache["lue"]:
        return {"cause": LISTE_INCONNUE, "org_id": int(org_id), "sub": None, "scope": None,
                "group_id": None, "until": None}
    de_l_org = par_org.get(int(org_id))
    if not de_l_org:
        return None
    maintenant = _maintenant()
    for cle in ((sub,) if sub else ()) + (spend_blocks.TOUTE_L_ORG,):
        b = de_l_org.get(cle)
        if b is not None and b["until"] > maintenant:
            return b
    return None


_PORTEE = {"member": "your personal daily credit limit",
           "group": "your team's daily credit limit",
           "org": "your organization's daily credit limit"}


_CREDITS = {"member": "The credits available to you are used up",
            "group": "The credits available to your team are used up",
            "org": "Your organization's credits are used up"}


def code(b: dict) -> str:
    """Le code du refus d'un blocage, selon sa cause."""
    return REFUS[b["cause"]][0]


def statut(b: dict) -> int:
    """Le statut HTTP du refus d'un blocage, selon sa cause."""
    return REFUS[b["cause"]][1]


def message(b: dict) -> str:
    """Le refus servi, qui dit la CAUSE du blocage et quand il finit au plus tard."""
    if b["cause"] == LISTE_INCONNUE:
        return ("Calls on the platform's shared keys are briefly unavailable: this server "
                "has not yet loaded the spend limits that apply to them. Retry in a few "
                "seconds. Hosted messaging and keys your organization or you set "
                "yourselves still work.")
    fin = b["until"].astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    if b["cause"] == spend_blocks.CREDITS_EPUISES:
        return (f"{_CREDITS.get(b['scope'], 'The credits that pay for these calls are used up')}"
                ": calls on the platform's shared keys are paused until credits are added "
                f"(this block ends at {fin} at the latest). Hosted messaging and keys your "
                "organization or you set yourselves still work; an admin can add credits in "
                "the organization's billing settings.")
    return (f"You have reached {_PORTEE.get(b['scope'], 'a daily credit limit')}, set by "
            f"an admin of your organization. Calls on the platform's shared keys resume "
            f"at {fin}. Hosted messaging and keys your organization or you set yourselves "
            "still work; an admin can raise the limit in the organization's usage settings.")


def donnees(b: dict) -> dict:
    """Ce que porte le refus, lisible par une machine (le front, un agent)."""
    if b["cause"] == LISTE_INCONNUE:
        return {"code": code(b), "retryable": True}
    return {"code": code(b), "retryable": False, "cause": b["cause"], "scope": b["scope"],
            "group_id": b.get("group_id"), "until": b["until"].isoformat()}


def refus(sub: Optional[str], org_id: Optional[int]) -> Optional[dict]:
    """Le blocage à opposer, journalisé, ou `None` si l'appel passe."""
    b = blocage(sub, org_id)
    if b is not None and b["cause"] == LISTE_INCONNUE:
        logger.warning("limites du jour : appel payant refusé org=%s sub=%s, la liste des "
                       "blocages n'a encore jamais été lue par ce processus", org_id, sub)
    elif b is not None:
        logger.info("blocage de dépense : refus org=%s sub=%s portée=%s cause=%s "
                    "jusqu'à %s", org_id, sub, b["scope"], b["cause"], b["until"])
    return b


def exiger(sub: Optional[str], org_id: Optional[int]) -> None:
    """La porte des OUTILS : lève le refus nommé (`McpError`, `data.code =
    daily_spend_limit | spend_credits_exhausted | spend_blocks_unavailable`) quand `sub`
    est bloqué dans `org_id`, ou que la liste n'a jamais été lue."""
    if (b := refus(sub, org_id)) is not None:
        raise McpError(ErrorData(code=INVALID_PARAMS, message=message(b), data=donnees(b)))


def code_du_refus(e: McpError) -> Optional[str]:
    """Le code d'un refus d'outil levé par `exiger` (via la résolution d'une clé), ou
    `None` pour tout autre refus — pour qu'une route qui relaie la résolution rende ce
    refus-là tel quel (`capabilities/_refus_de_depense.relaye`)."""
    data = getattr(getattr(e, "error", None), "data", None)
    code = data.get("code") if isinstance(data, dict) else None
    return code if code in {c for c, _ in REFUS.values()} else None


def facture_a_l_appel(connecteur: Optional[str]) -> bool:
    """Un appel de `connecteur` sur une clé refacturée compte dans la dépense du jour.
    Pas la messagerie hébergée : son option payante (`quotas.paid_option_for`, qui suit la
    délégation de clé de ses canaux) paie des SIÈGES, que le commerce facture à la
    connexion et au mois — un appel de plus ne coûte rien, une personne bloquée garde sa
    messagerie. Connecteur non dit (`None`) : compté, donc soumis à la limite."""
    return not connecteur or quotas.paid_option_for(connecteur) is None


def exiger_a_l_appel(sub: Optional[str], org: Optional[int],
                     connecteur: Optional[str] = None) -> None:
    """La porte d'un appel sur une clé que l'opérateur refacture : le blocage, sauf pour
    la messagerie hébergée (`facture_a_l_appel`). Seule, sans budget d'unités, pour
    l'endpoint anonyme d'un projet publié (`resolve_anon`, `sub=None` : le blocage de
    l'org qui le possède)."""
    if facture_a_l_appel(connecteur):
        exiger(sub, org)


def reserver(sub: str, org: Optional[int], key_mode: str,
             connecteur: Optional[str] = None) -> None:
    """La porte du RÉSOLVEUR, quand une clé que l'opérateur refacture gagne : le blocage
    d'abord — un refus ne laisse aucune réservation —, puis le budget d'unités
    (`credits.reserver`, inchangé). La messagerie hébergée passe (`facture_a_l_appel`)."""
    exiger_a_l_appel(sub, org, connecteur)
    credits.reserver(sub, org, key_mode)
