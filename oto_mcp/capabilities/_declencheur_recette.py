"""Un agent qui joue une RECETTE, sans modèle (27/11/2026).

Un déclencheur (`runner_triggers`) joue d'ordinaire une procédure avec un modèle. Il
peut aussi jouer une recette publiée de son org : même horloge (`kind=schedule`), même
porte (`kind=webhook`), même `run_now`, même file, mêmes livraisons — mais aucun
modèle, aucune clé de modèle, aucun abonnement. Le travail porte `payload.recipe` et la
famille `recette` (`runner_models.FAMILLE_RECETTE`) : seul un worker qui réserve avec
`provider="recette"` le voit (la clause de famille de `claim_next_job`), et il ne fait
qu'appeler `POST /api/me/recipes op=run` avec le jeton délégué du travail.

⚠️ **La version est ÉPINGLÉE** : le run tourne sous l'identité du propriétaire de
l'agent, et tout membre de l'org peut publier une nouvelle version d'une recette-code.
Suivre « la dernière publiée » ferait exécuter le code d'un autre avec les droits du
propriétaire. La version se pose à la création (celle en service) et ne change que par
une retouche explicite (`recipe.version`).

⚠️ **Base partagée avec l'ancien code** : la ligne garde `procedure = ''`, `tools = []`
et `model = NULL`. L'ancien tick et l'ancien webhook la lisent « sans modèle » et
sautent l'occurrence (`refused_no_model`) — jamais un run de modèle. La lecture sert
`procedure: null` (`NULLIF` dans `_COLS`).
"""
from __future__ import annotations

import json
import logging
import unicodedata
from typing import Any, Optional

from pydantic import BaseModel, Field

from .. import outils_du_travail, runner_models
from ..db import recipes as db_recipes
from ..recipes import code as code_recette
from ..recipes import contrat, outils_cites
from ._types import AuthzDenied

logger = logging.getLogger(__name__)

#: Le nom d'un compte affiché à côté de son adresse : sa longueur, « … » compris.
NOM_MAX = 80
#: Contrôle, format (dont le sens d'écriture), saut de ligne ou de paragraphe, demi-codet.
_HORS_LIGNE = frozenset({"Cc", "Cf", "Zl", "Zp", "Cs"})

#: Le genre de travail que joue un agent-recette.
FAMILLE = runner_models.FAMILLE_RECETTE

#: Les champs d'un agent à modèle, refusés sur un agent-recette (nommés dans le refus).
CHAMPS_D_AGENT = ("procedure", "model", "input", "tools", "max_steps", "max_tokens",
                  "max_run_seconds", "platform_tools", "effort", "temperature")

#: Le paramètre sous lequel un agent-recette WEBHOOK passe le corps reçu à sa recette
#: (`payload_mode` inline | fields). Un seul nom, jamais étalé dans les params : un
#: expéditeur ne peut pas réécrire un paramètre épinglé par le propriétaire.
PARAM_EVENEMENT = "event"


class RecipeSpec(BaseModel):
    """`recipe` d'`oto_trigger` : la recette publiée que l'agent joue."""
    slug: Optional[str] = Field(default=None, description=(
        "An org recipe slug (the trigger's org), published. Required at create; on "
        "update, omitted → the agent's current recipe."))
    version: Optional[int] = Field(default=None, description=(
        "The PINNED version. create: omitted → the version in service now. update: a "
        "number re-pins; omitted → unchanged. A newer published version never runs "
        "until re-pinned."))
    params: Optional[dict[str, Any]] = Field(default=None, description=(
        "The recipe's params (required ones must be given unless they have a default)."))
    datastore: Optional[int] = Field(default=None, description=(
        "The table number the run writes into, writable by the agent's owner. Required "
        "for a declarative recipe. update: `null` clears it (a code recipe only)."))


