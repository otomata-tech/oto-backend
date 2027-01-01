"""La garde d'un appel d'outil MARQUÉ lecture sensible, et l'écriture de son journal.

Un seul code pour les trois chemins qui exécutent un outil : l'appel MCP direct
(`middleware/lecture_sensible.py`), la cible d'`oto_call` et de tout ce qui passe par
`tools/meta.executer_cible`, et la face REST (`capabilities/tools_me._call`). Chacun fait :

1. `avant` — AVANT l'appel au connecteur, sur le contexte déjà résolu (org de l'appel,
   axes posés). Refus nommé si l'appel n'est pas DIRECT d'une personne
   (`sensitive_read_direct_only` : recette, fonction, agent hébergé, agent intégré,
   cascade…), si l'appelant n'est pas MEMBRE de l'org de l'appel
   (`sensitive_read_member_only`, `membre` : aucun passe-droit plateforme), ou si
   l'argument qui désigne le patient manque
   (`sensitive_read_patient_required`). Rien n'est écrit pour un refus : on ne trace pas
   les tentatives.
2. l'appel au connecteur, sous `en_cours(outil, appel)` — ce qui fait taire le contenu
   chez Sentry (`sentry_setup._before_send`), et relève la clé du coffre qui sert
   l'appel (`session_org.noter_compte_resolu`). Un appel en échec n'écrit rien.
3. `apres` — une ligne par patient servi, qui nomme la VOIE de l'appel (`VOIES`) et le
   COMPTE résolu, toutes dans UNE transaction VALIDÉE avant de rendre
   (`db/lectures_sensibles.ecrire`). Si l'écriture échoue, ou si la réponse sert
   un patient qu'on ne sait pas nommer, refus nommé et RIEN n'est rendu
   (`sensitive_read_journal_failed`, `sensitive_read_patient_unknown`). Une liste vide
   n'écrit rien et se rend.

Les refus naissent `RefusLectureSensible` ; chaque face le traduit (`vers_mcp` /
`vers_rest`). Rien ici ne journalise un contenu : le journal applicatif ne reçoit que le
TYPE d'une exception.
"""
from __future__ import annotations

import contextlib
import contextvars
import logging
from dataclasses import dataclass, field
from typing import Any, Iterator, Optional

from mcp.types import INVALID_PARAMS, ErrorData
from starlette.concurrency import run_in_threadpool

from .. import journal_reglages
from ..mcp_errors import McpError
from . import marque as marques

logger = logging.getLogger(__name__)

DIRECT_SEULEMENT = "sensitive_read_direct_only"
MEMBRE_SEULEMENT = "sensitive_read_member_only"
PATIENT_REQUIS = "sensitive_read_patient_required"
PATIENT_INCONNU = "sensitive_read_patient_unknown"
JOURNAL_EN_ECHEC = "sensitive_read_journal_failed"
#: Un outil servi sans conservation nommé là où son résultat serait gardé (`via`).
NON_CONSERVE = "result_not_kept"

#: Le statut REST de chaque refus.
_STATUTS = {DIRECT_SEULEMENT: 403, MEMBRE_SEULEMENT: 403, PATIENT_REQUIS: 400,
            PATIENT_INCONNU: 502, JOURNAL_EN_ECHEC: 503, NON_CONSERVE: 403}

#: Le `token_kind` d'une session OAuth (aucun jeton nommé) — le journal d'appels écrit
#: NULL ; ce journal-ci le NOMME, une preuve ne laisse pas de case vide à interpréter.
SESSION_OAUTH = "oauth"

#: La VOIE par laquelle une personne a appelé l'outil marqué, nommée par le chemin qui
#: l'exécute : l'appel MCP direct, la cible d'`oto_call`, la face REST. Le seul geste
#: admis est l'appel direct d'une personne ; la voie dit lequel des trois.
VOIE_MCP = "mcp"
VOIE_OTO_CALL = "oto_call"
VOIE_REST = "rest"
VOIES = frozenset({VOIE_MCP, VOIE_OTO_CALL, VOIE_REST})

_EN_COURS: contextvars.ContextVar[Optional[str]] = contextvars.ContextVar(
    "oto_lecture_sensible_en_cours", default=None)


