"""Contextes d'exécution — jetons d'appel (ADR 0038) + consultation REST (ADR 0023).

⚠️ **Les BRACELETS de session org/groupe sont INERTES depuis ADR 0038 B3** : plus
écrits par `oto_use_org`/`oto_use_group` (devenus hints sans état), plus lus par
`access.current_org`/`current_group`. Raisons : claude.ai renouvelle le
`Mcp-Session-Id` à CHAQUE appel (bracelet jamais relu, #72) et un session_id
recyclé cross-compte faisait hériter le scope (#108). Le scope est porté par
l'appel (`_org=`/`_project=`/`_group=`, contextvars `_CALL_*` ci-dessous) ou retombe
sur la maison. Les stores `_OVERRIDES`/`_GROUP_OVERRIDES`/`_PROJECT_OVERRIDES`
(B3b) et leurs fonctions sont **conservés transitoirement** (WIP en vol les
importe) — à supprimer au prochain nettoyage.

Sentinelle : `0` = profil **perso/global** (cohérent ADR 0015 `org_id=0`).
"""
from __future__ import annotations

import contextvars
from typing import Optional

# session_id -> org_id (0 = perso/global). Insertion-ordered → éviction du plus ancien.
_OVERRIDES: dict[str, int] = {}
_CAP = 100_000

# ── Org de consultation (view-as, face REST) ────────────────────────────────
# Notion DISTINCTE de l'override de session (MCP) : sur le dashboard on consulte
# une org sans rien persister ni muter l'identité d'action (ADR 0023). Porté par
# un contextvar PER-REQUÊTE (isolé par tâche Starlette), posé par l'adaptateur
# REST APRÈS validation d'appartenance, lu par le seam `access.current_org`.
# 0 = consulter le profil perso ; None = pas de consultation (→ repli maison).
_VIEW_ORG: contextvars.ContextVar[Optional[int]] = contextvars.ContextVar(
    "oto_view_org", default=None)


def set_view_org(org_id: Optional[int]) -> contextvars.Token:
    """Pose l'org de consultation pour la requête courante (renvoie le token à reset)."""
    return _VIEW_ORG.set(org_id)


def reset_view_org(token: contextvars.Token) -> None:
    _VIEW_ORG.reset(token)


def current_view_org() -> Optional[int]:
    """Org de consultation de la requête courante (None = aucune)."""
    return _VIEW_ORG.get()


# ── Org de l'APPEL (jeton explicite per-requête — modèle sans état de session) ─
# Override porté par un PARAMÈTRE d'appel (`_org=`), PAS par un état de session :
# celui-ci ne survit pas chez claude.ai (un Mcp-Session-Id neuf est frappé à CHAQUE
# tool call → un override keyé session_id n'est jamais relu par l'appel suivant).
# Contextvar PER-REQUÊTE (isolé par tâche Starlette) posé par l'adaptateur capacité
# APRÈS validation d'appartenance (is_org_member), lu EN PRIORITÉ par
# `access.current_org`. Robuste au stateless : vit le temps de l'appel, rien à
# persister ni à évincer. C'est la première pierre du modèle « contexte par
# identifiants d'appel » (remplace à terme l'override de session ci-dessous).
_CALL_ORG: contextvars.ContextVar[Optional[int]] = contextvars.ContextVar(
    "oto_call_org", default=None)


def _hors_verrou(org_id: object, route: str) -> None:
    """Toute org qu'un jeton d'appel pose (`_org`, `_project`, `_group`, `_instance`,
    l'org d'un run) passe ici : hors de l'org du travail d'un jeton de délégation, la
    pose est REFUSÉE, nommément (`verrou_org.py`) — jamais résolue ailleurs à sa place."""
    from . import verrou_org
    v = verrou_org.courant()
    if v is not None and verrou_org.hors(v.sub, org_id, route=route):
        from mcp.types import ErrorData, INVALID_PARAMS
        from .mcp_errors import McpError
        raise McpError(ErrorData(code=INVALID_PARAMS,
                                 message=str(verrou_org.HorsVerrou(org_id, v)),
                                 data={"code": verrou_org.CODE, "retryable": False}))


def set_call_org(org_id: int) -> contextvars.Token:
    """Épingle l'org de l'appel courant (renvoie le token à reset en fin d'appel)."""
    _hors_verrou(org_id, "call_org")
    return _CALL_ORG.set(org_id)


def reset_call_org(token: contextvars.Token) -> None:
    _CALL_ORG.reset(token)


def current_call_org() -> Optional[int]:
    """Org épinglée par le paramètre `_org=` de l'appel courant, ou None. Déjà gardée
    (is_org_member) à la pose par l'adaptateur → `current_org` la rend telle quelle."""
    return _CALL_ORG.get()


