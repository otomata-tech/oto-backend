"""Ce que le pont du bac à sable (`functions/pont.py`) a le droit d'appeler : les outils
DÉCLARÉS EN LECTURE, sous les mêmes gardes qu'`oto_call` (#1202, lot 1).

Le pont ne décide d'aucun droit ; cette fonction les porte tous, et ce sont ceux des
recettes déclaratives, au même endroit : `moteur._outil` (outil de connecteur, ni outil
de plateforme ni outil à modèle, déclaré en lecture — refus nommé sinon) puis
`moteur._appeler` → `meta.executer_cible` (activation du connecteur, axes d'appel, org du
run, journal sous le nom de l'outil, facturation, rédaction). L'identité est celle de
l'appelant (`sub`) : le code qui tourne n'en a aucune à lui.

Aucun outil de connecteur qui écrit pour une recette déclarative ni pour le pont en
lecture : il est refusé ici, avant tout appel. Une recette-code (`appeleur_de_recette`)
écrit dans le tableau que son exécution désigne et chez un tiers par TOUT outil de
connecteur, classé par le verbe de son op (`ecritures.classer_appel`) : les écritures et
les envois qu'elle DÉCLARE (`writes`), jamais en épreuve, dans l'org du run, bornés par
`max_writes` (et `max_sends`) ; jamais une op qui détruit. Elle tourne avec les droits
de qui l'EXÉCUTE (#1202) : le pont n'ouvre rien que l'appelant ne puisse appeler.

UN outil de plateforme qui écrit lui est ouvert, par sa branche nommée : `data_create_datastore`
(`ecritures.CREATION_DE_TABLEAUX`) — créer des tableaux et les ranger dans un projet de
l'org du run, en un appel ordinaire de l'outil. Des lectures d'organisation, op par op, lui
sont ouvertes aussi (`PLATEFORME_EN_LECTURE`). Tout autre outil de plateforme reste
refusé (`tool_not_allowed`).
"""
from __future__ import annotations

import logging
from typing import Any, Optional

from starlette.concurrency import run_in_threadpool

from .. import deprecations, geste, outils_du_travail, redaction, session_org
from ..datastore import via as ds_via
from ..datastore.registre import MAX_LOT_DE_CREATION
from ..mcp_errors import ErreurAmont
from ..tools import lecture as lecture_declaree
from . import ecritures as ec
from . import moteur

logger = logging.getLogger(__name__)

#: La clé du relevé de l'appel MCP (`session_org.note_call_trace`, versée dans
#: `tool_calls.args` par `server._TRACED_ARGS`) qui compte les refus du pont.
CLE_REFUS = "recipe_bridge_refusals"
#: Au plus tant de couples `code:outil` distincts par appel : une boucle qui essaie
#: mille noms ne gonfle pas la ligne du journal.
MAX_REFUS_DISTINCTS = 20


def _reponse(issue, *, nomme: bool = False) -> dict:
    """L'issue d'`executer_cible`, dans la forme que le pont rend au code. `nomme` : le
    refus curé d'un outil de plateforme garde son code nommé (`refus_nomme`) au lieu de
    sa classe (`invalid_input`) — la seule branche `data_create_datastore` le demande."""
    if not issue.ok:
        code = (issue.refus_nomme if nomme else None) or issue.code or "tool_failed"
        return {"ok": False, "code": code,
                "message": issue.message or "", "quantity": issue.quantity}
    if issue.retenu:
        return {"ok": False, "code": "redaction_withheld",
                "message": "The org's redaction policy withheld this tool's output.",
                "quantity": issue.quantity}
    return {"ok": True, "result": redaction.extract_payload(issue.result),
            "quantity": issue.quantity}


async def _executer(tool, sub: Optional[str], outil: str, arguments: dict, *,
                    nomme: bool = False) -> dict:
    """UN appel ordinaire de l'outil (`moteur._appeler` → `meta.executer_cible`) : ses
    gardes, son journal (`tool_calls`), sa rédaction. Un refus de garde est une réponse."""
    try:
        issue = await moteur._appeler(tool, sub, outil, dict(arguments))
    except ErreurAmont as e:
        # Arguments refusés par le schéma de l'outil, garde d'activation ou de
        # suspension : rien n'a été appelé. Un outil hors de la liste du travail hébergé
        # garde son code nommé : le code de la recette doit pouvoir le distinguer.
        data = e.error.data if isinstance(e.error.data, dict) else {}
        hors_liste = data.get("code") == outils_du_travail.CODE
        code = outils_du_travail.CODE if hors_liste else "call_refused"
        return {"ok": False, "code": code, "message": str(e.error.message)[:500]}
    return _reponse(issue, nomme=nomme)


def _sous_le_nom_d_aujourd_hui(appeler):
    """`appeler`, qui reçoit le nom d'aujourd'hui d'un outil que le code nomme par un
    ANCIEN nom (`deprecations.TOOLS` : `http_get` → `api_get`) — la traduction
    d'`oto_call`, par la même table (`moteur.sous_le_nom_d_aujourd_hui`). Sans elle, le
    pont cherchait l'ancien nom dans le catalogue et rendait `unknown_tool` à une recette
    qu'`oto_call` aurait servie."""
    async def servi(outil: str, arguments: dict) -> dict:
        with moteur.sous_le_nom_d_aujourd_hui(outil) as nom:
            reponse = await appeler(nom, arguments)
        _noter_refus(outil, reponse)
        return reponse
    return servi


