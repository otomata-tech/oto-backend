"""La file d'exécutions du runner — claim par bail, échec visible (chantier R2).

Quatre invariants, gravés ici parce qu'une réécriture distraite les casserait :

1. **Le claim est atomique et org-scopé** : `FOR UPDATE SKIP LOCKED` sur les jobs
   de l'org du worker uniquement — deux workers ne prennent jamais le même job,
   et un worker ne voit jamais les jobs d'une autre org (V1 : un worker = un
   jeton d'org ; le pool multi-org attend l'arbitrage compte-de-service).
2. **Un bail expiré se re-claime, il ne se vole pas** : le claim reprend aussi
   les jobs `claimed` dont le bail est mort — c'est LA reprise (un worker tué
   ne bloque un job que le temps du bail), et `attempts` compte chaque prise.
3. **À bout de tentatives : `failed`, VISIBLE, jamais une boucle.** Le claim
   marque d'abord les épaves (bail mort + tentatives épuisées) avant de servir —
   refuser-et-marquer, pas tourner.
4. **Seul le claimant conclut** : `complete`/`extend`/`bind_run` sont scopés
   `claimed_by = worker` (le patron de `finish_run`) — un pair ne peut ni fermer
   ni prolonger le job d'un autre.
5. **Part équitable entre orgs, par pool** (27/10/2026) : un worker de plateforme
   sert d'abord l'org qui a le moins de travaux en vol DANS LE POOL qu'il sert (la
   famille de modèles : clé, abonnement, ferme), puis le plus ancien dû — une org qui
   enfile une rafale ne retient plus les autres derrière elle, et garde toute la
   capacité tant qu'elle est seule à attendre. La part est celle de l'ORG, jamais du
   tenant (voir `claim_next_job`).
"""
from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
from typing import Any, Callable, Iterable, Optional

from .. import interrupteurs, runner_models
from . import modeles_eteints, user_subscriptions
from ._conn import _connect
from .index_concurrent import IndexConcurrent
from .lecture_bornee import lecture_d_agregat

logger = logging.getLogger(__name__)

# Backoff linéaire simple : un échec renvoie le job dans la file à +30 s × tentatives.
# Pas d'exponentiel en V1 — les échecs attendus (amont LLM en vrac) se lissent, et un
# job vraiment cassé atteint son plafond en minutes, pas en heures. Une exception, juste
# en dessous : le refus passager du fournisseur.
_BACKOFF_S = 30
# ⚠️ Un REFUS PASSAGER du fournisseur (429 rate limit, 529 surcharge, 5xx) ne se lisse
# pas en une minute : le 20/10/2026, trois travaux d'un agent webhook sont morts en quatre
# minutes, leurs trois tentatives (à +30 s puis +60 s) toutes tombées dans la même
# fenêtre de refus de six minutes sur la clé de son org. Ces échecs-là reculent plus
# loin : 2 min, puis 10 min (×5 à chaque tentative), PLAFONNÉ à 10 min — `max_attempts`
# se pose à l'enfilage sans borne haute, et un ×5 libre tiendrait la 6e tentative six
# heures et la 10e des années. Tout autre échec garde le linéaire. La relance reste une
# tentative comptée : le plafond `max_attempts` ne bouge pas.
_BACKOFF_PASSAGER_S = 120
_FACTEUR_PASSAGER = 5
_BACKOFF_PASSAGER_MAX_S = 600
# Lu sur le motif tel que le runner l'écrit : `fin_anormale (rate_limit, HTTP 429 : …)`
# (voie abonnement) ou `RateLimitError : HTTP 429 rate_limit_error — …` (API directe).
# ⚠️ 5xx = les seuls statuts d'indisponibilité (500, 502, 503, 504, 529) : un 501 ou un
# 505 dit que le fournisseur ne sait pas faire, attendre n'y change rien.
_REFUS_PASSAGER = re.compile(
    r"\bHTTP (?:429|500|502|503|504|529)\b|\b(?:rate_limit|overloaded|server_error)",
    re.IGNORECASE)
# ⚠️ Le motif porte aussi le CORPS de la réponse du fournisseur (`HTTP 429 : {…}`) : un
# refus DÉFINITIF y passe sous un statut ou un mot passager — OpenAI rend le quota
# épuisé (`insufficient_quota`) en HTTP 429, un 400 peut citer `rate_limit` dans son
# message. Un marqueur définitif l'emporte toujours : ce motif-là garde le linéaire,
# comme avant. Se tromper dans ce sens ne coûte que l'ancien recul ; dans l'autre, il
# tiendrait une clé morte dix minutes de plus par tentative.
_REFUS_DEFINITIF = re.compile(
    r"\bHTTP (?:4(?:[0-1]\d|2[0-8]|[3-9]\d))\b"
    r"|quota|credit|crédit|billing|insufficient|authenticat|permission|forbidden"
    r"|unauthori[sz]ed|invalid_request|invalid_api|invalid x-api-key|not_found"
    r"|cle_sans_workspace",
    re.IGNORECASE)


# ⚠️ Un CRÉDIT ÉPUISÉ chez le fournisseur (22/12/2026) ne se rejoue PAS : un refus
# `billing_error` (« Credit balance is too low ») sur la clé de l'org revient à l'identique,
# et chaque rejeu reprenait une place de la ferme pour rien. Le travail conclut `failed` À LA
# PREMIÈRE tentative, la raison écrite en tête du motif.
# ⚠️ Reconnu SEULEMENT dans un refus du fournisseur DU MODÈLE, à la forme que le runner lui
# donne, lue depuis la TÊTE du motif : un « HTTP 402 » rendu par un autre service (un outil,
# un connecteur, le serveur) ne dit rien de la clé du modèle.
_SANS_CREDIT = (r"billing_error|credit balance is too low|insufficient_quota"
                r"|insufficient credits")
# ⚠️ Le même motif sert en SQL (`~*`, `_refus_de_credit`) : aucune syntaxe propre à
# Python (pas de `\b`, qui vaut retour arrière en PostgreSQL).
_402 = r"402(?:[^0-9]|$)"
_CREDIT_EPUISE_MOTIF = (
    r"^(?:"
    # Voie abonnement / CLI : `fin_anormale (billing_error, HTTP 400 : …)`.
    rf"fin_anormale \(.*?(?:{_SANS_CREDIT}|HTTP {_402})"
    # Exception du SDK du fournisseur : `BadRequestError : HTTP 400 … — …`.
    r"|(?:APIStatusError|BadRequestError|PermissionDeniedError|RateLimitError) : "
    rf"(?:(?:HTTP |Error code: ){_402}|.*?(?:{_SANS_CREDIT}))"
    # API compatible (`chat/completions → 402 : …`) et `conversations → …`.
    r"|(?:RuntimeError : )?(?:chat/completions|conversations) → "
    rf"(?:{_402}|[0-9]{{3}} : .*?(?:{_SANS_CREDIT}))"
    r")")
_CREDIT_EPUISE = re.compile(_CREDIT_EPUISE_MOTIF, re.IGNORECASE | re.DOTALL)
RAISON_CREDIT_EPUISE = ("la clé n'a plus de crédit chez le fournisseur — non rejoué, "
                        "une nouvelle tentative échouerait pareil tant que le crédit "
                        "n'est pas rechargé : ")


def credit_epuise(motif: Optional[str]) -> bool:
    """Le motif d'échec dit-il que la clé n'a PLUS DE CRÉDIT chez le fournisseur ?
    Rejouer ne le répare pas : seul un rechargement le fait."""
    return bool(motif) and bool(_CREDIT_EPUISE.match(motif))


def refus_passager(motif: Optional[str]) -> bool:
    """Le motif d'échec nomme-t-il un refus PASSAGER du fournisseur (limite de débit,
    surcharge, erreur serveur) — et RIEN de définitif ? Une clé refusée (401, 403),
    un quota ou un crédit épuisé, un argument invalide (400) n'en sont pas : attendre
    plus longtemps ne les répare pas, et un marqueur définitif l'emporte sur un
    marqueur passager dans le même motif."""
    if not motif:
        return False
    return bool(_REFUS_PASSAGER.search(motif)) and not _REFUS_DEFINITIF.search(motif)


#: Les familles servies par un ABONNEMENT personnel (OTO-130) — lues du catalogue,
#: jamais recopiées. `runner_models` est PUR : la base peut le lire sans remonter
#: d'une couche (c'est déjà ce que fait la capacité).
_FAMILLES_ABONNEMENT = runner_models.FAMILLES_PERSONNELLES


def _abonnement_personnel(depot: Optional[str]) -> bool:
    """Ce worker sert-il un abonnement personnel ? Les gardes de `claim_next_job`
    qui n'ont de sens que pour un forfait ne s'allument que là."""
    return bool(depot) and depot in _FAMILLES_ABONNEMENT


_LEASE_DEFAULT_S = 600  # ~3× la ligne la plus lente mesurée (180 s) — le tour d'un run

# Le pouvoir délégué vit un peu plus longtemps que le bail : un agent qui
# conclut à la dernière seconde doit pouvoir écrire. Trop court couperait un
# travail abouti juste avant sa conclusion — le pire moment, puisqu'il a déjà
# tout coûté. Une seule marge, à l'émission (`capabilities.runner_jobs._delegue`)
# comme à la prolongation (`extend_job_lease`) : le jeton suit le bail.
MARGE_JETON_DELEGATION_S = 120

# Plafond d'une page de file. Il existait déjà — enfoui dans le LIMIT, appliqué sans
# être dit : `limit=1000` rendait 200 lignes et rien ne l'annonçait (#469). Il est
# nommé ici parce que c'est là que le SQL le fait respecter, et déclaré au contrat
# par la capacité, qui rend le total et le curseur sans lesquels une page pleine est
# indiscernable d'une file épuisée.
JOBS_PAGE_MAX = 200

# Clé RÉSERVÉE de `payload` : ce que la PLATEFORME écrit sur un travail, jamais qui
# l'enfile (`enqueue_job` la retire). `runs_detaches` y tient l'historique COMPLET
# des runs clos détachés à la réservation (`claim_next_job`), une entrée par run
# (dédupliquée sur `run_id`) : `{run_id, tentative, raison: "run_clos", a}`, où
# `tentative` est celle qui tenait le run et `a` l'instant du détachement. C'est le
# seul chemin d'un travail vers ses runs passés : `runs` ne porte aucun lien vers le
# travail, et le `bind_run` suivant écrase `run_id`. Le worker ne la lit pas.
# Un repli vers un modèle CHOISI par l'org (22/12/2026) détache aussi, `raison: "repli"`,
# et son défaire, `"repli_defait"` : la charge du travail change alors de modèle, donc
# chaque entrée porte la sienne (`charge`, et `repli` si ce run était replié) — voir
# `_runs_detaches_au_changement`. Sans `charge`, le run tournait sous celle du travail.
_CHAMP_PLATEFORME = "_plateforme"

#: La LIGNÉE d'un travail lancé par un autre agent hébergé (`runner.triggers op=run_now`
#: depuis un travail) : `{parent_job, root_job, depth}`. Écrite par le serveur seul, comme
#: `_plateforme` : une profondeur fournie par l'appelant désarmerait la borne des chaînes.
CHAMP_CHAINE = "_chaine"

#: Le travail qu'un travail RELANCE (`runner.triggers op=rerun`) : l'id du travail
#: d'origine, posé par le serveur. Le worker l'ignore (il lit la charge par `get`, champ
#: par champ) ; il sert à lire qu'une relance du même travail est encore en vol
#: (`relances_en_vol`) et à relier les deux dans l'historique de l'agent.
CHAMP_RELANCE = "rerun_of"

#: QUI a lancé ce travail à la main (`runner.triggers op=run_now|rerun`) : le compte de
#: la personne, quand le travail, lui, porte l'identité du propriétaire de l'agent
#: (`runner_jobs.sub`). Écrit par le serveur seul, comme `_chaine`. Absent = lancé par
#: l'horloge, un webhook, un autre agent. Servi en `launched_by` (`runner.jobs`).
CHAMP_LANCE_PAR = "_lance_par"

#: Combien de travaux lancés à la main sont passés DEVANT ce travail programmé. Écrit par
#: `claim_next_job` seul, retiré de toute charge reçue. À `MANUELS_DEVANT_MAX`, il passe
#: à son tour avant la main : un flot de lancements à la main n'affame pas l'arriéré.
CHAMP_DEPASSE = "_depasse"
MANUELS_DEVANT_MAX = 5

# L'entrée ajoutée à la trace — SQL évalué dans l'UPDATE de la réservation, donc sur
# les valeurs d'AVANT (`j.run_id`, `j.attempts`). Un run déjà tracé ne l'est pas deux fois.
_TRACE_RUN_CLOS = f"""
    COALESCE(j.payload, '{{}}'::jsonb) || jsonb_build_object('{_CHAMP_PLATEFORME}',
        COALESCE(j.payload->'{_CHAMP_PLATEFORME}', '{{}}'::jsonb) || jsonb_build_object(
            'runs_detaches',
            COALESCE(j.payload->'{_CHAMP_PLATEFORME}'->'runs_detaches', '[]'::jsonb)
            || CASE WHEN COALESCE(j.payload->'{_CHAMP_PLATEFORME}'->'runs_detaches',
                                  '[]'::jsonb)
                         @> jsonb_build_array(jsonb_build_object('run_id', j.run_id))
                    THEN '[]'::jsonb
                    ELSE jsonb_build_array(jsonb_build_object(
                             'run_id', j.run_id, 'tentative', j.attempts,
                             'raison', 'run_clos', 'a', NOW()))
               END))"""


#: La clé de `_plateforme` qui dit QUEL abonnement sert un travail pris : le `sub` du
#: porteur du forfait, posé à CHAQUE réservation d'un travail d'abonnement. En mode
#: personnel c'est le demandeur ; en mode pool, le membre qui a prêté le sien. Lue par
#: la borne des travaux en vol PAR ABONNEMENT (`_en_vol`, quel que soit le mode qui l'y
#: a mis), par la remise du sandbox et par le rapport de forfait.
#:
#: ⚠️ Dans la charge (`_plateforme`, que seul le serveur écrit) et non dans une colonne :
#: aucun `ALTER` sur `runner_jobs`, la table la plus sondée de la base PARTAGÉE.
_CLE_FORFAIT = "abonnement"

#: La clé de `_plateforme` qui dit si la réservation a servi ce travail PAR LE POOL
#: (`True`) ou par l'abonnement de son demandeur. La remise et la sonde du forfait la
#: lisent (`voie_prise`).
_CLE_POOL = "pool"

#: La clé de `_plateforme` qui dit QUAND la réservation a servi ce travail (horloge de la
#: base), réécrite à chaque prise. Le rapport de forfait la relit : ce qu'un run rapporte
#: ne défait pas un état plus fort écrit après sa prise (`user_subscriptions.
#: marquer_statut`). ⚠️ `NOW()`, le début de la transaction, et non `clock_timestamp()` :
#: la prise ne se date jamais APRÈS une pause que son instantané n'a pas vue.
_CLE_PRISE_LE = "prise_le"

#: Le porteur du forfait d'un travail, en SQL. Un travail pris avant que la clé
#: n'existe tournait sur l'abonnement de son demandeur : c'est ce que dit le COALESCE,
#: pas un repli.
_FORFAIT_SQL = (f"COALESCE({{a}}.payload->'{_CHAMP_PLATEFORME}'->>'{_CLE_FORFAIT}', "
                "{a}.sub)")

#: La clé de `_plateforme` qui dit QUEL COMPTE du porteur sert un travail pris
#: (`user_model_subscriptions.id`, 18/12/2026) — une personne peut en connecter
#: plusieurs par famille. Posée à chaque réservation d'un travail d'abonnement, à côté
#: de `_CLE_FORFAIT` ; lue par la sérialisation (un travail à la fois PAR COMPTE), la
#: remise du sandbox, la sonde et le rapport de forfait.
_CLE_COMPTE = "abonnement_id"


ENV_RUNS_PAR_COMPTE = "OTO_ABONNEMENT_RUNS_PAR_COMPTE"
RUNS_PAR_COMPTE_MAX = 4


def runs_par_compte() -> int:
    """Combien de travaux un abonnement PERSONNEL sert à la fois pour son titulaire
    (`ENV_RUNS_PAR_COMPTE`, de 1 à 4 ; 1 si l'instance ne déclare rien). Un abonnement
    PRÊTÉ au pool d'une org reste à un, pour son titulaire aussi, quel que soit ce
    réglage (`_en_vol`).

    ⚠️ Ne pas dépasser ce que la FERME accepte par sandbox (`FERME_SESSIONS_PAR_SANDBOX`,
    claude-sandbox-manager) : elle refuse le run en trop (409), et le travail y perd une
    tentative. Lu à chaque appel ; une valeur illisible lève (`interrupteurs`), et refuse
    le démarrage (`server.main`)."""
    return interrupteurs.entier_borne(
        ENV_RUNS_PAR_COMPTE, os.environ.get("OTO_ABONNEMENT_RUNS_PAR_COMPTE"),
        defaut=1, mini=1, maxi=RUNS_PAR_COMPTE_MAX)


def _compte_sql(a: str) -> str:
    """Le COMPTE qui sert le travail `a`, en SQL : celui que la réservation a écrit,
    sinon — un travail pris avant la clé — le plus ancien compte de son porteur (le
    seul qu'il avait alors). NULL si le porteur n'a aucun compte."""
    return (f"COALESCE(({a}.payload->'{_CHAMP_PLATEFORME}'->>'{_CLE_COMPTE}')::bigint, "
            f"(SELECT MIN(o.id) FROM user_model_subscriptions o "
            f"  WHERE o.sub = {_FORFAIT_SQL.format(a=a)} "
            f"    AND o.famille = {a}.payload->>'model_family'))")


def _en_vol(compte: str, famille: str, *, borne: int = 1, sauf: str = "") -> str:
    """« Le COMPTE `compte` (un `id` SQL) de `famille` sert déjà `borne` travaux ou plus » —
    la seule écriture de la borne, que la file, le pool et `_deja_en_vol` lisent. Deux
    comptes d'une même personne sont deux bacs à sable : ils se comptent à part. Tous les
    travaux en vol d'un compte comptent, ceux de son titulaire comme ceux du pool d'une org.

    ⚠️ **Un compte PRÊTÉ sert UN travail**, quelle que soit `borne` : dès qu'un prêt existe
    pour lui (à n'importe quelle org ; un autre compte de la personne ne compte pas), ou
    qu'un de ses travaux en vol vient du pool (un prêt retiré pendant qu'il sert), un seul
    travail en vol suffit à le remplir. À 1, la règle est déjà celle-là.

    `borne` : un entier du code (`runs_par_compte`), écrit dans la requête et non passé en
    paramètre — le fragment s'insère au milieu de paramètres positionnels. `sauf` : le
    travail à ne pas compter (`_deja_en_vol`).

    ⚠️ Un ensemble SANS référence au travail examiné : PostgreSQL le calcule une fois par
    réservation, et y cherche chaque compte. Corrélé (`EXISTS`), il relisait les travaux en
    vol, et le compte de chacun (`_compte_sql`), pour chaque travail dû. `OFFSET 0` : le
    compte d'un travail en vol se calcule une fois, pas à chacun de ses emplois. Les NULL
    s'écartent des deux côtés : la clause vaut vrai ou faux, jamais NULL (un `NOT IN` sur
    NULL écarterait le travail sans un mot)."""
    exclu = f" AND vol.id <> {sauf}" if sauf else ""
    pleins = "" if borne == 1 else f"""
                 GROUP BY v.famille, v.compte
                HAVING COUNT(*) >= {int(borne)} OR BOOL_OR(v.du_pool)
                    OR v.compte IN (SELECT pr.subscription_id
                                      FROM user_model_subscription_loans pr
                                     WHERE pr.subscription_id IS NOT NULL)"""
    return f"""COALESCE(({famille}, {compte}) IN (
                SELECT v.famille, v.compte
                  FROM (SELECT vol.payload->>'model_family' AS famille,
                               {_compte_sql("vol")} AS compte,
                               vol.payload->'{_CHAMP_PLATEFORME}'->>'{_CLE_POOL}' = 'true'
                                   AS du_pool
                          FROM runner_jobs vol
                         WHERE vol.status = 'claimed' AND vol.lease_until > NOW(){exclu}
                        OFFSET 0) v
                 WHERE v.famille IS NOT NULL AND v.compte IS NOT NULL{pleins}), FALSE)"""


_CHARGE_PRISE = f"CASE WHEN clos.a IS NULL THEN j.payload ELSE {_TRACE_RUN_CLOS} END"

#: La famille du travail examiné par la réservation.
_FAMILLE_RJ = "rj.payload->>'model_family'"


def _ouvert_ici(ab: str) -> str:
    """SQL : le COMPTE `ab` (un alias de `user_model_subscriptions`) SERT l'org du
    travail `rj` (08/10/2026, par compte depuis le 18/12/2026) : ouvert dans cette org
    (`user_model_subscription_orgs`) ET la personne en est toujours membre. Une seule
    écriture, lue par la réservation (sinon le compte ne sert pas, et sans autre compte
    le travail ATTEND) et par le repli (un compte qui n'est pas ouvert ici ne compte
    pas : un travail qui attend pour ça n'est pas bloqué par un plafond).

    ⚠️ `u.sub` et `u.famille` répètent ce que `subscription_id` dit déjà : c'est la clé
    `(sub, famille, org_id)`, et sans eux chaque travail dû relit toute la table."""
    return f"""(rj.org_id IS NULL OR EXISTS (
                    SELECT 1 FROM user_model_subscription_orgs u
                      JOIN org_members om
                        ON om.org_id = u.org_id AND om.sub = u.sub
                     WHERE u.subscription_id = {ab}.id
                       AND u.sub = {ab}.sub AND u.famille = {ab}.famille
                       AND u.org_id = rj.org_id))"""


def _par_le_pool(sonde: bool = False) -> str:
    """SQL : « ce travail `rj` passe par le pool de son org » — une seule écriture,
    lue par la réservation (avec la `sonde` de son worker) et par le repli (jamais
    `sonde` : il lit la pause STOCKÉE, `_pause_pour_l_org`)."""
    from .org_subscription_pool import sql_par_le_pool, sql_propre_sert
    return sql_par_le_pool(
        "rj.org_id", _FAMILLE_RJ, "rj.fleet_id IS NOT NULL",
        sql_propre_sert("rj.sub", _FAMILLE_RJ, _ouvert_ici, sonde), sonde)


def _fragments_abonnement(abonnement: bool, sonde: bool = False) -> dict:
    """Ce que la réservation ajoute pour un dépôt d'ABONNEMENT (OTO-130) — et RIEN
    pour tout autre dépôt : le SQL d'un worker de clé ne nomme même pas les tables du
    pool. Ces clauses décrivent ce qu'est un forfait, pas ce qu'est une file.

    **Voie personnelle** (mode `personnel` réglé, ou sans mode quand l'abonnement du
    demandeur sert ici) — le travail tourne sur l'abonnement de SON demandeur, `rj.sub` :

    1. Un nombre BORNÉ de travaux à la fois par COMPTE d'abonnement : UN, sauf réglage de
       l'instance (`runs_par_compte`). Le bac à sable est celui de la personne,
       et deux exécutions concurrentes y partagent une même session : le
       rafraîchissement du jeton se joue entre elles. Tant que ce n'est pas mesuré
       sur la ferme (question U4 du plan), le réglage reste à 1 et la file sérialise —
       une attente est réparable, une session cassée déconnecte la personne. « En vol
       sur cet abonnement » compte aussi les travaux qu'il sert pour le POOL d'une org,
       et un abonnement PRÊTÉ reste à un, réglage monté ou non (`_en_vol`).
    2. La personne qui ne peut pas servir ATTEND, elle n'échoue pas. Forfait épuisé :
       jusqu'à son échéance (sans échéance connue, rien ne freine — on retente, le
       fournisseur tranche). Session perdue ou déconnexion voulue : jusqu'à ce
       qu'elle se reconnecte (décidé le 21/09/2026). Arrêter ces travaux un par un
       tuait l'agent pour un état RÉPARABLE ; en attente, ils repartent tout seuls à
       la reconnexion. Ce n'est pas un arriéré qui s'accumule : le tick périme les
       occurrences programmées restées en file, et un webhook porte sa fraîcheur.

    **Par le pool** (`org_subscription_pool.sql_par_le_pool`, décidé PAR TRAVAIL :
    toujours en mode `pool` réglé ; sans mode réglé, quand l'abonnement du demandeur
    ne sert pas ici et qu'un prêteur est servable, ou pour une flotte qu'un prêt
    pourra servir) — le travail tourne sur l'abonnement d'un membre de CETTE org qui l'a PRÊTÉ
    (`user_model_subscription_loans`), toujours membre, servable (même règle que la
    clause 2 : `org_subscription_pool.PRETEUR_SERVABLE`) et sans AUCUN travail en vol
    (`runs_par_compte` ne vaut que pour un abonnement qui n'est pas prêté). Le
    prêteur servi le MOINS récemment d'abord (`servi_at`, NULL en tête). Aucun de
    libre : le travail ATTEND, `pending`, aucune tentative brûlée — jamais un échec.
    L'état du demandeur ne compte pas : il n'est pas celui qui paie.

    Le porteur choisi s'écrit dans la charge (`_plateforme.abonnement`), avec la voie
    prise (`_plateforme.pool`, que la remise et la sonde du forfait LISENT sans la
    recalculer), par la même écriture que la prise ; `_deja_en_vol` tranche ensuite la
    course de deux réservations simultanées sur le même abonnement."""
    if not abonnement:
        return {"colonnes_forfait": "", "jointure_pret": "", "clause_abonnement": "",
                "charge_prise": _CHARGE_PRISE, "retour_preteur": ""}
    from .org_subscription_pool import PRET_VIVANT, preteur_servable
    PRETEUR_SERVABLE = preteur_servable(sonde)
    return {
        "colonnes_forfait": (", pret.sub AS preteur, COALESCE(pret.sub, rj.sub) AS forfait,"
                             " COALESCE(pret.compte, compte.id) AS compte"),
        # ⚠️ LATERAL, et `FOR UPDATE OF rj` (écrit dans la prise, pour les deux
        # modes) : la ligne du prêteur n'est pas verrouillée (une jointure externe ne
        # se verrouille pas), la course entre deux prises sur le même prêteur se
        # tranche au verrou consultatif de `_deja_en_vol`.
        # `viap` : CE travail passe-t-il par le pool ? Lu une fois, par la prise et
        # par le choix du prêteur. ⚠️ `OFFSET 0` : sans lui, PostgreSQL déplie la sous-
        # requête et la recalcule à chacun de ses trois emplois, pour chaque travail dû.
        "jointure_pret": f"""CROSS JOIN LATERAL (SELECT {_par_le_pool(sonde)} AS actif
                                     OFFSET 0) viap
                LEFT JOIN LATERAL (
                    SELECT l.sub, ab.id AS compte FROM user_model_subscription_loans l
                      {PRET_VIVANT}
                     WHERE viap.actif
                       AND l.org_id = rj.org_id AND l.famille = {_FAMILLE_RJ}
                       AND {PRETEUR_SERVABLE}
                       AND NOT {_en_vol("ab.id", "l.famille")}
                     ORDER BY l.servi_at NULLS FIRST, l.created_at, l.sub, ab.id
                     LIMIT 1) pret ON TRUE
                -- La voie personnelle : le COMPTE du demandeur qui servira — ouvert
                -- dans CETTE org (08/10/2026, par compte), servable, libre ; le moins
                -- récemment servi d'abord (`servi_at`, NULL en tête). Aucun : le
                -- travail ATTEND.
                LEFT JOIN LATERAL (
                    SELECT ab.id FROM user_model_subscriptions ab
                     WHERE NOT viap.actif
                       AND ab.sub = rj.sub AND ab.famille = {_FAMILLE_RJ}
                       AND ab.statut NOT IN ('needs_login', 'disconnected')
                       AND NOT {user_subscriptions.pause_en_vigueur('ab', sonde)}
                       AND {_ouvert_ici("ab")}
                       AND NOT {_en_vol("ab.id", _FAMILLE_RJ, borne=runs_par_compte())}
                     -- Un compte CONNECTÉ d'abord : un plafond ancien qu'un worker
                     -- qui sonde peut servir ne passe pas devant un compte qui sert.
                     ORDER BY ab.statut = 'paused_limit', ab.servi_at NULLS FIRST, ab.id
                     LIMIT 1) compte ON TRUE""",
        "clause_abonnement": f"""AND CASE WHEN viap.actif
                        THEN pret.compte IS NOT NULL
                        ELSE compte.id IS NOT NULL
                             -- Un travail SANS org d'un demandeur SANS compte : pris,
                             -- pour que la remise l'arrête en le disant
                             -- (`_avec_abonnement`) — le comportement d'avant les comptes.
                             OR (rj.org_id IS NULL AND NOT EXISTS (
                                     SELECT 1 FROM user_model_subscriptions aucun
                                      WHERE aucun.sub = rj.sub
                                        AND aucun.famille = {_FAMILLE_RJ}
                                        AND aucun.sandbox_id IS NOT NULL))
                   END""",
        "charge_prise": f"""(SELECT jsonb_set(
                        c.charge, '{{{_CHAMP_PLATEFORME}}}',
                        COALESCE(c.charge->'{_CHAMP_PLATEFORME}', '{{}}'::jsonb)
                        || jsonb_build_object('{_CLE_FORFAIT}', pris.forfait,
                                              '{_CLE_COMPTE}', pris.compte,
                                              '{_CLE_POOL}', pris.preteur IS NOT NULL,
                                              '{_CLE_PRISE_LE}', NOW()))
                     FROM (SELECT COALESCE({_CHARGE_PRISE}, '{{}}'::jsonb) AS charge) c)""",
        # `fleet_id` : la remise refuse une flotte hors pool (`_avec_abonnement`) — un
        # passage armé en pool, dont l'org est repassée en personnel, ferait sinon
        # payer le forfait de son créateur pour le travail de tous.
        "retour_preteur": ", j.fleet_id, pris.preteur AS _preteur, pris.compte AS _compte",
    }


