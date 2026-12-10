"""Le bail d'une ligne — qui la tient, jusqu'à quand, et par quoi elle se libère.

Extrait de `db/datastore.py` sans un changement de comportement (#325). La file de
travail (ADR 0046 D) est une préoccupation entière : réserver, prolonger, libérer, et
savoir qui détient quoi.

Trois défauts constatés en PRODUCTION au premier essai réel valent d'être rappelés là
où ils se sont produits :

- le lien entre une ligne et le traitement en cours n'était pas enregistré, donc rien
  ne se libérait à la fin — et le TITULAIRE lui-même se voyait refuser l'écriture ;
- ce refus, non traduit en surface, ressortait en « erreur interne » ;
- la protection du chemin par LOT n'avait jamais rien protégé : un fail-open sur les
  horodatages « rendus en texte », alors que le row factory du dépôt les rend TOUS en
  texte — le cas cru marginal était le cas normal.

D'où la règle qui gouverne ce module : **une date de bail illisible REFUSE l'écriture
au lieu de l'ouvrir.** Un bail dont on ne sait pas s'il court protège peut-être encore
quelqu'un ; l'ignorance ne se résout pas en faveur de l'écrivain.

Le bail dit qui tient la ligne. Il ne dit pas combien de fois on l'a tenue pour rien :
c'est le plafond de reprises (`rowabandon`, #433), armé aux deux réservations et jugé
à chaque relâchement — par défaut sur tout tableau depuis oto#101.

**L'ordre de la file (oto#101).** Elle servait `ORDER BY row_id` — la plus ancienne
ligne éligible —, sans mémoire de ce qu'elle venait de servir : une ligne relâchée
(écrite ou non) qui correspondait encore au filtre revenait EN TÊTE, et trois workers
ont tourné sur les deux ou trois mêmes lignes sans jamais atteindre 834 lignes
fraîches. Livelock reproduit trois fois sur trois, chaque appel réussissant. La file
sert désormais **la ligne servie le moins récemment** : `claimed_at` (l'instant de la
dernière PRISE, jamais effacé) `NULLS FIRST` — une ligne jamais servie passe devant
toute ligne déjà servie —, puis `row_id` (ordre de création) entre égales. L'index
`idx_datastore_rows_file` porte exactement cette clé.
"""
from __future__ import annotations

import json
import logging
import os
import time
from typing import Optional

import psycopg

from .. import geste
from ._conn import _connect
from .estampille import ecriture_de_lignes
from .index_concurrent import IndexConcurrent
from .query import _ds_filter_clauses
from .rowabandon import abandonner_les_lignes_a_bout, plafond_de
from .rowavance import ACTEUR as _ACTEUR_FILE
from .rowavance import avances

logger = logging.getLogger(__name__)

# Les colonnes rendues avec une ligne réservée : son bail — À QUI, JUSQU'À QUAND et
# POUR QUEL RUN —, et ce que la file sait d'elle : combien de fois elle a été prise
# sans être écrite, et le motif si elle en est sortie (#433).
#
# ⚠️ `claimed_run` est dans TOUTE projection qui porte `claimed_by`, et pas seulement
# ici : `_row_to_dict` le lit par CLÉ (pas par `.get`) précisément pour qu'un chemin
# qui l'oublierait lève au lieu de servir un `null` — « ce bail n'a pas de run » est
# un fait, pas un défaut de SELECT. La garde mécanique est
# `tests/datastore/test_claimed_run_projection.py::test_toute_projection_de_ligne_porte_claimed_run`.
#
# `rev` (12/09/2026) : la révision de la ligne, servie `_revision` — une réservation,
# un renouvellement ou une libération la font avancer (déclencheur, `db/revision.py`).
_RENDU = ("RETURNING row_id, created_at, updated_at, data, rev, claimed_by, "
          "claimed_until, claimed_run, claims, abandon_reason, abandon_run, "
          "(claimed_until IS NOT NULL AND claimed_until > NOW())"
          "    AS claim_active")


# Ce que le tableau a le DROIT de servir, quel que soit le filtre — partagé par le pick
# et par le comptage de l'ordonnanceur, qui ne doivent jamais diverger.
_LIBRE_ET_EN_FILE = ("ns_id = %s AND abandon_reason IS NULL "
                     "AND (claimed_until IS NULL OR claimed_until < NOW())")