def _noter_refus(outil: str, reponse: Any) -> None:
    """Un refus du pont (`ok: false`) rendu au code d'une recette laisse une trace : le
    script le reçoit comme une valeur et peut « réussir » quand même, et sans elle rien
    ne disait qu'une recette butait (`unknown_tool` d'un ancien nom, #1822). Compté sous
    `code:outil` (le nom DEMANDÉ par le code) dans la ligne `tool_calls` de l'appel MCP
    qui joue la recette — son org, son outil (`oto_recipe`) et ses arguments y sont déjà
    — et journalisé."""
    if not isinstance(reponse, dict) or reponse.get("ok") is not False:
        return
    cle = f"{reponse.get('code') or 'refused'}:{outil}"
    logger.info("pont des recettes : refus %s", cle)
    trace = session_org.current_call_trace()
    if trace is None:
        return
    refus = trace.setdefault(CLE_REFUS, {})
    if cle in refus or len(refus) < MAX_REFUS_DISTINCTS:
        refus[cle] = refus.get(cle, 0) + 1


def _declaration_d_aujourd_hui(nom: str) -> str:
    """Une écriture déclarée (`tool` ou `tool:op`) sous le nom d'aujourd'hui de son outil :
    une recette qui déclare `http_post` déclare `api_post`, que le pont voit passer."""
    outil, sep, op = str(nom).partition(":")
    return deprecations.tool_canonique(outil) + sep + op


def _lecture(fastmcp, sub: Optional[str]):
    """L'appel en lecture du pont, sous le nom d'aujourd'hui déjà traduit."""
    async def appeler(outil: str, arguments: dict) -> dict:
        try:
            tool = await moteur._outil(fastmcp, outil)
        except moteur.RecetteRefusee as e:
            return {"ok": False, "code": e.code, "message": str(e)}
        return await _executer(tool, sub, outil, arguments)
    return appeler


def appeleur_en_lecture(fastmcp, sub: Optional[str]):
    """L'`appeler` du pont pour `sub` : un outil en lecture, ou une réponse `ok: false`
    nommée. Ne lève pas — un refus est une réponse."""
    return _sous_le_nom_d_aujourd_hui(_lecture(fastmcp, sub))


#: Ce qu'une page de `data_rows` peut rendre au code.
MAX_LIGNES_LUES = 500
_ARGS_LIRE = frozenset({"datastore", "filter", "fields", "limit", "cursor"})
_ARGS_ECRIRE = frozenset({"rows", "key", "datastore"})
_ARGS_SUPPRIMER = frozenset({"datastore", "id", "ids", "expected_revision"})
#: La suppression de lignes, ouverte à une recette-code qui la DÉCLARE dans `writes`
#: (19/12/2026) : dans les seuls tableaux de son exécution (celui d'`op=run` et ceux
#: que son corps nomme dans `tables`), comptée ligne par ligne dans `max_writes`,
#: jamais en épreuve — un appel ordinaire de l'outil, avec ses gardes.
SUPPRIMER = "data_delete_row"
#: Les plafonds de PLATEFORME d'une exécution, au-dessus desquels une recette-code ne se
#: publie pas : écritures (`limits.max_writes`) et lignes supprimées
#: (`limits.max_deletes`, appliqué aussi au pont aux versions déjà rangées).
PLAFOND_ECRITURES = 1000
PLAFOND_SUPPRESSIONS = 100


#: Les jetons de contexte qu'une écriture chez un tiers ne prend pas : elle se fait dans
#: l'org du run, jamais ailleurs. `_account` / `_instance` (quel compte du connecteur)
#: restent permis.
_AXES_HORS_RUN = frozenset({"_org", "_group", "_project"})


#: L'HORLOGE du pont (19/12/2026) : `oto.call("time_now", {tz?, at?})` rend l'heure dans
#: un fuseau, servie ICI — pas un outil (ni journal ni facture). Le bac à sable n'a pas
#: la base des fuseaux (Pyodide sans `tzdata` : `zoneinfo.ZoneInfo("Europe/Paris")` y
#: lève), et l'y ajouter changerait l'empreinte de la ferme ; le serveur l'a.
HORLOGE = "time_now"
FUSEAU_DEFAUT = "Europe/Paris"
_ARGS_HORLOGE = frozenset({"tz", "at"})
_JOURS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")