def enqueue_job(org_id: int, kind: str, payload: Optional[dict] = None,
                run_id: Optional[str] = None, max_attempts: int = 3,
                fleet_id: Optional[int] = None,
                sub: Optional[str] = None,
                delai_s: Optional[int] = None,
                perime_apres_s: Optional[int] = None,
                conn=None,
                seulement_si_servable: bool = False,
                chaine: Optional[dict] = None,
                lance_par: Optional[str] = None,
                relance_de: Optional[int] = None) -> Optional[dict]:
    """Enfile un travail, éventuellement rattaché à une FLOTTE.

    ⚠️ `sub` = **l'identité que l'agent portera en exécutant ce travail**, pas
    une simple trace d'audit. C'est le préalable du worker mutualisé : tant que
    l'identité vient du jeton présenté par le worker, il faut un worker par
    organisation. Absent = créateur inconnu (travaux d'avant le 02/09) ; on ne
    lui en invente pas un.

    ⚠️ `fleet_id` est ce qui rend un passage lisible d'un bout à l'autre : sans
    lui, `runner.fleets op=state` agrège sur un ensemble vide et répond
    `no_jobs_attached` pour toute flotte, toujours. La colonne existait depuis R4
    sans le moindre écrivain servi — une lecture complète à qui il manquait de
    quoi lire (#791).

    ⚠️ **L'APPARTENANCE de la flotte se vérifie AVANT**, chez l'appelant : la FK
    garantit que la flotte EXISTE, pas qu'elle soit celle de cette org. Rattacher
    un travail à la flotte d'autrui ferait entrer son coût et son avancement dans
    l'état d'un passage étranger. Son ÉTAT aussi, dans la même transaction
    (`conn`) : `runner.jobs op=enqueue` refuse une flotte hors
    `STATUTS_QUI_SERVENT` sous `verrouiller_la_flotte` (oto-backend#996).

    ⚠️ `_plateforme` (`_CHAMP_PLATEFORME`) est RETIRÉ de la charge : le serveur seul
    l'écrit, à la réservation. Retiré plutôt que refusé, comme la capacité retire
    `model_family` : une `ValueError` d'ici sortirait en 500, pas en refus nommé.

    ⚠️ **`_perime_apres_s` est retiré de la charge de l'appelant pour la MÊME
    raison, et son oubli a coûté un incident** (15/09/2026) : la réservation caste
    ce champ (`(payload->>'_perime_apres_s')::int`) à CHAQUE `claim_next_job`, y
    compris pour un worker de PLATEFORME (`org_id IS NULL`, donc sans filtre
    d'org). Une charge fournie par un seul appelant portant une valeur non-entière
    (ou hors bornes `int`) y faisait lever une exception PostgreSQL — arrêtant la
    réservation de TOUTE la flotte, pas seulement de l'org fautive. Le champ ne
    doit avoir qu'un seul écrivain : ce paramètre, jamais la charge reçue.

    `delai_s` (12/09/2026) : le travail ne devient réservable que dans N secondes.
    C'est ce qui rend le LISSAGE d'une rafale de webhooks possible sans rien
    perdre — au-delà du débit déclaré, la livraison est acceptée et son travail
    part plus tard. Le mécanisme existait déjà dans la table (`due_at`, que le
    claim filtre) ; il n'avait simplement aucun écrivain autre que « maintenant ».

    `perime_apres_s` : au-delà, ce travail ne doit plus partir. Posé dans la
    CHARGE (`_perime_apres`) plutôt que dans une colonne, parce que la réservation
    est le seul endroit qui puisse l'appliquer sans qu'une boucle de fond doive
    exister — et parce qu'un travail sans lui reste identique, octet pour octet.
    ⚠️ Un travail retardé QUI PÉRIME est le seul garde-fou contre un lissage qui
    deviendrait un arriéré : un événement d'hier joué demain rend un résultat
    faux, pas un résultat tardif (la leçon de #814).

    `conn` : la connexion de l'appelant, pour que l'enfilage partage SA
    transaction. La route des webhooks écrit la livraison et le travail ensemble
    ou pas du tout.

    `seulement_si_servable` (#907, oto#245) : n'enfiler que si la campagne
    `fleet_id` est ENCORE servable (`runner_fleets._ELIGIBLE` : armée, sans travail
    en attente, sous `max_rows`, moins de `workers` travaux en cours) — et rendre
    `None` sinon. La revérification et l'INSERT partagent la transaction et le
    verrou de campagne : c'est ce qui fait de `workers` une borne TENUE et non lue.
    ⚠️ Le verrou se prend dans une instruction À PART, avant l'INSERT : en
    READ COMMITTED l'instantané d'une instruction date de son DÉBUT, donc un verrou
    pris dans le `WHERE` de l'INSERT arriverait après l'instantané et ne verrait
    pas le travail qu'un sondage concurrent vient de valider.

    `chaine` : la lignée d'un travail lancé par un autre (`CHAMP_CHAINE`). Seul ce
    paramètre l'écrit — retirée de la charge reçue pour la même raison que les deux
    autres champs du serveur.

    `lance_par` : la personne qui l'a lancé à la main (`CHAMP_LANCE_PAR`), même règle. Une
    TRACE, jamais un droit : le droit de lancer un agent se juge dans
    `runner.triggers`, avant d'arriver ici. Le repli la lit aussi : un travail lancé à la
    main passe la porte `cle_sans_credit`. La réparation des agents
    (`medecin_agents.relancer`) remet en file sans passer par lui.
    `relance_de` : le travail fini dont celui-ci est la relance AUTOMATIQUE
    (`medecin_agents.relancer`). S'il avait commencé, la copie, qui n'a aucun run, le porte
    dans `_plateforme` (`_CLE_COMMENCE`) : elle attend Claude au lieu de se replier vers un
    modèle choisi et de refaire l'ordre (`_rien_commence`). Seul ce paramètre l'écrit.
    """
    if payload is not None:
        payload = {k: v for k, v in payload.items()
                  if k not in (_CHAMP_PLATEFORME, "_perime_apres_s", CHAMP_CHAINE,
                               CHAMP_LANCE_PAR, CHAMP_DEPASSE)}
    charge = dict(payload) if payload is not None else None
    # Un travail de RECETTE ne se rejoue jamais (ses écritures ont pu être faites) :
    # UNE tentative. Sans ça, un échec repartait en file avec backoff, le worker le
    # refusait (`recipe_job_not_replayed`) et ce refus écrasait la vraie cause dans
    # `last_error` (vu en e2e local, 28/11/2026). Ici, une seule fois pour l'horloge,
    # le webhook et `run_now`.
    if charge and charge.get("recipe"):
        max_attempts = 1
    if perime_apres_s:
        charge = charge or {}
        charge["_perime_apres_s"] = int(perime_apres_s)
    if chaine:
        charge = charge or {}
        charge[CHAMP_CHAINE] = dict(chaine)
    if lance_par:
        charge = charge or {}
        charge[CHAMP_LANCE_PAR] = lance_par
    if relance_de is not None and _a_commence(relance_de, conn):
        charge = charge or {}
        charge[_CHAMP_PLATEFORME] = {_CLE_COMMENCE: int(relance_de)}

    def _poser(c):
        return c.execute(
            """
            INSERT INTO runner_jobs (org_id, kind, payload, run_id, max_attempts,
                                     fleet_id, sub, due_at)
            VALUES (%s, %s, %s::jsonb, %s, %s, %s, %s,
                    NOW() + make_interval(secs => %s))
            RETURNING id, status, due_at, fleet_id, sub
            """,
            (org_id, kind,
             json.dumps(charge, ensure_ascii=False) if charge is not None else None,
             run_id, max(1, int(max_attempts)), fleet_id, sub,
             max(0, int(delai_s or 0))),
        ).fetchone()

    def _poser_si_servable(c):
        from .runner_fleets import _ELIGIBLE, _VERROU_CAMPAGNE
        c.execute("SET LOCAL lock_timeout = '200ms'")
        # Non bloquant, comme `campagne_a_servir` : un sondage qui arrive pendant
        # qu'un autre produit repart les mains vides et re-sondera.
        verrou = c.execute("SELECT pg_try_advisory_xact_lock(%s, %s::int) AS tenu",
                           (_VERROU_CAMPAGNE, fleet_id)).fetchone()
        if not verrou["tenu"]:
            return None
        return c.execute(
            f"""
            INSERT INTO runner_jobs (org_id, kind, payload, run_id, max_attempts,
                                     fleet_id, sub, due_at)
            SELECT %s, %s, %s::jsonb, %s, %s, f.id, %s,
                   NOW() + make_interval(secs => %s)
              FROM runner_fleets f
             WHERE f.id = %s AND {_ELIGIBLE}
            RETURNING id, status, due_at, fleet_id, sub
            """,
            (org_id, kind,
             json.dumps(charge, ensure_ascii=False) if charge is not None else None,
             run_id, max(1, int(max_attempts)), sub,
             max(0, int(delai_s or 0)), fleet_id),
        ).fetchone()

    if seulement_si_servable:
        if fleet_id is None:
            raise ValueError("seulement_si_servable exige fleet_id")
        poser = _poser_si_servable
    else:
        poser = _poser
    if conn is not None:
        row = poser(conn)
    else:
        with _connect() as c:
            row = poser(c)
    return dict(row) if row is not None else None


#: L'ajout d'UNE tentative à `attempt_errors` (`[{attempt, at, error}]`), son motif en
#: paramètre — partagé par l'échec conclu par le worker (`complete_job`, qui dit
#: pourquoi il s'ajoute), l'arrêt définitif (`arreter_definitivement`) et la
#: péremption d'un cycle (`perimer_travaux_du_declencheur`).
_AJOUT_A_ATTEMPT_ERRORS = """attempt_errors = COALESCE(attempt_errors, '[]'::jsonb)
                       || jsonb_build_array(jsonb_build_object(
                              'attempt', attempts,
                              'at', to_char(NOW() AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SSZ'),
                              'error', %s::text))"""


_RAISON_CYCLE = ("occurrence non prise dans son cycle : le déclencheur a enfilé "
                 "la suivante. Aucun agent ne dessert cette organisation.")


def perimer_travaux_du_declencheur(trigger_id: int, org_id: int,
                                   raison: str = _RAISON_CYCLE) -> int:
    """Périme les travaux `pending` d'un déclencheur que personne n'a pris.

    Appelée quand le tick enfile l'occurrence SUIVANTE : ce qui restait en
    attente n'a pas été pris **dans son cycle**, et ne le sera plus utilement.

    ⚠️ **La définition du « trop tard » vient du cron lui-même**, pas d'un délai
    choisi. Un délai fixe serait faux des deux côtés à la fois : trop court pour
    une veille mensuelle, absurdement long pour une veille horaire. Ici, une
    occurrence périme exactement quand la suivante arrive — la règle est la même
    pour toutes les cadences et il n'y a aucun réglage à tenir à jour.

    ⚠️ **Et elle ne SUPPRIME rien.** Un travail qui disparaît remplacerait un
    trou silencieux par un pire : il effacerait la preuve du premier. 41 travaux
    empilés depuis treize jours ont été le seul indice qu'une automatisation ne
    tournait pas (02/09) ; purgés à mesure, personne n'aurait jamais rien vu.
    L'état `expired` est ce qui rend la perte COMPTABLE.

    ⚠️ `expired` n'est pas `failed` : ce travail n'a jamais tourné. « Échoué »
    envoie chercher une erreur d'exécution qui n'existe pas, quand le fait est
    « personne n'est venu le prendre » — et les deux ne se réparent pas pareil.

    ⚠️ Couvre aussi les travaux RETENUS (`held`, 13/09/2026) : on vide la file
    d'un agent déclenché **pendant qu'il est en pause**, c'est même le moment le
    plus naturel pour le faire. Les oublier laisserait le seul geste de purge sans
    effet exactement là où on s'en sert.

    ⚠️ La raison s'écrit dans `last_error` ET s'ajoute à `attempt_errors`
    (21/10/2026) : le MÊME texte partout où l'on lit pourquoi un travail a fini.
    `attempt` y vaut `attempts` — 0 pour une occurrence que personne n'a prise.
    """
    with _connect() as conn:
        cur = conn.execute(
            f"""
            UPDATE runner_jobs
               SET status = 'expired', finished_at = NOW(),
                   last_error = %s,
                   {_AJOUT_A_ATTEMPT_ERRORS}
             WHERE org_id = %s AND status IN ('pending', 'held')
               AND payload->>'trigger_id' = %s
            """,
            (raison, raison, org_id, str(trigger_id)),
        )
        return cur.rowcount or 0


def file_du_declencheur(trigger_id: int, org_id: int) -> dict:
    """Ce qui ATTEND maintenant pour ce déclencheur : `{pending, held}` — et ce qui
    TOURNE (`claimed`).

    ⚠️ **Exactement le prédicat de `perimer_travaux_du_declencheur`**, et c'est la
    raison d'être de ce compte : il dit ce que « vider la file » viderait. Un écran
    qui pose ce bouton sous le journal des livraisons, sans ce nombre, laisse lire
    le journal comme la file — deux livraisons terminées depuis des heures y
    passaient pour deux événements en attente (16/09/2026).

    `held` est séparé de `pending` parce qu'ils ne disent pas la même chose :
    `pending` part dès qu'un worker passe, `held` attend qu'on rallume l'agent.
    `0` est un vrai zéro, jamais une absence de mesure.

    ⚠️ `claimed` (27/10/2026) n'est PAS dans ce que « vider la file » viderait : un
    travail pris par un worker tourne déjà. Il est compté à part pour qui doit savoir
    qu'une occurrence est EN VOL — la relance d'un travail mort (`medecin_agents`) ne
    double pas un run en cours.
    """
    return files_des_declencheurs(org_id, [trigger_id])[int(trigger_id)]


def files_des_declencheurs(org_id: int, trigger_ids: list[int]) -> dict[int, dict]:
    """`file_du_declencheur` pour toute une liste, en UNE lecture (oto-backend#1148) :
    `{trigger_id: {pending, held, claimed}}`, chaque id demandé présent, `0` compris.

    ⚠️ Aucun index ne sert `status = 'held'` (`idx_runner_jobs_live` couvre
    `pending`/`claimed`) : cette lecture PARCOURT `runner_jobs`. Faite une fois par
    déclencheur webhook de la liste, elle la parcourait autant de fois que l'org en
    avait, à chaque ouverture de l'écran des automatisations."""
    ids = [int(i) for i in trigger_ids]
    if not ids:
        return {}
    with _connect() as conn:
        rows = conn.execute(
            """
            SELECT payload->>'trigger_id' AS trigger_id,
                   COUNT(*) FILTER (WHERE status = 'pending')::int AS pending,
                   COUNT(*) FILTER (WHERE status = 'held')::int AS held,
                   COUNT(*) FILTER (WHERE status = 'claimed')::int AS claimed
              FROM runner_jobs
             WHERE org_id = %s AND status IN ('pending', 'held', 'claimed')
               AND payload->>'trigger_id' = ANY(%s)
             GROUP BY 1
            """,
            (org_id, [str(i) for i in ids]),
        ).fetchall()
    lus = {int(r["trigger_id"]): r for r in rows}
    return {i: {cle: lus.get(i, {}).get(cle) or 0
                for cle in ("pending", "held", "claimed")} for i in ids}


def relances_en_vol(job_id: int, trigger_id: int, org_id: int) -> int:
    """Combien de RELANCES du travail `job_id` (`runner.triggers op=rerun`) attendent ou
    tournent encore : `pending`, `held` ou `claimed`. `0` est un vrai zéro.

    ⚠️ Lue sur `trigger_id` ET `CHAMP_RELANCE` ensemble : un enfilage à la main peut
    poser `rerun_of` dans sa charge, jamais `trigger_id` (`trigger_id_server_set`). Le
    couple n'a donc qu'un écrivain, le serveur — sans lui, un travail enfilé à la main
    qui nommerait `rerun_of` bloquerait la relance d'un autre."""
    with _connect() as conn:
        row = conn.execute(
            f"""
            SELECT COUNT(*)::int AS n
              FROM runner_jobs
             WHERE org_id = %s AND status IN ('pending', 'held', 'claimed')
               AND payload->>'trigger_id' = %s
               AND payload->>'{CHAMP_RELANCE}' = %s
            """,
            (int(org_id), str(int(trigger_id)), str(int(job_id))),
        ).fetchone()
    return int(row["n"]) if row else 0


def comptage_perime(org_id: int, trigger_id: int) -> dict:
    """Ce qu'un déclencheur a PERDU : combien d'occurrences, et depuis quand.

    ⚠️ Dérivé de la file, jamais recopié sur le déclencheur : un compteur tenu à
    part diverge de ce qu'il compte, et c'est alors le compteur qu'on croit.
    """
    return comptages_perimes(org_id, [trigger_id])[int(trigger_id)]


def comptages_perimes(org_id: int, trigger_ids: list[int]) -> dict[int, dict]:
    """`comptage_perime` pour toute une liste, en UNE lecture (oto-backend#1148) :
    `{trigger_id: {expired_count, expired_since, expired_last}}`, chaque id demandé
    présent — `expired_count = 0` est un vrai zéro.

    Une lecture par déclencheur relisait, à chaque fois, TOUTES les lignes périmées de
    l'org (`idx_runner_jobs_expired` ne porte que `org_id`) pour n'en garder qu'un
    déclencheur : N passes sur les mêmes lignes pour une liste de N."""
    ids = [int(i) for i in trigger_ids]
    if not ids:
        return {}
    with _connect() as conn:
        rows = conn.execute(
            """
            SELECT payload->>'trigger_id' AS trigger_id,
                   COUNT(*)::int AS expired_count,
                   MIN(due_at)   AS expired_since,
                   MAX(due_at)   AS expired_last
              FROM runner_jobs
             WHERE org_id = %s AND status = 'expired'
               AND payload->>'trigger_id' = ANY(%s)
             GROUP BY 1
            """,
            (org_id, [str(i) for i in ids]),
        ).fetchall()
    lus = {int(r["trigger_id"]): r for r in rows}
    return {i: {"expired_count": lus.get(i, {}).get("expired_count") or 0,
                "expired_since": lus.get(i, {}).get("expired_since"),
                "expired_last": lus.get(i, {}).get("expired_last")} for i in ids}


#: Jusqu'où `derniers_travaux` regarde en arrière : un agent mensuel garde son
#: dernier passage visible, la lecture reste bornée sur `idx_runner_jobs_declencheurs`.
DERNIERS_TRAVAUX_JOURS = 35


def derniers_travaux(org_id: int, trigger_ids: list[int]) -> dict[int, dict]:
    """« Cet agent a-t-il tourné ? », servi AVEC l'agent : par déclencheur, sa
    dernière occurrence (`last_run` : `{status, due_at, finished_at}`) et la
    fin de son dernier passage réussi (`last_done_at`), en DEUX lectures pour toute
    la liste. Chaque id demandé est présent ; `None` = rien sur
    `DERNIERS_TRAVAUX_JOURS` jours.

    ⚠️ Pourquoi ici : la seule autre réponse était `oto_org_monitoring op=runs`, les
    runs de TOUTE l'org, plus récent d'abord. Un agent toutes les 15 min y repousse
    en dix heures le passage du matin d'un autre agent hors de la première page ; le 13/11, l'agent de veille
    d'un client en a conclu deux fois « n'a pas tourné aujourd'hui » à propos d'agents
    qui avaient tourné. `status` est celui du travail dans la file (`done`, `failed`,
    `expired`, `pending`, `claimed`, `held`) : il dit si l'occurrence a tourné, pas ce
    que l'agent a conclu — le run lié au travail (`bind_job_run`) est celui qu'ouvre le
    worker, pas celui qu'ouvre la procédure par `run_start`."""
    ids = [int(i) for i in trigger_ids]
    if not ids:
        return {}
    cles = [str(i) for i in ids]
    filtre = PREDICAT_DECLENCHEUR.replace("payload", "j.payload")
    with _connect() as conn:
        # Une passe AGRÉGÉE (pas de tri de toute la fenêtre, que `DISTINCT ON` payait),
        # puis les lignes des seules dernières échéances, retrouvées par égalité sur
        # `(org_id, due_at)` : deux lectures pour toute la liste, jamais une par agent.
        derniers = conn.execute(
            f"""
            SELECT j.payload->>'trigger_id' AS trigger_id,
                   MAX(j.due_at)::text AS echeance,
                   MAX(j.finished_at) FILTER (WHERE j.status = 'done') AS last_done_at
              FROM runner_jobs j
             WHERE j.org_id = %s AND j.kind = 'start'
               AND j.due_at >= NOW() - make_interval(days => %s)
               AND {filtre} AND j.payload->>'trigger_id' = ANY(%s)
             GROUP BY 1
            """,
            (org_id, DERNIERS_TRAVAUX_JOURS, cles),
        ).fetchall()
        lignes = conn.execute(
            f"""
            SELECT j.id, j.payload->>'trigger_id' AS trigger_id, j.due_at::text AS echeance,
                   j.due_at, j.status, j.finished_at
              FROM runner_jobs j
             WHERE j.org_id = %s AND j.kind = 'start'
               AND j.due_at = ANY(%s::timestamptz[])
               AND {filtre} AND j.payload->>'trigger_id' = ANY(%s)
            """,
            (org_id, [r["echeance"] for r in derniers], cles),
        ).fetchall() if derniers else []
    # L'échéance voyage en `::text` pleine précision : `_str_dict_row` rend `due_at`
    # tronqué à la seconde, et deux travaux d'une même seconde ne s'y distingueraient pas.
    echeance = {r["trigger_id"]: r["echeance"] for r in derniers}
    fins = {r["trigger_id"]: r["last_done_at"] for r in derniers}
    occurrence: dict[str, dict] = {}
    for r in lignes:
        t = r["trigger_id"]
        if r["echeance"] == echeance.get(t) and (t not in occurrence or r["id"] > occurrence[t]["id"]):
            occurrence[t] = r
    sortie: dict[int, dict] = {}
    for i in ids:
        r = occurrence.get(str(i))
        sortie[i] = {
            "last_run": None if r is None else {
                "status": r["status"], "due_at": r["due_at"],
                "finished_at": r["finished_at"]},
            "last_done_at": fins.get(str(i)),
        }
    return sortie


#: Granularité de la marque de présence d'un worker de PLATEFORME — bien en
#: dessous d'`ARME_FENETRE_S` (15 min) : un lecteur de `runner_arme`/`families`
#: (fenêtre de 15 min) ne voit jamais la différence entre « vu il y a 3 s » et
#: « vu il y a 28 s ». Une écriture évitée sous ce seuil ne prend aucun verrou.
#: Seul point d'écriture de `runner_platform_workers.last_seen_at` (17/09/2026) —
#: `verify_worker_secret` (`runner_workers.py`) est une lecture pure.
_PRESENCE_GRANULARITE_S = 30

#: Séparateur de la PORTÉE d'une présence par famille (`anthropic@org:226`) : un
#: worker filtré par `org_ids` ne sert sa famille qu'à ces orgs-là.
_PORTEE_ORG = "@org:"

#: ── ROUTAGE D'UNE ORG VERS LA FERME (29/09/2026) ─────────────────────────────
#: L'OPTION d'org (`oto_admin_set_option entity_type=org option=claude_farm`) qui
#: réserve les travaux de la famille `FAMILLE_FERME` de cette org aux seuls workers
#: de la ferme Claude Code (`engine=farm` au claim). Sans elle, un worker de la
#: boucle de la même famille les prend aussi — le premier qui réserve gagne, et un
#: moteur qu'on ne voulait pas pour cette org sert une part de ses travaux.
#: ⚠️ Jamais de retombée sur la boucle : faute de worker ferme vivant, le travail
#: ATTEND, et `runner_arme` ne déclare pas la famille servie pour cette org
#: (`model_not_served` à la pose, avec la raison).
OPTION_FERME = "claude_farm"
#: La famille que la ferme sert — la seule qu'une org routée lui réserve.
FAMILLE_FERME = "anthropic"
#: La marque d'une présence de FERME dans `runner_platform_depots`
#: (`anthropic#ferme`, `anthropic#ferme@org:178`) — sans DDL : `depot` est un TEXT.
_MARQUE_FERME = "#ferme"


def _org_routee_ferme(alias: str) -> str:
    """Le prédicat SQL « l'org de `alias` est routée vers la ferme » : un don d'option
    VIVANT, même lecture que `has_option_comp` (l'échéance mord en SQL)."""
    return (f"EXISTS (SELECT 1 FROM option_comps oc WHERE oc.entity_type = 'org' "
            f"AND oc.entity_id = {alias}.org_id::text AND oc.option = '{OPTION_FERME}' "
            f"AND (oc.expires_at IS NULL OR oc.expires_at > NOW()))")