def spec(brut: Any) -> dict:
    """`recipe` tel que l'entrée le porte (un objet nu : les schémas d'outil MCP sont
    PLATS, sans `$defs` — `test_with_signature_flat`), validé par `RecipeSpec`. Seules
    les clés PASSÉES sont rendues : à `update`, une clé absente garde la valeur posée,
    une clé passée à `null` la vide (`datastore`, `params`)."""
    from pydantic import ValidationError
    try:
        return RecipeSpec.model_validate(brut).model_dump(exclude_unset=True)
    except ValidationError as e:
        raise AuthzDenied(400, "invalid_recipe_spec",
                          "`recipe` = {slug, version?, params?, datastore?} : "
                          + "; ".join(f"{'.'.join(str(x) for x in err['loc']) or 'recipe'}: {err['msg']}"
                                      for err in e.errors())) from None


def exiger_un_worker(org_id: int) -> None:
    """Refuse de promettre une exécution qu'aucun worker `recette` vivant n'assure —
    la garde `no_runner_armed` / `exige_servi` des agents, dite pour une recette."""
    from . import _modele
    etat = _modele.exige_un_runner(org_id)
    if FAMILLE not in (etat.get("families") or []):
        raise AuthzDenied(
            409, "recipe_worker_unavailable",
            "aucun worker n'exécute les agents-recettes pour cette org en ce moment : "
            "l'exécution resterait en attente, puis périmerait. Reprends le geste quand "
            "l'exploitant aura démarré le worker `recette` d'oto-runner.")


def est_recette(t: Optional[dict]) -> bool:
    return bool((t or {}).get("recipe"))


def champs_refuses(inp: Any) -> list[str]:
    """Les champs d'agent à modèle passés dans `inp` (valeur non nulle)."""
    return [c for c in CHAMPS_D_AGENT if getattr(inp, c, None) not in (None, [], "")]


def _fiche_et_version(org_id: int, slug: str, version: Optional[int]) -> tuple[dict, dict]:
    fiche = db_recipes.get_recipe("org", str(int(org_id)), slug)
    if fiche is None:
        raise AuthzDenied(404, "unknown_recipe",
                          f"No recipe `{slug}` in this org. An agent plays a recipe of "
                          "its own org (`oto_recipe op=list scope=org`).")
    if not fiche.get("published_version"):
        raise AuthzDenied(409, "recipe_not_published",
                          f"`{slug}` has no published version: only a published version "
                          "runs. Publish it first (`oto_recipe op=publish`).")
    numero = int(version or fiche["published_version"])
    v = db_recipes.get_version(fiche["id"], numero)
    if v is None or v.get("status") != "publiee":
        raise AuthzDenied(409, "recipe_version_unknown",
                          f"`{slug}` has no published version {numero}.")
    return fiche, v


def _params_valides(corps: dict, params: Optional[dict]) -> None:
    try:
        contrat.params_resolus(corps, params or {})
    except contrat.RecetteInvalide as e:
        manquants = [p.split("`")[1] for p in e.problemes
                     if p.startswith("missing required param")]
        raise AuthzDenied(400, "recipe_missing_params" if manquants else "invalid_params",
                          str(e), details={"problems": e.problemes,
                                           **({"missing": manquants} if manquants else {})}
                          ) from None


def _tableau_ecrivable(datastore: Any, sub: str, org_id: int) -> None:
    """Le tableau, écrivable par `sub` — le PROPRIÉTAIRE de l'agent, sous l'identité
    duquel le run écrira, quel que soit l'éditeur qui le pose — DANS L'ORG DE L'AGENT,
    par la même résolution que l'exécution (`recipes/ecriture._ouvrir_tableau`). Chaque
    refus nommé.

    ⚠️ L'org est ÉPINGLÉE (`set_call_org`) : `current_org(propriétaire)` lirait sinon le
    contexte de la requête, ou à défaut l'org d'ACCUEIL du propriétaire — une autre que
    celle de l'agent s'il en a plusieurs. Le run, lui, part avec `X-Oto-Org` = l'org de
    l'agent : la pose juge dans la même."""
    from .. import session_org
    from ..recipes import ecriture
    jeton = session_org.set_call_org(int(org_id))
    try:
        ecriture._ouvrir_tableau(str(int(datastore)), ecrire=True, sub=sub)
    except ecriture.TableauIndisponible as e:
        raise AuthzDenied(400 if e.code != "datastore_not_found" else 404,
                          e.code, str(e)) from None
    finally:
        session_org.reset_call_org(jeton)