def horloge(arguments: dict, maintenant: Optional[Any] = None) -> dict:
    """L'heure dans le fuseau `tz` (IANA, défaut Europe/Paris) : maintenant, ou l'instant
    `at` (ISO 8601 avec décalage — sans décalage il est lu en UTC — ou secondes epoch)
    converti. Rend `{ok, result}` ou un refus `invalid_call` nommé ; ne lève pas."""
    from datetime import datetime, timezone
    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
    inconnus = sorted(set(arguments or {}) - _ARGS_HORLOGE)
    if inconnus:
        return {"ok": False, "code": "invalid_call",
                "message": f"`{HORLOGE}` takes tz?, at? (unknown: {inconnus})"}
    nom = (arguments or {}).get("tz") or FUSEAU_DEFAUT
    try:
        fuseau = ZoneInfo(str(nom))
    except (ZoneInfoNotFoundError, ValueError, OSError):
        return {"ok": False, "code": "invalid_call",
                "message": f"`tz`: unknown time zone `{nom}` (an IANA name, e.g. "
                           "\"Europe/Paris\")"}
    at = (arguments or {}).get("at")
    try:
        if at is None:
            instant = maintenant or datetime.now(timezone.utc)
        elif isinstance(at, (int, float)) and not isinstance(at, bool):
            instant = datetime.fromtimestamp(float(at), timezone.utc)
        elif isinstance(at, str):
            instant = datetime.fromisoformat(at.strip().replace("Z", "+00:00"))
            if instant.tzinfo is None:
                instant = instant.replace(tzinfo=timezone.utc)
        else:
            raise ValueError
        local = instant.astimezone(fuseau)
        utc = instant.astimezone(timezone.utc)
    except (ValueError, OverflowError, OSError):
        # Une date aux bornes du calendrier déborde aussi à la CONVERSION.
        return {"ok": False, "code": "invalid_call",
                "message": "`at`: an ISO 8601 date-time or epoch seconds, within the "
                           "calendar range"}
    decalage = local.utcoffset()
    minutes = int(decalage.total_seconds() // 60) if decalage is not None else 0
    signe = "+" if minutes >= 0 else "-"
    return {"ok": True, "result": {
        "tz": str(nom), "iso": local.isoformat(), "date": local.date().isoformat(),
        "time": local.strftime("%H:%M:%S"), "hour": local.hour, "minute": local.minute,
        "weekday": local.isoweekday(), "weekday_name": _JOURS[local.weekday()],
        "iso_week": local.isocalendar()[1],
        "utc_offset": f"{signe}{abs(minutes) // 60:02d}:{abs(minutes) % 60:02d}",
        "dst": bool(local.dst()), "utc": utc.isoformat(),
        "epoch": instant.timestamp()}}


#: Les outils de PLATEFORME qu'une recette-code peut LIRE (19/12/2026) : une liste
#: fermée de lentilles d'observation, op par op (une op ajoutée à l'outil n'y entre que
#: nommée ici). Les comptes et les états : ni le journal ligne à ligne (`calls`, `call`,
#: `export`, ni `run`, qui détaille un run appel par appel) ni le corps des signalements
#: (`signals`) ; d'`oto_trigger`, ni le corps des livraisons (`with_input`) ni
#: l'instruction de l'agent ni l'adresse de son webhook (retirées de la réponse). Les
#: libellés, les params et les messages d'erreur restent. Appels ORDINAIRES
#: (`meta.executer_cible`) sous l'identité de l'exécutant : la garde de
#: chaque outil (rôle d'org, liste du travail) décide, le pont n'élève rien. Aucune
#: écriture de plateforme : c'est le travail d'une personne ou d'un agent. ⚠️ AUCUN
#: `oto_admin_*` : tout membre publie une recette-code, et l'opérateur qui la lancerait
#: de sa session lui prêterait le rôle plateforme sans l'avoir nommé — la règle des
#: agents (`platform_tools`, nommés par le propriétaire seul) n'a pas d'équivalent ici.
PLATEFORME_EN_LECTURE: dict[str, frozenset] = {
    "oto_org_monitoring": frozenset({"summary", "connectors", "adoption", "runs",
                                     "gaps", "tool_quality", "agents_en_echec"}),
    "oto_trigger": frozenset({"list", "get", "deliveries", "links", "graph", "shares"}),
}


def _refus_hors_de_l_org_lue(arguments: dict, org_id: Optional[int]) -> Optional[dict]:
    """Une lecture d'organisation vise l'org du run, et elle seule : ni autre `org_id`,
    ni axe qui en sorte, ni run sans org. Le rôle, lui, reste jugé par l'outil."""
    nomme = arguments.get("org_id")
    if org_id is not None and not _AXES_HORS_RUN & set(arguments) \
            and (nomme is None or _entier(nomme) == int(org_id)):
        return None
    ici = f"organization {org_id}" if org_id is not None else "no organization"
    return {"ok": False, "code": "org_outside_run_org",
            "message": f"A recipe reads its run's org only ({ici}): leave `org_id` and "
                       f"{sorted(_AXES_HORS_RUN)} out. Nothing was called."}


#: Ce qu'un agent rendu à une recette ne porte pas : son instruction, et l'adresse de son
#: webhook (la connaître suffit à le déclencher quand la porte n'exige pas de preuve).
_CHAMPS_D_AGENT_RETENUS = ("input", "hook_url")


def _agents_pour_une_recette(reponse: dict) -> dict:
    """La réponse d'`oto_trigger` telle qu'une recette la reçoit."""
    resultat = reponse.get("result")
    if not isinstance(resultat, dict):
        return reponse

    def nu(agent):
        return {k: v for k, v in agent.items() if k not in _CHAMPS_D_AGENT_RETENUS} \
            if isinstance(agent, dict) else agent
    resultat = dict(resultat)
    if "trigger" in resultat:
        resultat["trigger"] = nu(resultat["trigger"])
    if isinstance(resultat.get("triggers"), list):
        resultat["triggers"] = [nu(a) for a in resultat["triggers"]]
    return {**reponse, "result": resultat}


def compteur_neuf() -> dict:
    """L'état des écritures chez un tiers d'UNE exécution, lu par le reçu. `envois` :
    celles d'entre elles qui envoient."""
    return {"writes": {}, "total": 0, "envois": 0, "stopped": None}


def appeleur_de_recette(fastmcp, sub: Optional[str], *, datastore: Any, ecrire: bool,
                        ecritures: frozenset = frozenset(), max_ecritures: int = 0,
                        max_envois: Optional[int] = None,
                        compteur: Optional[dict] = None,
                        tableaux: frozenset = frozenset(),
                        org_id: Optional[int] = None,
                        max_suppressions: Optional[int] = None,
                        lanceur: Optional[str] = None):
    """L'`appeler` d'une recette-code (lot 2) : celui de la lecture, plus les tableaux.

    - `data_rows(datastore, filter?, fields?, limit?, cursor?)` : lire un tableau que
      l'appelant peut lire — une page à la fois (`MAX_LIGNES_LUES`). `lanceur` : qui
      lance une recette À LUI, dont les tableaux personnels passent alors aussi
      (`tableau_designe_par_une_recette`) ; absent, l'org du run seulement.
    - `data_write(rows, key)` : écrire dans le tableau que `op=run` a désigné
      (`datastore`), avec les droits de l'appelant ; jamais en épreuve (`ecrire=False`).
      `key` est exigée : une relance repart du début, l'écriture doit être idempotente.
      `datastore` peut nommer un des `tableaux` que le CORPS de la recette déclare
      (`tables`), jamais un autre ; à défaut, celui d'`op=run`.
    - `data_delete_row(datastore?, id | ids, expected_revision?)` : supprimer des
      lignes des mêmes tableaux, si la recette déclare `data_delete_row` dans
      `writes` ; jamais en épreuve, chaque ligne comptée dans `max_ecritures`.

    Ces deux noms sont des appels ORDINAIRES des outils `data_rows` / `data_write`
    (`meta.executer_cible`, comme tout outil du pont) : leurs gardes (droits sur le
    tableau, org suspendue, axes, org du run), leur ligne dans `tool_calls`, leur
    rédaction. Le pont ne fait que RÉTRÉCIR ce que le code peut leur passer (arguments,
    tableau cible) ; il n'ouvre jamais le store lui-même.

    Un outil déclaré `LECTURE` suit `appeleur_en_lecture`. Tout autre outil de
    connecteur est classé (`ecritures.classer_appel`) : une op qui lit passe ; une op qui
    écrit ou envoie doit être dans `ecritures` (ce que la recette déclare), hors
    épreuve, sans jeton qui l'emmène hors de l'org du run, et dans la limite de
    `max_ecritures` (et de `max_envois` pour un envoi, s'il est posé) — comptée À LA
    TENTATIVE (un délai dépassé a pu écrire), PAR FICHE : un appel en lot (`items` /
    `ids` / `entries`, au plus `MAX_FICHES_PAR_APPEL`) compte autant d'écritures que de
    fiches, et n'est joué que s'il tient en entier dans ce qui reste ; une op qui détruit
    est refusée. `compteur` reçoit les comptes.

    `data_create_datastore` (`ecritures.CREATION_DE_TABLEAUX`, le seul outil de
    plateforme qui écrit) : créer un tableau, ou un lot (`datastores`, ≤
    `MAX_LOT_DE_CREATION`), et les ranger dans un projet — DÉCLARÉ dans `writes`, hors
    épreuve, chaque tableau compté comme une écriture de `max_ecritures`. Le propriétaire
    et le projet restent dans l'org du run (`org_id`, l'org épinglée par `oto_recipe`) :
    `owner` absent (qui exécute), l'org du run, ou une équipe de cette org ; `project_id`
    un projet de cette org. Un appel ordinaire de l'outil ensuite : ses propres gardes
    (appartenance, écriture sur le projet, portée) jouent encore, sous `sub`."""
    # Une version rangée avant le plafond de plateforme est bornée ici aussi.
    max_ecritures = min(max_ecritures, PLAFOND_ECRITURES)
    # Le bord (traduction du nom, trace des refus) est posé une fois, autour de tout
    # `appeler` : la lecture qu'il appelle n'en reprend pas un second.
    lecture = _lecture(fastmcp, sub)
    etat = compteur if compteur is not None else compteur_neuf()
    ecritures = frozenset(_declaration_d_aujourd_hui(d) for d in ecritures)
    trouveurs: set[str] = set()

    async def appeler(outil: str, arguments: dict) -> dict:
        if outil == HORLOGE:
            return horloge(arguments)
        if outil == ec.CREATION_DE_TABLEAUX:
            return await _creer_des_tableaux(arguments)
        if (outil == "data_rows" or not ec.hors_connecteur(outil)) \
                and arguments.get("datastore") is not None:
            # `data_rows` et les outils de connecteur qui prennent un tableau.
            numero, refus = await run_in_threadpool(
                tableau_designe_par_une_recette, arguments["datastore"], datastore, org_id,
                lanceur)
            if refus:
                return refus
            arguments = {**arguments, "datastore": numero}
        if outil == "data_rows":
            refus = _refus_lire(arguments)
            if refus:
                return refus
            return await _outil_de_tableau(fastmcp, sub, outil, arguments)
        if outil == "data_write":
            # `via` (qui a trouvé la valeur) : prouvé par les appels RÉUSSIS de CETTE
            # recette, que le pont voit passer — pas par le run, qu'une recette n'a pas
            # toujours. Jamais bloquant : non prouvé, l'écriture se fait sans attribution.
            via = arguments.get("via")
            arguments = {k: v for k, v in arguments.items() if k != "via"}
            if via is not None:
                nom = deprecations.tool_canonique(str(via).strip())
                if nom and nom in trouveurs:
                    # Le geste de l'appel qui a lancé la recette porte l'écriture ; sans
                    # lui (recette lancée hors requête), on en ouvre un : sinon `via`
                    # ne poserait rien, en silence.
                    portee = (geste.via(nom) if geste.courant() is not None
                              else geste.portee(geste.AGENT, sub, outil=nom))
                    with portee:
                        out = await appeler("data_write", arguments)
                    return out
                out = await appeler("data_write", arguments)
                if isinstance(out, dict):
                    out = {**out, "via_dropped": (
                        f"`via={nom}` ignored: this recipe has no successful `{nom}` "
                        f"call before this write. Written, unattributed.")}
                return out
            if not ecrire:
                return {"ok": False, "code": "write_in_test",
                        "message": "A test writes nothing: `data_write` only runs in "
                                   "`op=run`."}
            refus = _refus_ecrire(arguments)
            if refus:
                return refus
            cible, refus = await _cible_jugee(arguments, outil)
            if refus:
                return refus
            return await _outil_de_tableau(fastmcp, sub, outil,
                                           {**arguments, "datastore": cible})
        if outil == SUPPRIMER:
            return await _supprimer(arguments)
        if outil in PLATEFORME_EN_LECTURE:
            return await _plateforme_en_lecture(outil, arguments)
        out = await _chez_un_tiers(outil, arguments)
        # Ce que la recette a TROUVÉ chez un tiers : ce qu'un `data_write(via=…)`
        # pourra nommer (outils de la plateforme exclus, comme partout).
        if isinstance(out, dict) and out.get("ok") is not False \
                and not ds_via._PLATEFORME.search(outil):
            trouveurs.add(outil)
        return out

    async def _cible_jugee(arguments: dict, outil: str):
        """`_tableau_de_l_execution`, puis l'org : un tableau de `tables` n'est touché
        que s'il est de l'org du run (rejugé ici : il a pu changer depuis le départ)."""
        cible, refus = _tableau_de_l_execution(arguments, datastore, tableaux, outil)
        if refus or cible == str(datastore):
            return cible, refus
        if await run_in_threadpool(tableaux_hors_de_l_org, [cible], org_id):
            return None, {"ok": False, "code": CODE_TABLEAU_HORS_ORG,
                          "message": message_tableaux_hors_de_l_org([cible], org_id)}
        return cible, None

    async def _supprimer(arguments: dict) -> dict:
        if SUPPRIMER not in ecritures:
            return {"ok": False, "code": "write_not_declared",
                    "message": f"`{SUPPRIMER}` deletes rows and this recipe does not "
                               f"declare it (`writes`). Nothing was called."}
        if not ecrire:
            return {"ok": False, "code": "write_in_test",
                    "message": f"A test writes nothing: `{SUPPRIMER}` only runs in "
                               "`op=run`."}
        inconnus = sorted(set(arguments) - _ARGS_SUPPRIMER)
        lot = arguments.get("ids")
        un = arguments.get("id")
        if inconnus or (lot is None) == (un is None) \
                or (lot is not None and (not isinstance(lot, list)
                                         or not 1 <= len(lot) <= MAX_FICHES_PAR_APPEL)):
            return {"ok": False, "code": "invalid_call",
                    "message": f"`{SUPPRIMER}` takes datastore?, and `id` (one row) or "
                               f"`ids` (1 to {MAX_FICHES_PAR_APPEL}), expected_revision?"
                               + (f" (unknown: {inconnus})" if inconnus else "")}
        cible, refus = await _cible_jugee(arguments, SUPPRIMER)
        if refus:
            return refus
        fiches = len(lot) if lot is not None else 1
        plafond = PLAFOND_SUPPRESSIONS if max_suppressions is None \
            else min(max_suppressions, PLAFOND_SUPPRESSIONS)
        libre = plafond - etat["writes"].get(SUPPRIMER, 0)
        if fiches > libre:
            etat["stopped"] = etat["stopped"] or "max_deletes"
            return {"ok": False, "code": "budget_exhausted",
                    "message": f"This run's delete budget (max_deletes={plafond}) has "
                               f"{max(libre, 0)} row(s) left; this call deletes {fiches}. "
                               "Nothing was called."}
        reste = max_ecritures - etat["total"]
        if fiches > reste:
            etat["stopped"] = etat["stopped"] or "max_writes"
            return {"ok": False, "code": "budget_exhausted",
                    "message": f"This run's write budget (max_writes={max_ecritures}) "
                               f"has {max(reste, 0)} write(s) left; this call deletes "
                               f"{fiches}. Nothing was called."}
        # Réservées AVANT le premier `await`, comme les écritures chez un tiers.
        etat["total"] += fiches
        etat["writes"][SUPPRIMER] = etat["writes"].get(SUPPRIMER, 0) + fiches
        return await _outil_de_tableau(fastmcp, sub, SUPPRIMER,
                                       {**arguments, "datastore": cible})

    async def _plateforme_en_lecture(outil: str, arguments: dict) -> dict:
        ops = PLATEFORME_EN_LECTURE[outil]
        if arguments.get("op") not in ops:
            return {"ok": False, "code": "write_op_not_allowed",
                    "message": f"A recipe reads `{outil}` only with op in {sorted(ops)}: "
                               "a platform write is a person's or an agent's gesture. "
                               "Nothing was called."}
        refus = _refus_hors_de_l_org_lue(arguments, org_id)
        if refus:
            return refus
        if arguments.get("with_input") not in (None, False):
            return {"ok": False, "code": "argument_not_allowed",
                    "message": "A recipe reads deliveries without `with_input`: leave it "
                               "out. Nothing was called."}
        from ..tools import meta
        tool = await meta.resoudre_outil(fastmcp, outil)
        if tool is None:
            return {"ok": False, "code": "unknown_tool",
                    "message": f"`{outil}` is not served by this instance."}
        arguments = {k: v for k, v in arguments.items() if k != "org_id"}
        if "org_id" in ((getattr(tool, "parameters", None) or {}).get("properties") or {}):
            arguments["org_id"] = int(org_id)
        reponse = await _executer(tool, sub, outil, arguments)
        return _agents_pour_une_recette(reponse) if outil == "oto_trigger" else reponse

    async def _chez_un_tiers(outil: str, arguments: dict) -> dict:
        from ..tools import meta
        if outil not in ec.ECRITURES and ec.hors_connecteur(outil):
            # Outil de plateforme, à modèle ou hors connecteur : la lecture le refuse en
            # le nommant, comme avant.
            return await lecture(outil, arguments)
        tool = await meta.resoudre_outil(fastmcp, outil)
        if tool is None:
            if outil not in ec.ECRITURES:
                return await lecture(outil, arguments)
            return {"ok": False, "code": "unknown_tool",
                    "message": f"`{outil}` is not served by this instance."}
        if outil not in ec.ECRITURES and lecture_declaree.en_lecture(tool):
            return await lecture(outil, arguments)
        sens, nom = ec.classer_appel(outil, arguments, multiplexe=_multiplexe(tool))
        if sens == "refus":
            return {"ok": False, "code": "write_op_not_allowed", "message": nom}
        if sens == "lire":
            return await _executer(tool, sub, outil, arguments)
        fiches = _fiches(arguments, ec.lot_de(outil))
        envoi = sens == "envoyer"
        refus = _refus_ecrire_chez_un_tiers(nom, arguments, fiches, envoi=envoi)
        if refus:
            return refus
        # Réservées AVANT le premier `await` : le pont sert des appels en parallèle, et
        # deux écritures jugées sur le même reste passeraient toutes les deux.
        _reserver(nom, fiches, envoi=envoi)
        return await _executer(tool, sub, outil, arguments)

    async def _creer_des_tableaux(arguments: dict) -> dict:
        """`data_create_datastore` : la branche NOMMÉE du seul outil de plateforme qui écrit.
        Jugé dans l'ordre d'une écriture chez un tiers (déclarée, hors épreuve, sans jeton
        d'axe), puis ses arguments, puis l'org du run (base, hors boucle) ; le plafond se
        juge et se réserve en dernier, sans `await` jusqu'à l'appel."""
        nom = ec.CREATION_DE_TABLEAUX
        refus = _refus_de_declaration(nom, arguments)
        if refus:
            return refus
        fiches, refus = _tableaux_a_creer(arguments)
        if refus:
            return refus
        # L'outil reçoit les identifiants que le pont a JUGÉS, entiers : jamais une
        # chaîne qu'il relirait à sa façon après le contrôle de l'org du run.
        arguments = _identifiants_normalises(arguments)
        refus = await run_in_threadpool(_refus_hors_org_du_run, arguments, org_id)
        if refus:
            return refus
        from ..tools import meta
        tool = await meta.resoudre_outil(fastmcp, nom)
        if tool is None:
            # Un défaut de l'instance, pas du code : le pont le journalise (`bridge_error`).
            raise LookupError(f"`{nom}` is not served by this instance")
        refus = _refus_de_plafond(fiches)
        if refus:
            return refus
        _reserver(nom, fiches)
        return await _executer(tool, sub, nom, arguments, nomme=True)

    def _reserver(nom: str, fiches: int, *, envoi: bool = False) -> None:
        etat["total"] += fiches
        etat["writes"][nom] = etat["writes"].get(nom, 0) + fiches
        if envoi:
            etat["envois"] += fiches

    def _refus_ecrire_chez_un_tiers(nom: str, arguments: dict, fiches: Optional[int], *,
                                    envoi: bool = False) -> Optional[dict]:
        return _refus_de_declaration(nom, arguments) or _refus_de_lot(fiches) \
            or _refus_de_plafond(fiches, envoi=envoi)

    def _refus_de_declaration(nom: str, arguments: dict) -> Optional[dict]:
        if nom not in ecritures:
            ou = "" if nom in ec.PLATEFORME_DECLARABLE else " at the provider"
            return {"ok": False, "code": "write_not_declared",
                    "message": f"`{nom}` writes{ou} and this recipe does not "
                               f"declare it (`writes`: {sorted(ecritures)}). Nothing was "
                               "called."}
        if not ecrire:
            return {"ok": False, "code": "write_in_test",
                    "message": f"A test writes nothing: `{nom}` only runs in `op=run`."}
        hors = sorted(_AXES_HORS_RUN & set(arguments))
        if hors:
            return {"ok": False, "code": "write_outside_run_org",
                    "message": f"A write lands in the run's org: leave {hors} out."}
        return None

    def _refus_de_lot(fiches: Optional[int]) -> Optional[dict]:
        if fiches is None or not 1 <= fiches <= MAX_FICHES_PAR_APPEL:
            return {"ok": False, "code": "invalid_call",
                    "message": f"A batch (`items` / `ids` / `entries`) is a list of 1 to "
                               f"{MAX_FICHES_PAR_APPEL} records. Nothing was called."}
        return None

    def _refus_de_plafond(fiches: int, *, envoi: bool = False) -> Optional[dict]:
        if envoi and max_envois is not None and fiches > max_envois - etat["envois"]:
            etat["stopped"] = etat["stopped"] or "max_sends"
            return {"ok": False, "code": "budget_exhausted",
                    "message": f"This run's send budget (max_sends={max_envois}) has "
                               f"{max(max_envois - etat['envois'], 0)} send(s) left; this "
                               f"call sends {fiches}. Nothing was called."}
        reste = max_ecritures - etat["total"]
        if fiches > reste:
            # Un lot qui ne tient pas n'est pas joué en partie : le code peut le
            # redécouper dans ce qui reste, et le reçu dit que le plafond a mordu.
            etat["stopped"] = etat["stopped"] or "max_writes"
            return {"ok": False, "code": "budget_exhausted",
                    "message": f"This run's write budget (max_writes={max_ecritures}) "
                               f"has {max(reste, 0)} write(s) left; this call writes "
                               f"{fiches}. Nothing was called."}
        return None
    return _sous_le_nom_d_aujourd_hui(appeler)


#: Ce qu'un appel EN LOT peut porter de fiches : la borne des outils CRM de la liste
#: (`items` / `ids` / `entries`, 50 au plus).
MAX_FICHES_PAR_APPEL = 50


def _multiplexe(tool) -> bool:
    """L'outil prend-il une `op` ? Lu dans son schéma d'entrée."""
    schema = getattr(tool, "parameters", None) or {}
    return "op" in (schema.get("properties") or {})


def _fiches(arguments: dict, lot: Optional[str] = None) -> Optional[int]:
    """Combien de fiches touche un appel qui écrit : la longueur de son lot (`lot`, la
    clé déclarée par l'outil forcé — `record_ids` d'une liste HubSpot —, sinon `items`,
    sinon `ids`, sinon `entries` — les numéros ajoutés à une file d'Allo), 1 sans lot.
    `None` = un lot qui n'est pas une liste."""
    # `entries` = file Allo seulement (`add_queue_numbers`).
    for cle in ((lot,) if lot else ()) + ("items", "ids", "entries"):
        lot = arguments.get(cle)
        if lot is not None:
            return len(lot) if isinstance(lot, list) else None
    return 1


async def _outil_de_tableau(fastmcp, sub: Optional[str], outil: str,
                            arguments: dict) -> dict:
    from ..tools import meta
    tool = await meta.resoudre_outil(fastmcp, outil)
    if tool is None:
        # Un défaut de l'instance, pas du code : le pont le journalise (`bridge_error`).
        raise LookupError(f"`{outil}` is not served by this instance")
    return await _executer(tool, sub, outil, arguments)


def _refus_lire(arguments: dict) -> Optional[dict]:
    inconnus = sorted(set(arguments) - _ARGS_LIRE)
    if inconnus or "datastore" not in arguments:
        return {"ok": False, "code": "invalid_call",
                "message": "`data_rows` takes datastore, filter?, fields?, limit?, cursor?"
                           + (f" (unknown: {inconnus})" if inconnus else "")}
    limite = arguments.get("limit", 100)
    if not isinstance(limite, int) or isinstance(limite, bool) \
            or not 1 <= limite <= MAX_LIGNES_LUES:
        return {"ok": False, "code": "invalid_call",
                "message": f"`limit`: 1 to {MAX_LIGNES_LUES}"}
    return None


def _refus_ecrire(arguments: dict) -> Optional[dict]:
    inconnus = sorted(set(arguments) - _ARGS_ECRIRE)
    lignes, cle = arguments.get("rows"), arguments.get("key")
    if inconnus or not isinstance(lignes, list) or not lignes \
            or not all(isinstance(r, dict) for r in lignes) \
            or not isinstance(cle, str) or not cle:
        return {"ok": False, "code": "invalid_call",
                "message": "`data_write` takes rows (a non-empty list of objects) and key "
                           "(the column that identifies a row: a re-run must not duplicate)"
                           + (f" (unknown: {inconnus})" if inconnus else "")}
    return None


def _tableau_de_l_execution(arguments: dict, cible: Any, tableaux: frozenset,
                            outil: str) -> tuple[Optional[str], Optional[dict]]:
    """Le tableau où `outil` écrit : celui que le code nomme (`datastore`) s'il est
    celui d'`op=run` ou l'un des `tableaux` que le corps de la recette déclare
    (`tables`) ; à défaut, celui d'`op=run`. `(tableau, None)` ou `(None, refus)`.
    Le pont ne juge que la LISTE : les droits sur le tableau restent ceux de l'outil."""
    permis = set(tableaux) | ({str(cible)} if cible is not None else set())
    nomme = arguments.get("datastore")
    if nomme is None:
        if cible is None:
            return None, {"ok": False, "code": "no_target_table",
                          "message": f"`{outil}` writes into the table `op=run` names, "
                                     "or one the recipe declares in `tables`: pass "
                                     "`datastore` to the run, or name a declared table."}
        return str(cible), None
    if str(nomme) not in permis:
        return None, {"ok": False, "code": "write_outside_target",
                      "message": f"`{outil}` only writes into the table `op=run` names "
                                 f"and those the recipe declares in `tables` "
                                 f"({sorted(permis)})."}
    return str(nomme), None


CODE_TABLEAU_HORS_ORG = "table_outside_run_org"


def tableaux_hors_de_l_org(tableaux: list, org_id: Optional[int]) -> list:
    """Sync (base) : ceux des `tableaux` qui n'appartiennent ni à l'org `org_id` ni à une
    de ses équipes. Un tableau personnel, inconnu, ou un run sans org : hors."""
    from .. import ownership

    def dedans(ns: str) -> bool:
        if org_id is None:
            return False
        proprietaire = ownership.owner_of(ownership.TYPE_RESSOURCE_DATASTORE, ns)
        if proprietaire is None or proprietaire[0] not in ("org", "group"):
            return False
        org, connue = ownership.org_ou_vit(ownership.TYPE_RESSOURCE_DATASTORE, ns)
        return connue and org is not None and int(org) == int(org_id)
    return [t for t in tableaux if not dedans(str(t))]


def tableau_designe_par_une_recette(valeur: Any, cible: Any, org_id: Optional[int],
                                    lanceur: Optional[str] = None
                                    ) -> tuple[Optional[str], Optional[dict]]:
    """Sync (base) : `(numéro, None)` du tableau qu'un appel de recette désigne, ou
    `(None, refus)`. Le tableau du lanceur (`cible`) passe ; un autre suit la règle de
    `tables`. `lanceur` : qui lance une recette qui lui appartient ; ses tableaux
    personnels passent aussi. Un numéro inconnu est laissé à l'outil, qui le refuse."""
    from .. import access, ownership
    from ..datastore import jetons
    def lu(adresse: Any) -> Optional[int]:
        try:
            return _entier(jetons.resoudre(
                str(adresse), None, resoudre_slot=access.resolve_datastore_ref)[0])
        except Exception:  # noqa: SILENT — adresse illisible : `None`, refusé nommément plus bas
            return None
    numero = lu(valeur)
    if numero is None:
        return None, {"ok": False, "code": CODE_TABLEAU_HORS_ORG,
                      "message": "A recipe names a table by its number (or a bound "
                                 "`slot:`). Nothing was called."}
    proprietaire = ownership.owner_of(ownership.TYPE_RESSOURCE_DATASTORE, str(numero))
    if (cible is None or numero != lu(cible)) and proprietaire \
            and (lanceur is None or tuple(proprietaire) != ("user", lanceur)) \
            and tableaux_hors_de_l_org([numero], org_id):
        return None, {"ok": False, "code": CODE_TABLEAU_HORS_ORG,
                      "message": message_tableaux_hors_de_l_org([numero], org_id)}
    return str(numero), None


def message_tableaux_hors_de_l_org(tableaux: list, org_id: Optional[int]) -> str:
    noms = ", ".join(str(t) for t in tableaux)
    ici = f"organization {org_id}" if org_id is not None else "no organization"
    return (f"Table(s) {noms} in `tables` are not owned by the run's org ({ici}) or one of "
            "its teams. Move them there, publish a version without them, or name the "
            "table yourself as `datastore`. Nothing was written.")


# ── `data_create_datastore` : le seul outil de plateforme qui écrit ────────────

#: Ce qu'une recette peut lui passer : le tableau (ou le lot), son schéma, le
#: propriétaire, le projet. Ni jeton d'axe (`_org`, `_group`, `_project` : refusés avant,
#: `write_outside_run_org`), ni `_account` / `_instance`.
_ARGS_CREER = frozenset({"datastore", "datastores", "schema", "owner", "project_id"})


def _refus_creer(message: str) -> dict:
    return {"ok": False, "code": "invalid_call",
            "message": f"{message} Nothing was created."}


def _tableaux_a_creer(arguments: dict) -> tuple[Optional[int], Optional[dict]]:
    """`(tableaux à créer, None)`, ou `(None, refus)` : ce que l'appel compte dans
    `max_writes` — un par tableau du lot, un pour un tableau seul. La forme FINE de
    chaque élément (nom, doublons, schéma) reste jugée par l'outil, en entier, avant
    toute création."""
    inconnus = sorted(set(arguments) - _ARGS_CREER)
    if inconnus:
        return None, _refus_creer(
            f"`data_create_datastore` in a recipe takes datastore | datastores, schema?, "
            f"owner?, project_id? (unknown: {inconnus}).")
    seul, lot = arguments.get("datastore"), arguments.get("datastores")
    if (seul is None) == (lot is None):
        return None, _refus_creer("Give `datastore` (one table) OR `datastores` (a batch), "
                                  "not both and not neither.")
    if lot is None:
        if not isinstance(seul, str) or not seul.strip():
            return None, _refus_creer("`datastore` is the new table's name.")
        return 1, None
    if not isinstance(lot, list) or not 1 <= len(lot) <= MAX_LOT_DE_CREATION \
            or not all(isinstance(el, dict) for el in lot):
        return None, _refus_creer(
            f"`datastores` is a list of 1 to {MAX_LOT_DE_CREATION} objects "
            "{datastore, schema?}.")
    return len(lot), None


def _entier(valeur: Any) -> Optional[int]:
    """Un identifiant entier (`12` ou `"12"`), sinon None — jamais un booléen, jamais
    des chiffres hors ASCII (`"²"` passe `isdigit` et fait lever `int`)."""
    if isinstance(valeur, bool):
        return None
    if isinstance(valeur, int):
        return valeur
    if isinstance(valeur, str):
        v = valeur.strip()
        if v.isascii() and v.isdigit():
            return int(v)
    return None


def _identifiants_normalises(arguments: dict) -> dict:
    """`owner.id` et `project_id` en entiers quand ils en sont : ce que le pont juge et ce
    que l'outil reçoit sont la MÊME valeur. Un identifiant illisible reste tel quel, et
    `_refus_hors_org_du_run` le refuse."""
    out = dict(arguments)
    owner = out.get("owner")
    if isinstance(owner, dict) and _entier(owner.get("id")) is not None:
        out["owner"] = {**owner, "id": _entier(owner["id"])}
    if _entier(out.get("project_id")) is not None:
        out["project_id"] = _entier(out["project_id"])
    return out


def _refus_hors_org_du_run(arguments: dict, org_id: Optional[int]) -> Optional[dict]:
    """Sync (base) : le refus d'un propriétaire ou d'un projet hors de l'org du run, ou
    None. `owner` absent ou `{"type": "user"}` = qui exécute (le défaut de l'outil) ;
    `org` = l'org du run, rien d'autre ; `group` = une équipe de l'org du run ;
    `project_id` = un projet qui se range dans l'org du run (`orgs_du_projet` : d'org,
    d'une de ses équipes, ou personnel créé en elle). Un run sans org n'en nomme aucun.
    Les gardes de l'outil (membre de l'org ou de l'équipe, écriture sur le projet,
    portée) jouent ENSUITE, sous l'identité de qui exécute : celle-ci ne les remplace
    pas, elle les borne à l'org du run."""
    from ..db import projects as db_projects
    from .. import group_store
    ici = f"organization {org_id}" if org_id is not None else "no organization"
    owner = arguments.get("owner")
    if owner is not None:
        if not isinstance(owner, dict) or set(owner) - {"type", "id"}:
            return _refus_creer("`owner` is {\"type\": \"org\"|\"group\", \"id\": N}, or "
                                "absent for a table of your own.")
        sorte, ident = owner.get("type"), _entier(owner.get("id"))
        if sorte == "user":
            if owner.get("id") is not None:
                return _refus_creer("`owner: {\"type\": \"user\"}` is yourself: it takes "
                                    "no `id`.")
        elif sorte not in ("org", "group") or ident is None:
            return _refus_creer("`owner` is {\"type\": \"org\"|\"group\", \"id\": N}, or "
                                "absent for a table of your own.")
        else:
            org_du_proprietaire = (ident if sorte == "org"
                                   else group_store.org_ids_of_groups([ident]).get(ident))
            if org_id is None or org_du_proprietaire != int(org_id):
                qui = (f"organization {ident} is not it" if sorte == "org"
                       else f"team {ident} is not one of its teams")
                return {"ok": False, "code": "owner_outside_run_org",
                        "message": f"A recipe creates tables in its run's org ({ici}): "
                                   f"the {qui}. Nothing was created."}
    if "project_id" in arguments and arguments["project_id"] is not None:
        projet = _entier(arguments["project_id"])
        if projet is None:
            return _refus_creer("`project_id` is a project number.")
        if org_id is None or int(org_id) not in db_projects.orgs_du_projet(projet):
            return {"ok": False, "code": "project_outside_run_org",
                    "message": f"A recipe links tables to a project of its run's org "
                               f"({ici}): project {projet} is not one. Nothing was "
                               "created."}
    return None