def _cle_d_org_deposee(alias: str) -> str:
    """Le prédicat SQL « l'org de `alias` a déposé sa clé `FAMILLE_FERME` » : la ligne du
    coffre existe, au mono-compte (`account = ''`) — la lecture même de
    `credentials_store.has_credential("org", org_id, depot, account="")`, celle de la
    remise (`capabilities/runner_jobs._depot_pose`). Une clé retirée n'a plus de ligne
    (`credentials_store._delete`). Aucune valeur chiffrée n'est lue."""
    return (f"EXISTS (SELECT 1 FROM connector_credentials cc WHERE cc.entity_type = 'org' "
            f"AND cc.entity_id = {alias}.org_id::text AND cc.connector = '{FAMILLE_FERME}' "
            f"AND cc.account = '')")


def _servi_par_ce_worker(alias: str, famille_ferme: str) -> str:
    """Le prédicat SQL de la PRISE selon le moteur, le booléen « worker de ferme » en
    paramètre. `famille_ferme` = le booléen SQL « ce travail est de la famille
    `FAMILLE_FERME` ».

    - **La boucle** prend tout, sauf la famille ferme d'une org routée vers la ferme.
    - **La ferme** ne prend que ce qu'elle PEUT servir (21/10/2026) : la famille ferme
      d'une org routée vers elle, ou d'une org qui a déposé SA clé — elle ne tourne
      que sur la clé de l'org. Un travail d'une org non routée sans clé, qu'elle
      prenait pour l'arrêter aussitôt (un échec définitif pour un travail que la
      boucle aurait servi), ATTEND, sans brûler de tentative ; et `runner_arme` ne le
      promet pas servi."""
    routee = _org_routee_ferme(alias)
    return (f"(CASE WHEN %s THEN ({famille_ferme} AND ({routee} OR "
            f"{_cle_d_org_deposee(alias)})) ELSE NOT ({famille_ferme} AND {routee}) END)")


def _touch_platform_worker_presence(worker_sub: str, depot: Optional[str],
                                    org_ids: Optional[list] = None,
                                    ferme: bool = False) -> None:
    """Marque la présence d'un worker de PLATEFORME — SA PROPRE connexion,
    courte, committée avant que `claim_next_job` n'ouvre sa transaction de
    réservation.

    ⚠️ **C'est ICI, et seulement ici, que `runner_platform_workers` s'écrit**
    (17/09/2026, revue oto cd) — PAS dans `verify_worker_secret` (lecture pure
    depuis ce lot). Deux raisons de choisir ce point plutôt que l'authentification :
    un worker à jeton d'ORG (`OTO_RUNNER_ARMED=1`, oto-runner) sonde `claim_next_job`
    sans jamais passer par `verify_worker_secret`, réservé aux workers de
    PLATEFORME (préfixe `otow_`) — une écriture posée côté auth resterait
    invisible pour ces workers-là, et `runner_arme`/`no_runner_armed` les
    verrait toujours absents. Et l'`INSERT … ON CONFLICT` ci-dessous CRÉE la
    ligne si elle n'existe pas encore (`ON CONFLICT DO UPDATE`, avec la fenêtre
    en `WHERE`), quand un `UPDATE` seul ne réagirait jamais à une ligne absente
    — le cas exact d'un worker qui sonde avant d'avoir jamais été vu.
    `runner_platform_depots`, elle, est keyée `(worker_sub, depot)` : c'est une
    ligne PAR dépôt.

    ⚠️ **Un worker FILTRÉ (`org_ids`, 25/09/2026) note sa famille AVEC SA PORTÉE**
    (`<famille>@org:<id>`, une ligne par org servie), jamais nue : noté nu, un worker
    d'essai seul sur une famille la ferait lire « servie » par TOUTES les orgs, qui
    poseraient des agents qu'il ne prendra jamais — exactement ce que
    `no_runner_armed` existe pour empêcher. `runner_arme(org)` ne compte une famille
    portée que pour les orgs qu'elle nomme. Sans DDL : `depot` est un TEXT.

    ⚠️ **Un worker de FERME (`ferme`, 29/09/2026) marque sa présence** (`#ferme`
    entre la famille et la portée) : pour une org routée vers la ferme
    (`OPTION_FERME`), seule une présence marquée rend sa famille servie."""
    with _connect() as conn:
        conn.execute(
            f"""
            INSERT INTO runner_platform_workers (worker_sub, last_seen_at)
                 VALUES (%s, NOW())
            ON CONFLICT (worker_sub) DO UPDATE
               SET last_seen_at = NOW()
             WHERE runner_platform_workers.last_seen_at
                   < NOW() - interval '{_PRESENCE_GRANULARITE_S} seconds'
            """,
            (worker_sub,),
        )
        # La présence PAR FAMILLE — ce que `runner_arme` rend en `families`.
        # Seules les familles du catalogue se notent : `provider` est une
        # chaîne libre, et un dépôt que rien ne route n'a rien à promettre.
        from ..runner_models import FAMILLE_RECETTE, FAMILLES, FAMILLES_PRIVEES
        # ⚠️ Une famille PRIVÉE ne se note qu'avec sa portée `@org:` : nue, elle se
        # lirait servie par toutes les orgs. Le claim sans `org_ids` est déjà refusé
        # (`private_family_without_org_ids`) ; ce second verrou tient l'écriture.
        # La famille `recette` (agents-recettes, sans modèle) se note aussi : c'est elle
        # que la pose d'un agent-recette exige servie (`_declencheur_recette`).
        if ((depot in FAMILLES and (org_ids or depot not in FAMILLES_PRIVEES))
                or depot == FAMILLE_RECETTE):
            base = f"{depot}{_MARQUE_FERME}" if ferme else depot
            depots = ([f"{base}{_PORTEE_ORG}{int(o)}" for o in org_ids]
                      if org_ids else [base])
            for cle in depots:
                conn.execute(
                    f"""
                    INSERT INTO runner_platform_depots (worker_sub, depot, last_seen_at)
                         VALUES (%s, %s, NOW())
                    ON CONFLICT (worker_sub, depot) DO UPDATE
                       SET last_seen_at = NOW()
                     WHERE runner_platform_depots.last_seen_at
                           < NOW() - interval '{_PRESENCE_GRANULARITE_S} seconds'
                    """,
                    (worker_sub, cle),
                )


# L'intervalle du ménage quand la file est vide (`claim_next_job`), par org sondée.
_MENAGE_S = 30
_menage_passe: dict[Optional[int], float] = {}
_menage_verrou = threading.Lock()


def _menage_du(org_id: Optional[int]) -> bool:
    """Le ménage d'une file vide est-il dû ? Le répondre oui l'inscrit : deux workers
    qui sondent ensemble ne le paient qu'une fois. Par process : c'est une borne de
    charge, pas une exclusion, le faire deux fois reste sans effet."""
    intervalle = float(os.environ.get("OTO_RUNNER_MENAGE_S", _MENAGE_S))
    maintenant = time.monotonic()
    with _menage_verrou:
        passe = _menage_passe.get(org_id)
        if passe is not None and maintenant - passe < intervalle:
            return False
        _menage_passe[org_id] = maintenant
        return True


def _du_travail_en_vue(conn, org_id: Optional[int], orgs: Optional[list]) -> bool:
    """Y a-t-il un travail à prendre, quel que soit le worker ? Une lecture sur
    `idx_runner_jobs_live`. Elle ne décide pas qui le prend : un `True` mène à la prise,
    qui garde toutes ses gardes, et un travail réservé à un autre worker ne fait que
    rendre ce sondage aussi coûteux qu'avant. ⚠️ Mêmes prédicats que la prise sur le
    statut, le bail et les tentatives : un `False` ici ne doit jamais cacher un travail
    qu'elle aurait servi."""
    row = conn.execute(
        """
        SELECT EXISTS (
            SELECT 1 FROM runner_jobs rj
             WHERE (%s::bigint IS NULL OR rj.org_id = %s) AND rj.due_at <= NOW()
               AND (%s::bigint[] IS NULL OR rj.org_id = ANY(%s::bigint[]))
               AND rj.status IN ('pending', 'claimed')
               AND (rj.status = 'pending' OR rj.lease_until < NOW())
               AND rj.attempts < rj.max_attempts
        ) AS en_vue
        """,
        (org_id, org_id, orgs, orgs),
    ).fetchone()
    return bool(row["en_vue"])


#: L'âge au-delà duquel une échéance n'est plus une nouvelle (`marques_des_travaux_dus`).
#: Large devant l'aller-retour entre une réservation vide et l'attente qui la suit.
_MARQUE_RECENTE_S = 60


def marques_des_travaux_dus() -> list[dict]:
    """Par (org, famille), l'échéance la plus récente des travaux en attente et DUS, en
    microsecondes : `[{org_id, famille, marque}]`. Ce que surveille un worker en attente
    (`runner_veille`) ; ne dit pas qui peut prendre le travail.

    ⚠️ Seulement les échéances de la dernière minute : la lecture se répète tant qu'un
    worker attend, et un arriéré ne doit pas être relu à chaque fois — il n'apprend rien,
    la réservation qui a précédé l'attente l'a déjà jugé."""
    with _connect() as conn:
        rows = conn.execute(
            """
            SELECT rj.org_id, rj.payload->>'model_family' AS famille,
                   (EXTRACT(EPOCH FROM MAX(rj.due_at)) * 1000000)::bigint AS marque
              FROM runner_jobs rj
             WHERE rj.status = 'pending' AND rj.attempts < rj.max_attempts
               AND rj.due_at <= NOW() AND rj.due_at > NOW() - make_interval(secs => %s)
             GROUP BY 1, 2
            """, (_MARQUE_RECENTE_S,)).fetchall()
    return [dict(r) for r in rows]


def claim_next_job(org_id: Optional[int], worker_sub: str,
                   lease_seconds: int = _LEASE_DEFAULT_S,
                   depot: Optional[str] = None,
                   famille_seule: bool = False,
                   org_ids: Optional[list] = None,
                   ferme: bool = False,
                   porteur: Optional[str] = None,
                   sonde: bool = False) -> Optional[dict]:
    """Le prochain job, bail posé — ou None (file vide).

    ⚠️ `sonde` : le worker SONDE le forfait d'un travail servi en pause
    (`forfait_sonde`) — une pause plus vieille que `user_subscriptions.VERIFICATION_S`,
    et dont la fenêtre est inconnue, ne le freine plus
    (`user_subscriptions.pause_en_vigueur`) : la sonde tranchera.

    ⚠️ `depot` = le dépôt de clé que le worker nomme, c'est-à-dire la FAMILLE de
    modèles qu'il sait servir (`runner_models`). Il ne réserve que les travaux de
    cette famille ET ceux qui n'en portent aucune — un travail sans famille est
    servi par n'importe qui, sur son propre modèle, comme avant le 12/09/2026.
    Sans dépôt, il ne prend QUE les travaux sans famille : un worker qui ne dit
    pas ce qu'il sert ne reçoit jamais un modèle qu'il ne saurait pas appeler.

    ⚠️ `famille_seule` (13/09/2026) : le worker ne prend QUE les travaux de sa
    famille — jamais ceux qui n'en portent aucune. C'est ce que demande un worker
    qui ne tient AUCUNE clé de modèle à lui (`org_key_only` côté capacité) : un
    travail sans famille est celui d'un agent posé sans modèle, que les workers
    existants servent sur LEUR modèle. Le prendre lui ferait changer de
    fournisseur en silence — et, faute de clé de plateforme, échouer. Sans ce
    filtre, ouvrir un pool Anthropic « clés clients seules » aurait volé et cassé
    les agents historiques des organisations qui n'ont pas déposé de clé.

    Marque d'abord `failed` les épaves (bail mort + tentatives épuisées) : elles
    deviennent VISIBLES au lieu d'être re-servies pour rien. Sur une file vide, ce
    ménage ne passe qu'une fois par `OTO_RUNNER_MENAGE_S` (30 s) : le sondage à vide ne
    coûte qu'une lecture.

    ⚠️ `org_id=None` = **worker de PLATEFORME** : il sert toutes les
    organisations, selon la part équitable ci-dessous. Ce n'est pas
    une garde retirée — un worker n'a jamais eu de droit propre : ce qu'il
    reçoit avec le travail est un jeton délégué au nom du DEMANDEUR, borné au
    bail. Le filtre par org venait de ce que la capacité était déclarée pour un
    membre d'organisation, ce qui imposait un worker par client.

    ⚠️ PART ÉQUITABLE (27/10/2026) : l'ordre n'est plus `due_at` seul (FIFO
    global, où une org qui enfilait deux mille travaux faisait attendre toutes les
    autres). D'abord l'org qui a le MOINS de travaux en vol (bail vivant) dans la
    FAMILLE du travail, puis le plus ancien dû. Aucune borne : une org seule à
    attendre prend toutes les places.

    - **Par pool** : la charge se compte par `(org, famille)`. Chaque famille est un
      pool de capacité distinct (clé de plateforme, abonnement `*_subscription`,
      ferme) ; une org qui remplit les abonnements de ses membres n'a rien pris aux
      workers de clé, et n'y passe pas derrière les autres.
    - **Par org, pas par tenant** : la part est celle de l'org qui paie et attend.
      Le tenant ne règle rien dans la file (aucun réglage par tenant, convention
      gardée par `tests/test_tenant_ne_s_etend_plus.py`) ; un regroupement par
      tenant ferait d'un gros tenant une seule part face à une org isolée.
    - **Coût** : la charge (`charge`) est calculée UNE fois par réservation, sur les
      seules lignes vivantes (`idx_runner_jobs_live`), puis jointe. Une sous-requête
      corrélée dans l'`ORDER BY` la recomptait pour CHAQUE ligne éligible —
      quadratique en rafale (banc : `tests/test_runner_jobs_index_vivant.py`).

    `org_ids` (25/09/2026) : le worker ne réserve QUE les travaux de ces orgs — pour
    essayer un moteur sur une organisation avant de le donner au parc. `None` = toutes,
    comme avant. Il RESTREINT, il n'élargit jamais : un appelant scopé à son org
    (`org_id`) ne voit que l'intersection. Seule la PRISE est filtrée ; les épaves et les
    périmés de toutes les orgs se constatent toujours au sondage (à vide, au plus une fois
    par `OTO_RUNNER_MENAGE_S`).

    `ferme` (29/09/2026) : le worker est un exécutant de la FERME Claude Code. Un
    travail de la famille `FAMILLE_FERME` d'une org routée vers la ferme
    (`OPTION_FERME`) n'est réservé QUE par lui : tout autre worker ne le voit plus,
    et il attend plutôt que de retomber sur la boucle. Lui ne réserve que ce qu'il peut
    servir : ceux-là, et la famille ferme d'une org qui a déposé SA clé (21/10/2026,
    `_servi_par_ce_worker`).

    `porteur` (10/10/2026) : ne réserver QUE les travaux de ce porteur (`runner_jobs.sub`).
    C'est la garde d'un claim par un MEMBRE d'org (jeton d'API, pas un secret de
    machine) : le travail réservé revient avec un jeton de délégation AU NOM de son
    porteur (`capabilities/runner_jobs._delegue`), et un membre qui réservait le travail
    d'un collègue recevait donc un jeton qui agit en son nom. En SQL, dans la prise :
    filtrer après coup laisserait le travail d'autrui `claimed` par lui. `None` = tout
    porteur — le worker de PLATEFORME seul. Un travail sans porteur (`sub` NULL) n'est
    jamais pris sous ce filtre. Seule la PRISE est filtrée, comme `org_ids`."""
    if org_id is None:
        # Le SONDAGE vaut présence, HORS de la transaction de réservation
        # ci-dessous (oto-backend, lot perf 17/09/2026, mesuré par oto cd :
        # `runner_platform_workers` ne porte QU'UNE ligne — les 12 unités
        # `oto-runner@N` partagent un seul secret — et un upsert de présence
        # posé ICI, dans la même transaction que le `FOR UPDATE SKIP LOCKED`,
        # tenait le verrou de cette ligne pendant TOUTE la réservation : les
        # 12 workers passaient un par un. Sa propre connexion, courte,
        # committée avant que la réservation ne commence.
        _touch_platform_worker_presence(worker_sub, depot, org_ids, ferme)
    with _connect() as conn:
        if org_id is not None:
            conn.execute(
                """
                INSERT INTO runner_workers (org_id, worker_sub, last_seen_at)
                     VALUES (%s, %s, NOW())
                ON CONFLICT (org_id, worker_sub)
                  DO UPDATE SET last_seen_at = NOW()
                """,
                (org_id, worker_sub),
            )
        # ⚠️ Le sondage à VIDE ne coûte qu'une lecture (31/10/2026). Douze workers
        # sondent toutes les 15 s : ~69 000 sondages par jour, presque tous sur une
        # file vide, payaient chacun le ménage ci-dessous et la grosse prise. Dès
        # qu'un travail est en vue, RIEN ne change : le ménage passe avant la prise,
        # et un travail périmé ne peut donc pas partir. À vide, il passe toutes les
        # `_MENAGE_S` secondes : une épave se constate alors un peu plus tard, sans
        # que personne n'attende après elle.
        orgs = [int(o) for o in org_ids] if org_ids else None
        en_vue = _du_travail_en_vue(conn, org_id, orgs)
        if en_vue or _menage_du(org_id):
            conn.execute(
                """
                UPDATE runner_jobs
                   SET status = 'failed', finished_at = NOW(),
                       last_error = COALESCE(last_error, '') ||
                                    ' [bail expiré, tentatives épuisées]'
                 WHERE (%s::bigint IS NULL OR org_id = %s) AND status = 'claimed'
                   AND lease_until < NOW() AND attempts >= max_attempts
                """,
                (org_id, org_id),
            )
            # ⚠️ Ce qui a trop attendu PÉRIME, avant d'être servi (12/09/2026). Un
            # travail déclenché par un webhook porte sa fraîcheur dans sa charge
            # (`_perime_apres_s`, posé par `enqueue_job`) : au-delà, il ne part plus.
            #
            # Sans ça, un lissage devient un ARRIÉRÉ — une rafale retardée se
            # déverserait le lendemain, et un agent traiterait un événement d'hier
            # comme s'il venait d'arriver. C'est exactement la faute que les
            # occurrences programmées ont payée (#814) : « une veille quotidienne
            # exécutée treize jours plus tard ne rend pas un résultat en retard, elle
            # rend un résultat FAUX ».
            #
            # `expired` et non `failed` : ce travail n'a jamais tourné. Et ici plutôt
            # que dans une boucle de fond, pour la même raison que les épaves
            # ci-dessus — le sondage est le seul rendez-vous garanti.
            conn.execute(
                """
                UPDATE runner_jobs
                   SET status = 'expired', finished_at = NOW(),
                       last_error = 'livraison périmée : le travail a attendu plus '
                                    'longtemps que la fraîcheur déclarée par son '
                                    'déclencheur. Un événement traité trop tard rend '
                                    'un résultat faux, pas un résultat tardif.'
                 WHERE (%s::bigint IS NULL OR org_id = %s) AND status = 'pending'
                   AND payload ? '_perime_apres_s'
                   AND created_at + make_interval(
                           secs => (payload->>'_perime_apres_s')::int) < NOW()
                """,
                (org_id, org_id),
            )
        if not en_vue:
            return None
        # ⚠️ Un `start` dont le run lié est CLOS se sert SANS run : le worker lit
        # `run_id` absent comme « ouvre un run neuf », et reprendrait sinon un fil
        # clos dont l'historique tient des lignes déjà libérées. La clôture se lit
        # du FAIT `run_finish` (`_run_closure`, la vérité de `run_closed_at`) : il
        # s'inscrit en tâche de fond APRÈS la réponse, donc pas lisible au
        # `complete` qui suit — ici, backoff ou bail mort lui ont laissé le temps.
        # Sans fait inscrit, rien n'est détaché. Jamais un `continue` (il EST la
        # reprise d'un fil), jamais un bail repris sur un run ouvert. La trace
        # (`_CHAMP_PLATEFORME`) s'écrit dans la MÊME écriture que le détachement.
        from .usage import _run_closure
        abonnement = _abonnement_personnel(depot)
        if abonnement:
            # Point de sauvegarde, et non un rollback : la connexion peut être
            # PARTAGÉE avec un appelant (`_emprunt_partage`), dont une annulation
            # entière déferait aussi les écritures. Seule la prise se défait.
            conn.execute("SAVEPOINT prise_abonnement")
        frag = _fragments_abonnement(abonnement, sonde)
        de_la_famille_ferme = f"rj.payload->>'model_family' IS NOT DISTINCT FROM '{FAMILLE_FERME}'"
        # Ce qu'un travail doit tenir pour être pris par CE worker : le même filtre pour
        # choisir l'organisation (`tete`) et le travail (`pris`), avec les mêmes paramètres.
        prenable = f"""(%s::bigint IS NULL OR rj.org_id = %s) AND rj.due_at <= NOW()
                   AND (%s::bigint[] IS NULL OR rj.org_id = ANY(%s::bigint[]))
                   -- Un membre ne réserve que SES travaux (voir `porteur`).
                   AND (%s::text IS NULL OR rj.sub = %s)
                   -- Org SUSPENDUE (`org_suspension`) : ses travaux restent en file,
                   -- intacts, et ne sont pas réservés. Ils repartent à la levée.
                   AND NOT EXISTS (SELECT 1 FROM orgs o_susp WHERE o_susp.id = rj.org_id
                                    AND o_susp.suspended_at IS NOT NULL)
                   -- ⚠️ La forme `status IN (...) AND (status = 'pending' OR ...)`
                   -- n'est pas cosmétique : le `OR` nu d'avant (17/09/2026, cf.
                   -- oto-backend#deadlock) empêchait le planificateur de se limiter
                   -- à l'index partiel `idx_runner_jobs_live` — il ne peut se
                   -- restreindre à un index PARTIEL que si le WHERE IMPLIQUE son
                   -- prédicat, et une disjonction sur DEUX statuts écrite sans le
                   -- dire explicitement ne le prouve pas au planificateur.
                   AND rj.status IN ('pending', 'claimed')
                   AND (rj.status = 'pending' OR rj.lease_until < NOW())
                   AND rj.attempts < rj.max_attempts
                   -- ⚠️ `''` et jamais NULL pour « aucun dépôt » : `= ''` rend
                   -- FAUX, `= NULL` rend INCONNU. Même tri dans cette forme,
                   -- mais la première réécriture qui NIE la clause (`NOT …`)
                   -- ferait de l'inconnu une exclusion muette.
                   -- ⚠️ La négation porte sur le BOOLÉEN `famille_seule`, jamais
                   -- sur la clause de famille : un worker « famille seule » perd
                   -- les travaux sans famille, et rien d'autre ne bouge. (Pas de
                   -- marqueur de paramètre dans ce commentaire : psycopg les compte
                   -- aussi dans les commentaires SQL.)
                   AND (rj.payload->>'model_family' = %s
                        OR (rj.payload->>'model_family' IS NULL AND NOT %s))
                   -- La famille ferme d'une org routée vers la ferme : à un worker
                   -- de ferme, qui ne prend que ce qu'il peut servir
                   -- (`_servi_par_ce_worker`).
                   AND {_servi_par_ce_worker("rj", de_la_famille_ferme)}
                   {frag['clause_abonnement']}"""
        params_prenable = (org_id, org_id, orgs, orgs, porteur, porteur, depot or "",
                           bool(famille_seule), bool(ferme))
        row = conn.execute(
            f"""
            -- ⚠️ PART ÉQUITABLE (27/10/2026, docstring) : la charge en vol de chaque
            -- (org, famille), calculée UNE fois — MATERIALIZED, jamais recalculée par
            -- ligne candidate. Ses prédicats impliquent celui de `idx_runner_jobs_live`
            -- (même forme `status IN (...)` que la prise) : elle ne lit que les lignes
            -- vivantes, jamais l'historique.
            WITH charge AS MATERIALIZED (
                SELECT org_id, payload->>'model_family' AS famille, COUNT(*) AS n
                  FROM runner_jobs
                 WHERE status IN ('pending', 'claimed')
                   AND status = 'claimed' AND lease_until >= NOW()
                 GROUP BY 1, 2
            ), tete AS MATERIALIZED (
                -- ⚠️ PART ÉQUITABLE : QUELLE org (et quelle famille) est servie. D'abord
                -- la moins chargée dans cette famille (aucune ligne dans `charge` = rien
                -- en vol), puis celle dont le travail prenable est le plus ancien dû.
                -- Aucune priorité à la main ici : elle ne joue pas entre organisations.
                SELECT rj.org_id, rj.payload->>'model_family' AS famille FROM runner_jobs rj
                {frag['jointure_pret']}
                LEFT JOIN charge c
                       ON c.org_id = rj.org_id
                      AND c.famille IS NOT DISTINCT FROM rj.payload->>'model_family'
                 WHERE {prenable}
                 ORDER BY COALESCE(c.n, 0), rj.due_at
                   FOR UPDATE OF rj SKIP LOCKED
                 LIMIT 1
            ), pris AS (
                -- QUEL travail de cette org : un travail LANCÉ À LA MAIN par une personne
                -- (22/12/2026, marqueur posé par le serveur seul) avant son arriéré, puis
                -- le plus ancien dû. Borne : un travail programmé que la main a doublé
                -- MANUELS_DEVANT_MAX fois (`CHAMP_DEPASSE`) passe avant elle.
                -- ⚠️ `OF rj` : seul le travail se verrouille. Sans lui, en abonnement,
                -- `FOR UPDATE` viserait aussi le prêteur, côté nullable d'une jointure
                -- externe : refusé par PostgreSQL (le prêteur se tranche à
                -- `_deja_en_vol`). Les CTE ne sont pas re-verrouillées.
                SELECT rj.id, rj.kind, rj.run_id{frag['colonnes_forfait']}
                  FROM tete
                  JOIN runner_jobs rj
                    ON rj.org_id = tete.org_id
                   AND rj.payload->>'model_family' IS NOT DISTINCT FROM tete.famille
                {frag['jointure_pret']}
                 WHERE {prenable}
                 ORDER BY CASE WHEN COALESCE((rj.payload->>'{CHAMP_DEPASSE}')::int, 0)
                                    >= {MANUELS_DEVANT_MAX} THEN 0
                               WHEN rj.payload ? '{CHAMP_LANCE_PAR}' THEN 1
                               ELSE 2 END,
                          rj.due_at
                   FOR UPDATE OF rj SKIP LOCKED
                 LIMIT 1
            ), clos AS (
                -- Le DERNIER `run_start` du run, et sa clôture : même lecture que
                -- `run_closed_at` (une clôture antérieure à l'ouverture ne compte pas).
                SELECT f.created_at AS a
                  FROM pris
                  JOIN tool_calls s ON s.tool = 'run_start' AND s.run_id = pris.run_id
                  {_run_closure("s")}
                 WHERE pris.kind = 'start'
                 ORDER BY s.created_at DESC
                 LIMIT 1
            )
            UPDATE runner_jobs j
               SET status = 'claimed', claimed_by = %s, attempts = j.attempts + 1,
                   claimed_at = NOW(),
                   lease_until = NOW() + make_interval(secs => %s),
                   run_id  = CASE WHEN clos.a IS NULL THEN j.run_id END,
                   payload = {frag['charge_prise']}
              FROM pris LEFT JOIN clos ON TRUE
             WHERE j.id = pris.id
            RETURNING j.id, j.kind, j.run_id, j.payload, j.attempts, j.max_attempts,
                      j.lease_until, j.sub, j.org_id{frag['retour_preteur']}
            """,
            (*params_prenable, *params_prenable, worker_sub, int(lease_seconds)),
        ).fetchone()
        row = dict(row) if row else None
        if abonnement:
            preteur = row.pop("_preteur", None) if row else None
            compte = row.pop("_compte", None) if row else None
            if row and _deja_en_vol(conn, row):
                # Un autre worker a pris, AU MÊME INSTANT, un autre travail servi par
                # le MÊME abonnement (le même demandeur, ou le même prêteur du pool).
                # Cette prise-ci se défait : le travail retourne `pending`, sa
                # tentative n'est pas comptée, et il repartira au sondage suivant —
                # sur un autre prêteur s'il y en a un de libre.
                conn.execute("ROLLBACK TO SAVEPOINT prise_abonnement")
                row = None
            elif row and compte is not None:
                # Les tourniquets : ce COMPTE passe en DERNIER — parmi les comptes de
                # son titulaire (voie personnelle), et, prêté, dans toutes les orgs
                # auxquelles il l'est (un forfait, une file d'attente).
                conn.execute("UPDATE user_model_subscriptions SET servi_at = NOW() "
                             "WHERE id = %s", (compte,))
                if preteur:
                    conn.execute(
                        "UPDATE user_model_subscription_loans SET servi_at = NOW() "
                        "WHERE subscription_id = %s", (compte,))
            conn.execute("RELEASE SAVEPOINT prise_abonnement")
        if row and CHAMP_LANCE_PAR in (row.get("payload") or {}):
            _noter_le_depasse(conn, row)
    return row