# ── Autres axes-contexte d'appel (même modèle que _CALL_ORG, posés par le même
# middleware) — project/group/run_id/account. Généralisation du contexte par
# identifiants d'appel (remplace à terme les overrides de session par axe). Chacun
# est gardé/dérivé à la pose par le middleware ; None = axe non fourni pour l'appel.
_CALL_PROJECT: contextvars.ContextVar[Optional[int]] = contextvars.ContextVar(
    "oto_call_project", default=None)
_CALL_GROUP: contextvars.ContextVar[Optional[int]] = contextvars.ContextVar(
    "oto_call_group", default=None)
_CALL_RUN: contextvars.ContextVar[Optional[str]] = contextvars.ContextVar(
    "oto_call_run", default=None)
_CALL_ACCOUNT: contextvars.ContextVar[Optional[str]] = contextvars.ContextVar(
    "oto_call_account", default=None)


def set_call_project(project_id: int) -> contextvars.Token:
    return _CALL_PROJECT.set(project_id)


def reset_call_project(token: contextvars.Token) -> None:
    _CALL_PROJECT.reset(token)


def current_call_project() -> Optional[int]:
    """Projet épinglé par `_project=` de l'appel courant (déjà gardé can_access), ou None."""
    return _CALL_PROJECT.get()


def set_call_group(group_id: int) -> contextvars.Token:
    return _CALL_GROUP.set(group_id)


def reset_call_group(token: contextvars.Token) -> None:
    _CALL_GROUP.reset(token)


def current_call_group() -> Optional[int]:
    """Groupe épinglé par `_group=` de l'appel courant (déjà gardé can_read_group), ou None."""
    return _CALL_GROUP.get()


# Clés d'un projet PARTAGÉ (#480) : le verdict `access.heritage.ClesDuProjet` calculé à
# la pose de `_project=` quand l'appelant n'atteint pas de lui-même toutes les clés du
# propriétaire (hors de son org, ou hors de son équipe). Lu par le walker de cascade —
# zéro requête sur le chemin chaud. None = rien à dire (hors projet, ou membre de tout).
_CALL_CLES: contextvars.ContextVar[Optional[object]] = contextvars.ContextVar(
    "oto_call_cles", default=None)


def set_call_cles(verdict: object) -> contextvars.Token:
    return _CALL_CLES.set(verdict)


def reset_call_cles(token: contextvars.Token) -> None:
    _CALL_CLES.reset(token)


def current_call_cles() -> Optional[object]:
    """Verdict des clés du projet de l'appel (`access.heritage`), ou None."""
    return _CALL_CLES.get()


def set_call_run(run_id: str) -> contextvars.Token:
    return _CALL_RUN.set(run_id)


def reset_call_run(token: contextvars.Token) -> None:
    _CALL_RUN.reset(token)


def current_call_run() -> Optional[str]:
    """run_id EXPLICITE de l'appel courant (axe `_run_id=`, `X-Oto-Run`, verbes `run_*`),
    ou None. Ne rend JAMAIS le run de la session : voir `current_session_run`."""
    return _CALL_RUN.get()


# ── Le run de la SESSION (#830) ───────────────────────────────────────────────
# Deux runs distincts, deux ContextVars, deux familles de lecteurs :
#
# - `_CALL_RUN` (ci-dessus) : le run que l'appel NOMME (`_run_id=`). Seul lu par ce qui
#   DÉCIDE sur le run : `run_org.pin_for_call` (#639 — l'appel se résout dans l'org du
#   run, et il est REFUSÉ si l'appelant n'en est plus membre) et les gardes anti-agent
#   d'`oto_fleet` (`runner_fleets._run_courant` : `not_from_a_run`,
#   `not_your_own_fleet`). Les étendre au run de session ferait changer d'org, ou
#   refuser, des appels qui n'ont rien nommé.
# - `_SESSION_RUN` : le sommet de la pile de runs de la session (`guide_run`), posé par
#   `CallContextMiddleware` quand l'appel ne nomme aucun run. Lu, via
#   `current_call_or_session_run`, par ce qui RATTACHE au run sans rien décider : le
#   datastore (réservation, verrou de ligne, indice de refus), le journal des gestes
#   (`geste.estampille`), les jobs `jev`. Un agent qui encadre son travail par
#   `run_start` y est reconnu sans repasser le jeton à chaque appel.
#
# Le repli du middleware sur la pile était mort depuis le 28/08/2026 (lu sur le
# `MiddlewareContext`, qui n'a pas `get_state`) : rallumé ici, pour la seconde famille
# seulement.
_SESSION_RUN: contextvars.ContextVar[Optional[str]] = contextvars.ContextVar(
    "oto_session_run", default=None)


def set_session_run(run_id: str) -> contextvars.Token:
    return _SESSION_RUN.set(run_id)