def tourne_pour(org_id: int, version: dict, sub: str) -> bool:
    """`sub` lance-t-il cette version depuis une app ? Celle qu'un administrateur ACTUEL de
    l'org a publiée vaut pour tous ; celle d'un autre, pour lui seul. Le rôle est celui
    d'`org_members`, jamais l'escalade d'un opérateur de la plateforme."""
    from .. import org_store
    publieur = version.get("decided_by")
    return publieur is not None and (
        publieur == sub or org_store.get_org_role(int(org_id), publieur) == "org_admin")


def ecritures_dehors(corps: dict) -> list[str]:
    """Les écritures chez un tiers que cette version déclare (`writes`)."""
    return [w for w in (corps.get("writes") or []) if isinstance(w, str)]


def tableaux_declares(corps: dict) -> list[int]:
    """Les tableaux qu'une recette-code déclare écrire (`tables`), en plus de celui de son
    exécution. Une app ne sait juger que le tableau qu'elle nomme : elle les refuse."""
    return list(corps.get("tables") or [])


def cree_des_tableaux(corps: dict) -> bool:
    """La version déclare la création de tableaux, qui peut les lier à un projet : un
    travail d'app ne porte pas la marque qui ouvre ce lien, elle s'y refuse donc."""
    from ..recipes import ecritures as ec
    return ec.CREATION_DE_TABLEAUX in (corps.get("writes") or [])


def supprime_des_lignes(corps: dict) -> bool:
    """La version déclare la suppression de lignes (`data_delete_row`)."""
    from ..recipes import pont
    return pont.SUPPRIMER in (corps.get("writes") or [])


def _nom_affichable(nom: Optional[str]) -> str:
    """Le nom sur une ligne, borné : ni contrôle, ni sens d'écriture, ni saut de ligne."""
    propre = "".join(" " if unicodedata.category(c) in _HORS_LIGNE else c for c in nom or "")
    propre = " ".join(propre.split())
    return propre if len(propre) <= NOM_MAX else propre[:NOM_MAX - 1].rstrip() + "…"


def nom_du_compte(sub: Optional[str]) -> Optional[str]:
    """« adresse (nom) » : l'adresse d'abord, car un nom se choisit ; `None` : inconnu."""
    from .. import db
    compte = (db.get_user(sub) or {}) if sub else {}
    nom, email = _nom_affichable(compte.get("name")), compte.get("email")
    if not email:
        return f"{nom} (address unknown)" if nom else None
    return email if nom.casefold() in ("", email.casefold()) else f"{email} ({nom})"


def tableau_parent(corps: dict) -> Optional[str]:
    """Le numéro du tableau PARENT d'une recette déclarative à `for_each`, ou None. Le run
    y écrit aussi : l'état de chaque ligne traitée (`status_column`, créée si elle
    manque)."""
    fe = None if code_recette.est_code(corps) else corps.get("for_each")
    return str(int(fe["datastore"])) if isinstance(fe, dict) else None


def valider(org_id: int, spec: dict, actuel: Optional[dict] = None, *,
            sub: str, verifier_tableau: bool = True) -> dict:
    """La recette à stocker sur l'agent : `{slug, version, params, datastore}`, la
    version ÉPINGLÉE. `actuel` = la recette déjà posée (update) : une clé absente de
    `spec` est gardée (même slug), la version comprise ; `params`/`datastore` passés à
    `null` sont vidés. `sub` = le propriétaire de l'agent : c'est pour lui que le
    tableau doit être écrivable."""
    base = dict(actuel or {})
    slug = ((spec.get("slug") or "").strip() or base.get("slug") or "").strip()
    if not slug:
        raise AuthzDenied(400, "missing_fields", "`recipe.slug` is required.")
    meme = slug == base.get("slug")

    def _garde(cle: str):
        if cle in spec:
            return spec[cle]
        return base.get(cle) if meme else None

    version = spec.get("version") or (base.get("version") if meme else None)
    params = _garde("params")
    datastore = _garde("datastore")
    _, v = _fiche_et_version(org_id, slug, version)
    corps = v.get("body") or {}
    _params_valides(corps, params)
    if datastore is None and not code_recette.est_code(corps):
        raise AuthzDenied(400, "missing_fields",
                          "`recipe.datastore` is required: a declarative recipe writes "
                          "its rows into a table.")
    if datastore is not None and verifier_tableau:
        _tableau_ecrivable(datastore, sub, org_id)
    return {"slug": slug, "version": int(v["version"]),
            "params": params or None, "datastore": int(datastore) if datastore else None}