# L'ordre de service de `claim_next` (oto#101) : la ligne servie le MOINS récemment,
# une ligne jamais servie d'abord, puis l'ordre de création. ⚠️ Expression figée à
# l'identique de l'index `idx_datastore_rows_file` (même colonnes, même sens, même
# `NULLS FIRST`) : un écart ne casserait rien de visible, il ferait seulement trier
# tout le tableau à chaque réservation.
#
# Aucun `order_by` n'est accepté par la réservation (oto#101, volet 2, ouvert) : le
# jour où il l'est, il passe DEVANT cette clé, qui reste le départage — sans quoi un
# ordre explicite sur une colonne que le traitement ne fait pas avancer rouvrirait
# le livelock entre lignes de même rang.
_ORDRE_DE_SERVICE = "claimed_at ASC NULLS FIRST, row_id ASC"

# `claimed_at` : l'instant de la dernière PRISE d'une ligne (réservation par
# `claim_next`, ou par `claim_row` quand elle change de mains). Ni le relâchement,
# ni l'expiration, ni l'écriture ne l'effacent — c'est une mémoire de service, pas
# un bail. Posée par le démarrage (base neuve, ou existante si la révision 0030 n'a
# pas été jouée) et par la révision 0030, idempotents l'un envers l'autre.
DDL_COLONNE_DERNIERE_PRISE = (
    "ALTER TABLE datastore_rows ADD COLUMN IF NOT EXISTS claimed_at TIMESTAMPTZ")
INDEX_FILE = "idx_datastore_rows_file"
# Partiel sur `abandon_reason IS NULL` : une ligne sortie de la file n'y a pas de
# place, et le pick porte ce prédicat mot pour mot (`_LIBRE_ET_EN_FILE`).
_CORPS_INDEX_FILE = (f"{INDEX_FILE} ON datastore_rows "
                     "(ns_id, claimed_at ASC NULLS FIRST, row_id) "
                     "WHERE abandon_reason IS NULL")
DDL_INDEX_FILE = f"CREATE INDEX IF NOT EXISTS {_CORPS_INDEX_FILE}"

#: La révision qui pose `INDEX_PAR_RUN`.
REVISION_LIGNES_PAR_RUN = "20261204_1600_lignes_par_run"
#: Les lignes qu'un RUN tient (`claimed_run = %s`) : `datastore_active_leases_of`
#: (piste d'adresse #517, `hors_org.tenu_par_le_run` à chaque résolution de tableau
#: sous un run) et `datastore_release_by_run` (`run_finish`, `complete`). Sans lui,
#: chacun de ces appels parcourait TOUTE la table des lignes — mesuré en production le
#: 04/12/2026 : 6 parcours complets par minute de 747 000 lignes (1,2 Go), pour 195
#: lignes qui portent un run. Partiel sur `claimed_run IS NOT NULL` : l'index ne pèse
#: que les lignes réservées, et `claimed_run = %s` l'implique, le planificateur le prend
#: sans que les requêtes changent.
#: Seuil bas : au démarrage, la construction non concurrente bloquerait les écritures
#: des lignes ; au-delà, le geste manuel CONCURRENTLY
#: (`oto-mcp maintenance index-concurrents 20261204_1600_lignes_par_run`).
INDEX_PAR_RUN = IndexConcurrent(
    nom="idx_datastore_rows_claimed_run", table="datastore_rows",
    forme="(claimed_run) WHERE claimed_run IS NOT NULL",
    revision=REVISION_LIGNES_PAR_RUN, max_lignes=10_000)


def _perimetre_reclamable(ns_id: int, filters: Optional[list]) -> tuple:
    """Le périmètre réclamable de `claim_next`.

    `abandon_reason IS NULL` est un filet de PLATEFORME, indépendant du filtre du
    client : une ligne sortie de la file ne se sert plus, même à un appelant qui ne
    filtre sur rien. Le filtre dit ce que l'appelant VEUT ; ceci dit ce que le tableau
    a le DROIT de servir.

    ⚠️ Un comptage « ce que la file servirait » a existé du 09/09 au 13/09/2026, jamais
    branché, et retiré sur décision : « la plateforme ne compte pas à la place de
    l'agent ». **Renversé le 14/09/2026** pour l'ordonnanceur des campagnes hébergées,
    qui tirait au hasard entre une file de 171 lignes et une file vide
    (`datastore_compter_reservables`, juste en dessous), puis pour le superviseur d'une
    campagne (`oto_fleet op=state`). Il ne part jamais avec un travail ni dans une
    consigne : l'agent qui réserve découvre toujours la file en réservant.
    """
    fclauses, fparams = _ds_filter_clauses(filters)
    where = "WHERE " + _LIBRE_ET_EN_FILE
    params: list = [ns_id, *fparams]
    for c in fclauses:
        where += f" AND {c}"
    return where, params