def reset_session_run(token: contextvars.Token) -> None:
    _SESSION_RUN.reset(token)


def current_session_run() -> Optional[str]:
    """Le run actif de la session (sommet de pile, posé par le middleware), ou None."""
    return _SESSION_RUN.get()


def current_call_or_session_run() -> Optional[str]:
    """Le run de l'appel : l'explicite d'abord, sinon celui de la session. Pour les
    lecteurs qui RATTACHENT (datastore, gestes, jobs) — jamais pour ceux qui décident
    d'une org ou d'un refus (`current_call_run`, #639/#830)."""
    return current_call_run() or current_session_run()


# ── FACE par laquelle l'appel est entré (oto#83) ──────────────────────────────
# Le backend a deux portes sur le MÊME service : les tools MCP, écrits POUR un
# modèle (schémas et descriptions rédigés pour lui, `mcp=None # la face agent`
# partout dans le registre datastore), et les routes REST `/api/*`, que servent le
# dashboard, les fronts tiers et les scripts du client.
#
# C'est la SEULE information sur la nature de l'appelant que le serveur détient
# lui-même : un identifiant de run est DÉCLARÉ par l'appelant (le runner le pose en
# `setdefault`, le modèle peut l'écraser, et le chemin Conversations ne peut pas
# l'injecter du tout), un `client_id` est celui du client OAuth, un user-agent
# s'écrit. La porte empruntée, non.
#
# Posée par `CallContextMiddleware` (donc sur les DEUX faces MCP, authentifiée comme
# anonyme : elles servent le même registre, dont `_build_mcp` pose les middlewares), remise à sa valeur
# d'avant dans le `finally`. Jamais posée sur le chemin REST — une requête REST tourne
# dans sa propre tâche, dont le contexte n'a jamais vu cette variable.
FACE_MCP = "mcp"

_CALL_FACE: contextvars.ContextVar[Optional[str]] = contextvars.ContextVar(
    "oto_call_face", default=None)


def set_call_face(face: str) -> contextvars.Token:
    return _CALL_FACE.set(face)


def reset_call_face(token: contextvars.Token) -> None:
    _CALL_FACE.reset(token)


def current_call_face() -> Optional[str]:
    """`"mcp"` si l'appel courant est entré par un tool MCP, sinon `None`.

    `None` couvre la face REST, le boot, les tâches de fond et les tests — tout ce
    qui n'est pas un appel d'outil. Le défaut est donc « pas un agent », ce qui est
    le bon côté de l'erreur : un masquage qui s'applique par accident retirerait une
    colonne à l'écran de son propriétaire."""
    return _CALL_FACE.get()


# ── Org du RUN de l'appel (#639, 30/08/2026) ──────────────────────────────────
# Sans `_org=`, un appel fait DANS un run se résout dans l'org du run (`runs.org_id`),
# pas dans l'org maison du sub. Posée par `run_org.pin_for_call` (middleware) UNE fois
# par appel, APRÈS les axes — donc jamais quand `_org=`/`_project=` a déjà posé l'org —
# et après garde d'appartenance ; lue par `access.current_org` entre le jeton et la
# consultation/maison. None = l'appel ne porte pas de run connu en org.
_CALL_RUN_ORG: contextvars.ContextVar[Optional[int]] = contextvars.ContextVar(
    "oto_call_run_org", default=None)


def set_call_run_org(org_id: int) -> contextvars.Token:
    _hors_verrou(org_id, "run_org")
    return _CALL_RUN_ORG.set(org_id)


def reset_call_run_org(token: contextvars.Token) -> None:
    _CALL_RUN_ORG.reset(token)


def current_call_run_org() -> Optional[int]:
    """Org du run de l'appel courant, déjà gardée (appartenance) à la pose, ou None."""
    return _CALL_RUN_ORG.get()


_CALL_INSTANCE: contextvars.ContextVar[Optional[object]] = contextvars.ContextVar(
    "oto_call_instance", default=None)


def set_call_instance(ref: object) -> contextvars.Token:
    """Épingle l'instance de connecteur de l'appel courant (un `InstanceRef` parsé,
    ADR 0038 B6 — déjà gardé par niveau à la pose par l'axe `_instance=`)."""
    return _CALL_INSTANCE.set(ref)


def reset_call_instance(token: contextvars.Token) -> None:
    _CALL_INSTANCE.reset(token)


def current_call_instance() -> Optional[object]:
    """`InstanceRef` épinglé par `_instance=` de l'appel courant, ou None. Lu par
    `access._resolve_credential_impl` : résolution EN DUR de cette ligne du coffre,
    jamais de fallback (§C ADR 0038)."""
    return _CALL_INSTANCE.get()


def set_call_account(account: str) -> contextvars.Token:
    return _CALL_ACCOUNT.set(account)