def exiger_le_parametre_evenement(org_id: int, recette: dict, mode: Optional[str]) -> None:
    """Un agent-recette webhook qui transmet le corps reçu (`payload_mode` inline |
    fields) le passe sous `params.event` : la recette épinglée doit pouvoir le
    recevoir. Refus nommés, à la pose et à chaque retouche :

    - `recipe_event_param_missing` : la recette déclare des params, mais pas `event`
      (`contrat.params_resolus` refuserait chaque livraison en `unknown param`) ;
    - `recipe_event_param_pinned` : `event` épinglé dans `recipe.params` — la
      livraison le remplacerait, l'épingle mentirait.

    Un `event` REQUIS est déjà refusé à la pose (`recipe_missing_params` : ni la pose
    ni `run_now` n'ont de corps). `ignore` (le défaut) ne transmet rien et n'exige rien."""
    if (mode or "ignore") == "ignore":
        return
    if PARAM_EVENEMENT in (recette.get("params") or {}):
        raise AuthzDenied(400, "recipe_event_param_pinned",
                          f"`recipe.params.{PARAM_EVENEMENT}` is filled by each delivery "
                          f"(payload_mode={mode}): do not pin it.")
    _, v = _fiche_et_version(org_id, recette.get("slug") or "", recette.get("version"))
    declares = (v.get("body") or {}).get("params") or {}
    if declares and PARAM_EVENEMENT not in declares:
        raise AuthzDenied(400, "recipe_event_param_missing",
                          f"payload_mode={mode} passes the received body as "
                          f"`params.{PARAM_EVENEMENT}`, and recipe `{recette.get('slug')}` "
                          f"v{v.get('version')} does not declare `{PARAM_EVENEMENT}`. "
                          "Declare it (not required) in a new version, then re-pin.")


#: Ce qui décide d'un run d'agent-recette, et la valeur que « rien » y prend : ce qu'il
#: joue, ce qu'il reçoit du corps d'un webhook, et quelles livraisons le font partir.
_DECIDE_DU_RUN = {"recipe": None, "payload_mode": "ignore", "payload_fields": None,
                  "hook_filter": None}


def change_le_run(actuel: dict, champs: dict) -> bool:
    """`champs` (colonnes prêtes à écrire) changent-elles VRAIMENT ce qui décide d'un run ?
    La valeur déjà posée, repassée, ne change rien. Comparé en JSON : `1` et `true`,
    égaux en Python, ne le sont pas pour un filtre ou un paramètre."""
    def ecrit(valeur: Any, rien: Any) -> str:
        return json.dumps(valeur or rien, sort_keys=True)
    return any(c in champs and ecrit(champs[c], rien) != ecrit(actuel.get(c), rien)
               for c, rien in _DECIDE_DU_RUN.items())


def motif_de_refus(t: dict) -> Optional[tuple[str, str]]:
    """Revérifié À L'ENFILAGE (tick, webhook, run_now) : la recette existe, la version
    épinglée est publiée, les params tiennent. `(code, message)` ou None. Le tableau se
    juge à l'exécution (l'identité de la requête n'existe pas dans le tick).

    ⚠️ **Ne lève jamais.** Le tick a déjà consommé l'échéance quand il juge : une
    exception sortirait de `_tick` et sauterait le reste du tour (un 500 côté webhook).
    Toute autre erreur que le refus nommé devient le refus `recipe_check_failed`, le
    détail au journal."""
    r = t.get("recipe") or {}
    try:
        _, v = _fiche_et_version(int(t["org_id"]), r.get("slug") or "", r.get("version"))
        _params_valides(v.get("body") or {}, r.get("params"))
    except AuthzDenied as e:
        return e.code, e.message
    except Exception:  # noqa: BLE001 — un refus nommé, jamais une exception au tick
        logger.exception("agent-recette %s (org %s) : vérification de la recette `%s` "
                         "impossible", t.get("id"), t.get("org_id"), r.get("slug"))
        return ("recipe_check_failed",
                "the pinned recipe could not be checked (server error); the occurrence "
                "was skipped.")
    return None