def datastore_compter_reservables(ns_id: int, perimetres: dict) -> dict:
    """`{clé: lignes que claim_next servirait}` pour plusieurs périmètres d'UN tableau,
    en UN scan. Ne réserve rien, n'écrit rien.

    `perimetres` = `{clé: filtres}`, les filtres étant ceux que `claim_next` passerait
    (`datastore/file_de_travail.perimetre_de_reservation`).

    ⚠️ **La passe d'abandon n'est pas appelée — un comptage qui écrit serait un piège —
    mais son effet est reproduit** : `claim_next` verse d'abord dans l'état d'abandon
    les lignes libres à `claims ≥ plafond`, qui sortent alors de la file. Les compter
    sur-estimerait exactement ce qu'on veut savoir. D'où `claims < plafond`, avec le
    plafond DÉCLARÉ au schéma : le paramètre `max_claims` d'un appel ne peut que
    l'assouplir (`rowabandon.plafond_de`), le compte est donc un plancher dans ce cas.
    Un schéma au plafond mal déclaré LÈVE ici comme il lève à la réservation.

    ⚠️ **Un scan par tableau, et `data` détoasté UNE fois par ligne.** Mesuré sur 8 910
    lignes larges, base au schéma servi : un compte par campagne coûte ~150 ms (et la
    file VIDE est la plus chère, le scan va au bout). Grouper les campagnes d'un tableau
    en `count(*) FILTER` ne suffit pas : chaque `data ->> champ` de chaque filtre
    redétoaste le JSONB — 6 campagnes, 406 ms. La sous-requête le matérialise une fois
    (`data || '{}'`, `OFFSET 0` pour qu'elle ne soit pas aplatie) : 67 ms, mêmes
    comptes. Elle expose aussi les colonnes réelles que les filtres méta visent
    (`row_id`, `created_at`, `updated_at` — `query._DS_META_*_COLS`).

    Le chiffre est une PHOTO : entre le comptage et la réservation, un autre worker
    peut prendre la dernière ligne."""
    if not perimetres:
        return {}
    cles = list(perimetres)
    colonnes, params = [], []
    for i, cle in enumerate(cles):
        fclauses, fparams = _ds_filter_clauses(perimetres[cle])
        colonnes.append(f"count(*) FILTER (WHERE {' AND '.join(fclauses) or 'TRUE'}) AS n{i}")
        params.extend(fparams)
    where = _LIBRE_ET_EN_FILE
    params.append(ns_id)
    politique = plafond_de(ns_id)
    if politique is not None:
        where += " AND claims < %s"
        params.append(politique.valeur)
    with _connect() as conn:
        # `rev` n'est lu par aucun filtre : il suit l'invariant « une projection de
        # ligne porte sa révision » (`test_revision_de_ligne.py`), plus simple à tenir
        # sans exception qu'avec une.
        row = conn.execute(
            f"SELECT {', '.join(colonnes)} FROM ("
            "  SELECT row_id, created_at, updated_at, data || '{}'::jsonb AS data, rev"
            f"    FROM datastore_rows WHERE {where} OFFSET 0) lignes",
            tuple(params)).fetchone()
    return {cle: int(row[f"n{i}"]) for i, cle in enumerate(cles)}


# Nombre d'essais sur `DeadlockDetected` — même idiome que `init_db()`
# (`_init.py::init_db`), symétrique côté trafic vivant plutôt que côté migration :
# un `ALTER`/`ADD CONSTRAINT` de boot tient un `AccessExclusiveLock` sur des dizaines
# de tables dans une seule transaction (commentaire d'`init_db`, incident Sentry du
# 2026-07-30) ; si PG choisit pour VICTIME un `claim_next` en vol plutôt que la
# migration, l'agent reçoit `deadlock detected` en pleine face pour une contention
# purement liée au déploiement, pas à son propre travail. `init_db` rejoue déjà sa
# propre transaction ; ceci fait le symétrique côté appelant, sur la SEULE ressource
# perdue par un rejeu (le pick lui-même — jamais posé faute de gagner la course), pas
# sur tout l'outil MCP.
_CLAIM_DEADLOCK_ATTEMPTS = "OTO_MCP_CLAIM_DEADLOCK_ATTEMPTS"