def reset_call_account(token: contextvars.Token) -> None:
    _CALL_ACCOUNT.reset(token)


def current_call_account() -> Optional[str]:
    """Compte (identité connecteur) épinglé par `_account=` de l'appel courant, ou None."""
    return _CALL_ACCOUNT.get()


# ── Comptes des ÉTAPES d'une cascade (`waterfall_*`) ─────────────────────────
# Une cascade appelle PLUSIEURS connecteurs : un `_account` unique y serait lu par
# chacun d'eux (`resolve_credential` lit `_CALL_ACCOUNT`), donc jamais posé là. Ces
# deux-là ne sont lus que par la cascade (`waterfall/comptes.py`), qui passe à chaque
# étape le compte de SON connecteur, en argument de l'appel de l'étape.
_CALL_STEP_ACCOUNTS: contextvars.ContextVar[Optional[dict]] = contextvars.ContextVar(
    "oto_call_step_accounts", default=None)
_CALL_CASCADE_ACCOUNT: contextvars.ContextVar[Optional[str]] = contextvars.ContextVar(
    "oto_call_cascade_account", default=None)


def set_call_step_accounts(accounts: dict) -> contextvars.Token:
    return _CALL_STEP_ACCOUNTS.set(dict(accounts))


def reset_call_step_accounts(token: contextvars.Token) -> None:
    _CALL_STEP_ACCOUNTS.reset(token)


def current_call_step_accounts() -> Optional[dict]:
    """`{connecteur: compte}` posé par `_accounts=` sur une cascade, ou None."""
    return _CALL_STEP_ACCOUNTS.get()


def set_call_cascade_account(account: str) -> contextvars.Token:
    return _CALL_CASCADE_ACCOUNT.set(account)


def reset_call_cascade_account(token: contextvars.Token) -> None:
    _CALL_CASCADE_ACCOUNT.reset(token)


def current_call_cascade_account() -> Optional[str]:
    """Le `_account=` passé à une cascade (jamais posé en `_CALL_ACCOUNT`), ou None."""
    return _CALL_CASCADE_ACCOUNT.get()


# ── Relevé de résolution de l'appel (« ce que le SERVEUR a résolu ») ─────────
# Sens inverse des axes ci-dessus : ceux-là portent ce que l'APPELANT a fourni,
# celui-ci ce que le serveur a résolu PENDANT l'appel — aujourd'hui le `ns_id` d'un
# tableau du datastore, pour que le journal cite l'ENTITÉ et non la chaîne tapée.
# `data_write("leads-clients", …)` et `data_write("160", …)` désignent le même tableau ;
# sans l'id résolu, la lecture du journal doit corréler par NOM — or un nom n'est
# unique que par propriétaire (donc à borner par tenant), il change au renommage, et
# un `slot:<name>` n'est pas rétro-résolvable. L'id supprime les trois d'un coup.
#
# HOLDER MUTABLE (dict posé vide au point d'entrée), et non une valeur rebindée :
# la plupart des handlers de tools sont des `def` sync dispatchés en threadpool, où
# `copy_context()` copie les BINDINGS — un `.set()` fait dans le thread ne remonte
# jamais au contexte appelant, alors que la mutation du dict posé en amont, si (c'est
# le même objet). Vérifié empiriquement avant d'être écrit ici.
_CALL_TRACE: contextvars.ContextVar[Optional[dict]] = contextvars.ContextVar(
    "oto_call_trace", default=None)


def set_call_trace(holder: dict) -> contextvars.Token:
    """Pose le relevé de l'appel courant (dict vide, rempli par les seams de résolution)."""
    return _CALL_TRACE.set(holder)


def reset_call_trace(token: contextvars.Token) -> None:
    _CALL_TRACE.reset(token)


def current_call_trace() -> Optional[dict]:
    """Relevé de l'appel courant, ou None hors appel MCP (REST, stdio, tests)."""
    return _CALL_TRACE.get()


def note_call_trace(**values) -> None:
    """Consigne au relevé de l'appel courant — écrit DEDANS, ne le remplace jamais
    (le holder est l'objet que le contexte parent relira).

    No-op hors appel MCP : un seam de résolution ne doit jamais dépendre de la
    présence du journal. Les valeurs `None` sont ignorées. La ref de la clé qui sert
    l'appel (`instance`, posée par le résolveur unique) va aussi au relevé d'une lecture
    sensible (`noter_compte_resolu`), face REST comprise."""
    noter_compte_resolu(values.get("instance"))
    holder = _CALL_TRACE.get()
    if holder is None:
        return
    holder.update({k: v for k, v in values.items() if v is not None})


