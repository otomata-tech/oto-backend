"""La garde d'un appel d'outil MARQUÉ lecture sensible, et l'écriture de son journal.

Un seul code pour les trois chemins qui exécutent un outil : l'appel MCP direct
(`middleware/lecture_sensible.py`), la cible d'`oto_call` et de tout ce qui passe par
`tools/meta.executer_cible`, et la face REST (`capabilities/tools_me._call`). Chacun fait :

1. `avant` — AVANT l'appel au connecteur, sur le contexte déjà résolu (org de l'appel,
   axes posés). Refus nommé si l'appel n'est pas DIRECT d'une personne
   (`sensitive_read_direct_only` : recette, fonction, agent hébergé, agent intégré,
   cascade…), si l'appelant n'est pas administrateur MEMBRE de l'org de l'appel
   (`sensitive_read_admin_only`, `admin_membre` : aucun passe-droit plateforme), ou si l'argument qui désigne le patient manque
   (`sensitive_read_patient_required`). Rien n'est écrit pour un refus : on ne trace pas
   les tentatives.
2. l'appel au connecteur, sous `en_cours(outil)` — ce qui fait taire le contenu chez
   Sentry (`sentry_setup._before_send`). Un appel en échec n'écrit rien.
3. `apres` — une ligne par patient servi, toutes dans UNE transaction VALIDÉE avant de
   rendre (`db/lectures_sensibles.ecrire`). Si l'écriture échoue, ou si la réponse sert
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
from dataclasses import dataclass
from typing import Any, Iterator, Optional

from mcp.types import INVALID_PARAMS, ErrorData
from starlette.concurrency import run_in_threadpool

from ..mcp_errors import McpError
from . import marque as marques

logger = logging.getLogger(__name__)

DIRECT_SEULEMENT = "sensitive_read_direct_only"
ADMIN_SEULEMENT = "sensitive_read_admin_only"
PATIENT_REQUIS = "sensitive_read_patient_required"
PATIENT_INCONNU = "sensitive_read_patient_unknown"
JOURNAL_EN_ECHEC = "sensitive_read_journal_failed"
#: Un outil servi sans conservation nommé là où son résultat serait gardé (`via`).
NON_CONSERVE = "result_not_kept"

#: Le statut REST de chaque refus.
_STATUTS = {DIRECT_SEULEMENT: 403, ADMIN_SEULEMENT: 403, PATIENT_REQUIS: 400,
            PATIENT_INCONNU: 502, JOURNAL_EN_ECHEC: 503, NON_CONSERVE: 403}

#: Le `token_kind` d'une session OAuth (aucun jeton nommé) — le journal d'appels écrit
#: NULL ; ce journal-ci le NOMME, une preuve ne laisse pas de case vide à interpréter.
SESSION_OAUTH = "oauth"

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
def en_cours(outil: str) -> Iterator[None]:
    """L'outil marqué, ou dont les erreurs sont tues, dont l'appel s'exécute — lu par
    Sentry pour ne rien emporter (ni message, ni miette)."""
    jeton = _EN_COURS.set(outil)
    try:
        yield
    finally:
        _EN_COURS.reset(jeton)


def erreur_tue(outil: Optional[str]) -> bool:
    """Le message d'erreur de `outil` ne se garde pas (journal d'appels, Sentry) : une
    lecture sensible, ou un outil d'un connecteur déclaré `erreurs_tues` dans son entrée
    du registre (`providers/<nom>.py`)."""
    if marques.est_marque(outil):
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
    """Un appel marqué ADMIS : sa déclaration, l'identité figée à l'admission, ses
    arguments (copie : la garde lit ceux que le connecteur a reçus)."""
    marque: marques.LectureSensible
    sub: str
    courriel: Optional[str]
    token_kind: str
    org_id: int
    args: dict


def _indirect() -> Optional[str]:
    """Ce qui fait d'une requête l'appel d'un AGENT HÉBERGÉ, ou None : un jeton de
    délégation, ou le travail qu'un jeton porte (`verrou_org.travail_de_la_requete`)."""
    from .. import verrou_org
    from ..auth import hooks
    if hooks.current_token_axes().get("token_kind") == "delegation":
        return "a hosted agent's delegation token"
    if verrou_org.travail_de_la_requete() is not None:
        return "a hosted agent's job"
    return None


def admin_membre(sub: str, org_id: int) -> bool:
    """Administrateur PAR APPARTENANCE de l'org : la ligne `org_members` dit `org_admin`.
    Jamais `roles.is_org_admin`, qui élève un admin plateforme en admin de toute org : la
    lecture d'un dossier sensible ne connaît aucun passe-droit (ni plateforme, ni
    `super_admin`, ni consultation)."""
    from .. import org_store, roles
    return org_store.get_org_role(int(org_id), sub) == roles.ORG_ADMIN


def juger(m: marques.LectureSensible, args: dict, *, direct: bool,
          token_kind: Optional[str] = None) -> Appel:
    """Sync (threadpool : lit la base). Admet l'appel ou lève `RefusLectureSensible`."""
    from .. import access, db
    from ..auth import hooks
    outil = m.outil
    if not direct:
        raise RefusLectureSensible(
            DIRECT_SEULEMENT,
            f"`{outil}` is served to a person calling it directly (or through "
            f"oto_call): not to a recipe, a function, a hosted or in-app agent, nor to "
            f"write into a table.")
    indirect = _indirect()
    if indirect is not None:
        raise RefusLectureSensible(
            DIRECT_SEULEMENT,
            f"`{outil}` is served to a person calling it directly: not to {indirect}.")
    sub = hooks.current_user_sub_from_token()
    org = access.current_org(sub) if sub else None
    if not sub or org is None or not admin_membre(sub, org):
        raise RefusLectureSensible(
            ADMIN_SEULEMENT,
            f"`{outil}` is served to the administrators of the organization the call "
            f"runs under"
            + (f" (#{org})." if org is not None else "."))
    _exiger_patient(m, args)
    user = db.get_user(sub) or {}
    kind = token_kind or hooks.current_token_axes().get("token_kind") or SESSION_OAUTH
    return Appel(m, sub, user.get("email"), str(kind), int(org), dict(args))


def _exiger_patient(m: marques.LectureSensible, args: dict) -> None:
    if m.patient_exige and not str(args.get(m.patient_exige) or "").strip():
        raise RefusLectureSensible(
            PATIENT_REQUIS,
            f"`{m.outil}` needs `{m.patient_exige}`: the patient whose record is read is "
            f"logged, and this answer does not name them.")


async def avant(outil: str, args: Optional[dict], *, direct: bool,
                token_kind: Optional[str] = None) -> Optional[Appel]:
    """None pour un outil non marqué (rien n'est lu) ; sinon l'appel admis, ou le refus."""
    m = marques.marque_de(outil)
    if m is None:
        return None
    return await run_in_threadpool(juger, m, dict(args or {}), direct=direct,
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


def lignes(appel: Appel, resultat: Any, call_uid: str) -> list[dict]:
    """Une ligne par patient servi (aucune pour une liste vide)."""
    m = appel.marque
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
                    "call_uid": call_uid})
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