def datastore_claim_next(ns_id: int, *, worker: str, lease_seconds: int = 900,
                         filters: Optional[list] = None,
                         run_id: Optional[str] = None,
                         max_claims: Optional[int] = None) -> Optional[dict]:
    """Claim atomique de la prochaine row claimable du namespace — la ligne servie
    le moins récemment, une ligne jamais servie d'abord, puis l'ordre de création
    (`_ORDRE_DE_SERVICE`, oto#101). `filters` = mêmes filtres whitelistés que
    la lecture (`_ds_filter_clauses`), typiquement `[{field:'status',op:'eq',…}]`.
    Renvoie la row (avec bail posé) ou None si plus rien à traiter.

    `max_claims` ASSOUPLIT pour cette passe le plafond de reprises en vigueur —
    déclaré au schéma (#433) ou de plateforme (oto#101). La réservation
    INCRÉMENTE le compteur de la ligne : c'est l'écriture qui le remet à zéro,
    jamais le fait de la reprendre.

    ⚠️ La passe d'abandon tourne AVANT le pick, hors de sa transaction : elle
    ramasse les lignes à bout que personne n'a relâchées (agent mort, bail
    expiré) — le relâchement, lui, s'occupe du cas nominal.

    Rejoue sur `DeadlockDetected` (oto-backend, Sentry PYTHON-STARLETTE-8Z) : la
    victime d'un cycle contre une migration de boot n'a RIEN posé — un rejeu est
    aussi sûr qu'un premier essai, jamais un double claim."""
    attempts = max(1, int(os.environ.get(_CLAIM_DEADLOCK_ATTEMPTS, "3")))
    for attempt in range(1, attempts + 1):
        try:
            return _datastore_claim_next_once(
                ns_id, worker=worker, lease_seconds=lease_seconds,
                filters=filters, run_id=run_id, max_claims=max_claims)
        except psycopg.errors.DeadlockDetected:
            if attempt == attempts:
                raise
            delay = 0.2 * attempt
            logger.warning(
                "datastore_claim_next(ns_id=%s): deadlock (tentative %d/%d) — "
                "nouvel essai dans %.1fs", ns_id, attempt, attempts, delay)
            time.sleep(delay)
    return None  # pragma: no cover — inatteignable (la boucle raise ou return)


def _datastore_claim_next_once(ns_id: int, *, worker: str, lease_seconds: int,
                               filters: Optional[list], run_id: Optional[str],
                               max_claims: Optional[int]) -> Optional[dict]:
    abandonner_les_lignes_a_bout(ns_id, max_claims=max_claims)
    where, params = _perimetre_reclamable(ns_id, filters)
    with _connect() as conn:
        picked = conn.execute(
            f"SELECT row_id FROM datastore_rows {where} "
            f"ORDER BY {_ORDRE_DE_SERVICE} LIMIT 1 FOR UPDATE SKIP LOCKED",
            tuple(params),
        ).fetchone()
        if not picked:
            return None
        row = conn.execute(
            "UPDATE datastore_rows SET claimed_by = %s, "
            "claimed_until = NOW() + (%s || ' seconds')::interval, claimed_run = %s, "
            "claims = claims + 1, claimed_at = NOW() "
            "WHERE ns_id = %s AND row_id = %s "
            + _RENDU,
            (str(worker), int(lease_seconds), run_id, ns_id, picked["row_id"]),
        ).fetchone()
        if row is not None and run_id:
            # Ce que la FILE a rendu à ce run (oto#243) — compté ICI, par la plateforme
            # qui sert la ligne : le worker ne sait pas ce qu'est une ligne (oto-runner
            # f082336). `+ 1` SANS COALESCE : `NULL + 1` reste NULL, donc un run ouvert
            # avant la colonne reste « non mesuré » au lieu d'un compte partiel qui se
            # lirait complet. `datastore_claim_row` ne compte pas : il RENOUVELLE aussi
            # un bail, et c'est la file pilotée à la main.
            # Ordre des verrous : ligne du tableau PUIS ligne du run. Aucune transaction
            # ne prend un run puis une ligne de tableau — `finish_run` n'écrit que le
            # run, la libération que les lignes, la purge des runs ni l'un ni l'autre
            # d'un tableau —, donc aucun cycle possible.
            conn.execute("UPDATE runs SET lignes_reservees = lignes_reservees + 1 "
                         "WHERE run_id = %s", (run_id,))
        return dict(row) if row else None