# ── Les comptes résolus pendant l'appel d'une LECTURE SENSIBLE ───────────────
# Le journal des lectures sensibles (`lectures_sensibles/garde.py`) nomme la clé du
# coffre qui a servi chaque lecture : une org qui tient deux comptes du même connecteur
# doit pouvoir dire de quel compte vient une référence de patient. Le résolveur unique
# (`access.resolve._note_resolved_instance`) note la ref de la ligne du coffre
# (`note_call_trace(instance=…)`), qui la verse ici ; la garde pose le holder autour de
# l'appel marqué (`garde.en_cours`), sur les trois chemins — la face REST comprise, où
# le relevé MCP ci-dessus n'est pas posé. Même holder MUTABLE que le relevé, pour la
# même raison (threadpool). No-op hors d'un appel marqué.
_COMPTES_RESOLUS: contextvars.ContextVar[Optional[list]] = contextvars.ContextVar(
    "oto_comptes_resolus", default=None)


def set_comptes_resolus(holder: list) -> contextvars.Token:
    return _COMPTES_RESOLUS.set(holder)


def reset_comptes_resolus(token: contextvars.Token) -> None:
    _COMPTES_RESOLUS.reset(token)


def noter_compte_resolu(ref: Optional[str]) -> None:
    """Ajoute la ref d'une clé du coffre résolue pendant l'appel marqué — une fois."""
    holder = _COMPTES_RESOLUS.get()
    if holder is not None and ref and ref not in holder:
        holder.append(ref)


# ── Avis de l'appel (ce que la RÉPONSE doit dire en tête) ────────────────────
# Un seam de résolution qui constate un usage à corriger (un tableau adressé par son
# nom) le dit à l'agent dans la réponse même, quelle que soit sa forme : l'avis est
# posé en tête du canal texte par `middleware.rappel_contexte`, au-dessus de tout ce
# qui réécrit ce canal. Même holder MUTABLE que le relevé ci-dessus, pour la même
# raison (threadpool). No-op hors appel MCP : la face REST dit la même chose par ses
# en-têtes (`capabilities/_rest_adapter`).
_CALL_AVIS: contextvars.ContextVar[Optional[list]] = contextvars.ContextVar(
    "oto_call_avis", default=None)


def set_call_avis(holder: list) -> contextvars.Token:
    return _CALL_AVIS.set(holder)


def reset_call_avis(token: contextvars.Token) -> None:
    _CALL_AVIS.reset(token)


def noter_avis(texte: str) -> None:
    """Ajoute un avis à la réponse de l'appel courant — une fois par texte."""
    holder = _CALL_AVIS.get()
    if holder is not None and texte and texte not in holder:
        holder.append(texte)


# ── La FORME sous laquelle l'appel a désigné un tableau (`ref_kind`) ──────────
# Le journal cite le tableau RÉSOLU (`ns_id`, nom canonique) : `957`, `slot:vivier` et
# `mes_leads` y laissaient la même trace. Un nom est REFUSÉ depuis le retrait
# (`datastore_by_name`) : la forme `name` compte ces refus. La forme est notée au point
# où l'adresse reçue est jugée — `access.resolve_datastore_ref` pour `slot:`, les
# résolutions par numéro (store `_resolve`, lien de projet, automatisation, portée d'un
# jeton) pour `number`, le refus d'un nom (`datastore.errors.refus_tableau_par_nom`, par
# où passent toutes les faces qui le refusent) pour `name` — et rejoint le journal :
#   - face MCP : le relevé de l'appel (`_CALL_TRACE`), versé dans `args` par
#     `calllog.apply_call_trace` (`server._TRACED_ARGS`) ;
#   - face REST : le holder posé par le journal des routes (`api.routes.RestCallLogger`),
#     versé dans les `args` de la ligne de route. Un holder À PART, et non le relevé
#     MCP : ce relevé, posé en REST, ferait lire `key_mode`/`quantity` aux gardes de
#     crédit et de budget qui le prennent pour un appel MCP.
# Jamais le nom lui-même : seulement sa forme. Plusieurs tableaux désignés dans un même
# appel : la forme la plus dépréciée l'emporte (`name` > `slot` > `number`).
REF_NUMBER = "number"
REF_SLOT = "slot"
REF_NAME = "name"
_RANG_REF = {REF_NUMBER: 0, REF_SLOT: 1, REF_NAME: 2}

_REF_REST: contextvars.ContextVar[Optional[dict]] = contextvars.ContextVar(
    "oto_ref_rest", default=None)


def set_ref_rest(holder: dict) -> contextvars.Token:
    """Pose le holder de la requête REST (dict vide, relu par le journal des routes)."""
    return _REF_REST.set(holder)


def reset_ref_rest(token: contextvars.Token) -> None:
    _REF_REST.reset(token)