class RefusLectureSensible(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code, self.message = code, message


def vers_mcp(e: RefusLectureSensible) -> McpError:
    return McpError(ErrorData(code=INVALID_PARAMS,
                              message=f"Refusal `{e.code}`: {e.message}",
                              data={"code": e.code, "retryable": False}))


def vers_rest(e: RefusLectureSensible):
    from ..capabilities._types import AuthzDenied
    return AuthzDenied(_STATUTS.get(e.code, 403), e.code, e.message)


@contextlib.contextmanager
def en_cours(outil: str, appel: Optional["Appel"] = None) -> Iterator[None]:
    """L'outil marqué, ou dont les erreurs sont tues, dont l'appel s'exécute — lu par
    Sentry pour ne rien emporter (ni message, ni miette). Pour un appel marqué ADMIS
    (`appel`), relève aussi les clés du coffre que l'appel résout (`appel.comptes`)."""
    from .. import session_org
    jeton = _EN_COURS.set(outil)
    releve = session_org.set_comptes_resolus(appel.comptes) if appel is not None else None
    try:
        yield
    finally:
        if releve is not None:
            session_org.reset_comptes_resolus(releve)
        _EN_COURS.reset(jeton)


def erreur_tue(outil: Optional[str]) -> bool:
    """Le message d'erreur de `outil` ne se garde pas (journal d'appels, Sentry) : une
    lecture sensible, les réglages d'un connecteur (`journal_reglages`), ou un outil d'un
    connecteur déclaré `erreurs_tues` dans son entrée du registre (`providers/<nom>.py`)."""
    if marques.est_marque(outil) or journal_reglages.est_un_reglage(outil):
        return True
    con = _connecteur_de(outil)
    return con is not None and con.erreurs_tues


def _connecteur_de(outil: Optional[str]):
    """L'entrée du registre qui gouverne `outil`, par son espace de noms (aucune liste
    recopiée)."""
    if not outil:
        return None
    from .. import providers
    from ..tool_visibility import namespace_of
    return providers.connector_for_namespace(namespace_of(outil))


def _connecteur_sans_conservation(outil: Optional[str]):
    con = _connecteur_de(outil)
    if con is None or not con.sans_conservation or outil in con.conserves:
        return None
    return con


def sans_conservation(outil: Optional[str]) -> bool:
    """Le résultat de `outil` ne se garde pas au-delà de l'échange en cours : une lecture
    sensible, ou un outil d'un connecteur déclaré `sans_conservation` dans son entrée du
    registre, hors de ses outils `conserves`."""
    return marques.est_marque(outil) or _connecteur_sans_conservation(outil) is not None


def prefixes_d_outils() -> frozenset:
    """Les préfixes d'outils déclarés par les tenants (`acme` pour `acme_call`), tels que
    déclarés : un échange enregistré peut en porter plusieurs, quel que soit le tenant de
    qui l'écrit. Non filtrés — un nom se juge sous TOUTES ses formes, une forme de plus ne
    fait que retirer davantage. Un registre des tenants illisible LÈVE."""
    from .. import tenancy
    return frozenset(p for p in (str(getattr(e, "tool_prefix", "") or "")
                                 for e in tenancy.current().entries()) if p)


def refus_recette(outil: Optional[str]) -> Optional[str]:
    """Le refus d'une recette qui appellerait un outil servi sans conservation (elle en
    écrirait le résultat dans un tableau), sinon `None`."""
    if not sans_conservation(outil):
        return None
    return f"`{outil}`'s results are not kept: a recipe never calls it. Nothing was called."


def args_sans_conservation(outil: Optional[str]) -> frozenset:
    """Les arguments de `outil` à ne jamais journaliser en clair, au titre de son connecteur
    servi sans conservation (vide sinon)."""
    con = _connecteur_sans_conservation(outil)
    return frozenset(con.args_empreintes) if con is not None else frozenset()


def outil_en_cours() -> Optional[str]:
    return _EN_COURS.get()


@dataclass(frozen=True)
class Appel:
    """Un appel marqué ADMIS : sa déclaration, l'identité figée à l'admission, la voie
    de l'appel, ses arguments (copie : la garde lit ceux que le connecteur a reçus), et
    les refs des clés du coffre que l'appel résout (remplies sous `en_cours`)."""
    marque: marques.LectureSensible
    sub: str
    courriel: Optional[str]
    token_kind: str
    org_id: int
    args: dict
    voie: str
    comptes: list = field(default_factory=list)


#: Les porteurs qui nomment une personne : une session interactive (aucun jeton nommé)
#: et le jeton d'API d'une personne. Tout autre type de jeton est refusé.
JETONS_D_UNE_PERSONNE = frozenset({None, "user"})


#: Le `token_kind` journalisé d'une session interactive sur la face REST.
SESSION_REST = "rest"


def type_rest() -> str:
    """Le type du porteur de la requête REST courante, tel que le journal le porte : le
    type de son jeton nommé (`user`…), ou `rest` pour une session interactive."""
    from ..auth import hooks
    return str((hooks.porteur_rest() or {}).get("token_kind") or SESSION_REST)


def appel_indirect() -> Optional[str]:
    """Ce qui fait qu'une requête n'est pas l'appel direct de la personne qu'elle nomme,
    ou None : un jeton de délégation, tout jeton qui ne nomme pas une personne (clé
    d'org, worker, service ; MCP comme REST), une identité de la plateforme, le travail
    qu'un jeton porte (`verrou_org.travail_de_la_requete`), ou un opérateur plateforme
    qui « voit en tant que » cette personne (REST : le sub de l'appel est alors celui de
    la cible)."""
    from .. import session_org, verrou_org
    from ..auth import hooks, platform_worker, service_identity
    porteur = hooks.porteur_rest()
    types = {hooks.current_token_axes().get("token_kind"),
             *((porteur.get("token_kind"),) if porteur is not None else ())}
    if "delegation" in types:
        return "a hosted agent's delegation token"
    if not types <= JETONS_D_UNE_PERSONNE:
        return "a key that names no person"
    if platform_worker.current() is not None or service_identity.current() is not None:
        return "a platform service"
    if verrou_org.travail_de_la_requete() is not None:
        return "a hosted agent's job"
    if verrou_org.org_lue() is not None:
        return "a token that only reads one organization"
    if session_org.current_view_user() or session_org.current_view_as_operator():
        return "a platform operator viewing as another user"
    return None


def membre(sub: str, org_id: int) -> bool:
    """Une PERSONNE membre de l'org, par sa seule ligne `org_members` (`org_member` ou
    `org_admin`, lecture dédiée `db.lectures_sensibles.role_de_membre`). Un compte de
    service (la clé d'API d'une org) est refusé, en plus, nommément : il ne nomme
    personne. Jamais `roles.is_org_admin` ni un rôle plateforme : la lecture d'un dossier
    sensible ne connaît aucun passe-droit (ni plateforme, ni `super_admin`, ni
    consultation)."""
    from .. import org_store, roles
    from ..db import lectures_sensibles as journal
    if org_store.org_du_compte_de_service(sub) is not None:
        return False
    return journal.role_de_membre(int(org_id), sub) in roles.ORG_ROLE_ORDER


def juger(m: marques.LectureSensible, args: dict, *, direct: bool, voie: str,
          token_kind: Optional[str] = None) -> Appel:
    """Sync (threadpool : lit la base). Admet l'appel ou lève `RefusLectureSensible`."""
    from .. import access, db
    from ..auth import hooks
    if voie not in VOIES:
        raise ValueError(f"voie inconnue : {voie!r}")
    outil = m.outil
    if not direct:
        raise RefusLectureSensible(
            DIRECT_SEULEMENT,
            f"`{outil}` is served to a person calling it directly (or through "
            f"oto_call): not to a recipe, a function, a hosted or in-app agent, nor to "
            f"write into a table.")
    indirect = appel_indirect()
    if indirect is not None:
        raise RefusLectureSensible(
            DIRECT_SEULEMENT,
            f"`{outil}` is served to a person calling it directly: not to {indirect}.")
    sub = hooks.current_user_sub_from_token()
    org = access.current_org(sub) if sub else None
    if not sub or org is None or not membre(sub, org):
        raise RefusLectureSensible(
            MEMBRE_SEULEMENT,
            f"`{outil}` is served to the members of the organization the call runs under"
            + (f" (#{org})." if org is not None else "."))
    _exiger_patient(m, args)
    user = db.get_user(sub) or {}
    kind = token_kind or hooks.current_token_axes().get("token_kind") or SESSION_OAUTH
    return Appel(m, sub, user.get("email"), str(kind), int(org), dict(args), voie)


def _exiger_patient(m: marques.LectureSensible, args: dict) -> None:
    if m.patient_exige and not str(args.get(m.patient_exige) or "").strip():
        raise RefusLectureSensible(
            PATIENT_REQUIS,
            f"`{m.outil}` needs `{m.patient_exige}`: the patient whose record is read is "
            f"logged, and this answer does not name them.")


async def avant(outil: str, args: Optional[dict], *, direct: bool, voie: str,
                token_kind: Optional[str] = None) -> Optional[Appel]:
    """None pour un outil non marqué (rien n'est lu) ; sinon l'appel admis, ou le refus.
    `voie` : le chemin qui exécute l'appel (`VOIES`)."""
    m = marques.marque_de(outil)
    if m is None:
        return None
    return await run_in_threadpool(juger, m, dict(args or {}), direct=direct, voie=voie,
                                   token_kind=token_kind)


def charge_de(resultat: Any) -> Any:
    """Le résultat d'un outil, DÉBALLÉ : le canal structuré (ou le JSON du texte) d'un
    `ToolResult`, sans l'enveloppe `{"result": …}` d'une sortie non-objet ; l'objet
    rendu tel quel sur la face REST."""
    from .. import redaction
    if hasattr(resultat, "content") or hasattr(resultat, "structured_content"):
        charge = redaction.extract_payload(resultat)
    else:
        charge = resultat
    if isinstance(charge, dict) and set(charge) == {"result"}:
        charge = charge["result"]
    return charge


def _ref(v: Any) -> Optional[str]:
    """Une référence OPAQUE : un texte court et non vide, ou None."""
    if v is None or isinstance(v, bool):
        return None
    s = str(v).strip()
    if not s:
        return None
    if len(s) > marques.REF_MAX or any(c.isspace() for c in s):
        raise RefusLectureSensible(
            JOURNAL_EN_ECHEC, "a record reference is not an opaque identifier: the read "
                              "cannot be logged, nothing is returned.")
    return s


def compte_de(appel: Appel) -> Optional[str]:
    """La clé du coffre qui a servi l'appel (sa ref, `instance_refs`), ou None si aucune
    clé du coffre n'a été résolue. Plusieurs clés : leurs refs, dans l'ordre, séparées
    d'une virgule."""
    return ",".join(appel.comptes) or None


def lignes(appel: Appel, resultat: Any, call_uid: str) -> list[dict]:
    """Une ligne par patient servi (aucune pour une liste vide)."""
    m = appel.marque
    compte = compte_de(appel)
    nature = _ref(m.nature(appel.args))
    if nature is None:
        raise RefusLectureSensible(JOURNAL_EN_ECHEC,
                                   f"`{m.outil}` declares no nature for this call.")
    exige = _ref(appel.args.get(m.patient_exige)) if m.patient_exige else None
    out = []
    for s in m.servis(appel.args, charge_de(resultat)) or ():
        patient = _ref(s.patient) or exige
        if patient is None:
            raise RefusLectureSensible(
                PATIENT_INCONNU,
                f"`{m.outil}` served a record without naming its patient: the read cannot "
                f"be logged, nothing is returned.")
        out.append({"org_id": appel.org_id, "utilisateur_id": appel.sub,
                    "courriel": appel.courriel, "token_kind": appel.token_kind,
                    "outil": m.outil, "connecteur": m.connecteur, "nature": nature,
                    "dossier": _ref(s.dossier), "patient": patient,
                    "call_uid": call_uid, "voie": appel.voie, "compte": compte})
    return out


def journaliser(appel: Appel, resultat: Any, call_uid: str) -> int:
    """Sync (threadpool). Écrit et VALIDE les lignes de l'appel, ou lève le refus."""
    from ..db import lectures_sensibles as journal
    try:
        a_ecrire = lignes(appel, resultat, call_uid)
        return journal.ecrire(a_ecrire)
    except RefusLectureSensible:
        raise
    except Exception as e:
        # Le TYPE seul : le message d'une erreur SQL recopie les valeurs de la ligne.
        logger.error("journal des lectures sensibles en échec pour %s (%s) : lecture "
                     "refusée", appel.marque.outil, type(e).__name__)
        raise RefusLectureSensible(
            JOURNAL_EN_ECHEC, f"the read of `{appel.marque.outil}` could not be logged: "
                              f"nothing is returned. Retry in a moment.") from None


async def apres(appel: Optional[Appel], resultat: Any, call_uid: str) -> None:
    """Écrit le journal d'un appel admis ; ne fait rien pour un outil non marqué, ni
    pour un résultat d'erreur (rien n'a été servi)."""
    if appel is None or getattr(resultat, "is_error", False):
        return
    await run_in_threadpool(journaliser, appel, resultat, call_uid)