def datastore_claim_row(ns_id: int, row_id: str, *, worker: str,
                        lease_seconds: int = 900,
                        run_id: Optional[str] = None,
                        filters: Optional[list] = None) -> Optional[dict]:
    """Claim d'une row **nommée** (≠ pick de la suivante) — la file pilotée par un
    humain, qui choisit la ligne qu'il traite et à qui le serveur la réserve.

    Même condition d'éligibilité que `datastore_claim_next` (bail NULL ou expiré),
    plus le RENOUVELLEMENT par le même worker : rafraîchir son écran ne doit pas
    coûter sa propre ligne. L'UPDATE conditionnel EST l'atomicité — deux appels
    concurrents sur la même row, un seul repart avec le bail.

    `filters` = le périmètre déclaré au tableau (#517), dans la clause de l'UPDATE :
    une ligne hors périmètre n'est pas réservable, même nommée, même par son
    titulaire — sinon la réservation ciblée serait la porte de côté du périmètre.

    None = row absente, hors périmètre, OU sous bail actif d'un AUTRE worker ; les
    distinguer coûte une relecture, laissée à l'appelant (chemin d'échec seulement).

    ⚠️ Le compteur de reprises monte ici aussi (#433) — mais sur une PRISE, pas sur
    un renouvellement : reprendre une ligne dont le bail a lâché compte, la garder
    non. `claim_next`, lui, n'a pas la nuance à porter : sa clause d'éligibilité
    exclut déjà le bail actif, donc il ne renouvelle jamais rien.

    ⚠️ **Renouveler ne change pas de run** (oto#230) : la même distinction décide de
    `claimed_run`. Une PRISE pose le run de l'appel ; un renouvellement garde celui
    du bail qu'il prolonge. `claimed_run` est la SEULE preuve de titularité en
    écriture (`FileDeTravailMixin._lease_guard`), alors que `worker` est un libellé
    que l'appelant choisit : le réécrire sur la foi du libellé détachait le run qui
    tenait la ligne (renouvelée hors run, elle ne se libérait plus à la fin du run et
    son titulaire se voyait refuser l'écriture) ou la rattachait à un autre. Changer
    de run, c'est libérer puis réserver — deux gestes, chacun tracé."""
    fclauses, fparams = _ds_filter_clauses(filters)
    perimetre = "".join(f" AND {c}" for c in fclauses)
    # RÉSERVER, c'est PRENDRE une ligne : un nouveau titulaire, ou une ligne dont le
    # bail a lâché. Le titulaire qui renouvelle ne la prend pas — elle ne lui a jamais
    # échappé — donc son geste ne consomme pas le plafond (#433) : sur une file
    # pilotée à la main, rafraîchir son écran est le geste le plus banal, et le
    # compter la viderait de ses lignes. Il ne change pas non plus le run qui la
    # tient (oto#230, cf. docstring), ni sa date de prise (oto#101).
    # ⚠️ Les colonnes lues dans le SET sont celles d'AVANT l'UPDATE (PG) :
    # `claimed_until` désigne bien le bail que cet appel remplace.
    prise = "(claimed_until IS NULL OR claimed_until < NOW())"
    with _connect() as conn:
        row = conn.execute(
            "UPDATE datastore_rows SET claimed_by = %s, "
            "claimed_until = NOW() + (%s || ' seconds')::interval, "
            f"claimed_run = CASE WHEN {prise} THEN %s ELSE claimed_run END, "
            f"claims = claims + CASE WHEN {prise} THEN 1 ELSE 0 END, "
            # Même nuance pour la mémoire de service (oto#101) : une PRISE la date,
            # un renouvellement ne déplace pas la ligne dans la file.
            f"claimed_at = CASE WHEN {prise} THEN NOW() ELSE claimed_at END "
            f"WHERE ns_id = %s AND row_id = %s AND ({prise} OR claimed_by = %s)"
            + perimetre + " " + _RENDU,
            (str(worker), int(lease_seconds), run_id, ns_id, row_id, str(worker),
             *fparams),
        ).fetchone()
        return dict(row) if row else None