def noter_forme_tableau(forme: str) -> None:
    """Note la forme d'une désignation de tableau dans les holders posés. No-op hors
    appel MCP et hors requête REST. Une forme inconnue est une faute de l'appelant."""
    rang = _RANG_REF[forme]
    for holder in (_CALL_TRACE.get(), _REF_REST.get()):
        if holder is not None and rang > _RANG_REF.get(holder.get("ref_kind"), -1):
            holder["ref_kind"] = forme


# ── L'ancien nom sous lequel l'appel est arrivé (`deprecations.TOOLS`) ─────────
# Le bord du protocole (`middleware.alias`) et `oto_call` rétablissent le nom
# d'aujourd'hui avant que le reste ne le lise ; ce qui a été DEMANDÉ ne reste lisible
# qu'ici, pour deux lecteurs seulement : le journal, qui compte l'usage de l'alias
# (`calllog.apply_call_trace`), et l'avis en tête de la réponse. Rien d'autre ne doit
# s'en servir : un gate qui le lirait rétablirait deux noms pour un outil.
_NOM_DEPRECIE: contextvars.ContextVar[Optional[str]] = contextvars.ContextVar(
    "oto_nom_deprecie", default=None)


def set_nom_deprecie(nom: str) -> contextvars.Token:
    return _NOM_DEPRECIE.set(nom)


def reset_nom_deprecie(token: contextvars.Token) -> None:
    _NOM_DEPRECIE.reset(token)


def nom_deprecie_de_l_appel() -> Optional[str]:
    """L'ancien nom sous lequel l'appel courant est arrivé, ou None."""
    return _NOM_DEPRECIE.get()


# ── La valeur dépréciée que l'appel a envoyée (`deprecations.VALEURS`) ─────────
# Même compteur que l'ancien nom ci-dessus, pour une VALEUR réécrite par
# `deprecations.valeur_canonique` (une valeur d'hier de `resource_type`). La
# réécriture a lieu DANS la validation de l'entrée, souvent en threadpool : un `.set()`
# n'y remonterait pas. Elle s'écrit donc dans les holders MUTABLES déjà posés autour
# de l'appel — le relevé MCP (`_CALL_TRACE`, versé par `calllog.apply_call_trace`) et
# celui de la requête REST (`_REF_REST`, versé par `api.routes.RestCallLogger`) —, sous
# la clé `deprecated_value` de `args`. No-op hors appel.
CLE_VALEUR_DEPRECIEE = "deprecated_value"


def noter_valeur_depreciee(champ_valeur: str) -> None:
    """Note `"<champ>=<valeur reçue>"` pour le journal de l'appel ou de la requête."""
    for holder in (_CALL_TRACE.get(), _REF_REST.get()):
        if holder is not None and champ_valeur:
            holder[CLE_VALEUR_DEPRECIEE] = champ_valeur


# ── View-as USER (« voir en tant que », face REST, LECTURE SEULE) ────────────
# Extension de la consultation à l'axe USER : un opérateur plateforme « voit en
# tant que » un autre user dans le dashboard. Contextvar per-requête posé par
# ViewAsMiddleware APRÈS validation (opérateur + cible existe + méthode GET), lu
# par `_authenticate` qui renvoie alors le **sub cible** → tout `/api/me/*` rend
# la vue de la cible. REST-ONLY et lecture seule : le MCP ne lit JAMAIS ce
# contextvar (zéro impersonation dans Claude), les mutations sont rejetées en amont.
_VIEW_USER: contextvars.ContextVar[Optional[str]] = contextvars.ContextVar(
    "oto_view_user", default=None)


def set_view_user(sub: Optional[str]) -> contextvars.Token:
    """Pose le user de consultation pour la requête courante (renvoie le token à reset)."""
    return _VIEW_USER.set(sub)


def reset_view_user(token: contextvars.Token) -> None:
    _VIEW_USER.reset(token)


def current_view_user() -> Optional[str]:
    """Sub consulté pour la requête courante (None = aucun → sub réel)."""
    return _VIEW_USER.get()


# L'OPÉRATEUR d'une écriture en « voir en tant que » ACCEPTÉE (super_admin +
# `X-Oto-View-As-Write: 1`, validé par ViewAsMiddleware). Posé seulement dans ce cas :
# une écriture faite sous l'identité de la cible doit pouvoir nommer qui l'a saisie
# (ex. `meta.set_by_operator` d'une clé perso). None partout ailleurs.
_VIEW_AS_OPERATOR: contextvars.ContextVar[Optional[str]] = contextvars.ContextVar(
    "oto_view_as_operator", default=None)


def set_view_as_operator(sub: Optional[str]) -> contextvars.Token:
    return _VIEW_AS_OPERATOR.set(sub)


def reset_view_as_operator(token: contextvars.Token) -> None:
    _VIEW_AS_OPERATOR.reset(token)