def _noter_le_depasse(conn, pris: dict) -> None:
    """Le travail `pris`, lancé à la main, est passé devant : UNE marque au plus ancien
    travail programmé dû avant lui, de son org et de sa famille, qui n'a pas encore son
    compte (`CHAMP_DEPASSE`). Un travail compté mais pas servable (abonnement occupé) ne
    retient donc pas les marques des suivants."""
    conn.execute(
        f"""
        UPDATE runner_jobs
           SET payload = jsonb_set(payload, '{{{CHAMP_DEPASSE}}}', to_jsonb(
                   COALESCE((payload->>'{CHAMP_DEPASSE}')::int, 0) + 1))
         WHERE id = (
               SELECT p.id FROM runner_jobs p, runner_jobs m
                WHERE m.id = %s AND p.org_id = m.org_id AND p.status = 'pending'
                  AND p.due_at < m.due_at AND NOT p.payload ? '{CHAMP_LANCE_PAR}'
                  AND p.payload->>'model_family'
                      IS NOT DISTINCT FROM m.payload->>'model_family'
                  AND COALESCE((p.payload->>'{CHAMP_DEPASSE}')::int, 0)
                      < {MANUELS_DEVANT_MAX}
                ORDER BY p.due_at, p.id
                LIMIT 1
                  FOR UPDATE OF p SKIP LOCKED)
        """,
        (pris["id"],))


#: ────────────────────────────────────────────────────────────────────────────
#: REPLI PLAFOND → clé API (OTO-130, 27/09/2026)
#:
#: Un travail d'ABONNEMENT dont le SEUL obstacle est un PLAFOND de consommation
#: (`paused_limit`, échéance FUTURE) — par défaut jamais `needs_login`/`disconnected`
#: (la personne doit se reconnecter ; voir « QUAND » plus bas pour l'élargissement,
#: sous l'interrupteur d'instance), jamais un pool VIDE (personne ne prête, ce n'est
#: pas une pause, c'est une absence) — peut REJOUER sur la clé de modèle API de son
#: org, au même tier, plutôt qu'attendre la réinitialisation du forfait. Ça déplace
#: une dépense réelle d'un abonnement
#: personnel gratuit vers des jetons facturés à l'org : **décision produit,
#: assumée, jamais silencieuse** — chaque repli s'écrit dans la charge du
#: travail (`_plateforme.repli`), au même endroit que le rapport de forfait.
#:
#: ⚠️ **Narrowly ciblé sur CE cas** : un travail qui attend parce que personne ne
#: dessert la famille, ou parce que le propriétaire doit se reconnecter,
#: continue d'ATTENDRE — ce module ne touche à rien d'autre.
#:
#: Décisions du 28/09/2026 (revue de #1086) :
#: - le repli se RÈGLE par org ; sans réglage, c'est le défaut de l'INSTANCE
#:   (`org_subscription_pool.repli_api_par_defaut`, 08/10/2026 : fermé sauf instance
#:   qui le déclare) — il exige toujours la clé déposée par l'org ;
#: - il ne part que d'un forfait RÉELLEMENT épuisé, ou dont le seuil de l'org du
#:   TRAVAIL est dépassé (`_pause_pour_l_org`) — la pause est portée par la
#:   personne, et le seuil plus serré d'une autre org ne fait pas payer celle-ci ;
#: - il est BORNÉ : un plafond de jetons par run (`REPLI_MAX_TOKENS`, sauf plafond
#:   déclaré par l'agent) et un seul repli en vol par forfait, comme le chemin
#:   abonnement (`_deja_en_vol`) ;
#: - même modèle, même palier : Opus reste Opus — sauf cible choisie par
#:   l'org (« VERS QUEL MODÈLE » plus bas).
#:
#: SECONDE manière de dire « je paie » (19/11/2026, `docs/repli-cle-plateforme.md`) :
#: le réglage d'org `repli_cle_plateforme`, posé par un org_admin, sur une instance
#: qui le PERMET (`org_subscription_pool.repli_cle_plateforme_permis`, fermé par
#: défaut). Il ne remplace pas la règle ci-dessus, il en ajoute une porte, aussi
#: explicite que la clé déposée :
#: - il CHOISIT LE PAYEUR, pas le repli : `repli_api` (ou le défaut de l'instance)
#:   reste la porte « se replier ou attendre », et fermée, rien ne replie ;
#: - il ne sert qu'une org SANS clé déposée : une org qui a la sienne paie sur elle
#:   (même illisible au coffre : elle paie déjà son fournisseur, elle ne bascule pas) ;
#: - la clé de plateforme qu'il ouvre est la clé PARTAGÉE REFACTURÉE, celle que la
#:   remise sert déjà, estampillée et réglée tour par tour à l'org
#:   (`capabilities.runner_jobs._avec_cle`, `meter_usage`) — jamais la clé
#:   d'environnement d'un worker, que rien ne mesure. Une org à qui la clé partagée
#:   n'est pas ACCORDÉE attend, comme avant ;
#: - même cas étroit, mêmes bornes, même stamp : le payeur s'écrit dans
#:   `_plateforme.repli.payeur` (`PAYEUR_CLE_ORG` | `PAYEUR_CLE_PLATEFORME`).
#:
#: QUAND se replier (22/11/2026, `docs/repli-cle-plateforme.md` §Quand se replier) : le
#: réglage d'org `repli_quand`, posé par un org_admin, et LU SEULEMENT sur une instance
#: qui permet le repli sur la clé de plateforme (`repli_cle_plateforme_permis`, décision
#: du 15/12/2026). Interrupteur éteint, `_jointures_de_repli` ne lit pas la colonne,
#: et chaque clause se réduit à la règle ci-dessus, à l'identique ; aucun garde neuf,
#: aucun mot neuf dans le stamp. Allumé : `plafond` (le défaut, et toute org qui n'a rien
#: réglé) est la règle ci-dessus ; `plafond_ou_deconnexion` ÉLARGIT le seul cas
#: déclencheur — ni la porte, ni le payeur, ni les bornes :
#: - voie personnelle : l'abonnement du demandeur ouvert ici est AUSSI repliable quand il
#:   est `needs_login` ou `disconnected` (`_deconnecte` : sandbox posé, depuis
#:   `DECONNEXION_TENUE_S`) ;
#: - voie du pool : au moins un prêteur vivant, et CHACUN en pause pour l'org OU
#:   déconnecté — un pool mélangé plafond + déconnexion se replie ;
#: - sans mode réglé, un demandeur SANS abonnement ouvert ici n'a que le pool (il
#:   complète) : quand aucun prêteur ne peut servir, c'est ce pool que le repli remplace
#:   (`voiep`), au lieu de la voie personnelle où il n'a rien.
#: Restent en ATTENTE : un pool sans prêteur, un demandeur sans abonnement hors de ce
#: dernier cas, `repli_api` fermé, une org sans payeur. Et, interrupteur allumé, un
#: modèle ÉTEINT par l'org (`orgs.disabled_models`) — celui du travail ou celui
#: d'arrivée — ne se replie jamais (`_modeles_allumes`), quel que soit le réglage.
#: Une déconnexion se stampe (`_plateforme.repli.cause = CAUSE_DECONNEXION`,
#: `reason = signed_out`) ; un plafond garde le stamp d'avant, mot pour mot.
#:
#: VERS QUEL MODÈLE (22/12/2026, même document §Vers quel modèle) : le réglage d'org
#: `repli_modeles`, sous le même interrupteur d'instance. Un modèle d'abonnement sans choix
#: suit la règle ci-dessus ; un choix l'envoie au modèle OpenRouter nommé. Une même org
#: peut donc replier Opus chez l'un et Haiku chez l'autre : un worker ne lit que les
#: travaux dont l'ARRIVÉE est servie par son dépôt (`_ARRIVEE_PERMISE`), avant la limite
#: comme à la prise. Cible éteinte, dans une région écartée ou retirée du catalogue : le
#: travail attend, jamais un autre modèle.
#: ────────────────────────────────────────────────────────────────────────────

#: QUI PAIE un repli — les mots mêmes du payeur d'un travail conclu
#: (`result.paye_par`, `jetons_des_travaux`). Seul `PAYEUR_CLE_PLATEFORME` s'écrit, dans
#: `_plateforme.repli.payeur`, à la prise : un repli sans `payeur` (sur la clé de l'org,
#: le stamp d'avant, inchangé) se lit `PAYEUR_CLE_ORG`.
PAYEUR_CLE_ORG = "cle_org"
PAYEUR_CLE_PLATEFORME = "cle_plateforme"
PAYEURS_DE_REPLI = (PAYEUR_CLE_ORG, PAYEUR_CLE_PLATEFORME)


def payeur_du_repli(repli: Optional[dict]) -> Optional[str]:
    """Le payeur stampé d'un repli (`_plateforme.repli`), `PAYEUR_CLE_ORG` pour un repli
    d'avant le champ ; None si ce n'est pas un repli."""
    if not isinstance(repli, dict):
        return None
    return repli.get("payeur") or PAYEUR_CLE_ORG


#: POURQUOI un travail s'est replié (22/11/2026). Seul `CAUSE_DECONNEXION` s'écrit, dans
#: `_plateforme.repli.cause`, à la prise : un repli au plafond garde le stamp d'avant,
#: mot pour mot (sans `cause`, il se lit `CAUSE_PLAFOND`) — comme le payeur.
CAUSE_PLAFOND = "plafond"
CAUSE_DECONNEXION = "deconnexion"


def cause_du_repli(repli: Optional[dict]) -> Optional[str]:
    """La cause stampée d'un repli (`_plateforme.repli`), `CAUSE_PLAFOND` pour un repli
    sans le champ ; None si ce n'est pas un repli."""
    if not isinstance(repli, dict):
        return None
    return repli.get("cause") or CAUSE_PLAFOND


#: Le plafond de jetons d'un run replié, quand son agent n'en déclare pas. Mesuré en
#: prod le 28/09/2026 sur 30 jours de runs finis : `claude-sonnet-5` médiane 12 360,
#: p90 33 271, max 50 831 jetons ; le run le plus lourd, toutes familles, 481 206
#: (`mistral-small-2603`). 500 000 laisse dix fois le plus gros run Claude observé et
#: coupe une boucle qui s'emballe avant qu'elle ne coûte plus que quelques dollars à
#: l'org — qui n'a rien demandé de plus que « ne pas attendre ». L'agent s'arrête à
#: la fin du tour qui l'atteint (`stopped=max_tokens`).
REPLI_MAX_TOKENS = 500_000

#: Les clés de charge que la prise d'un repli réécrit, et que `defaire_le_repli` rend
#: telles qu'avant : le modèle, sa famille, ce que le catalogue attache au modèle
#: (`runner_models.charge`), et le plafond de jetons.
_CHARGE_DU_MODELE = ("model", "model_family", "effort", "max_output_tokens",
                     "providers", "max_tokens")


def _pause_pour_l_org(ab: str, org: str, seuil_defaut_pct: int) -> str:
    """SQL : l'abonnement `ab` est-il en pause POUR l'org `org` — plafond à échéance
    future, et forfait épuisé (refus du fournisseur) ou usage au-delà du seuil de
    CETTE org (`_abonnement.seuil`, relu ici : le plafond perso borné à
    `LIMITE_PERSO_MAX`, sinon celui de l'org, sinon le défaut) ? Toujours vrai ou faux, jamais NULL : un
    `bool_and` lirait un NULL comme un « oui » (une échéance ou une cause absentes).

    Une pause sans cause (écrite avant la révision `0025`) n'ouvre rien.

    ⚠️ Jamais `sonde` : le repli lit la pause STOCKÉE, quel que soit le worker. Une pause
    ancienne qu'une sonde revérifiera reste une pause pour le repli (22/10/2026)."""
    return f"""COALESCE(
        {user_subscriptions.pause_en_vigueur(ab)}
        AND ({ab}.limit_epuise
             OR {ab}.limit_utilisation >= (CASE
                    WHEN {ab}.limite_pct IS NOT NULL
                    THEN LEAST({ab}.limite_pct, {int(user_subscriptions.LIMITE_PERSO_MAX)})
                    ELSE COALESCE((SELECT lim.limite_pct FROM org_model_subscription_limits lim
                                    WHERE lim.org_id = {org} AND lim.famille = {ab}.famille),
                                  {int(seuil_defaut_pct)})
                    END) / 100.0),
        false)"""


def _forfait_de_repli(rj: str, voie: str) -> str:
    """SQL : le FORFAIT qu'un repli remplace — celui du demandeur en voie personnelle,
    le pool de l'org en voie du pool (`voie` = l'alias de la voie du REPLI, `voiep`).
    Un seul repli en vol par forfait."""
    return (f"({rj}.payload->>'model_family') || ':' || CASE WHEN {voie}.actif "
            f"THEN 'org:' || {rj}.org_id ELSE 'sub:' || {rj}.sub END")


#: Combien de temps un abonnement doit être resté déconnecté (ou à reconnecter) avant
#: qu'un travail se replie à cause de lui (`plafond_ou_deconnexion`, 22/11/2026). Le
#: repli PAYE des jetons : un `needs_login` écrit le temps d'un jeton qui se renouvelle,
#: ou une déconnexion défaite dans la minute, ne doit pas acheter un run. ⚠️ L'horloge
#: est `updated_at` : toute écriture de la ligne la rajeunit — le sens sûr (le repli
#: attend un peu plus), comme `pause_en_vigueur`.
DECONNEXION_TENUE_S = 600


def _deconnecte(ab: str) -> str:
    """SQL : l'abonnement `ab` est-il DÉCONNECTÉ pour le repli — `needs_login` ou
    `disconnected`, un sandbox posé (une ligne sans sandbox n'a jamais été connectée :
    rien à reconnecter, la lecture de `_abonnement.reparable`), et depuis au moins
    `DECONNEXION_TENUE_S` ? Toujours vrai ou faux, jamais NULL (lu sous `bool_and`)."""
    return (f"COALESCE({ab}.statut IN ('{user_subscriptions.A_RECONNECTER}', "
            f"'{user_subscriptions.DECONNECTE}') AND {ab}.sandbox_id IS NOT NULL "
            f"AND {ab}.updated_at <= NOW() - make_interval(secs => "
            f"{int(DECONNEXION_TENUE_S)}), false)")


def _quand_se_replier(deconnexion: bool) -> str:
    """SQL : la lecture `quand` — ce que l'org a choisi (`repli_quand`) et si elle a
    réglé un MODE. ⚠️ Interrupteur d'instance ÉTEINT (`deconnexion` faux) : deux
    constantes, la colonne n'est pas lue — un réglage resté posé est ignoré, et chaque
    clause de `_jointures_de_repli` se réduit à celle d'avant."""
    from .org_subscription_pool import REPLI_AUSSI_DECONNECTE
    if not deconnexion:
        return "CROSS JOIN LATERAL (SELECT FALSE AS deconnexion, FALSE AS mode_regle) quand"
    return f"""CROSS JOIN LATERAL (
             SELECT COALESCE(bool_or(q.repli_quand = '{REPLI_AUSSI_DECONNECTE}'), FALSE)
                        AS deconnexion,
                    COALESCE(bool_or(q.mode IS NOT NULL), FALSE) AS mode_regle
               FROM org_model_subscription_modes q
              WHERE q.org_id = rj.org_id AND q.famille = {_FAMILLE_RJ}
            ) quand"""


def _jointures_de_repli(seuil_defaut_pct: int, deconnexion: bool) -> str:
    """Les lectures qui décident si un travail `rj` est repliable, et POURQUOI — la même
    dans la liste des candidats et dans la prise, qui la revérifie (une seule écriture) :

    - `modep` : sa voie, la même que la réservation (`_par_le_pool`, jamais `sonde`) ;
    - `quand` : ce que l'org a choisi (`repli_quand`, 22/11/2026), lu seulement si
      `deconnexion` (l'instance le permet, `repli_cle_plateforme_permis`) ;
    - `perso` : voie personnelle, les comptes du demandeur ouverts ICI (`_ouvert_ici`),
      aucun ne pouvant servir : en pause pour l'org du travail (`_pause_pour_l_org`) —
      ou, si l'org l'a choisi, déconnecté (`_deconnecte`) — au moins un, les autres en
      pause ou hors service ;
    - `voiep` : la voie du REPLI — celle de la réservation, plus un cas, sous
      `plafond_ou_deconnexion` seulement : sans mode réglé, le pool COMPLÈTE, et un
      demandeur SANS abonnement ouvert ici n'a que lui. Quand aucun prêteur ne peut
      servir, la réservation le renvoie sur une voie personnelle où il n'a rien ; le
      repli, lui, remplace le pool qu'il aurait emprunté ;
    - `pool` : voie du pool, au moins un prêt VIVANT, et CHACUN en pause pour l'org — ou,
      si l'org l'a choisi, en pause OU déconnecté.

    Chaque lecture rend sa `cause` (`CAUSE_PLAFOND` exactement quand la règle d'avant
    tient, `CAUSE_DECONNEXION` sinon) et son échéance (`reset_at`, NULL pour une
    déconnexion, qui n'en a pas). Repliable = l'une des deux rend une ligne
    (`_REPLIABLE`).

    ⚠️ `quand.deconnexion` faux (interrupteur éteint, ou réglage `plafond`) : chaque
    clause se réduit À L'IDENTIQUE à celle d'avant — `voiep` vaut `modep`, la cause est
    toujours `CAUSE_PLAFOND`, et une pause porte toujours son échéance (elle est future,
    `pause_en_vigueur`) — d'où un même ensemble de travaux repliables, et la même
    échéance."""
    from .org_subscription_pool import PRET_VIVANT
    pause = _pause_pour_l_org("ab", "rj.org_id", seuil_defaut_pct)
    return f"""
      LEFT JOIN LATERAL (SELECT {_par_le_pool()} AS actif) modep ON TRUE
      {_quand_se_replier(deconnexion)}
      LEFT JOIN LATERAL (
             -- Les COMPTES du demandeur ouverts ici (18/12/2026) : repliable seulement
             -- quand AUCUN ne peut servir — au moins un en pause pour l'org (ou, si
             -- l'org l'a choisi, déconnecté), et chacun des autres en pause, à
             -- reconnecter ou déconnecté. Un compte libre ou simplement occupé fait
             -- ATTENDRE le travail : il le servira. Pour un seul compte, la règle
             -- d'avant à l'identique.
             SELECT CASE WHEN bool_or(e.pause)
                         THEN MIN(e.limit_reset_at) FILTER (WHERE e.pause) END AS reset_at,
                    CASE WHEN bool_or(e.pause) THEN '{CAUSE_PLAFOND}'
                         ELSE '{CAUSE_DECONNEXION}' END AS cause
               FROM (SELECT ab.limit_reset_at, {pause} AS pause,
                            {_deconnecte("ab")} AS deconnecte,
                            COALESCE(ab.statut IN ('{user_subscriptions.A_RECONNECTER}',
                                                   '{user_subscriptions.DECONNECTE}'),
                                     false) AS hors_service
                       FROM user_model_subscriptions ab
                      WHERE NOT modep.actif AND ab.sub = rj.sub
                        AND ab.famille = {_FAMILLE_RJ}
                        AND {_ouvert_ici("ab")}) e
             HAVING bool_or(e.pause OR (quand.deconnexion AND e.deconnecte))
                AND bool_and(e.pause OR e.hors_service
                             OR (quand.deconnexion AND e.deconnecte))
            ) perso ON TRUE
      CROSS JOIN LATERAL (
             SELECT modep.actif
                    OR (quand.deconnexion AND NOT quand.mode_regle
                        AND rj.org_id IS NOT NULL
                        AND NOT EXISTS (
                                SELECT 1 FROM user_model_subscriptions propre
                                 WHERE propre.sub = rj.sub
                                   AND propre.famille = {_FAMILLE_RJ}
                                   AND {_ouvert_ici("propre")}))
                        AS actif
            ) voiep
      LEFT JOIN LATERAL (
             SELECT CASE WHEN bool_and(e.pause) THEN MAX(e.limit_reset_at) END AS reset_at,
                    CASE WHEN bool_and(e.pause) THEN '{CAUSE_PLAFOND}'
                         ELSE '{CAUSE_DECONNEXION}' END AS cause
               FROM (SELECT ab.limit_reset_at, {pause} AS pause,
                            {_deconnecte("ab")} AS deconnecte
                       FROM user_model_subscription_loans l
                       {PRET_VIVANT}
                      WHERE voiep.actif AND l.org_id = rj.org_id
                        AND l.famille = {_FAMILLE_RJ}) e
             HAVING COUNT(*) > 0
                AND bool_and(e.pause OR (quand.deconnexion AND e.deconnecte))
            ) pool ON TRUE"""


#: Le travail est repliable (`_jointures_de_repli`), pourquoi, et l'échéance qui l'a
#: déclenché — trois lectures des mêmes jointures, pour les candidats et la prise.
_REPLIABLE = "(perso.cause IS NOT NULL OR pool.cause IS NOT NULL)"
_CAUSE = "COALESCE(perso.cause, pool.cause)"
_ECHEANCE = "COALESCE(perso.reset_at, pool.reset_at)"


def _modeles_allumes(vers: str) -> str:
    """SQL : l'org du travail `rj` n'a éteint (`orgs.disabled_models`, #1778) ni le
    modèle du travail, ni son modèle d'ARRIVÉE (`vers`, une expression SQL). Un modèle
    éteint s'arrête, il ne se replie jamais : rerouté, un `sub:*` éteint tournerait sur
    un modèle allumé ; replié vers un modèle éteint, le travail serait arrêté à la remise
    (`_avec_cle`) au lieu d'attendre.

    ⚠️ Lu seulement sous l'interrupteur d'instance (`repli_cle_plateforme_permis`) :
    éteint, le repli est celui d'avant, à l'identique (décision du 15/12/2026). Lu AVANT
    la limite des candidats, comme le reste de ce qui décide : trente travaux d'une org
    au modèle d'arrivée éteint cacheraient sinon ceux d'une org qui peut replier.

    `orgs.claude_plans_only` éteint tout Claude payé à l'usage : un repli au même palier
    attend, un repli vers un modèle d'un autre fabricant passe. Les ids sont écrits en
    toutes lettres (constantes du catalogue) et `vers` n'apparaît qu'UNE fois : la prise le
    passe en paramètre (`%s`)."""
    payants = ", ".join(f"'{i}'" for i in runner_models.claude_payants())
    eteints = (f"(o_et.disabled_models || CASE WHEN o_et.claude_plans_only "
               f"THEN ARRAY[{payants}]::text[] ELSE ARRAY[]::text[] END)")
    return f"""NOT EXISTS (SELECT 1 FROM orgs o_et
                      WHERE o_et.id = rj.org_id
                        AND (rj.payload->>'model' = ANY({eteints})
                             OR {vers} = ANY({eteints})))"""


#: Le modèle que le CLI d'abonnement écrit sur un message qu'il FABRIQUE — un refus de
#: plafond, une session perdue : un texte, aucun jeton, aucun modèle n'a répondu.
_MODELE_FABRIQUE = "<synthetic>"

#: La clé de `_plateforme` d'une relance automatique dont le travail d'origine (sa valeur)
#: avait COMMENCÉ (`enqueue_job(relance_de=…)`).
_CLE_COMMENCE = "deja_commence"


def _a_commence(job_id: int, conn=None) -> bool:
    """Ce travail a-t-il commencé (`_rien_commence`) ? Introuvable : réputé commencé."""
    sql = f"SELECT {_rien_commence()} AS rien FROM runner_jobs rj WHERE rj.id = %s"
    if conn is not None:
        row = conn.execute(sql, (int(job_id),)).fetchone()
    else:
        with _connect() as c:
            row = c.execute(sql, (int(job_id),)).fetchone()
    return not (row and row["rien"])


def _rien_commence() -> str:
    """Le travail `rj` n'a encore RIEN FAIT : un run commencé sur Claude attend Claude, le
    repli vers un modèle choisi ne prend que les autres. Un run commencé sur le modèle de
    repli, lui, peut être défait et rejoué (docs/runner-et-automatisations.md).

    « Commencé » = un appel d'outil, ou un tour où le modèle a rendu quelque chose. Lu de ce
    que le serveur a ENREGISTRÉ, jamais de la présence d'un `run_id` : le travail qui
    découvre le plafond en porte déjà un. Tous les runs du travail comptent, celui en cours
    et les détachés (`runs_detaches`) : une prise rendue sans avoir tourné a pu détacher un
    run qui, lui, avait agi. Chacun doit PROUVER qu'il n'a rien fait, sinon il est réputé
    commencé :
    - aucun appel au journal, hors l'ouverture et la clôture que le worker pose lui-même ;
    - un fil lisible depuis son PREMIER message (`seq` 1 : une purge l'aurait emporté) ;
    - dans ce fil, l'ordre et les messages fabriqués par le CLI, rien d'autre ;
    - une clôture au journal : un run encore ouvert a peut-être un worker vivant dessus,
      qui agirait APRÈS la prise.

    Un travail sans aucun run n'a rien commencé : `bind_run` précède tout appel au modèle.
    Sauf la relance automatique d'un travail commencé, qui le porte (`_CLE_COMMENCE`).
    Les preuves se cherchent par clé (`idx_tool_calls_run`, `run_messages (run_id, seq)`,
    la clôture par `idx_tool_calls_run_finish_ref`), la moins chère d'abord."""
    from .usage import _run_closure
    return f"""NOT COALESCE(rj.payload->'{_CHAMP_PLATEFORME}' ? '{_CLE_COMMENCE}', FALSE)
               AND NOT EXISTS (
                   SELECT 1 FROM (
                       SELECT rj.run_id AS id WHERE rj.run_id IS NOT NULL
                       UNION ALL
                       SELECT d->>'run_id' FROM jsonb_array_elements(
                           rj.payload->'{_CHAMP_PLATEFORME}'->'runs_detaches') d) r
                    WHERE EXISTS (SELECT 1 FROM tool_calls a
                                   WHERE a.run_id = r.id AND a.kind = 'mcp'
                                     AND a.tool NOT IN ('run_start', 'run_finish'))
                       OR NOT EXISTS (SELECT 1 FROM run_messages m
                                       WHERE m.run_id = r.id AND m.seq = 1)
                       OR EXISTS (SELECT 1 FROM run_messages m
                                   WHERE m.run_id = r.id AND m.role <> 'user'
                                     AND (m.role <> 'assistant'
                                          OR m.provider_raw->>'model'
                                             IS DISTINCT FROM '{_MODELE_FABRIQUE}'))
                       OR NOT EXISTS (SELECT 1 FROM tool_calls s {_run_closure("s")}
                                       WHERE s.tool = 'run_start' AND s.run_id = r.id
                                         AND f.created_at IS NOT NULL))"""