def datastore_row_within(ns_id: int, row_id: str, filters: list) -> bool:
    """Cette ligne est-elle DANS le périmètre (#517) ? Le chemin d'échec de
    `datastore_claim_row` : un None y couvre trois situations, et « hors périmètre »
    se dit autrement que « prise par un autre » — l'une s'attend, l'autre s'instruit.
    Jugé par le MÊME moteur que le pick, jamais par une évaluation Python du filtre
    qui divergerait de lui."""
    fclauses, fparams = _ds_filter_clauses(filters)
    where = "WHERE ns_id = %s AND row_id = %s" + "".join(f" AND {c}" for c in fclauses)
    with _connect() as conn:
        hit = conn.execute(
            f"SELECT 1 AS ok FROM datastore_rows {where}",
            (ns_id, row_id, *fparams)).fetchone()
        return hit is not None


def datastore_release_by_run(run_id: str, *, erreur: Optional[str] = None) -> int:
    """Libère toutes les lignes réservées sous ce run — la TROISIÈME voie du verrou.

    Appelée à la fermeture d'un run, quel que soit son issue (`done`, `failed`,
    `blocked`) : un run qui se termine ne travaille plus, donc ne tient plus rien.

    ⚠️ **Ce qu'elle NE couvre PAS, contrairement à ce que ce commentaire affirmait :
    l'agent qui MEURT.** Un agent mort n'appelle pas `run_finish` — c'est la
    définition. `stale` est par ailleurs DÉRIVÉ (`run_status.is_stale`), jamais posé :
    rien ne ferme un run abandonné, donc rien ne libère ses lignes. Le seul filet pour
    ce cas reste l'expiration du bail, celui qui a mis **18 jours** à jouer sur la
    seule ligne réservée qu'ait portée la production. Le ramassage des runs abandonnés
    est une décision à part (#324).

    Ce qu'elle couvre réellement : l'agent qui TERMINE son run en oubliant de relâcher
    ses lignes. Plus petit que promis, et probablement le cas fréquent.

    Depuis #633 (29/08/2026), un second appelant : la conclusion d'un job du runner
    (`runner.jobs` op=complete) — le WORKER survit à l'agent mort et libère le run
    que le job connaît. L'agent conversationnel (hors runner) qui meurt reste au bail.

    ⚠️ Aucune garde de worker ici, et c'est voulu : la garde du release protège d'un
    agent qui libérerait la ligne d'un AUTRE. Ici c'est le run lui-même qui se ferme —
    il ne peut libérer que ce qu'il tenait, la clause `claimed_run = %s` s'en charge.

    `erreur` = l'échec que l'appelant connaît (la conclusion en échec d'un travail) :
    une ligne que ce relâchement fait abandonner le porte dans son motif (#491).

    Rend le nombre de lignes libérées (0 = le cas normal, un run qui n'a rien
    réservé)."""
    if not run_id:
        return 0
    liberees = _relacher("claimed_run = %s", (str(run_id),))
    _juger_le_plafond(liberees, erreur=erreur)
    return len(liberees)


def _juger_le_plafond(liberees: list[dict], *, erreur: Optional[str] = None) -> None:
    """Un relâchement sans écriture est LE geste que le plafond mesure : le traitement
    s'est conclu, la ligne revient intacte. L'évaluation suit la libération, jamais
    l'inverse — une ligne encore sous bail n'est pas à bout. Une ligne AVANCÉE a été
    écrite (`claims = 0`) : le plafond ne la concerne pas, et ne la prend pas.

    Le run qui tenait chaque ligne part avec elle : le relâchement vient de l'effacer
    de la ligne, et c'est lui que l'abandon interroge et garde (#491)."""
    par_tableau: dict = {}
    for r in liberees:
        par_tableau.setdefault(int(r["ns_id"]), {})[r["row_id"]] = r["run"]
    for ns_id, relachees in par_tableau.items():
        abandonner_les_lignes_a_bout(ns_id, relachees=relachees, erreur=erreur)