def current_view_as_operator() -> Optional[str]:
    """Opérateur réel d'une écriture en view-as acceptée (None = pas ce cas)."""
    return _VIEW_AS_OPERATOR.get()


# L'écriture en « voir en tant que » est ACCEPTÉE pour la requête courante — même
# jugement que celui qui laisse passer une écriture (cible appliquée + `X-Oto-View-As-
# Write: 1` + super_admin, ViewAsMiddleware), posé AUSSI sur une lecture : `/api/me`
# en tire `view_as_read_only` (oto#212). Ne porte aucune identité : l'opérateur d'une
# écriture reste `current_view_as_operator`, posé seulement quand on écrit.
_VIEW_AS_WRITE_ACCEPTED: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "oto_view_as_write_accepted", default=False)


def set_view_as_write_accepted(accepted: bool) -> contextvars.Token:
    return _VIEW_AS_WRITE_ACCEPTED.set(accepted)


def reset_view_as_write_accepted(token: contextvars.Token) -> None:
    _VIEW_AS_WRITE_ACCEPTED.reset(token)


def view_as_write_accepted() -> bool:
    """Vrai ssi la vue est appliquée ET son écriture acceptée par le middleware."""
    return _VIEW_AS_WRITE_ACCEPTED.get()


# « Voir en tant que » posé par un ORG_ADMIN (oto#270) : l'org O à laquelle la vue est
# BORNÉE. Posé par ViewAsMiddleware, APRÈS ses gardes (admin réel de O, cible membre
# réel de O, lecture seule), et nulle part ailleurs. Lu par le seam `ownership`
# (visibilité des ressources), l'adaptateur REST des capacités (org résolue = O) et les
# rares listes « compte entier ». None = pas de vue bornée : tous ces chemins sont
# alors STRICTEMENT ceux d'avant — c'est la garantie que les chemins normaux ne bougent
# pas. Une vue d'opérateur plateforme ne le pose pas (elle n'est pas bornée à une org).
_VIEW_AS_BOUND_ORG: contextvars.ContextVar[Optional[int]] = contextvars.ContextVar(
    "oto_view_as_bound_org", default=None)


def set_view_as_bound_org(org_id: int) -> contextvars.Token:
    return _VIEW_AS_BOUND_ORG.set(int(org_id))


def reset_view_as_bound_org(token: contextvars.Token) -> None:
    _VIEW_AS_BOUND_ORG.reset(token)


def current_view_as_bound_org() -> Optional[int]:
    """L'org O d'une vue « en tant que » posée par un org_admin, ou None (aucune)."""
    return _VIEW_AS_BOUND_ORG.get()


# ── Axe ÉQUIPE (groupe) — même mécanique que l'org (ADR 0023 étendu) ─────────
# Le store ne garde QUE des group_id réels ; « pas de groupe » (niveau org) se
# DÉRIVE = override d'org présent SANS override de groupe ⇒ niveau org. Ça tient
# l'invariant « groupe actif ⊂ org active » sans jamais faire fuiter le home_group.
_GROUP_OVERRIDES: dict[str, int] = {}
_VIEW_GROUP: contextvars.ContextVar[Optional[int]] = contextvars.ContextVar(
    "oto_view_group", default=None)


def set_group_override(session_id: str, group_id: int) -> None:
    """Pose l'override d'équipe de session (un group_id réel)."""
    _GROUP_OVERRIDES.pop(session_id, None)
    _GROUP_OVERRIDES[session_id] = group_id
    while len(_GROUP_OVERRIDES) > _CAP:
        del _GROUP_OVERRIDES[next(iter(_GROUP_OVERRIDES))]


def clear_group_override(session_id: str) -> None:
    """Retire l'override d'équipe (retour niveau org pour la session)."""
    _GROUP_OVERRIDES.pop(session_id, None)


def get_group_override(session_id: Optional[str]) -> tuple[bool, Optional[int]]:
    if session_id is None or session_id not in _GROUP_OVERRIDES:
        return (False, None)
    return (True, _GROUP_OVERRIDES[session_id])


def current_group_override() -> tuple[bool, Optional[int]]:
    return get_group_override(current_session_id())


def set_view_group(group_id: Optional[int]) -> contextvars.Token:
    return _VIEW_GROUP.set(group_id)


def reset_view_group(token: contextvars.Token) -> None:
    _VIEW_GROUP.reset(token)


def current_view_group() -> Optional[int]:
    return _VIEW_GROUP.get()


def current_session_id() -> Optional[str]:
    """`session_id` de la session MCP courante, ou None hors contexte MCP (REST,
    code hors requête). Sert de clé de l'override ET de discriminant MCP/REST."""
    try:
        from fastmcp.server.dependencies import get_context

        sid = getattr(get_context(), "session_id", None)
        return sid or None
    # noqa: SILENT — hors contexte de session : pas d'identifiant à corréler
    except Exception:
        return None