def _a_choisir_sql() -> str:
    """`modeles_eteints.a_choisir` en SQL, pour l'org du travail `rj` : sa clé Anthropic
    déposée, et aucun admin qui ait choisi le modèle."""
    return f"""EXISTS (SELECT 1 FROM connector_credentials k_ch
                           WHERE k_ch.entity_type = 'org'
                             AND k_ch.entity_id = rj.org_id::text
                             AND k_ch.connector = 'anthropic' AND k_ch.account = '')
               AND NOT EXISTS (SELECT 1 FROM orgs o_ch WHERE o_ch.id = rj.org_id
                    AND '{modeles_eteints.A_CHOISIR}' = ANY(o_ch.chosen_models))"""


def _remplacant_sql() -> str:
    """Ce qui prend la place du modèle à choisir (`modeles_eteints.sans_choix`)."""
    return f"""CASE WHEN EXISTS (SELECT 1 FROM orgs o_av WHERE o_av.id = rj.org_id
                      AND '{modeles_eteints.D_AVANT}' = ANY(o_av.disabled_models))
                   THEN '{modeles_eteints.ORDINAIRE}'
                   ELSE '{modeles_eteints.D_AVANT}' END"""


#: Le modèle d'ARRIVÉE du travail `rj` : la cible que l'org a choisie pour son modèle, sinon
#: le même palier chez Anthropic (`%s`, `runner_models.repli_au_meme_palier` en JSON).
_ARRIVEE = f"""CROSS JOIN LATERAL (
             SELECT CASE WHEN brut.modele = '{modeles_eteints.A_CHOISIR}'
                          AND {_a_choisir_sql()}
                         THEN {_remplacant_sql()}
                         ELSE brut.modele END AS modele
               FROM (SELECT COALESCE(reg_m.repli_modeles ->> (rj.payload->>'model'),
                                     %s::jsonb ->> (rj.payload->>'model')) AS modele) brut
            ) arrivee"""

#: L'arrivée est servie par le dépôt du worker, et permise chez l'org (22/12/2026) — la
#: même écriture pour les candidats, avant leur limite, et pour la prise, qui la revérifie :
#: - elle est dans la liste attendue (`%s`) : chez les candidats, toutes les arrivées du
#:   dépôt (`runner_models.arrivees_de_repli`) ; à la prise, le SEUL modèle décidé — un
#:   admin qui a changé la cible entre les deux gagne. Une cible retirée du catalogue n'est
#:   dans aucune liste ;
#: - vers un modèle CHOISI, seul un `start` qui n'a rien commencé (`_rien_commence`, ajouté
#:   par `_clauses_d_arrivee`) : un `continue` poursuit un fil de Claude, et un run commencé
#:   ne se rejoue pas ailleurs. Les deux attendent leur abonnement ;
#: - ni elle ni le modèle du travail n'est éteint (`_modeles_allumes`) ;
#: - elle ne tourne pas en Chine (`%s`, `runner_models.MODELES_EN_CHINE`) pour une org qui
#:   l'a écartée (`orgs.allow_cn_models`, la règle de `_modele.region_bloquee`).
#: ⚠️ Lue seulement sous l'interrupteur d'instance (`repli_cle_plateforme_permis`) :
#: éteint, la colonne n'est pas lue et le repli est celui d'avant.
_ARRIVEE_PERMISE = f"""
               AND arrivee.modele = ANY(%s::text[])
               AND {_modeles_allumes("arrivee.modele")}
               AND NOT EXISTS (SELECT 1 FROM orgs o_rg
                                WHERE o_rg.id = rj.org_id AND NOT o_rg.allow_cn_models
                                  AND arrivee.modele = ANY(%s::text[]))"""


def _clauses_d_arrivee(attendus: Iterable[str],
                       famille: str) -> tuple[str, list, str, list]:
    """`_ARRIVEE` et `_ARRIVEE_PERMISE`, chacune avec ses paramètres, pour une arrivée
    parmi `attendus`, de la famille `famille`. Au même palier, le SQL d'avant, à
    l'identique : il ne lit ni le fil ni le journal."""
    permise = _ARRIVEE_PERMISE
    if famille != runner_models.FAMILLE_DE_REPLI_PAR_DEFAUT:
        permise += f"""
               AND rj.kind = 'start'
               AND {_rien_commence()}"""
    return (_ARRIVEE, [json.dumps(runner_models.repli_au_meme_palier())],
            permise, [list(attendus), list(runner_models.MODELES_EN_CHINE)])


def _vers_un_choix(repli: str) -> str:
    """Le stamp `repli` (SQL) est celui d'un repli vers un modèle CHOISI par l'org : son
    arrivée n'est pas chez Anthropic. Lu sur `to_family`, que tout stamp porte ; un stamp
    absent rend FAUX. `charge_sans_repli` lit la même règle."""
    return (f"COALESCE({repli}->>'to_family' "
            f"<> '{runner_models.FAMILLE_DE_REPLI_PAR_DEFAUT}', FALSE)")


def _runs_detaches_au_changement(p: str, run: str, tentative: str, raison: str,
                                 replie: bool, sauf: str = "NULL") -> str:
    """`{runs_detaches: […]}` (ou `{}`) quand la charge `p` d'un travail va CHANGER de
    modèle : le run en cours (`run`, s'il y en a un) y entre, celui qu'on rattache (`sauf`)
    en sort, et chaque run encore sans `charge` reçoit celle qu'on quitte. Sans elle,
    « Continuer » un de ces runs le poursuivrait sous le modèle d'ARRIVÉE du travail
    (`modele_du_run`) — un fil au format d'un fournisseur rejoué chez un autre.
    Un paramètre : `_CHARGE_DU_MODELE`."""
    ailleurs = f"COALESCE({p}->'_plateforme'->'runs_detaches', '[]'::jsonb)"
    return f"""COALESCE((
        SELECT jsonb_build_object('runs_detaches', jsonb_agg(
                   CASE WHEN e ? 'charge' THEN e ELSE e || quittee.c END ORDER BY rang))
          FROM jsonb_array_elements({ailleurs} || CASE
                   WHEN {run} IS NULL OR {ailleurs}
                        @> jsonb_build_array(jsonb_build_object('run_id', {run}))
                   THEN '[]'::jsonb
                   ELSE jsonb_build_array(jsonb_build_object(
                       'run_id', {run}, 'tentative', {tentative},
                       'raison', '{raison}', 'a', NOW())) END)
               WITH ORDINALITY AS t(e, rang),
               (SELECT jsonb_build_object('charge', COALESCE(
                           jsonb_object_agg(k, v), '{{}}'::jsonb)
                           {", 'repli', TRUE" if replie else ""}) AS c
                  FROM jsonb_each({p}) AS q(k, v) WHERE k = ANY(%s::text[])) quittee
         WHERE e->>'run_id' IS DISTINCT FROM {sauf}
        HAVING COUNT(*) > 0), '{{}}'::jsonb)"""


_REPLI_EN_VOL = """SELECT 1 FROM runner_jobs vol
                    WHERE vol.status = 'claimed' AND vol.lease_until > NOW()
                      AND vol.payload->'_plateforme'->'repli'->>'forfait' = {forfait}"""


#: Ce que l'org a CHOISI pour le repli d'un travail `rj`, et si elle a déposé une clé
#: du dépôt d'arrivée (`%s`) : `reg_m` = sa ligne de réglage (ou NULL), `reg.deposee` =
#: la PRÉSENCE de la ligne du coffre — la même lecture que `pool_au_plafond`. Lue par
#: les candidats et par la prise, qui la revérifie pour le payeur plateforme.
_REGLAGE_DE_REPLI = """
      LEFT JOIN org_model_subscription_modes reg_m
             ON reg_m.org_id = rj.org_id
            AND reg_m.famille = rj.payload->>'model_family'
      LEFT JOIN LATERAL (
             SELECT EXISTS (SELECT 1 FROM connector_credentials c
                             WHERE c.entity_type = 'org'
                               AND c.entity_id = rj.org_id::text
                               AND c.connector = %s) AS deposee
            ) reg ON TRUE"""


def _cle_ok_pour_repli(org_id: int, famille: str) -> bool:
    """Le repli est-il payable **par l'ORG elle-même** ? Sa propre clé déposée,
    et RIEN d'autre : pas le barreau tenant, pas la clé de plateforme, pas la clé
    d'environnement du worker.

    ⚠️ Cette règle ne s'est PAS assouplie le 19/11/2026. Le repli sur la clé de
    plateforme (`PAYEUR_CLE_PLATEFORME`) est une AUTRE porte, avec son propre « je
    paie » explicite (le réglage `repli_cle_plateforme`, sur une instance qui le
    permet) et sa propre lecture — celle de la remise, injectée dans
    `repli_disponible` par la capacité. Cette fonction-ci ne répond toujours qu'à
    « l'org paie-t-elle sur SA clé ? ».

    ⚠️ C'est la règle la plus STRICTE du dépôt, et c'est délibéré. La cascade
    ordinaire (`access.walk_cascade`) sert un travail que l'org a demandé sur un
    modèle qu'elle a choisi ; ici le travail avait choisi un ABONNEMENT — gratuit
    pour l'org — et c'est NOUS qui le déplaçons vers des jetons facturés. Déplacer
    une dépense vers quelqu'un qui ne l'a pas demandée, ce serait le faire payer
    sans qu'il ait rien signé : seule une org qui a posé SA clé a dit « je paie
    mes jetons ». Sans clé d'org, le travail continue d'ATTENDRE la
    réinitialisation du forfait — le comportement d'avant, jamais un échec dur.

    ⚠️ Ne PAS lire `runner.org_key_required` ici (ce qu'une première version
    faisait) : ce réglage est à `false` par défaut, et « non exigée » y veut dire
    « la clé d'env du worker fera l'affaire » — c'est-à-dire, sur ce chemin, que
    la plateforme paierait le repli de toutes les orgs sans clé. Le réglage
    répond à « qui peut tourner ? », cette fonction à « qui PAIE ? ».

    ⚠️ **La MÊME lecture que la REMISE** (`capabilities._cle_de_modele`), et non la
    simple présence de la ligne (`has_credential`, qui ne DÉCHIFFRE pas). Les deux
    divergent sans qu'aucune course ne soit en jeu : un coffre qui ne rend pas la
    clé — master key indisponible au boot, ligne illisible — laisse la LIGNE en
    place et fait pourtant rendre `None` à la remise. Or la remise, dans ce cas,
    **retombe sur la clé de la plateforme** (son propre commentaire le dit). On
    aurait donc rerouté un travail en jurant que l'org paie, pour nous le faire
    payer, silencieusement : le défaut même que ce lot ferme, rentré par l'autre
    porte. Ce qui DÉCIDE doit être ce qui SERT.

    Recopié plutôt qu'importé : le sens unique des 4 couches (ADR 0004) interdit à
    `db` de remonter vers `capabilities`. Vérifié AVANT la prise : rerouter vers un
    dépôt qui arrêterait ensuite le travail romprait la promesse « jamais un échec
    dur »."""
    from .. import credentials_store, providers
    c = providers.connector_for_provider(famille)
    if not c or c.kind != "credential":
        return False
    try:
        ligne = credentials_store.get_credential_with_meta("org", str(org_id), famille)
    except Exception:
        logger.warning("clé `%s` illisible pour l'org %s — repli refusé, le travail "
                       "attend son forfait", famille, org_id, exc_info=True)
        return False
    return bool(ligne and ligne.get("secret"))


#: Combien de temps un refus `credit_epuise` sur la clé d'une org ferme le repli vers
#: elle (`cle_sans_credit`). Passé ce délai, UN repli retente — et s'il échoue encore,
#: il conclut tout de suite (`complete_job`) et referme la porte pour autant : au plus
#: un travail perdu par org et par fenêtre, au lieu de tous. Un travail RÉUSSI sur la
#: même famille rouvre la porte sans attendre (l'org a rechargé).
CLE_SANS_CREDIT_S = 6 * 3600


def _refus_de_credit(org: str) -> str:
    """SQL : la clé de l'org `org` (colonne ou paramètre) est connue SANS CRÉDIT sur une
    famille. Paramètres, dans l'ordre : fenêtre en secondes, famille, raison écrite par `complete_job`, famille
    (la clé du coffre), famille."""
    return f"""EXISTS (
              SELECT 1 FROM runner_jobs f
               WHERE f.org_id = {org} AND f.finished_at IS NOT NULL
                 AND f.finished_at > NOW() - make_interval(secs => %s)
                 AND f.status = 'failed'
                 AND f.payload->>'model_family' = %s
                 AND (starts_with(f.last_error, %s) OR f.last_error ~* %s)
                 AND f.payload->'_plateforme'->'cle_partagee' IS NULL
                 AND COALESCE(f.payload->'_plateforme'->'repli'->>'payeur',
                              '{PAYEUR_CLE_ORG}') = '{PAYEUR_CLE_ORG}'
                 AND NOT EXISTS (
                       SELECT 1 FROM connector_credentials k
                        WHERE k.entity_type = 'org' AND k.entity_id = f.org_id::text
                          AND k.connector = %s AND k.set_at > f.finished_at)
                 AND NOT EXISTS (
                       SELECT 1 FROM runner_jobs d
                        WHERE d.org_id = f.org_id AND d.finished_at IS NOT NULL
                          AND d.finished_at > f.finished_at
                          AND d.status = 'done'
                          AND d.payload->>'model_family' = %s
                          AND d.payload->'_plateforme'->'cle_partagee' IS NULL))"""


def _params_refus_de_credit(famille: str) -> tuple:
    return (int(CLE_SANS_CREDIT_S), famille, RAISON_CREDIT_EPUISE, _CREDIT_EPUISE_MOTIF,
            famille, famille)


def cle_sans_credit(org_id: int, famille: str) -> bool:
    """La clé de `famille` DE L'ORG est-elle connue SANS CRÉDIT ? Vrai quand un de ses
    travaux, payé par elle (ni clé partagée, ni repli payé par la plateforme), a fini
    `failed` sur un refus `credit_epuise` depuis moins de `CLE_SANS_CREDIT_S` — et
    qu'aucun travail de la même famille n'a réussi depuis, ni que la clé n'a été reposée\n    depuis (`set_at` du coffre : une clé remplacée se juge à neuf).

    22/12/2026 : une org n'avait plus de crédit Anthropic ; chaque fois que
    l'abonnement de son demandeur touchait son plafond, ses travaux se repliaient sur
    cette clé et y mouraient. Plutôt qu'un échec rapide, le travail RESTE EN FILE pour
    son abonnement : c'est ce que fait déjà une org sans clé déposée, et il tourne à la
    réinitialisation du forfait au lieu d'être perdu.

    Lit `idx_runner_jobs_conclus` (org_id, finished_at)."""
    with _connect() as conn:
        row = conn.execute(
            f"SELECT {_refus_de_credit('%s::bigint')} AS sans_credit",
            (org_id, *_params_refus_de_credit(famille))).fetchone()
    return bool(row and row["sans_credit"])


def estampiller_cle_partagee(job_id: int, worker_sub: str, depot: str,
                             mode: str) -> bool:
    """Écrit sur le travail QUI paie cette tentative : la clé PARTAGÉE `depot`,
    servie depuis le rang `mode` (`tenant` | `platform`), et le numéro de la
    tentative. C'est ce que la réservation et le règlement de chaque appel au modèle
    relisent, et la conclusion pour clore les tours
    (`capabilities.runner_jobs._clore_la_tentative`).

    ⚠️ La tentative fait partie de l'estampille : un travail re-filé puis repris
    sur la clé de SON org garderait sinon l'estampille d'avant, et serait facturé
    pour une clé qui ne l'a pas servi. Un appel ne se règle au budget que si la
    tentative estampillée est celle en cours.

    Faux si le travail n'est plus à ce worker : rien n'est alors servi."""
    with _connect() as conn:
        cur = conn.execute(
            """
            UPDATE runner_jobs j
               SET payload = jsonb_set(
                       COALESCE(j.payload, '{}'::jsonb), '{_plateforme}',
                       COALESCE(j.payload->'_plateforme', '{}'::jsonb)
                       || jsonb_build_object('cle_partagee', jsonb_build_object(
                              'depot', %s::text, 'mode', %s::text,
                              'tentative', j.attempts)))
             WHERE j.id = %s AND j.claimed_by = %s AND j.status = 'claimed'
            """,
            (depot, mode, job_id, worker_sub))
        return bool(cur.rowcount)


def tentative_en_cours(job_id: int, worker_sub: str) -> Optional[dict]:
    """La tentative en cours d'un travail réservé par ce worker : `org_id`, `sub`,
    `attempts`, son run (`run_id`), le modèle de sa charge (`model`, ou None) et l'estampille
    `cle_partagee` (ou None) — de quoi réserver et régler un appel au modèle au budget
    d'unités, au prix de CE modèle. None si le travail n'est plus à ce worker."""
    with _connect() as conn:
        row = conn.execute(
            """
            SELECT org_id, sub, attempts, run_id, payload->>'model' AS model,
                   payload->'_plateforme'->'cle_partagee' AS cle_partagee
              FROM runner_jobs
             WHERE id = %s AND claimed_by = %s AND status = 'claimed'
            """, (job_id, worker_sub)).fetchone()
    return dict(row) if row else None


def defaire_le_repli(job_id: int, worker_sub: str, raison: str,
                     delai_s: int = 60) -> bool:
    """Un travail REPLIÉ que la remise n'a finalement pas pu payer sur la clé de son
    org : on le remet EXACTEMENT comme avant le repli — son modèle d'abonnement
    retrouvé — et on le rend à la file, sans compter la tentative.

    ⚠️ Défaire le repli ET rendre à la file dans la MÊME écriture. Rendre sans
    défaire laisserait en file un travail estampillé `anthropic` : n'importe quel
    worker de cette famille le reprendrait plus tard, et si la clé de l'org n'est
    toujours pas lisible, il tournerait sur la clé d'ENVIRONNEMENT du worker — la
    nôtre. Le travail retrouve donc son `sub:*`, et redevient ce qu'il était : un
    travail qui attend la réinitialisation d'un forfait — sa charge rendue À L'OCTET
    (`charge_avant`) : ni l'effort du modèle d'arrivée, ni le plafond de jetons du
    repli ne restent sur un travail d'abonnement.

    Le RUN aussi, quand la prise l'avait détaché (`repli.run_avant`, un repli vers un
    modèle choisi) : le travail retrouve le sien, et ceux que la tentative repliée a
    ouverts restent tracés, sous le modèle qui les a fait tourner.

    Le `repli` de la charge n'est pas effacé mais DÉCLASSÉ en `repli_defait` (avec
    sa raison) : un repli tenté puis annulé est un fait d'exploitation, et l'effacer
    rendrait ce chemin invisible le jour où il se met à mordre en boucle."""
    choisi = _vers_un_choix("j.payload->'_plateforme'->'repli'")
    with _connect() as conn:
        detaches = _runs_detaches_au_changement(
            "j.payload", "j.run_id", "j.attempts", "repli_defait", True,
            sauf="(j.payload->'_plateforme'->'repli'->>'run_avant')")
        cur = conn.execute(
            f"""
            UPDATE runner_jobs j
               SET status = 'pending', claimed_by = NULL, lease_until = NULL,
                   attempts = GREATEST(j.attempts - 1, 0),
                   due_at = NOW() + make_interval(secs => %s),
                   run_id = CASE WHEN {choisi}
                                 THEN j.payload->'_plateforme'->'repli'->>'run_avant'
                                 ELSE j.run_id END,
                   payload = jsonb_set(
                       (j.payload - %s::text[])
                       || (j.payload->'_plateforme'->'repli'->'charge_avant'),
                       '{{_plateforme}}',
                       (CASE WHEN {choisi}
                             THEN (j.payload->'_plateforme') - 'runs_detaches' || {detaches}
                             ELSE j.payload->'_plateforme' END) - 'repli'
                       || jsonb_build_object('repli_defait',
                              (j.payload->'_plateforme'->'repli')
                              || jsonb_build_object('raison', %s::text,
                                                    'defait_at', to_jsonb(NOW()))))
             WHERE j.id = %s AND j.claimed_by = %s AND j.status = 'claimed'
               AND j.payload->'_plateforme'->'repli'->'charge_avant' IS NOT NULL
            """,
            (int(delai_s), list(_CHARGE_DU_MODELE), list(_CHARGE_DU_MODELE), raison,
             job_id, worker_sub))
        return bool(cur.rowcount)


def charge_sans_repli(payload: dict) -> dict:
    """La charge d'un travail, telle que DEMANDÉE : celle d'avant le repli s'il était replié
    vers un modèle choisi par l'org (22/12/2026), inchangée sinon.

    Pour qui RECOPIE la charge d'un travail fini (`medecin_agents.relancer`,
    `runner.triggers op=rerun`) : `enqueue_job` retire le stamp, et une charge recopiée repliée tournerait chez l'autre fournisseur sans
    la règle du payeur. Au même palier, la copie reste ce qu'elle était."""
    repli = (payload.get(_CHAMP_PLATEFORME) or {}).get("repli") or {}
    if repli.get("to_family") in (None, runner_models.FAMILLE_DE_REPLI_PAR_DEFAUT):
        return payload
    return {**{k: v for k, v in payload.items() if k not in _CHARGE_DU_MODELE},
            **repli["charge_avant"]}


def candidats_repli_abonnement(org_id: Optional[int], org_ids: Optional[list],
                               familles: frozenset, depot: str, seuil_defaut_pct: int,
                               limit: int = 25, ferme: bool = False,
                               plateforme: bool = False) -> list[dict]:
    """Travaux `pending` d'une famille d'ABONNEMENT que l'org PEUT replier — lecture
    SEULE, hors verrou, pour que l'appelant choisisse une cible avant le claim
    atomique (`claim_fallback_job`, qui revérifie la MÊME pause : entre les deux, une
    reconnexion a pu gagner).

    Voie personnelle : le DEMANDEUR est en pause pour l'org du travail
    (`_pause_pour_l_org`). Voie du pool (`_par_le_pool`) : au moins un prêt VIVANT, et
    TOUS ses prêteurs le sont — un mélange avec un prêteur simplement déconnecté,
    ou servable, n'est PAS un pool « en pause », et n'ouvre aucun repli (l'état du
    demandeur ne compte jamais en pool : il ne paie pas). Sur une instance qui permet
    le repli sur la clé de plateforme, et sous `plafond_ou_deconnexion` (22/11/2026), un
    abonnement déconnecté compte comme une pause, des deux côtés, et un demandeur sans
    abonnement d'une org sans mode réglé suit son pool (`_jointures_de_repli`) ; un
    prêteur SERVABLE empêche toujours le repli, un modèle éteint ou d'une région écartée
    ne se replie pas, et seuls les travaux dont l'arrivée est servie par `depot` sont lus
    (`_ARRIVEE_PERMISE`, 22/12/2026) : `depot` est donc bien le dépôt d'arrivée dont
    `deposee` lit la clé. Le candidat porte alors cette arrivée, `to_model`.

    Chaque candidat dit `deposee` : l'org a-t-elle une ligne de clé `depot` au coffre
    (sa clé paiera), ou non (seule la clé de plateforme le pourrait) ; et sa `cause`
    (`CAUSE_PLAFOND` | `CAUSE_DECONNEXION`).

    ⚠️ L'interrupteur de l'org (`repli_api`), ce qui PAIE, une clé d'org sans crédit
    (`_refus_de_credit`, sauf travail lancé à la main) et le forfait déjà en vol se
    filtrent ICI, AVANT la limite : filtrés après, vingt-cinq travaux plus anciens
    d'orgs qui ne peuvent pas payer cacheraient pour toujours celui d'une org qui le
    peut. « Ce qui paie » = la PRÉSENCE d'une clé `depot` de l'org, OU — seulement si
    `plateforme` (l'instance le permet, l'appelant a de quoi juger la clé de
    plateforme) — le réglage `repli_cle_plateforme` de l'org (19/11/2026). La clé de
    l'org se DÉCHIFFRE ensuite (`_cle_ok_pour_repli`) : la présence de la ligne ne dit
    pas que le coffre la rendra. L'ACCÈS à la clé de plateforme (l'accord, le palier
    refacturé, le prix du modèle, les crédits) se juge aussi ensuite, candidat par
    candidat (`repli_disponible`) : il passe par la cascade des clés, qui n'a pas
    d'écriture SQL. D'où DEUX lectures, chacune sous sa limite : les orgs qui paient
    sur leur clé, puis — seulement si `plateforme` — les orgs opt-in, réduites au plus
    ancien travail par forfait, demandeur et modèle (un seul repli vole par forfait).
    Un opt-in que la plateforme ne peut pas payer ne cache donc jamais une org qui paie
    sur SA clé ; il peut encore, au-delà de `limit` forfaits rejetés plus anciens,
    retarder un autre opt-in qui, lui, le pourrait. Rendus fusionnés, du plus ancien au
    plus récent.

    ⚠️ Un repli vers `FAMILLE_FERME` pour une org routée vers la ferme n'est ouvert
    qu'à un worker de ferme (`ferme`) : sinon, le repli ferait passer par la boucle
    un travail que l'org a réservé à la ferme. Et un worker de ferme ne replie que
    ce qu'il peut servir (`_servi_par_ce_worker`)."""
    from .org_subscription_pool import repli_api_par_defaut, repli_cle_plateforme_permis
    if not familles:
        return []
    vers_ferme = "TRUE" if depot == FAMILLE_FERME else "FALSE"
    # L'élargissement de `repli_quand` et le garde des modèles éteints vivent sous
    # l'interrupteur d'instance (décision du 15/12/2026) : éteint, la lecture d'avant.
    deconnexion = repli_cle_plateforme_permis()
    arrivee, arrivee_p, permise, permise_p = "", [], "", []
    to_model = " arrivee.modele AS to_model," if deconnexion else ""
    if deconnexion:
        arrivee, arrivee_p, permise, permise_p = _clauses_d_arrivee(
            runner_models.arrivees_de_repli(depot), depot)

    def lire(payeur_sql: str, enveloppe: str) -> list[dict]:
        base = f"""
            SELECT rj.id, rj.org_id, rj.sub, rj.due_at,
                   rj.payload->>'model' AS model,
                   rj.payload->>'model_family' AS model_family,
                   reg.deposee, {_CAUSE} AS cause,{to_model}
                   {_forfait_de_repli("rj", "voiep")} AS forfait
              FROM runner_jobs rj
              {_jointures_de_repli(seuil_defaut_pct, deconnexion)}
              {_REGLAGE_DE_REPLI}
              {arrivee}
             WHERE (%s::bigint IS NULL OR rj.org_id = %s)
               AND (%s::bigint[] IS NULL OR rj.org_id = ANY(%s::bigint[]))
               AND rj.status = 'pending' AND rj.due_at <= NOW()
               AND rj.attempts < rj.max_attempts
               AND rj.payload->>'model_family' = ANY(%s)
               AND {_REPLIABLE}
               {permise}
               AND COALESCE(reg_m.repli_api, %s)
               AND {payeur_sql}
               -- Une clé d'org SANS CRÉDIT ne paie pas le repli, sauf lancement à la
               -- main. Filtré AVANT la limite, une fois par org qui attend.
               AND (NOT reg.deposee OR rj.payload ? '{CHAMP_LANCE_PAR}'
                    OR rj.org_id NOT IN (
                        SELECT o.org_id
                          FROM (SELECT DISTINCT org_id FROM runner_jobs
                                 WHERE status = 'pending') o
                         WHERE {_refus_de_credit('o.org_id')}))
               AND NOT EXISTS ({_REPLI_EN_VOL.format(
                   forfait=_forfait_de_repli("rj", "voiep"))})
               AND {_servi_par_ce_worker("rj", vers_ferme)}"""
        with _connect() as conn:
            return [dict(r) for r in conn.execute(
                enveloppe.format(base=base),
                (depot, *arrivee_p, org_id, org_id, org_ids, org_ids, list(familles),
                  *permise_p, repli_api_par_defaut(), *_params_refus_de_credit(depot),
                  bool(ferme), limit)).fetchall()]

    # ⚠️ DEUX lectures, chacune sous SA limite (19/11/2026). Sous une seule, les
    # travaux d'orgs opt-in que la clé de plateforme ne peut pas payer — rejetés APRÈS
    # la limite, à chaque sondage (pas d'accord, modèle sans prix, solde…) — cachaient
    # pour toujours celui d'une org qui paie sur SA clé.
    cles = lire("reg.deposee", "{base}\n ORDER BY rj.due_at\n LIMIT %s")
    if not plateforme:
        return cles
    # Côté plateforme, un seul repli vole par forfait : on n'en garde que le plus
    # ancien par forfait, demandeur et modèle — ce qui décide de la payabilité (l'accès
    # se résout au nom du demandeur, le prix est celui du modèle replié). Trente
    # travaux d'un même forfait rejeté n'occupent donc qu'une place.
    # ⚠️ Et les places se servent À TOUR DE RÔLE entre orgs (22/12/2026) : le plus ancien
    # de chacune, puis le deuxième… Un quota atteint bloque une org entière, forfait par
    # forfait : vingt-six personnes de la même remplissaient la limite à elles seules.
    plateforme_seule = lire(
        "NOT reg.deposee AND COALESCE(reg_m.repli_cle_plateforme, FALSE)",
        "SELECT p.* FROM (SELECT DISTINCT ON (c.forfait, c.sub, c.model) c.* "
        "FROM ({base}) c ORDER BY c.forfait, c.sub, c.model, c.due_at, c.id) p "
        "ORDER BY ROW_NUMBER() OVER (PARTITION BY p.org_id ORDER BY p.due_at, p.id), "
        "p.due_at, p.id LIMIT %s")
    return sorted(cles + plateforme_seule, key=lambda r: (r["due_at"], r["id"]))