def _relacher(clause: str, params: tuple, *, precondition=None) -> list[dict]:
    """Libère les lignes sous bail que `clause` désigne, et AVANCE dans la même
    transaction celles qu'une passe a écrites (oto#95, `rowavance`) — l'unique
    relâchement, que la ligne soit rendue une à une (`data_release`, libération forcée)
    ou en bloc (`run_finish`, conclusion d'un job).

    **Une transaction, la ligne verrouillée de bout en bout** : libérer puis avancer en
    deux temps laisserait une réservation s'intercaler et prendre la ligne dans son
    état d'AVANT — la passe qu'on vient de faire serait refaite. `claim_next` saute la
    ligne verrouillée (`SKIP LOCKED`), et la retrouve à l'état suivant.

    L'avance est une écriture du SERVEUR, comme l'abandon : même geste que l'appel qui
    relâche (on le retrouve), source `system`, acteur `service:file-de-travail` — et
    rattachée au RUN qui tenait la ligne, pas à celui de l'appel (un `run_finish`, un
    superviseur qui force) : c'est sa passe qu'elle conclut.

    `precondition(conn)` = un contrôle sous la même transaction, avant tout geste
    (la révision attendue d'oto#217). Rend `[{ns_id, row_id, run, avance}]`, `run` =
    le run qui tenait la ligne, `avance` = `{field, from, to}` ou None."""
    with geste.comme(geste.SYSTEM, acteur=geste.service(_ACTEUR_FILE)), \
            ecriture_de_lignes() as conn:
        if precondition is not None:
            precondition(conn)
        lignes = conn.execute(
            "SELECT ns_id, row_id, data, claims, claimed_at, claimed_run "
            f"FROM datastore_rows WHERE {clause} AND claimed_by IS NOT NULL "
            "ORDER BY ns_id, row_id FOR UPDATE", params).fetchall()
        if not lignes:
            return []
        a_poser = {(a.ns_id, a.row_id): a for a in avances(conn, lignes)}
        conn.execute(
            "UPDATE datastore_rows SET claimed_by = NULL, claimed_until = NULL, "
            "claimed_run = NULL "
            f"WHERE {clause} AND claimed_by IS NOT NULL", params)
        for a in a_poser.values():
            # Le run de la passe, pour le journal : un réglage de transaction, comme
            # le reste de l'estampille (`estampille._POSER`) — il vaut pour l'UPDATE
            # qui suit, le suivant le repose.
            conn.execute("SELECT set_config('oto.run_id', %s, true)",
                         (a.run_id or "",))
            conn.execute(
                "UPDATE datastore_rows SET "
                "  data = jsonb_set(data, ARRAY[%s], %s::jsonb, true), "
                "  updated_at = NOW() "
                "WHERE ns_id = %s AND row_id = %s",
                (a.champ, json.dumps(a.cellule), a.ns_id, a.row_id))
            logger.info(
                "datastore: ligne avancée — tableau=%s ligne=%s %s → %s run=%s",
                a.ns_id, a.row_id, a.depuis, a.vers, a.run_id)
    return [{"ns_id": int(r["ns_id"]), "row_id": r["row_id"], "run": r["claimed_run"],
             "avance": (a_poser[(int(r["ns_id"]), str(r["row_id"]))].rendu()
                        if (int(r["ns_id"]), str(r["row_id"])) in a_poser else None)}
            for r in lignes]


def datastore_active_lease(ns_id: int, row_id: str) -> Optional[dict]:
    """Le bail ACTIF d'une ligne, ou None — expiré compte pour libre.

    ⚠️ « Actif » est la nuance qui empêche la protection en écriture de devenir un
    mur : un bail expiré ne protège rien (son titulaire est mort), sinon le zombie de
    18 jours mesuré en production aurait bloqué cette ligne pendant 18 jours."""
    with _connect() as conn:
        row = conn.execute(
            "SELECT claimed_by, claimed_until, claimed_run FROM datastore_rows "
            "WHERE ns_id = %s AND row_id = %s AND claimed_by IS NOT NULL "
            "  AND claimed_until IS NOT NULL AND claimed_until > NOW()",
            (ns_id, row_id)).fetchone()
        return dict(row) if row else None


def datastore_claimed_rows(ns_id: int) -> list[dict]:
    """Rows sous bail de file de travail (ADR 0046 D) — la vue « en cours » du
    dashboard. Bail actif OU expiré confondus (le consommateur tranche sur
    `claimed_until`), plus ancien bail d'abord."""
    with _connect() as conn:
        rows = conn.execute(
            "SELECT row_id, created_at, updated_at, data, rev, claimed_by, claimed_until, "
            "       claimed_run, claims, abandon_reason, abandon_run, "
            "       (claimed_until IS NOT NULL AND claimed_until > NOW())"
            "           AS claim_active "
            "FROM datastore_rows WHERE ns_id = %s AND claimed_by IS NOT NULL "
            "ORDER BY claimed_until ASC",
            (ns_id,),
        ).fetchall()
        return [dict(r) for r in rows]