def set_override(session_id: str, org_id: Optional[int]) -> None:
    """Pose l'override de session (`org_id=None` → perso, stocké 0)."""
    _OVERRIDES.pop(session_id, None)  # ré-insère en queue (récence)
    _OVERRIDES[session_id] = org_id or 0
    while len(_OVERRIDES) > _CAP:
        del _OVERRIDES[next(iter(_OVERRIDES))]  # évince le plus ancien


def get_override(session_id: Optional[str]) -> tuple[bool, Optional[int]]:
    """`(present, org_id)`. `present=False` → pas d'override (repli maison).
    `org_id=None` quand l'override est « perso »."""
    if session_id is None or session_id not in _OVERRIDES:
        return (False, None)
    v = _OVERRIDES[session_id]
    return (True, None if v == 0 else v)


def current_override() -> tuple[bool, Optional[int]]:
    """Override de la session courante (convenience MCP)."""
    return get_override(current_session_id())


# ── Projet de session (bracelet éphémère, ADR 0032 §4 B2.2) ──────────────────
# Mirroir de l'override d'org : un projet « actif » DANS la conversation, posé par
# `oto_use_project`, lu par la résolution d'identité pour appliquer la surcharge
# connecteur PRÉFAITE du projet (jamais déclarée à la volée). Pas de « projet maison »
# persistant (un projet est toujours explicite) ⇒ pas d'override = None. Keyé par
# session_id (sync), MCP-only ; meurt avec la conversation. Borné (`_CAP`).
_PROJECT_OVERRIDES: dict[str, int] = {}


def set_project_override(session_id: str, project_id: int) -> None:
    """Pose le projet actif de la session (le bracelet sélectionne, ne déclare rien)."""
    _PROJECT_OVERRIDES.pop(session_id, None)  # ré-insère en queue (récence)
    _PROJECT_OVERRIDES[session_id] = project_id
    while len(_PROJECT_OVERRIDES) > _CAP:
        del _PROJECT_OVERRIDES[next(iter(_PROJECT_OVERRIDES))]


def clear_project_override(session_id: str) -> None:
    """Retire le projet actif (retour « hors projet » pour la session)."""
    _PROJECT_OVERRIDES.pop(session_id, None)


def get_project_override(session_id: Optional[str]) -> Optional[int]:
    """`project_id` actif de la session, ou None (pas de projet épinglé)."""
    if session_id is None:
        return None
    return _PROJECT_OVERRIDES.get(session_id)


def current_project_override() -> Optional[int]:
    """Projet actif de la session courante (convenience MCP)."""
    return get_project_override(current_session_id())


# ── Org épinglée par sous-domaine (« 1 oto par org », endpoint scopé) ─────────
# Un endpoint `<slug>--mcp.oto.ninja` épingle l'org POUR LA CONNEXION. Le Host est
# sur CHAQUE requête HTTP → on l'enregistre per-requête sur deux supports : un
# contextvar (couvre les handlers de la MÊME requête, ex. l'initialize qui calcule
# la visibilité) ET un dict keyé par session_id (couvre les lectures hors-contextvar
# des appels d'outils, comme l'override de session). La GARDE d'appartenance vit
# dans `access.current_org` (sub connu) : un non-membre est ignoré → repli maison,
# zéro fuite. Hard-lock : `current_org` priorise ce candidat ⇒ `oto_use_org` no-op.
_SUBDOMAIN_ORG: dict[str, int] = {}
_SUBDOMAIN_CV: contextvars.ContextVar[Optional[int]] = contextvars.ContextVar(
    "oto_subdomain_org", default=None)


def set_subdomain_cv(org_id: int) -> contextvars.Token:
    return _SUBDOMAIN_CV.set(org_id)


def reset_subdomain_cv(token: contextvars.Token) -> None:
    _SUBDOMAIN_CV.reset(token)


def store_subdomain_org(session_id: str, org_id: int) -> None:
    """Mémorise l'org du sous-domaine pour la session MCP (lecture hors-contextvar)."""
    _SUBDOMAIN_ORG.pop(session_id, None)
    _SUBDOMAIN_ORG[session_id] = org_id
    while len(_SUBDOMAIN_ORG) > _CAP:
        del _SUBDOMAIN_ORG[next(iter(_SUBDOMAIN_ORG))]


def current_subdomain_candidate() -> Optional[int]:
    """Org candidate épinglée par le sous-domaine de la connexion courante, ou None.
    Candidate = AVANT garde d'appartenance (appliquée par `access.current_org`)."""
    v = _SUBDOMAIN_CV.get()
    if v is not None:
        return v
    sid = current_session_id()
    return _SUBDOMAIN_ORG.get(sid) if sid else None