def claim_fallback_job(job_id: int, worker_sub: str, to_model: str, to_family: str,
                       seuil_defaut_pct: int,
                       lease_seconds: int = _LEASE_DEFAULT_S,
                       payeur: str = PAYEUR_CLE_ORG) -> Optional[dict]:
    """Réclame UN travail d'abonnement en pause pour le REJOUER sur `to_model`
    (famille `to_family`, une clé API) — revérifie la pause dans le WHERE de
    l'UPDATE, jamais celle lue par `candidats_repli_abonnement` : entre les deux, le
    porteur (ou le pool) a pu redevenir servable, et une reconnexion gagne toujours
    contre un repli en cours de décision.

    La revérification est la lecture même des candidats (`_jointures_de_repli`,
    `_REPLIABLE`, et, sous l'interrupteur d'instance, `repli_quand` et
    `_ARRIVEE_PERMISE`), pour TOUT payeur : un admin qui repasse à `plafond` ou change
    la cible de ce modèle, une personne qui se reconnecte, un modèle éteint, une région écartée,
    une instance qui referme l'interrupteur entre la lecture et la prise, gagnent.

    `payeur` (19/11/2026) : qui paiera le run replié, stampé dans `_plateforme.repli`
    seulement pour `PAYEUR_CLE_PLATEFORME` (un repli sur la clé de l'org garde le stamp
    d'avant, sans `payeur`). Pour `PAYEUR_CLE_PLATEFORME`, le WHERE revérifie AUSSI ce que l'org a choisi —
    `repli_api` (ou le défaut de l'instance) et `repli_cle_plateforme` toujours
    ouverts, et toujours AUCUNE clé `to_family` déposée par elle : un admin qui referme
    le réglage, ou une org qui dépose sa clé, entre la lecture et la prise, gagne. La
    permission de l'instance et l'accès à la clé partagée ont été jugés par l'appelant
    juste avant (`repli_disponible`), et la remise les rejuge.

    Réécrit la CHARGE DU MODÈLE dans la MÊME écriture que la prise
    (`runner_models.charge(to_model)` : son effort, son plafond de sortie —
    `claude-haiku-4-5` répond 400 à un effort) : tout ce qui lit le travail ensuite
    (la clé exigée, l'usage compté à la conclusion, le rapport de forfait) doit voir
    un travail `to_family` ORDINAIRE, jamais un abonnement déguisé — sans ça,
    `noter_rapport` lèverait la pause d'un abonnement qui n'a pourtant pas tourné, et
    l'usage compterait zéro jeton pour une exécution qui en a réellement consommé
    (payée par l'org). Le plafond de jetons part avec : celui que l'agent a déclaré,
    sinon `REPLI_MAX_TOKENS`.

    ⚠️ Vers un modèle CHOISI par l'org (22/12/2026), seul un travail qui n'a RIEN COMMENCÉ
    se replie (`_rien_commence`, relu ici) : un run commencé attend Claude. Et il part SANS
    son run : le fil qu'un refus y a laissé est au format de Claude (`provider_raw`), et le
    worker le rejouerait tel quel chez un autre fournisseur. Le run est détaché et tracé,
    le worker en ouvre un neuf. Au même palier, ni l'un ni l'autre, comme avant.

    Un seul repli en vol par forfait : même verrou consultatif, pris APRÈS la prise,
    et même relecture que `_deja_en_vol` — deux workers qui prennent au même instant
    deux travaux du même forfait ne se voient pas dans leurs instantanés.

    Le repli se STAMPE, jamais silencieusement : `_plateforme.repli` porte l'AVANT
    (`charge_avant`, rendue telle quelle par `defaire_le_repli`), l'APRÈS, le mode,
    le forfait, l'échéance qui a déclenché le repli et son PAYEUR — visible partout où
    `payload` l'est déjà (`runner.jobs get/list`, `op=deliveries`). Une DÉCONNEXION
    (22/11/2026) s'y dit : `cause: deconnexion`, `reason: signed_out`, `reset_at` nul ;
    un plafond garde le stamp d'avant, mot pour mot."""
    from .org_subscription_pool import repli_api_par_defaut, repli_cle_plateforme_permis
    if payeur not in PAYEURS_DE_REPLI:
        raise ValueError(f"payeur de repli hors contrat : {payeur!r}")
    charge_apres = json.dumps(runner_models.charge(to_model))
    # Vers un autre fournisseur, le run en cours se détache ; le défaire le rend.
    run_id, detaches, run_avant, detaches_p = "j.run_id", "'{}'::jsonb", "'{}'::jsonb", []
    if to_family != runner_models.FAMILLE_DE_REPLI_PAR_DEFAUT:
        run_id = "NULL"
        detaches = _runs_detaches_au_changement(
            "cible.payload", "cible.run_id", "cible.attempts", "repli", False)
        run_avant = "jsonb_build_object('run_avant', cible.run_id)"
        detaches_p = [list(_CHARGE_DU_MODELE)]
    deconnexion = repli_cle_plateforme_permis()
    arrivee, arrivee_p, permise, permise_p = "", [], "", []
    if deconnexion:
        arrivee, arrivee_p, permise, permise_p = _clauses_d_arrivee(
            {to_model} & set(runner_models.arrivees_de_repli(to_family)), to_family)
    elif to_family != runner_models.FAMILLE_DE_REPLI_PAR_DEFAUT:
        return None     # l'instance a refermé depuis la lecture : aucun choix n'est lu
    with _connect() as conn:
        conn.execute("SAVEPOINT prise_repli")
        row = conn.execute(
            f"""
            WITH cible AS (
                SELECT rj.id, rj.payload, rj.run_id, rj.attempts,
                       {_ECHEANCE} AS reset_at, {_CAUSE} AS cause,
                       CASE WHEN voiep.actif THEN 'pool' ELSE 'personnel' END AS mode,
                       {_forfait_de_repli("rj", "voiep")} AS forfait
                  FROM runner_jobs rj
                  {_jointures_de_repli(seuil_defaut_pct, deconnexion)}
                  {_REGLAGE_DE_REPLI}
                  {arrivee}
                 WHERE rj.id = %s AND rj.status = 'pending' AND rj.due_at <= NOW()
                   AND rj.attempts < rj.max_attempts
                   AND {_REPLIABLE}
                   {permise}
                   AND NOT EXISTS (SELECT 1 FROM orgs o_susp WHERE o_susp.id = rj.org_id
                                    AND o_susp.suspended_at IS NOT NULL)
                   AND (%s::text <> '{PAYEUR_CLE_PLATEFORME}'
                        OR (COALESCE(reg_m.repli_api, %s)
                            AND COALESCE(reg_m.repli_cle_plateforme, FALSE)
                            AND NOT reg.deposee))
                 FOR UPDATE OF rj
            )
            UPDATE runner_jobs j
               SET status = 'claimed', claimed_by = %s, attempts = j.attempts + 1,
                   claimed_at = NOW(),
                   lease_until = NOW() + make_interval(secs => %s), run_id = {run_id},
                   payload = jsonb_set(
                       (cible.payload - %s::text[]) || %s::jsonb
                       || jsonb_build_object('max_tokens', COALESCE(
                              cible.payload->'max_tokens', to_jsonb(%s::int))),
                       '{{_plateforme}}',
                       COALESCE(cible.payload->'_plateforme', '{{}}'::jsonb)
                       || {detaches}
                       || jsonb_build_object('repli', jsonb_build_object(
                              'from_model', cible.payload->>'model',
                              'from_family', cible.payload->>'model_family',
                              'to_model', %s::text, 'to_family', %s::text,
                              'mode', cible.mode, 'forfait', cible.forfait,
                              'reason', CASE WHEN cible.cause = '{CAUSE_PLAFOND}'
                                             THEN 'paused_limit' ELSE 'signed_out' END,
                              'reset_at', to_jsonb(cible.reset_at),
                              'charge_avant', (
                                  SELECT COALESCE(jsonb_object_agg(k, v), '{{}}'::jsonb)
                                    FROM jsonb_each(cible.payload) AS e(k, v)
                                   WHERE k = ANY(%s::text[])),
                              'at', to_jsonb(NOW()))
                          -- Le payeur ne s'écrit que pour la clé de PLATEFORME : un
                          -- repli sur la clé de l'org garde le stamp d'avant, mot pour
                          -- mot (sans `payeur`, il se lit `PAYEUR_CLE_ORG`).
                          || CASE WHEN %s::text = '{PAYEUR_CLE_PLATEFORME}'
                                  THEN jsonb_build_object('payeur', %s::text)
                                  ELSE '{{}}'::jsonb END
                          -- La cause ne s'écrit que pour une DÉCONNEXION (jamais sous
                          -- l'interrupteur éteint) : un plafond garde le stamp d'avant.
                          || CASE WHEN cible.cause = '{CAUSE_DECONNEXION}'
                                  THEN jsonb_build_object('cause', cible.cause)
                                  ELSE '{{}}'::jsonb END
                          -- Le run détaché, NULL s'il n'y en avait pas : seulement vers
                          -- un modèle choisi, `defaire_le_repli` le rend.
                          || {run_avant})
                   )
              FROM cible
             WHERE j.id = cible.id
            RETURNING j.id, j.kind, j.run_id, j.payload, j.attempts, j.max_attempts,
                      j.lease_until, j.sub, j.org_id
            """,
            (to_family, *arrivee_p, job_id, *permise_p, payeur, repli_api_par_defaut(),
             worker_sub, int(lease_seconds), list(_CHARGE_DU_MODELE),
             charge_apres, REPLI_MAX_TOKENS, *detaches_p, to_model, to_family,
             list(_CHARGE_DU_MODELE), payeur, payeur),
        ).fetchone()
        row = dict(row) if row else None
        if row:
            forfait = row["payload"]["_plateforme"]["repli"]["forfait"]
            conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
                         (f"repli:{forfait}",))
            en_vol = conn.execute(
                _REPLI_EN_VOL.format(forfait="%s") + " AND vol.id <> %s LIMIT 1",
                (forfait, row["id"])).fetchone()
            if en_vol:
                # Un autre repli du MÊME forfait a été pris au même instant : celui-ci
                # se défait, tentative non comptée, et repartira au sondage suivant.
                conn.execute("ROLLBACK TO SAVEPOINT prise_repli")
                row = None
        conn.execute("RELEASE SAVEPOINT prise_repli")
    return row


def repli_disponible(org_id: Optional[int], org_ids: Optional[list], worker_sub: str,
                     depot: Optional[str], seuil_defaut_pct: int,
                     lease_seconds: int = _LEASE_DEFAULT_S,
                     ferme: bool = False,
                     plateforme_paie: Optional[Callable[[dict], bool]] = None
                     ) -> Optional[dict]:
    """Tente un repli abonnement épuisé → clé API pour le dépôt `depot` d'un worker
    de PLATEFORME (`claim_next_job` a déjà rendu `None` pour lui) : parcourt les
    candidats du PLUS ANCIEN au plus récent, s'arrête au premier repli que l'org
    PAIE et qui gagne la course du claim. `None` si rien n'est repliable — l'appelant
    continue d'ATTENDRE, jamais un échec : un candidat sans payeur, ou perdu à la
    course, est SAUTÉ, pas arrêté.

    Qui paie, candidat par candidat :
    - l'org a une ligne de clé `depot` : SA clé, déchiffrée comme à la remise
      (`_cle_ok_pour_repli`), et rien d'autre — illisible, le candidat est sauté, il
      ne bascule JAMAIS sur la clé de plateforme (l'org paie déjà son fournisseur) ;
    - elle n'en a pas, a ouvert `repli_cle_plateforme`, l'instance le permet, et
      `plateforme_paie(candidat)` (19/11/2026) : la clé de PLATEFORME. Ce jugement est
      celui de la REMISE, injecté par la capacité — la base ne remonte pas vers elle
      (ADR 0004) : la clé partagée accordée à l'org pour son demandeur, au palier
      refacturé, un worker qui mesure chaque appel, hors ferme, crédits et limite du
      jour. Ce qui DÉCIDE est ce qui SERT : décider sur moins ferait prendre un
      travail que la remise ne servirait pas, et le défaire à chaque sondage. Sans
      `plateforme_paie` (tout autre appelant), cette porte reste fermée.

    Le candidat porte `to_model` quand `plateforme_paie` le reçoit : c'est le modèle
    replié qui se refacture, pas celui de l'abonnement.

    `seuil_defaut_pct` : le plafond d'une org qui n'a rien réglé
    (`_abonnement.DEFAUT_LIMITE_PCT`), passé par la capacité — la base ne remonte
    pas vers elle (ADR 0004)."""
    from .org_subscription_pool import repli_cle_plateforme_permis
    familles = runner_models.familles_de_repli(depot)
    if not familles:
        return None
    # Lu UNE fois par sondage : une valeur illisible lève (`interrupteurs`), comme
    # `OTO_REPLI_API_PAR_DEFAUT`. Éteint, seul le même palier replie.
    permis = repli_cle_plateforme_permis()
    if not permis and depot != runner_models.FAMILLE_DE_REPLI_PAR_DEFAUT:
        return None
    plateforme = plateforme_paie is not None and permis
    for cand in candidats_repli_abonnement(org_id, org_ids, familles, depot,
                                           seuil_defaut_pct, ferme=ferme,
                                           plateforme=plateforme):
        # Interrupteur éteint, la lecture ne rend pas d'arrivée : le même palier.
        to_model = cand.get("to_model") or modeles_eteints.sans_choix(
            cand["org_id"], runner_models.repli_api(cand["model"]))
        if not to_model or runner_models.famille(to_model) != depot:
            continue
        # La clé se lit sur le dépôt d'ARRIVÉE (c'est lui qui facture), DÉCHIFFRÉE
        # comme à la remise ; l'interrupteur de l'org est déjà filtré en SQL.
        if cand["deposee"]:
            if not _cle_ok_pour_repli(cand["org_id"], depot):
                continue
            payeur = PAYEUR_CLE_ORG
        elif plateforme and plateforme_paie({**cand, "to_model": to_model}):
            payeur = PAYEUR_CLE_PLATEFORME
        else:
            continue
        row = claim_fallback_job(cand["id"], worker_sub, to_model, depot,
                                 seuil_defaut_pct, lease_seconds, payeur=payeur)
        if row:
            return row
    return None


def _lignee_de(conn, job_id: int, org_id: int, cle: str, select: str) -> Any:
    """Ce que `select` lit des travaux dont la lignée nomme `job_id` à la clé `cle`
    (`parent_job` : ses enfants ; `root_job` : toute sa chaîne), quel que soit leur
    statut — un run terminé a été payé autant qu'un run en attente.

    ⚠️ Par `idx_runner_jobs_declencheurs` (`INDEX_DECLENCHEURS`, `(org_id, due_at)`
    partiel) : `org_id` égal, le prédicat de l'index MOT POUR MOT (un travail de
    `run_now` porte toujours le `trigger_id` de son agent), et `due_at` borné par la
    NAISSANCE de l'ancêtre (`a.created_at`). Un descendant naît après lui, à
    `due_at = NOW()`, et son `due_at` n'avance jamais qu'en avant (reports, nouvelles
    tentatives) : la borne n'en perd aucun. Le `due_at` de l'ancêtre ne servirait pas —
    une nouvelle tentative le repousse APRÈS les enfants de la précédente. La lignée
    n'est qu'un filtre sur les lignes que l'index rend.

    ⚠️ Un ancêtre absent LÈVE : la lignée est écrite par le serveur et la file n'est
    pas purgée, un ancêtre introuvable est un défaut — compter zéro ouvrirait la borne."""
    descendants = f"""
              FROM runner_jobs
             WHERE org_id = %(org)s AND due_at >= a.created_at
               AND {PREDICAT_DECLENCHEUR}
               AND payload->'{CHAMP_CHAINE}'->>'{cle}' = %(job_txt)s"""
    row = conn.execute(
        f"""
        SELECT {select.format(descendants=descendants)} AS v
          FROM runner_jobs a
         WHERE a.id = %(job)s AND a.org_id = %(org)s
        """,
        {"job": int(job_id), "org": int(org_id), "job_txt": str(int(job_id))},
    ).fetchone()
    if row is None:
        raise LookupError(f"travail {job_id} introuvable dans l'org {org_id} : la lignée "
                          "d'une chaîne d'agents nomme un ancêtre qui n'existe pas")
    return row["v"]


def enfants_du_travail(job_id: int, org_id: int) -> list[str]:
    """Les agents (`trigger_id`, en texte) que le travail `job_id` a déjà lancés par
    `run_now` — un par travail enfant. Lu par la lignée que le serveur écrit
    (`CHAMP_CHAINE`), jamais par un argument de l'appel ; voie : `_lignee_de`."""
    with _connect() as conn:
        return list(_lignee_de(conn, job_id, org_id, "parent_job",
                               "ARRAY(SELECT payload->>'trigger_id' {descendants})"))


def runs_de_la_chaine(root_job: int, org_id: int) -> int:
    """Combien de runs la chaîne partie du travail `root_job` compte déjà, ce départ
    compris : lui, plus chaque travail dont la lignée le nomme pour racine. Voie :
    `_lignee_de`."""
    with _connect() as conn:
        return 1 + _lignee_de(conn, root_job, org_id, "root_job",
                              "(SELECT COUNT(*)::int {descendants})")


def charge_du_travail(job_id: int) -> Optional[dict]:
    """La charge STOCKÉE d'un travail (`payload`), ou None s'il n'existe pas — ce que la
    liste d'outils d'un travail hébergé lit à chaque appel (`outils_du_travail`). Sans
    filtre d'org : le travail est celui du jeton de la requête, pas un nom passé par
    l'appelant."""
    with _connect() as conn:
        row = conn.execute("SELECT payload FROM runner_jobs WHERE id = %s",
                           (job_id,)).fetchone()
    return row["payload"] if row else None


def agent_du_travail(job_id: int, org_id: int) -> Optional[int]:
    """L'agent hébergé (`runner_triggers.id`) dont le travail `job_id` est un run, s'il
    est de l'org `org_id` — None pour un travail enfilé à la main ou d'un passage, ou
    dont l'agent a été supprimé. Sans filtre de porteur : un run lancé à la main par un
    éditeur (`oto_trigger op=run`) tourne sous lui, et reste un run de cet agent.

    Le travail est celui du jeton de la requête, pas un nom passé par l'appelant, et le
    `trigger_id` de sa charge n'est posé que par le serveur (horloge, webhook,
    `oto_trigger op=run`) : `runner.jobs enqueue` refuse d'en recevoir un."""
    with _connect() as conn:
        row = conn.execute(
            "SELECT t.id FROM runner_jobs j JOIN runner_triggers t "
            "  ON t.id::text = j.payload->>'trigger_id' "
            "WHERE j.id = %s AND j.org_id = %s AND t.org_id = j.org_id",
            (job_id, org_id)).fetchone()
    return int(row["id"]) if row else None


def porteur_et_famille(job_id: int) -> Optional[dict]:
    """`{sub, org_id, model_family, abonnement, abonnement_id, pool, prise_le}` d'un
    travail — de quoi adresser le rapport de forfait à la conclusion (OTO-130) au COMPTE
    qui l'a SERVI (`abonnement` : le demandeur, ou le prêteur du pool ; `abonnement_id` :
    son compte, le plus ancien pour un travail pris avant la clé), et lire le plafond que
    son ORG a réglé (`_abonnement.seuil`). `prise_le` : l'instant de la prise, en texte à la
    microseconde avec son fuseau ; None pour un travail pris avant que la clé n'existe.

    Une lecture À PART, et non deux colonnes de plus au `RETURNING` de
    `complete_job` : ce retour est un contrat (`{status, run_id}`) que six bancs
    tiennent à l'octet, et l'élargir pour un à-côté ferait bouger tous ses
    lecteurs pour une famille qui n'en concerne qu'un."""
    with _connect() as conn:
        row = conn.execute(
            "SELECT sub, org_id, payload->>'model_family' AS model_family, "
            f"{_FORFAIT_SQL.format(a='runner_jobs')} AS abonnement, "
            f"{_compte_sql('runner_jobs')} AS abonnement_id, "
            f"(payload->'{_CHAMP_PLATEFORME}'->>'{_CLE_POOL}')::boolean AS pool, "
            f"payload->'{_CHAMP_PLATEFORME}'->>'{_CLE_PRISE_LE}' AS prise_le "
            "FROM runner_jobs WHERE id = %s", (job_id,)).fetchone()
    return dict(row) if row else None


def voie_prise(voie, job_id) -> bool:
    """La voie que la RÉSERVATION a écrite (`_plateforme.pool`) : `True` par le pool,
    `False` par l'abonnement du demandeur. Toute prise d'un travail d'abonnement
    l'écrit (`_fragments_abonnement`) ; absente, le travail n'a pas été pris par
    `claim_next_job` — on lève plutôt que de deviner qui paie."""
    if voie is None:
        raise RuntimeError(f"travail {job_id} : aucune voie écrite par la réservation "
                           f"(`{_CHAMP_PLATEFORME}.{_CLE_POOL}`)")
    return bool(voie)


def par_le_pool(job: dict) -> bool:
    """`voie_prise` d'un travail pris (sa charge)."""
    plateforme = (job.get("payload") or {}).get(_CHAMP_PLATEFORME) or {}
    return voie_prise(plateforme.get(_CLE_POOL), job.get("id"))


def porteur_du_forfait(job: dict) -> Optional[str]:
    """Le `sub` dont l'ABONNEMENT sert ce travail pris : celui que la réservation a
    écrit (`_plateforme.abonnement`), sinon son demandeur — la lecture Python de
    `_FORFAIT_SQL`, pour la remise du sandbox."""
    plateforme = (job.get("payload") or {}).get(_CHAMP_PLATEFORME) or {}
    return plateforme.get(_CLE_FORFAIT) or job.get("sub")


def compte_du_forfait(job: dict) -> Optional[int]:
    """Le COMPTE que la réservation a écrit pour ce travail pris
    (`_plateforme.abonnement_id`), ou None — un travail pris avant la clé : l'appelant
    lit alors le plus ancien compte du porteur (`user_subscriptions.get_subscription`
    sans `compte_id`), la lecture Python de `_compte_sql`."""
    plateforme = (job.get("payload") or {}).get(_CHAMP_PLATEFORME) or {}
    compte = plateforme.get(_CLE_COMPTE)
    return int(compte) if compte is not None else None


def _deja_en_vol(conn, pris: dict) -> bool:
    """Le COMPTE d'abonnement qui sert ce travail (`_plateforme.abonnement_id`) était-il
    déjà à sa borne, sans le compter ? Le porteur est le demandeur en mode personnel, le
    prêteur en mode pool : un seul compte pour les deux, parce qu'un bac à sable ne sait
    pas pour qui il travaille. La borne est celle de la voie PRISE : un par le pool ;
    `runs_par_compte` pour le titulaire, qu'`_en_vol` ramène à un si ce compte est
    prêté ou sert déjà le pool. Deux prises simultanées, une à soi et une du pool, n'en
    gardent donc qu'une, dans les deux ordres.

    Un prêt créé pendant que deux travaux du titulaire tournent ne les coupe pas : ils
    finissent, et rien d'autre ne part sur ce compte tant qu'il en reste un.

    ⚠️ **Pourquoi la clause `NOT EXISTS` de la réservation ne suffit pas** (mesuré
    le 21/09/2026, trois prises simultanées → deux travaux en vol) : elle lit un
    INSTANTANÉ. Deux réservations parallèles prennent chacune un travail différent
    servi par le même abonnement, et aucune ne voit la prise de l'autre — elle n'est
    pas encore committée. Même course en mode pool : deux workers choisissent le même
    prêteur, libre dans leurs deux instantanés.

    D'où le verrou consultatif, pris APRÈS la prise et BLOQUANT : les réservations
    d'un même abonnement passent une à une. La première ne voit que la sienne et
    garde ; la suivante attend le commit de la première, puis relit — en READ
    COMMITTED, chaque ordre a son instantané, donc elle VOIT la prise committée —
    et se défait si la borne est atteinte. Le verrou tombe avec la transaction : aucun
    état à nettoyer.

    Pas d'interblocage possible : la seconde tient sa ligne et attend le verrou ;
    la première tient le verrou et n'a besoin d'aucune ligne de la seconde."""
    porteur = porteur_du_forfait(pris)
    if not porteur:
        return False
    charge = pris.get("payload") or {}
    famille = charge.get("model_family")
    compte = compte_du_forfait(pris)
    if compte is None:
        # Aucun compte écrit (un travail sans org d'un demandeur sans compte, que la
        # remise arrêtera) : rien à sérialiser.
        return False
    par_le_pool = bool((charge.get(_CHAMP_PLATEFORME) or {}).get(_CLE_POOL))
    borne = 1 if par_le_pool else runs_par_compte()
    # ⚠️ DEUX verrous, toujours dans cet ordre. Le premier est celui de la version d'avant
    # les comptes, par PERSONNE : tant que les deux versions servent la même base, lui seul
    # les fait passer une à une sur un même bac à sable. À retirer dans la livraison qui
    # suit celle-ci. Le second, par COMPTE, est celui qui reste.
    for cle in (f"abonnement:{famille}:{porteur}", f"abonnement:{famille}:compte:{compte}"):
        conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (cle,))
    return conn.execute(
        f"SELECT {_en_vol('%s::bigint', '%s::text', borne=borne, sauf='%s')} AS pleine",
        (famille, compte, pris["id"]),
    ).fetchone()["pleine"]