def datastore_active_leases_of(*, run_id: Optional[str] = None,
                               worker: Optional[str] = None) -> list[dict]:
    """Les lignes qu'un run (et, si donné, un worker) tient EN CE MOMENT — la
    réservation lue comme une adresse (#517).

    ⚠️ Baux ACTIFS seulement, contrairement à `datastore_claimed_rows` qui rend aussi
    les baux échus pour la vue du dashboard : ici la réponse sert à DÉSIGNER une ligne
    où écrire. Un bail échu ne désigne plus rien — la ligne est peut-être déjà repartie
    à quelqu'un d'autre, et écrire dessus au nom d'un bail mort est exactement ce que
    le verrou natif interdit.

    Sans `run_id`, aucune ligne : l'appartenance se prouve par le jeton de run, jamais
    par le seul nom de worker — celui-ci est une étiquette que l'appelant choisit, donc
    qu'un autre peut porter. Il ne sert qu'à RESTREINDRE.

    Rendu volontairement étroit (`ns_id`, `row_id`) : l'appelant nomme les tableaux
    lui-même, et rapatrier ici la jointure obligerait ce module — qui ne connaît que
    le bail — à connaître le catalogue."""
    if not run_id:
        return []
    garde = "" if worker is None else " AND claimed_by = %s"
    params: tuple = (run_id,) if worker is None else (run_id, str(worker))
    with _connect() as conn:
        rows = conn.execute(
            "SELECT ns_id, row_id, claimed_by, claimed_until FROM datastore_rows "
            "WHERE claimed_run = %s AND claimed_until IS NOT NULL "
            f"AND claimed_until > NOW(){garde} ORDER BY claimed_until ASC",
            params,
        ).fetchall()
        return [dict(r) for r in rows]


def datastore_release_claim(ns_id: int, row_id: str, worker: Optional[str], *,
                            expected_revision: Optional[int] = None,
                            avance: Optional[dict] = None) -> bool:
    """Libère le bail d'une row. `worker` non-None = gardé (on ne libère pas le
    claim d'un autre) ; None = libération inconditionnelle (chemin interne : entrée
    en état terminal, supervision humaine). Renvoie False si rien n'a été libéré (pas
    de bail, ou bail d'un autre worker).

    Efface aussi `claimed_run` (#664) : `datastore_release_by_run` compte TOUT ce qui
    porte le run, donc une ligne rendue à la main mais restée marquée serait recomptée
    par `run_finish` / `complete` dans `rows_released`.

    `expected_revision` (oto#217) = la révision de la ligne telle que l'appelant l'a
    lue — la précondition des DEUX régimes, faute de quoi elle serait inerte sur celui
    qui en a le plus besoin : la libération forcée, qui n'a aucune garde. Jugée sous le
    verrou de la ligne, avant l'UPDATE : `RowNotFound` si la ligne n'existe plus,
    `RevisionConflict` si elle a changé depuis la lecture (une réservation reprise par
    un autre worker EN EST une), et zéro ligne touchée dans les deux cas.

    `avance` = dict OUT (patron `trace`) : reçoit `{field, from, to}` quand la ligne,
    écrite par sa passe, est passée à l'état suivant (oto#95, `_relacher`)."""
    guard = "" if worker is None else " AND claimed_by = %s"
    params: tuple = (ns_id, row_id) if worker is None else (ns_id, row_id, str(worker))

    def _revision_attendue(conn) -> None:
        if expected_revision is None:
            return
        from ..datastore.errors import RevisionConflict, RowNotFound
        locked = conn.execute(
            "SELECT rev FROM datastore_rows "
            "WHERE ns_id = %s AND row_id = %s FOR UPDATE",
            (ns_id, row_id)).fetchone()
        if locked is None:
            raise RowNotFound(row_id)
        if int(locked["rev"]) != int(expected_revision):
            raise RevisionConflict(row_id, expected_revision, locked["rev"])

    liberees = _relacher(f"ns_id = %s AND row_id = %s{guard}", params,
                         precondition=_revision_attendue)
    if liberees and liberees[0]["avance"] and avance is not None:
        avance.update(liberees[0]["avance"])
    # Rendre la ligne sans l'avoir écrite est le cas NOMINAL du faux départ : c'est
    # ici, à la ligne qu'on vient de relâcher, que le plafond se juge.
    _juger_le_plafond(liberees)
    return bool(liberees)