def _corps_epingle(org_id: int, r: dict) -> Optional[dict]:
    fiche = db_recipes.get_recipe("org", str(int(org_id)), r.get("slug") or "")
    v = db_recipes.get_version(fiche["id"], int(r["version"])) if fiche else None
    corps = (v or {}).get("body")
    return corps if isinstance(corps, dict) else None


def _outils_du_corps(corps: Optional[dict]) -> list[str]:
    return list(dict.fromkeys(["oto_recipe", *outils_cites.outils_cites(corps)]))


def outils(org_id: int, r: dict) -> list[str]:
    """La liste d'outils du travail : `oto_recipe` et ce que cite la version épinglée —
    la garde du serveur (`outils_du_travail`) n'en laisse passer aucun autre."""
    return _outils_du_corps(_corps_epingle(org_id, r))


def lie_a_la_creation(corps: Optional[dict]) -> bool:
    """La version épinglée DÉCLARE `data_create_datastore` dans `writes` et le CITE
    (`oto.call` littéral, donc dans la liste) : son travail porte la marque
    `outils_du_travail.LIEN_A_LA_CREATION` (décision du 18/12/2026). Elle ouvre le SEUL
    lien que `data_create_datastore(project_id=…)` fait par `oto_project op=link` —
    jamais `oto_project` lui-même : ni le pont (qui le refuse `tool_not_allowed`), ni un
    autre chemin du travail ne le gagnent. Un agent à MODÈLE n'a pas la marque : il liste
    `oto_project` lui-même."""
    from ..recipes import ecritures as ec
    if not isinstance(corps, dict):
        return False
    return ec.CREATION_DE_TABLEAUX in (corps.get("writes") or []) \
        and ec.CREATION_DE_TABLEAUX in outils_cites.outils_cites(corps)


def charge(t: dict, origine: str, *, project_id: Optional[int],
           evenement: Any = None) -> dict:
    """La charge du travail `start` d'un agent-recette — UNE définition pour l'horloge,
    le webhook et `run_now`. Aucune instruction, aucun modèle. `project_id` : celui que
    l'appelant a résolu par `_projet_de_l_agent.de_l_agent`, la voie des trois.
    `evenement` : ce que le webhook transmet du corps reçu (`runner_hook.
    evenement_de_recette`), posé sous `params.event` — une DONNÉE d'un tiers, que le
    jeton délégué rejoue telle quelle (`recipes._exiger_la_recette_du_travail`)."""
    r = t["recipe"]
    params = dict(r.get("params") or {})
    if evenement is not None:
        params[PARAM_EVENEMENT] = evenement
    corps = _corps_epingle(int(t["org_id"]), r)
    marque = ({outils_du_travail.LIEN_A_LA_CREATION: True}
              if lie_a_la_creation(corps) else {})
    return {
        **marque,
        "recipe": {"slug": r["slug"], "version": int(r["version"]), "scope": "org",
                   "params": params,
                   **({"datastore": int(r["datastore"])} if r.get("datastore") else {})},
        "model_family": FAMILLE,
        "tools": _outils_du_corps(corps),
        "label": t.get("label") or f"{origine} — recette {r['slug']}",
        "trigger_id": t["id"],
        "project_id": project_id,
    }


def lecture(org_id: int, ts: list[dict]) -> list[dict]:
    """Les agents servis, augmentés pour un agent-recette de `recipe_title` et
    `recipe_latest_version` (la version publiée aujourd'hui : « v3 épinglée, v4
    disponible »). Une lecture par recette distincte."""
    memo: dict[str, Optional[dict]] = {}
    out = []
    for t in ts:
        r = t.get("recipe")
        if not r:
            out.append(t)
            continue
        slug = r.get("slug") or ""
        if slug not in memo:
            memo[slug] = db_recipes.get_recipe("org", str(int(org_id)), slug)
        f = memo[slug]
        out.append({**t, "recipe_title": (f or {}).get("title"),
                    "recipe_latest_version": (f or {}).get("published_version")})
    return out