def refuser_pour_identite(job_id: int, worker_sub: str, raison: str) -> bool:
    """Arrête DÉFINITIVEMENT un travail dont le porteur ne peut plus agir.

    ⚠️ Pas `complete_job(ok=False)` : celui-là refile avec backoff jusqu'au
    plafond de tentatives. **Une identité invalide ne se répare pas en
    réessayant** — on rejouerait trois fois le même refus, en trois fois plus de
    temps, pour le même verdict. Le seul effet serait de retarder le moment où
    quelqu'un le voit.

    ⚠️ Et surtout pas un relâchement silencieux : le travail repartirait au worker
    suivant, indéfiniment. Une file qui tourne sans jamais aboutir, et rien pour
    dire pourquoi — c'est exactement le trou de #814 sous une autre forme.

    `failed` et non `expired` : celui-ci a bien été PRIS, et il ne peut pas
    s'exécuter. `expired` dit « personne n'est venu le prendre », ce qui serait
    faux ici et enverrait chercher au mauvais endroit.
    """
    return arreter_definitivement(job_id, worker_sub, raison)


def rendre_a_la_file(job_id: int, worker_sub: str, raison: str,
                     delai_s: int = 60) -> bool:
    """Défait une prise SANS la compter : le travail retourne `pending`.

    L'inverse exact d'`arreter_definitivement`, pour un motif qui se RÉPARE sans
    toucher au travail — son demandeur doit se reconnecter à son abonnement
    (OTO-130). La réservation saute déjà ces personnes ; ceci ne sert qu'à la
    course où l'état change entre la prise et la garde. La tentative est rendue
    (`attempts - 1`) : le travail n'a rien tenté, et trois de ces courses ne
    doivent pas le tuer. La raison s'écrit quand même — un travail qui attend dit
    pourquoi."""
    with _connect() as conn:
        cur = conn.execute(
            """
            UPDATE runner_jobs
               SET status = 'pending', claimed_by = NULL, lease_until = NULL,
                   attempts = GREATEST(attempts - 1, 0),
                   due_at = NOW() + make_interval(secs => %s), last_error = %s
             WHERE id = %s AND claimed_by = %s AND status = 'claimed'
            """,
            (int(delai_s), raison, job_id, worker_sub),
        )
        return bool(cur.rowcount)


#: Combien de fois un travail de RECETTE peut être rendu à la file avant d'avoir démarré
#: (`reporter_recette`) : au-delà, il meurt `recipe_never_started` — une recette que le
#: bac à sable refuse depuis des heures ne doit pas tourner en rond sans fin.
REPORTS_RECETTE_MAX = 30
#: Les bornes du délai d'un report : jamais une relance en rafale, jamais plus de 10 min.
REPORT_DELAI_MIN_S = 5
REPORT_DELAI_MAX_S = 600


def reporter_recette(job_id: int, worker_sub: str, raison: str,
                     delai_s: int) -> Optional[dict]:
    """Rend à la file un travail de RECETTE refusé AVANT d'avoir démarré (le bac à
    sable plein, la route lourde au plafond) — sans compter la tentative.

    Un travail de recette n'a qu'UNE tentative (`enqueue_job`) : un refus de place le
    tuait alors que rien n'avait tourné. Ici, comme `rendre_a_la_file` : `pending`,
    tentative rendue, bail effacé, échéance reculée de `delai_s` (borné 5–600 s) ; et en
    plus le run lié est DÉTACHÉ (`run_id` NULL) — la reprise ouvre un run neuf, et la garde
    « jamais rejouée » du worker (un run déjà lié) ne la prend pas pour un rejeu. Le
    compte des reports vit dans la charge (`_reports`) ; au-delà de
    `REPORTS_RECETTE_MAX`, le travail échoue `recipe_never_started` avec la raison.

    Rend `{status, reports}`, ou None si ce worker ne tient pas (ou plus) ce travail."""
    delai = max(REPORT_DELAI_MIN_S, min(int(delai_s), REPORT_DELAI_MAX_S))
    with _connect() as conn:
        row = conn.execute(
            """
            UPDATE runner_jobs
               SET status = CASE WHEN COALESCE((payload->>'_reports')::int, 0) + 1 > %s
                                 THEN 'failed' ELSE 'pending' END,
                   finished_at = CASE WHEN COALESCE((payload->>'_reports')::int, 0) + 1 > %s
                                      THEN NOW() ELSE finished_at END,
                   claimed_by = NULL, lease_until = NULL, run_id = NULL,
                   attempts = GREATEST(attempts - 1, 0),
                   due_at = NOW() + make_interval(secs => %s),
                   payload = jsonb_set(payload, '{_reports}',
                       to_jsonb(COALESCE((payload->>'_reports')::int, 0) + 1)),
                   last_error = CASE WHEN COALESCE((payload->>'_reports')::int, 0) + 1 > %s
                                     THEN 'recipe_never_started: ' || %s
                                     ELSE 'deferred: ' || %s END
             WHERE id = %s AND claimed_by = %s AND status = 'claimed'
         RETURNING status, (payload->>'_reports')::int AS reports
            """,
            (REPORTS_RECETTE_MAX, REPORTS_RECETTE_MAX, delai, REPORTS_RECETTE_MAX,
             raison, raison, job_id, worker_sub),
        ).fetchone()
    return dict(row) if row else None


def tenu_par(job_id: int, worker_sub: str) -> bool:
    """Le travail est-il pris, bail courant, par ce worker ? La garde d'un rapport qui
    agit sur la connexion d'un tiers (`op=forfait`) : on ne parle que de ce qu'on tient."""
    with _connect() as conn:
        row = conn.execute(
            "SELECT 1 FROM runner_jobs WHERE id = %s AND claimed_by = %s "
            "AND status = 'claimed'", (job_id, worker_sub)).fetchone()
    return row is not None


def travaux_en_attente_d_abonnement(sub: str, famille: str) -> int:
    """Combien de travaux de cette personne attendent SA reconnexion (ou la fin de
    son plafond) — ce que l'écran annonce : « 3 travaux repartiront »."""
    with _connect() as conn:
        row = conn.execute(
            "SELECT COUNT(*) AS n FROM runner_jobs "
            "WHERE sub = %s AND status = 'pending' "
            "AND payload->>'model_family' = %s",
            (sub, famille)).fetchone()
    return int(row["n"]) if row else 0


def arreter_definitivement(job_id: int, worker_sub: str, raison: str) -> bool:
    """Le geste commun à TOUT refus qui ne se répare pas en réessayant : `failed`,
    avec sa raison écrite, scopé au claimant — jamais un retour en file.

    Extrait de `refuser_pour_identite` le 12/09/2026, quand un second motif est
    apparu : un travail dont l'org n'a pas déposé la clé de modèle qu'on exige
    (`capabilities/_cle_exigee.py`). Deux fonctions portant le même UPDATE auraient
    fini par diverger ; deux NOMS sur un seul geste disent chacun leur motif.

    ⚠️ La raison s'AJOUTE aussi à `attempt_errors`, comme un échec conclu par le
    worker (`complete_job`) : sans elle, un travail arrêté ici se lisait `failed`
    avec `attempt_errors=[]` partout où l'on lit les tentatives (`oto_trigger`,
    l'écran) — un échec définitif sans un motif."""
    with _connect() as conn:
        cur = conn.execute(
            f"""
            UPDATE runner_jobs
               SET status = 'failed', finished_at = NOW(), last_error = %s,
                   {_AJOUT_A_ATTEMPT_ERRORS}
             WHERE id = %s AND claimed_by = %s AND status = 'claimed'
            """,
            (raison, raison, job_id, worker_sub),
        )
        return bool(cur.rowcount)


def modele_du_run(run_id: str, org_id: int) -> dict:
    """Le modèle sous lequel un run a DÉMARRÉ — `{model, model_family}`, plus
    `effort`, `max_output_tokens` et `providers` s'il en portait, ou `{}`.

    Lu sur le travail `start` du run (lié par `bind_run`). Un `continue` le reprend :
    un fil ouvert sur une voie ne se poursuit pas sur une autre — la voie
    Conversations et la boucle Messages n'ont pas le même fil. `effort` et
    `max_output_tokens` (14/09/2026) suivent la MÊME règle que `model`/`model_family` :
    ceux posés au `start`, jamais recalculés depuis le catalogue courant — un catalogue
    qui changerait entre le départ et la reprise ne doit pas faire continuer le fil sur
    un autre réglage que celui sous lequel il a commencé.

    ⚠️ Les deux voyagent ENSEMBLE : le worker lève sur un effort qui raisonne sans
    plafond (oto-runner `agent_llm_openai.plafond_de_sortie`). Relire l'un sans l'autre
    faisait lever toute reprise d'un run Medium (relevé en revue le 14/09/2026).
    `providers` (22/12/2026) suit la même règle : sans les hôtes épinglés, la reprise d'un
    run OpenRouter partait chez n'importe quel hôte, à n'importe quel prix. Ceux du premier
    travail : des hôtes changés au catalogue ne sont pas des modèles contradictoires. À la
    réservation, ceux du catalogue du jour les remplacent (`runner_jobs._charge_servie`).

    ⚠️ Un run CLOS est détaché de son travail à la reprise (`claim_next_job`) : son
    `run_id` n'y figure plus. À défaut d'association courante — qui prime, comme
    avant —, le travail se retrouve par sa trace `_plateforme.runs_detaches`, dans
    CETTE org seulement. Des travaux aux modèles différents lèvent `RuntimeError` :
    en choisir un continuerait peut-être le fil sur la mauvaise voie, et `{}` le
    lancerait sur le modèle du worker. Aucun index ne couvre `payload` : la lecture
    est bornée à l'org, et ne sert que « Continuer ». Une trace qui porte sa `charge`
    (`_runs_detaches_au_changement`) la dit : le travail a changé de modèle depuis."""
    row = _charge_du_run(run_id, org_id)
    if not row or not row["model_family"]:
        return {}
    out = {"model": row["model"], "model_family": row["model_family"]}
    if row.get("effort"):
        out["effort"] = row["effort"]
    if row.get("max_output_tokens"):
        # `->>` rend du TEXTE : le worker attend l'entier que `charge()` avait posé.
        out["max_output_tokens"] = int(row["max_output_tokens"])
    if row.get("providers"):
        out["providers"] = row["providers"]
    return out


def suite_de_repli(run_id: str, org_id: int) -> Optional[dict]:
    """Ce run a-t-il tourné REPLIÉ vers un modèle choisi par l'org (22/12/2026) ? Alors
    `{max_tokens}`, le plafond de jetons sous lequel il a tourné ; None sinon — un run
    ordinaire, ou replié au même palier.

    « Continuer » un tel run est un travail NEUF, sans le stamp du repli (`enqueue_job` le
    retire) : sans cette lecture, il perdrait les deux règles du repli — son plafond, et
    une clé que l'org a choisie (`capabilities.runner_jobs`)."""
    row = _charge_du_run(run_id, org_id)
    if not row or not row["replie"]:
        return None
    return {"max_tokens": int(row["max_tokens"] or REPLI_MAX_TOKENS)}


def _charge_du_run(run_id: str, org_id: int) -> Optional[dict]:
    """La charge de modèle sous laquelle un run a tourné, lue sur son travail `start` (voir
    `modele_du_run`), et `replie` : vers un modèle choisi par l'org."""
    def colonnes(p: str, replie: str) -> str:
        return f"""{p}->>'model' AS model,
                   {p}->>'model_family' AS model_family,
                   {p}->>'effort' AS effort,
                   {p}->>'max_output_tokens' AS max_output_tokens,
                   {replie} AS replie"""
    stampe = _vers_un_choix(f"payload->'{_CHAMP_PLATEFORME}'->'repli'")
    with _connect() as conn:
        row = conn.execute(
            f"""
            SELECT {colonnes("payload", stampe)},
                   payload->'providers' AS providers, payload->>'max_tokens' AS max_tokens
              FROM runner_jobs
             WHERE run_id = %s AND org_id = %s AND kind = 'start'
             ORDER BY id
             LIMIT 1
            """,
            (run_id, org_id),
        ).fetchone()
        if row is not None:
            return dict(row)
        couples = conn.execute(
            f"""
            SELECT {colonnes("c.p", "c.replie")},
                   (array_agg(c.p->'providers' ORDER BY id))[1] AS providers,
                   (array_agg(c.p->>'max_tokens' ORDER BY id))[1] AS max_tokens,
                   array_agg(id ORDER BY id) AS travaux
              FROM runner_jobs
              CROSS JOIN LATERAL (
                   SELECT COALESCE(e->'charge', payload) AS p,
                          CASE WHEN e ? 'charge' THEN e ? 'repli' ELSE {stampe} END AS replie
                     FROM jsonb_array_elements(
                              payload->'{_CHAMP_PLATEFORME}'->'runs_detaches') e
                    WHERE e->>'run_id' = %s LIMIT 1) c
             WHERE org_id = %s AND kind = 'start'
               AND payload->'{_CHAMP_PLATEFORME}'->'runs_detaches'
                   @> jsonb_build_array(jsonb_build_object('run_id', %s::text))
             GROUP BY 1, 2, 3, 4, 5
            """,
            (run_id, org_id, run_id),
        ).fetchall()
    if len(couples) > 1:
        raise RuntimeError(
            f"run {run_id} détaché de travaux aux modèles contradictoires — "
            + " ; ".join(f"{c['model']}/{c['model_family']} : travaux {c['travaux']}"
                         for c in couples)
            + ". Aucun n'est choisi.")
    return dict(couples[0]) if couples else None


def bind_job_run(job_id: int, worker_sub: str, run_id: str) -> bool:
    """Lie un job `start` au run que le worker vient d'ouvrir — claimant seul."""
    with _connect() as conn:
        cur = conn.execute(
            """
            UPDATE runner_jobs SET run_id = %s
             WHERE id = %s AND claimed_by = %s AND status = 'claimed'
            """,
            (run_id, job_id, worker_sub),
        )
        return bool(cur.rowcount)


def extend_job_lease(job_id: int, worker_sub: str,
                     lease_seconds: int = _LEASE_DEFAULT_S) -> bool:
    """Prolonge le bail — le heartbeat du worker. Claimant seul.

    ⚠️ **Le jeton de délégation du travail suit le bail** (#1333), dans la MÊME
    transaction et seulement si le bail a été prolongé : émis une fois au claim pour
    `bail + marge`, il expirait sinon en plein vol d'un travail long dont le bail était
    pourtant tenu — 401, puis le travail rejoué en entier jusqu'au plafond de
    tentatives. Il est porté à `NOW() + bail + marge`, jamais raccourci (`GREATEST`) ;
    un jeton révoqué n'est pas prolongé. Le filtre sur `sub` (le porteur du travail)
    sert l'index `idx_user_api_tokens_sub` : `job_id` n'en a pas."""
    with _connect() as conn, conn.transaction():
        row = conn.execute(
            """
            UPDATE runner_jobs
               SET lease_until = NOW() + make_interval(secs => %s)
             WHERE id = %s AND claimed_by = %s AND status = 'claimed'
            RETURNING sub
            """,
            (int(lease_seconds), job_id, worker_sub),
        ).fetchone()
        if row is None:
            return False
        if row["sub"]:
            conn.execute(
                """
                UPDATE user_api_tokens
                   SET expires_at = GREATEST(
                           expires_at, NOW() + make_interval(secs => %s))
                 WHERE sub = %s AND kind = 'delegation' AND job_id = %s
                   AND revoked_at IS NULL
                """,
                (int(lease_seconds) + MARGE_JETON_DELEGATION_S, row["sub"], job_id),
            )
        return True


def complete_job(job_id: int, worker_sub: str, ok: bool,
                 error: Optional[str] = None,
                 run_id: Optional[str] = None,
                 result: Optional[dict] = None) -> Optional[dict]:
    """Conclut la prise : `done`, ou re-file avec backoff, ou `failed` au plafond.

    `result` (R5, flotte) = le résultat DÉCLARÉ par le worker (usage_tokens,
    stopped, steps…) : c'est ce qu'un ordonnanceur de flotte lit pour sa garde
    budget — jamais un secret, jamais du contenu de fil.

    Rend `{status, run_id}` conclu — `run_id` = le run que le job connaît après
    la conclusion (celui de l'appel, sinon celui posé par `bind_run`/`enqueue`,
    sinon None) : c'est la clé de la libération des baux du datastore (#633),
    lue par la capacité sans second aller-retour — ou None si le job n'est pas
    au claimant (déjà re-claimé après bail mort, ou jamais à lui) : l'appelant
    ne conclut pas ce qui ne lui appartient plus. Rend aussi `org_id`, `sub`,
    `attempts` et l'estampille `cle_partagee` (ou None) : de quoi clore, sans
    relire le travail, ce qu'une clé partagée a payé."""
    with _connect() as conn:
        if ok:
            row = conn.execute(
                """
                UPDATE runner_jobs
                   SET status = 'done', finished_at = NOW(),
                       run_id = COALESCE(%s, run_id), last_error = NULL,
                       result = COALESCE(%s::jsonb, result)
                 WHERE id = %s AND claimed_by = %s AND status = 'claimed'
                RETURNING status, run_id, org_id, sub, attempts,
                          payload->'_plateforme'->'cle_partagee' AS cle_partagee
                """,
                (run_id, json.dumps(result) if result is not None else None,
                 job_id, worker_sub),
            ).fetchone()
        else:
            # Échec : au plafond → failed VISIBLE ; sinon retour en file, backoff
            # linéaire (2 min puis 10 sur un refus passager, `refus_passager`), la trace
            # d'erreur conservée pour l'audit. `result` s'écrit comme au succès — la
            # conclusion suivante l'écrase, rien ne s'additionne.
            #
            # ⚠️ `attempt_errors` s'AJOUTE (`||`), là où `last_error` écrase : les
            # tentatives d'un même travail échouent parfois pour des raisons
            # différentes, et seule la dernière survivait. Le numéro vient de
            # `attempts`, qui est déjà à jour quand on arrive ici (posé à la
            # réservation) — donc il nomme bien la tentative qu'on conclut.
            #
            # ⚠️ Un crédit épuisé (`credit_epuise`) conclut `failed` tout de suite, sa
            # raison en tête du motif : le rejouer reprendrait une place pour le même
            # refus.
            motif = (error or 'échec non détaillé')[:500]
            definitif = credit_epuise(motif)
            if definitif:
                motif = (RAISON_CREDIT_EPUISE + motif)[:500]
            row = conn.execute(
                f"""
                UPDATE runner_jobs
                   SET status   = CASE WHEN attempts >= max_attempts OR %s
                                       THEN 'failed' ELSE 'pending' END,
                       finished_at = CASE WHEN attempts >= max_attempts OR %s
                                          THEN NOW() ELSE NULL END,
                       due_at   = NOW() + make_interval(secs => CASE WHEN %s
                                          THEN LEAST(%s, %s * power(%s, attempts - 1))
                                          ELSE %s * attempts END),
                       lease_until = NULL, claimed_by = NULL,
                       last_error = %s,
                       {_AJOUT_A_ATTEMPT_ERRORS},
                       result = COALESCE(%s::jsonb, result)
                 WHERE id = %s AND claimed_by = %s AND status = 'claimed'
                RETURNING status, run_id, org_id, sub, attempts,
                          payload->'_plateforme'->'cle_partagee' AS cle_partagee
                """,
                (definitif, definitif,
                 refus_passager(motif), _BACKOFF_PASSAGER_MAX_S, _BACKOFF_PASSAGER_S,
                 _FACTEUR_PASSAGER, _BACKOFF_S,
                 motif, motif,
                 json.dumps(result) if result is not None else None,
                 job_id, worker_sub),
            ).fetchone()
    return dict(row) if row else None


# D'OÙ vient un travail, en SQL. Le discriminant existe déjà dans la table : la
# colonne `fleet_id` pour un passage, `payload->>'trigger_id'` pour un déclencheur
# programmé, ni l'un ni l'autre pour un appel direct. Le filtre est SERVI, pas
# laissé au client : la file est paginée (`id DESC`), et un passage de 2 000 lignes
# remplit la première page à lui seul — un tri côté client rendrait « aucun travail
# programmé » sur une org qui en joue un chaque matin. Un écran qui ment sur
# l'absence est pire que pas d'écran.
_SOURCES = {
    "batch": "fleet_id IS NOT NULL",
    "scheduled": "fleet_id IS NULL AND payload->>'trigger_id' IS NOT NULL",
    "manual": "fleet_id IS NULL AND payload->>'trigger_id' IS NULL",
}


def _filtre_de_file(org_id: int, status: Optional[str],
                    source: Optional[str] = None,
                    fleet_id: Optional[int] = None,
                    trigger_id: Optional[int] = None) -> tuple[str, list]:
    """Le WHERE commun à la page et à son compte — une seule définition de « la
    file », sinon le total finit par décrire une autre population que les lignes
    qu'il accompagne. `source` et `fleet_id` en font partie pour cette raison
    exacte : servir un filtre à la page sans l'appliquer au compte redonnerait un
    total qui décrit autre chose que ce qui est affiché."""
    q = " WHERE org_id = %s"
    params: list = [org_id]
    if status:
        q += " AND status = %s"
        params.append(status)
    if source:
        clause = _SOURCES.get(source)
        if clause is None:
            raise ValueError(f"source inconnue : {source}")
        q += f" AND ({clause})"
    if fleet_id is not None:
        q += " AND fleet_id = %s"
        params.append(int(fleet_id))
    # Le déclencheur n'a pas de colonne : le tick le pose dans le payload
    # (`runner_tick.py`). Même raison que `fleet_id` — l'historique d'un
    # déclencheur trié côté client donne un total qui ne peut pas servir de
    # dénominateur, donc des taux faux sans que rien ne le signale.
    if trigger_id is not None:
        # ⚠️ Comparaison en TEXTE, jamais `::bigint`. `payload` est un JSON libre : il
        # suffit d'UNE ligne de l'org dont `trigger_id` n'est pas un nombre pour que le
        # cast fasse échouer la requête ENTIÈRE — pas seulement cette ligne-là. Le
        # filtre deviendrait alors une panne, sur des données qu'aucun de nos écrivains
        # ne produit mais que rien n'empêche d'exister.
        # La forme sûre était déjà deux fonctions plus haut (`perimer_travaux_du_
        # declencheur`, `comptage_perime`) : c'est la même clé, lue de la même façon.
        q += " AND payload->>'trigger_id' = %s"
        params.append(str(int(trigger_id)))
    return q, params


def _issue_servie() -> str:
    """Les colonnes de l'issue que l'agent a conclue (`issues_des_travaux`), servies
    seulement quand l'instance compte les runs bloqués : éteint, la fiche d'un travail
    est celle d'avant."""
    from . import issues_des_travaux
    return ", run_outcome, run_note" if issues_des_travaux.compte_les_bloques() else ""


def list_jobs(org_id: int, status: Optional[str] = None,
              limit: int = 50, before_id: Optional[int] = None,
              source: Optional[str] = None,
              fleet_id: Optional[int] = None,
              trigger_id: Optional[int] = None) -> list[dict]:
    """La file vue d'en haut (surveillance dashboard) : les jobs de l'org, du
    plus récent au plus ancien, filtrables par statut. Le payload est rendu
    (références seulement, par contrat d'enqueue) mais jamais tronqué en
    silence — c'est une LISTE : elle rend de quoi écarter, le détail par get.

    ⚠️ `lease_until` en fait partie, et ce n'est pas un champ de plus : sans lui,
    « ce bail a expiré » ne se lit pas — il se DEVINE à un seuil sur l'ancienneté,
    et un seuil dérivé range dans la même case un travail lent et un travail mort.
    La colonne porte la DATE ; c'est au lecteur de la comparer à l'heure qu'il est.
    `fleet_id` dit à quel PASSAGE le travail appartient (R4).

    `before_id` = pagination keyset sur l'ordre servi (`id DESC`) : la page suivante
    est « les jobs plus anciens que celui-ci ». Un keyset plutôt qu'un OFFSET parce
    qu'une file bouge sous la marche — un job enfilé entre deux pages décalerait
    tout un OFFSET et ferait sauter une ligne.

    ⚠️ `JOBS_PAGE_MAX` reste appliqué ICI en dernier ressort, mais la borne qui
    ENGAGE est celle du contrat (`capabilities/runner_jobs.py`) : c'est elle qui la
    déclare et qui rend le total + le curseur qui la disent. Une borne connue du
    seul SQL est exactement ce que #469 reprochait."""
    ou, params = _filtre_de_file(org_id, status, source, fleet_id, trigger_id)
    q = ("SELECT id, kind, run_id, payload, status, attempts, max_attempts, "
         "       claimed_by, lease_until, last_error, attempt_errors, result, "
         "       due_at, created_at, finished_at, fleet_id, sub" + _issue_servie() +
         " FROM runner_jobs") + ou
    if before_id is not None:
        q += " AND id < %s"
        params.append(int(before_id))
    q += " ORDER BY id DESC LIMIT %s"
    params.append(max(1, min(int(limit), JOBS_PAGE_MAX)))
    with _connect() as conn:
        rows = conn.execute(q, tuple(params)).fetchall()
    return [dict(r) for r in rows]


def count_jobs(org_id: int, status: Optional[str] = None,
               source: Optional[str] = None,
               fleet_id: Optional[int] = None,
               trigger_id: Optional[int] = None) -> int:
    """Le nombre de jobs de la file, MÊMES filtres que `list_jobs` et sans son
    plafond : c'est le chiffre qu'un bilan de vague vient chercher, et celui qui
    dit qu'une page est tronquée. Le curseur, lui, dit comment lire la suite.

    **Le coût a été mesuré avant d'être ajouté au chemin de la liste**, parce que ce
    dépôt a déjà gelé sa boucle sur une requête lente : sur un banc de 200 000 jobs
    répartis sur 50 orgs — ~20× le volume réel — le compte d'une org prend **7 ms**
    (seq scan parallèle) contre 3 ms pour la page. Pas d'index posé pour ça : il
    coûterait un DDL au boot et une empreinte de schéma pour économiser des
    millisecondes sur une surface de surveillance. À revoir si la file change
    d'ordre de grandeur."""
    ou, params = _filtre_de_file(org_id, status, source, fleet_id, trigger_id)
    with _connect() as conn:
        row = conn.execute("SELECT count(*) AS n FROM runner_jobs" + ou,
                           tuple(params)).fetchone()
    return int(dict(row)["n"])


def get_job(job_id: int, org_id: int) -> Optional[dict]:
    """Lecture d'un job, org-scopée — même 404 qu'un job inexistant côté capacité.

    `lease_until` est rendu comme `list_jobs` le rend, pour la même raison : la
    fiche d'un travail doit pouvoir dire si son bail court encore."""
    with _connect() as conn:
        row = conn.execute(
            "SELECT id, kind, run_id, payload, status, attempts, max_attempts, result, "
            "       claimed_by, lease_until, last_error, attempt_errors, due_at, created_at, "
            "       finished_at, fleet_id, sub" + _issue_servie() +
            " FROM runner_jobs WHERE id = %s AND org_id = %s",
            (job_id, org_id),
        ).fetchone()
    return dict(row) if row else None


# ── Le runner est-il ARMÉ pour cette org ? ───────────────────────────────────
# La fenêtre au-delà de laquelle un worker n'est plus tenu pour présent. Un worker
# sonde en continu (le claim revient `None` sur file vide et il repart) : quinze
# minutes laissent passer un redéploiement ou un reboot sans crier au loup.
#
# ⚠️ Le choix du sens de l'erreur est ASYMÉTRIQUE, et c'est lui qui fixe la valeur.
# Un refus à tort se répare tout seul — le message dit quoi faire, et poser le
# déclencheur trente secondes plus tard marche. Une acceptation à tort fabrique
# une promesse qui ment TOUS LES JOURS, sans une erreur, jusqu'à ce que quelqu'un
# s'aperçoive que le rapport n'arrive pas. On refuse donc du bon côté, avec une
# fenêtre assez large pour qu'un aléa d'exploitation ne la morde pas.
ARME_FENETRE_S = 15 * 60


def runner_arme(org_id: int) -> dict:
    """Ce que l'org peut dire de ses workers : présence, ancienneté, nombre.

    ⚠️ Rendu DÉCLARÉ, jamais déduit de compteurs à zéro par l'appelant : `armed`
    est un booléen que le serveur pose, et `last_seen` distingue « aucun worker
    n'est jamais venu » (None) de « il en est venu un, il y a trop longtemps ».
    Les deux appellent des gestes différents — monter un runner, ou aller voir
    pourquoi celui qui existe s'est tu.

    `families` (12/09/2026) = les familles de modèles qu'un worker de PLATEFORME
    vivant a déclarées au claim, dans la même fenêtre. ⚠️ Un worker au jeton
    d'org compte dans `workers` mais ne déclare aucune famille : il ne sert que
    les agents sans modèle (cf. `capabilities/_modele.exige_servi`). Une famille
    PORTÉE (`<famille>@org:<id>`, worker filtré par `org_ids`) ne compte que pour
    l'org qu'elle nomme.

    `farm_routed` (29/09/2026) : l'org est routée vers la ferme (`OPTION_FERME`).
    Sa famille `FAMILLE_FERME` n'est alors servie que si un worker de FERME vivant
    la sert pour elle — un worker de la boucle ne la prendra jamais. Pour une org NON
    routée, un worker de ferme ne la sert que si l'org a déposé SA clé (21/10/2026,
    `_servi_par_ce_worker`) : sans clé, seule la boucle la sert."""
    with _connect() as conn:
        routee, familles = _presences_par_famille(conn, org_id, ARME_FENETRE_S)
        row = conn.execute(
            """
            SELECT COUNT(*) FILTER (
                       WHERE last_seen_at > NOW() - make_interval(secs => %s)
                   ) AS vivants,
                   MAX(last_seen_at) AS dernier
              FROM (
                   SELECT last_seen_at FROM runner_workers WHERE org_id = %s
                    UNION ALL
                   -- Un worker de PLATEFORME sert toutes les orgs : il compte
                   -- comme présent pour celle-ci. Sans ce bras, une org servie
                   -- uniquement par lui se lirait « aucun runner » et son
                   -- premier déclencheur serait refusé pour rien.
                   SELECT last_seen_at FROM runner_platform_workers
                   ) t
            """,
            (ARME_FENETRE_S, org_id),
        ).fetchone()
    vivants = int(row["vivants"] or 0) if row else 0
    dernier = row["dernier"] if row else None
    return {"armed": vivants > 0,
            "workers": vivants,
            "last_seen": str(dernier) if dernier else None,
            "families": sorted(familles),
            "farm_routed": bool(routee)}


def _presences_par_famille(conn, org_id: int,
                           fenetre_s: Optional[int]) -> tuple[bool, dict]:
    """`(routée vers la ferme, {famille: dernière présence})` des workers de
    PLATEFORME qui servent cette famille POUR CETTE ORG — la règle de `families`
    (portée `@org:`, ferme), écrite une seule fois. `fenetre_s` = ne garder que les
    présences de cette fenêtre (`runner_arme`) ; None = toutes, jamais purgées
    (`dernier_vu_de_famille`). Deux lectures, sur la connexion de l'appelant."""
    org = conn.execute(
        f"SELECT {_org_routee_ferme('o')} AS r, {_cle_d_org_deposee('o')} AS c "
        f"FROM (SELECT %s::bigint AS org_id) o",
        (int(org_id),),
    ).fetchone()
    routee, cle_d_org = org["r"], org["c"]
    rows = conn.execute(
        """
        SELECT famille, MAX(last_seen_at) AS dernier
          FROM (SELECT split_part(split_part(depot, %s, 1), %s, 1) AS famille,
                       position(%s in depot) > 0 AS de_ferme, last_seen_at
                  FROM runner_platform_depots
                 WHERE (%s::int IS NULL
                        OR last_seen_at > NOW() - make_interval(secs => %s::int))
                   AND (position(%s in depot) = 0
                        OR depot = split_part(depot, %s, 1) || %s || %s)) t
         WHERE famille <> %s OR (CASE WHEN de_ferme THEN %s ELSE NOT %s END)
         GROUP BY famille
        """,
        (_PORTEE_ORG, _MARQUE_FERME[0], _MARQUE_FERME, fenetre_s, fenetre_s,
         _PORTEE_ORG, _PORTEE_ORG, _PORTEE_ORG, str(int(org_id)),
         FAMILLE_FERME, bool(routee or cle_d_org), bool(routee)),
    ).fetchall()
    return bool(routee), {r["famille"]: r["dernier"] for r in rows}


def dernier_vu_de_famille(org_id: int, famille: str) -> Optional[Any]:
    """Quand un worker qui sert `famille` POUR CETTE ORG a été vu pour la dernière
    fois (`runner_platform_depots.last_seen_at`, hors fenêtre), ou None s'il n'en a
    jamais été vu. Ce que dit une péremption quand la famille n'est pas servie
    (`_abonnement.raison_de_peremption`, 21/10/2026) : « personne n'est jamais
    venu » et « il s'est tu le … » n'envoient pas au même geste."""
    with _connect() as conn:
        return _presences_par_famille(conn, org_id, None)[1].get(famille)


# --- Les travaux d'un DÉCLENCHEUR : le prédicat et l'index qui le servent ---------
# Le résumé de la page Agents et le temps gagné lisent les travaux d'une org sur une
# fenêtre, qui portent une clé `trigger_id`. Sans index, chaque lecture balaye toute la
# file : mesuré en production le 18/10/2026, 775 ms à froid (42 ms à chaud) et 86 616
# lignes écartées, pour l'org la plus chargée, dont tous les travaux viennent de
# flottes. L'index ne garde que les travaux d'un déclencheur (une fraction de la file :
# les flottes n'en portent pas), rangés par (org, échéance). Son prédicat est celui des
# requêtes, mot pour mot : un prédicat d'index que la requête n'implique pas ne sert
# aucune lecture.
PREDICAT_DECLENCHEUR = "payload->>'trigger_id' ~ '^[0-9]+$'"

#: La révision qui pose l'index des travaux d'un déclencheur.
REVISION_DECLENCHEURS = "0067_runner_jobs_declencheurs"

#: Posé CONCURRENTLY par sa révision, ou par le démarrage d'une base neuve (`_init.py`),
#: sous le verdict commun (`index_concurrent`).
INDEX_DECLENCHEURS = IndexConcurrent(
    nom="idx_runner_jobs_declencheurs",
    table="runner_jobs",
    forme=f"(org_id, due_at) WHERE {PREDICAT_DECLENCHEUR}",
    revision=REVISION_DECLENCHEURS,
)

#: La révision qui pose l'index des travaux CONCLUS d'une org.
REVISION_CONCLUS = "20261104_1200_runner_jobs_finis"

#: Les jetons des travaux (`jetons_des_travaux`, lentille `org.usage.tokens`) lisent
#: les travaux conclus d'une org sur une fenêtre de `finished_at` : sans index, la
#: lecture balaye toute la file. Le prédicat est celui de la requête, mot pour mot.
#: Posé CONCURRENTLY par sa révision, ou par le démarrage d'une base neuve (`_init.py`),
#: sous le verdict commun (`index_concurrent`).
INDEX_CONCLUS = IndexConcurrent(
    nom="idx_runner_jobs_conclus",
    table="runner_jobs",
    forme="(org_id, finished_at) WHERE finished_at IS NOT NULL",
    revision=REVISION_CONCLUS,
)


def resume_des_declencheurs(org_id: int, jours: int) -> tuple[list[dict], list[dict]]:
    """Ce que la page Agents DESSINE, en deux lectures pour toute l'org : par
    déclencheur, combien de travaux de chaque statut sont tombés dus à chaque
    HEURE des `jours` derniers jours, et la dernière panne de chacun.

    Une heure plutôt qu'un jour : c'est la plus fine des cases que l'écran trace
    (24 h en heures), et l'écran regroupe lui-même en jours ou en quarts de
    journée. Les lignes sont creuses — une heure sans travail n'existe pas.

    ⚠️ Remplace, pour la page, une lecture par agent (`list_jobs` × N, 200 lignes
    pleines chacune) : N requêtes et des mégaoctets de `result`, pour tracer des
    cases et un total."""
    with _connect() as conn:
        cases = conn.execute(
            f"""
            SELECT payload->>'trigger_id' AS trigger_id,
                   date_trunc('hour', due_at) AS heure, status, COUNT(*)::int AS n
              FROM runner_jobs
             WHERE org_id = %s AND due_at >= NOW() - make_interval(days => %s)
               AND {PREDICAT_DECLENCHEUR}
             GROUP BY 1, 2, 3
            """,
            (org_id, int(jours)),
        ).fetchall()
        pannes = conn.execute(
            f"""
            SELECT DISTINCT ON (payload->>'trigger_id')
                   payload->>'trigger_id' AS trigger_id, due_at, last_error
              FROM runner_jobs
             WHERE org_id = %s AND status = 'failed'
               AND due_at >= NOW() - make_interval(days => %s)
               AND {PREDICAT_DECLENCHEUR}
             ORDER BY payload->>'trigger_id', due_at DESC
            """,
            (org_id, int(jours)),
        ).fetchall()
    # La clé est lue en TEXTE (jamais `::bigint`, cf. `_filtre_de_file`) ; le filtre
    # `~ '^[0-9]+$'` garantit qu'elle se convertit, côté Python.
    return ([{**r, "trigger_id": int(r["trigger_id"])} for r in cases],
            [{**r, "trigger_id": int(r["trigger_id"])} for r in pannes])


def jetons_des_travaux(org_id: int, jours: int) -> list[dict]:
    """Les jetons que les travaux CONCLUS de l'org ont déclarés, par jour UTC de
    conclusion, par agent (`payload.trigger_id`, NULL = lancé à la main), par
    payeur (`result.paye_par` : `cle_org`, `cle_plateforme`, `abonnement`) et par
    modèle. La lentille `org.usage.tokens` les rend tels quels.

    Le payeur ne filtre rien : un travail d'abonnement consomme des jetons même si
    aucun crédit n'est débité, et c'est justement ce que l'écran veut montrer.

    ⚠️ Le payeur d'un travail REPLIÉ est celui que la PRISE a stampé
    (`_plateforme.repli.payeur`, 19/11/2026), avant ce que le worker déclare : c'est
    le serveur qui a choisi la clé et l'a remise (un repli que la remise n'a pas pu
    payer comme prévu est défait, et sa trace passe en `repli_defait`). Sans ça, le
    run qu'un abonnement épuisé a déplacé sur la clé de plateforme ne se lirait
    `cle_plateforme` que si le worker le disait. Seul ce payeur-là se stampe : sans
    lui (repli sur la clé de l'org, ou aucun repli), la lecture est celle d'avant.

    ⚠️ Un poste non déclaré n'est PAS un zéro (`runner_fleets` lit de même). Le CASE
    ne somme que les nombres ; `non_mesures` compte les travaux dont l'entrée ou la
    sortie n'en est pas un (un run coupé en vol côté abonnement ne déclare pas sa
    sortie) — l'écran les DIT au lieu de les ranger dans le total.

    Les travaux en cours sont exclus : sans `finished_at`, ils n'ont pas de jour.

    `secondes` : le temps que les travaux ont tourné (voir `duree` ci-dessous) ;
    `non_chronometres` : ceux dont le temps n'est pas connu — la somme est un minorant.

    `unites_reglees` : les unités de budget que le grand livre a RÉGLÉES pour les tours de
    modèle des travaux de la case (les mouvements `settle` de `anthropic.messages:*`
    rapprochés de leur travail par `meta.runner_job_id`, `credits_tours.appariement`),
    toutes tentatives confondues, payés par l'ORG seulement : un payeur `user:<sub>` (une
    org en mode personne) en sort — ce qu'un membre règle lui-même ne se lit pas ici, la
    lentille étant celle de l'admin (décision du 22/11/2026). Positives (un règlement est
    un mouvement négatif).
    0 pour un travail sans tour réglé : un abonnement, ou la clé de l'org. Des UNITÉS,
    jamais des crédits : le commerce seul les convertit (`db/schema/credits.py`).

    ⚠️ Les règlements sont sommés PAR TRAVAIL avant le regroupement (sous-requête `rg`) :
    un travail a un règlement par tour, et les joindre tels quels multiplierait ses jetons,
    son temps et son compte de travaux par son nombre de tours.

    ⚠️ Les tours journalisés AU COÛT (`tours_au_cout`, OpenRouter) n'y sont PAS : ils
    s'écrivent au journal (`tool_calls`, en micro-dollars que le fournisseur a facturés),
    jamais au grand livre d'unités, et rien ici ne les tarife.

    Lecture d'agrégat BORNÉE (`lecture_d_agregat`) : au-delà de sa durée maximale, elle
    lève `LectureTropLongue`, que la face rend en `503 aggregate_timeout`. Servie par
    `idx_runner_jobs_conclus` (`INDEX_CONCLUS`), dont elle porte le prédicat, et pour les
    règlements par `idx_credit_movements_travail` (`credits.INDEX_REGLEMENTS_PAR_TRAVAIL`),
    dont elle porte le prédicat aussi. ⚠️ Sans ce second index, elle reste JUSTE mais
    parcourt le grand livre ligne à ligne (mesuré : ~9 s pour 1,6 M de règlements) : sur
    un gros grand livre, elle sort en 503 — l'index se pose avant de servir la lentille."""
    # Paresseux : `access` importe `db`.
    from ..access import credits_tours as tours
    from .credits import PREDICAT_REGLEMENT_DE_TRAVAIL
    nombre = "jsonb_typeof(result->'{}') = 'number'"

    # Le temps d'un travail : de l'ouverture de SON run à sa conclusion. Seul un
    # `start` ouvre son run en commençant ; un `continue` reprend un run ancien, dont
    # le début daterait le travail de la veille — il n'est pas chronométré (NULL,
    # compté dans `non_chronometres`), plutôt que gonfler la journée. Borné à 3 h :
    # un horodatage aberrant ne fait pas à lui seul la courbe.
    duree = ("CASE WHEN rj.kind = 'start' AND r.started_at IS NOT NULL "
             "AND r.started_at <= rj.finished_at "
             "THEN LEAST(EXTRACT(EPOCH FROM rj.finished_at - r.started_at), 10800) END")

    def somme(poste: str) -> str:
        return (f"COALESCE(SUM(CASE WHEN {nombre.format(poste)} "
                f"THEN (result->'{poste}')::numeric END), 0)::bigint")

    with lecture_d_agregat("jetons des travaux") as conn:
        rows = conn.execute(
            f"""
            SELECT (rj.finished_at AT TIME ZONE 'UTC')::date AS jour,
                   CASE WHEN payload->>'trigger_id' ~ '^[0-9]+$'
                        THEN payload->>'trigger_id' END AS trigger_id,
                   COALESCE(payload->'_plateforme'->'repli'->>'payeur',
                            result->>'paye_par') AS paye_par,
                   COALESCE(result->>'model', payload->>'model') AS modele,
                   COUNT(*)::int AS travaux,
                   {somme('usage_input')} AS entree,
                   {somme('usage_output')} AS sortie,
                   {somme('usage_cache_read')} AS lecture_cache,
                   {somme('usage_cache_write')} AS ecriture_cache,
                   COUNT(*) FILTER (WHERE NOT (COALESCE({nombre.format('usage_input')}, FALSE)
                                          AND COALESCE({nombre.format('usage_output')}, FALSE)))::int
                       AS non_mesures,
                   COALESCE(SUM({duree}), 0)::bigint AS secondes,
                   COUNT(*) FILTER (WHERE {duree} IS NULL)::int AS non_chronometres,
                   COALESCE(SUM(rg.unites), 0)::bigint AS unites_reglees
              FROM runner_jobs rj
              LEFT JOIN runs r ON r.run_id = rj.run_id
              -- Une ligne PAR TRAVAIL (voir la docstring) : les travaux de la fenêtre,
              -- cherchés au grand livre par l'index des règlements d'un travail. La
              -- fenêtre est celle de la requête englobante (même `NOW()` dans une
              -- instruction).
              -- ⚠️ `= ANY(ARRAY(…))`, pas `IN (SELECT …)` : mesuré sur 1,6 M de
              -- règlements et 1 500 travaux dans la fenêtre, le semi-join laissait le
              -- planificateur balayer TOUT le grand livre (~0,4 s, et linéaire en sa
              -- taille) ; le tableau des travaux se cherche dans l'index (~25 ms).
              LEFT JOIN (
                    SELECT meta->>'runner_job_id' AS travail, -SUM(amount) AS unites
                      FROM credit_movements
                     WHERE {PREDICAT_REGLEMENT_DE_TRAVAIL}
                       AND payer NOT LIKE 'user:%%'
                       AND connector = %s AND left(function, length(%s)) = %s
                       AND meta->>'runner_job_id' = ANY(ARRAY(
                             SELECT t.id::text FROM runner_jobs t
                              WHERE t.org_id = %s AND t.finished_at IS NOT NULL
                                AND t.finished_at >= NOW() - make_interval(days => %s)))
                     GROUP BY 1) rg ON rg.travail = rj.id::text
             WHERE rj.org_id = %s AND rj.finished_at IS NOT NULL
               AND rj.finished_at >= NOW() - make_interval(days => %s)
             GROUP BY 1, 2, 3, 4
             ORDER BY 1, 2, 3, 4
            """,
            (tours.MODELE_CONNECTOR, tours.PREFIXE_DES_MODELES, tours.PREFIXE_DES_MODELES,
             org_id, int(jours), org_id, int(jours)),
        ).fetchall()
    return [{**r, "jour": str(r["jour"])[:10],
             "trigger_id": int(r["trigger_id"]) if r["trigger_id"] is not None else None}
            for r in rows]


# --- Le temps gagné des agents : les surcharges d'une org (`time_saved.py`) -----
# Posée par la révision `0066_orgs_time_saved_minutes` ET par le démarrage, sous
# garde de catalogue — même DDL.
COLONNE_TEMPS_GAGNE = "time_saved_minutes"
DDL_COLONNE_TEMPS_GAGNE = f"ALTER TABLE orgs ADD COLUMN IF NOT EXISTS {COLONNE_TEMPS_GAGNE} JSONB"


def minutes_gagnees_de_l_org(org_id: int) -> dict:
    """Les surcharges de l'org, `{}` quand elle n'en pose aucune (ou est inconnue)."""
    with _connect() as conn:
        row = conn.execute(
            f"SELECT {COLONNE_TEMPS_GAGNE} AS v FROM orgs WHERE id = %s", (org_id,)
        ).fetchone()
    v = row["v"] if row else None
    return v if isinstance(v, dict) else {}


def poser_minutes_gagnees(org_id: int, minutes: Optional[dict]) -> bool:
    """Pose (ou retire, `None`/`{}`) les surcharges de l'org. False si l'org est absente."""
    with _connect() as conn:
        row = conn.execute(
            f"UPDATE orgs SET {COLONNE_TEMPS_GAGNE} = %s::jsonb WHERE id = %s RETURNING id",
            (json.dumps(minutes) if minutes else None, org_id),
        ).fetchone()
    return row is not None


#: Les arguments qui NOMMENT l'enregistrement touché, dans l'ordre où on les essaie —
#: pour « un même enregistrement compte une fois par jour ».
CLES_D_ENREGISTREMENT = ("id", "record_id", "person_id", "contact_id", "company_id",
                         "lead_id", "issue_id", "row_id", "email", "linkedin_url", "url")

#: L'agent d'un travail, en TEXTE et sans zéro de tête : deux écritures du même nombre
#: (`"5"`, `"05"`) désignent le même agent, comme leur `int()` côté Python. Jamais
#: casté : la clé n'est lue qu'en texte (`PREDICAT_DECLENCHEUR` garantit des chiffres).
_AGENT_DU_TRAVAIL = "COALESCE(NULLIF(ltrim(payload->>'trigger_id', '0'), ''), '0')"

#: Les runs d'agents CONCLUS `done` de la fenêtre, des agents demandés — servis par
#: `idx_runner_jobs_declencheurs`, dont la lecture porte le prédicat.
_TRAVAUX_CONCLUS = f"""
    travaux AS MATERIALIZED (
        SELECT id, {_AGENT_DU_TRAVAIL} AS agent, run_id, due_at
          FROM runner_jobs
         WHERE org_id = %(org)s AND status = 'done'
           AND due_at >= NOW() - make_interval(days => %(jours)s)
           AND {PREDICAT_DECLENCHEUR}
           AND {_AGENT_DU_TRAVAIL} = ANY(%(agents)s)
    )"""


def formes_des_runs_conclus(org_id: int, jours: int, agents: list[int],
                            classer) -> tuple[list[dict], list[dict]]:
    """La matière du temps gagné des `agents` (`time_saved`), COMPTÉE PAR LA BASE :
    par agent, les formes de ses runs conclus `done` sur la fenêtre — combien d'actions,
    d'écritures et de recherches chaque run a produites — et le nombre de runs de
    chaque forme ; puis, par agent, les runs sans aucun appel au journal (pas de
    `run_id`, ou rien sous lui), qui ne sont PAS comptés.

    `classer(outil, op)` → `(type, outil canonique)` ou None (`time_saved.classe`) :
    il juge chaque couple DISTINCT `(outil, op)` du journal de ces runs — autant que de
    variété d'outils et d'`op`, pas d'appels —, et la base applique le verdict à
    chaque appel. Python ne décode donc ni un travail ni un appel : ce qu'il reçoit
    dépend du nombre de couples, d'agents et de formes, pas du nombre de runs (le gel d'1,4-2 s du
    13/11/2026 décodait des centaines de milliers d'appels sous le GIL).

    Mêmes règles que `time_saved.formes_des_runs`, la référence en mémoire : appels
    `mcp` réussis, un enregistrement (action ou écriture qui nomme une clé non vide)
    une fois par jour et par agent, la PREMIÈRE occurrence comptant — dans l'ordre où
    les runs sont tombés dus, puis des appels dans le run. Un run est un TRAVAIL :
    deux travaux d'un même `run_id` (une reprise) comptent chacun ses appels."""
    if not agents:
        return [], []
    p = {"org": org_id, "jours": int(jours), "agents": [str(int(a)) for a in agents]}
    cle = "COALESCE(" + ", ".join(f"tc.args->>'{k}'" for k in CLES_D_ENREGISTREMENT) + ")"
    with _connect() as conn:
        couples = conn.execute(
            f"""
            WITH {_TRAVAUX_CONCLUS}
            SELECT DISTINCT tc.tool, tc.args->>'op' AS op
              FROM (SELECT DISTINCT run_id FROM travaux WHERE run_id IS NOT NULL) t
              JOIN tool_calls tc ON tc.run_id = t.run_id
             WHERE tc.kind = 'mcp' AND tc.ok
            """, p).fetchall()
        # Une `op` absente et une `op` vide se jugent pareil (`kind_of`) : la carte les
        # confond, et n'a qu'une entrée par couple — une jointure qui en trouverait deux
        # compterait l'appel deux fois.
        carte: dict[tuple[str, str], tuple[str, str]] = {}
        for c in couples:
            if (v := classer(c["tool"], c["op"])):
                carte.setdefault((c["tool"], c["op"] or ""), v)
        formes = []
        if carte:
            outils = [t for t, _o in carte]
            ops = [o for _t, o in carte]
            types = [k for k, _c in carte.values()]
            canoniques = [c for _k, c in carte.values()]
            formes = conn.execute(
                f"""
                WITH carte AS (
                    SELECT * FROM unnest(%(outils)s::text[], %(ops)s::text[],
                                         %(types)s::text[], %(canoniques)s::text[])
                           AS c(tool, op, kind, canon)
                ),
                {_TRAVAUX_CONCLUS},
                -- Les seules colonnes utiles, tirées une fois : ni `args` entier ni
                -- aucun corps ne voyage au-delà.
                bruts AS MATERIALIZED (
                    SELECT t.id AS travail, t.agent, t.due_at, tc.id AS appel,
                           tc.created_at, tc.tool, COALESCE(tc.args->>'op', '') AS op,
                           {cle} AS cle
                      FROM travaux t
                      JOIN tool_calls tc ON tc.run_id = t.run_id
                     WHERE tc.kind = 'mcp' AND tc.ok
                ),
                appels AS (
                    SELECT b.*, c.kind, c.canon,
                           (c.kind IN ('action', 'record') AND COALESCE(b.cle, '') <> '')
                               AS marque
                      FROM bruts b
                      JOIN carte c ON c.tool = b.tool AND c.op = b.op
                ),
                -- Un enregistrement nommé ne compte qu'à sa PREMIÈRE occurrence chez son
                -- agent, ce jour-là : dans l'ordre des runs, puis des appels du run.
                premiers AS (
                    SELECT DISTINCT ON (agent, kind, canon, cle, jour) travail, agent, kind
                      FROM (SELECT *, to_char(created_at AT TIME ZONE 'UTC', 'YYYY-MM-DD')
                                          AS jour
                              FROM appels WHERE marque) m
                     ORDER BY agent, kind, canon, cle, jour, due_at, travail, created_at, appel
                ),
                comptes AS (
                    SELECT travail, agent, kind FROM appels WHERE NOT marque
                    UNION ALL
                    SELECT travail, agent, kind FROM premiers
                ),
                par_run AS (
                    SELECT agent,
                           COUNT(*) FILTER (WHERE kind = 'action') AS actions,
                           COUNT(*) FILTER (WHERE kind = 'record') AS records,
                           COUNT(*) FILTER (WHERE kind = 'research') AS research
                      FROM comptes
                     GROUP BY travail, agent
                )
                SELECT agent, actions::int, records::int, research::int, COUNT(*)::int AS runs
                  FROM par_run
                 GROUP BY 1, 2, 3, 4
                 ORDER BY 1, 2, 3, 4
                """,
                {**p, "outils": outils, "ops": ops, "types": types,
                 "canoniques": canoniques}).fetchall()
        sans_journal = conn.execute(
            f"""
            WITH {_TRAVAUX_CONCLUS}
            SELECT agent, COUNT(*)::int AS runs
              FROM travaux t
             WHERE t.run_id IS NULL
                OR NOT EXISTS (SELECT 1 FROM tool_calls tc
                                WHERE tc.run_id = t.run_id AND tc.kind = 'mcp')
             GROUP BY 1
             ORDER BY 1
            """, p).fetchall()
    return ([{**r, "trigger_id": int(r.pop("agent"))} for r in formes],
            [{"trigger_id": int(r["agent"]), "runs": r["runs"]} for r in sans_journal])
