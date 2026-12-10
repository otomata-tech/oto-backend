"""Remplissage des vecteurs de classement (#318) — boucle de fond, jamais au boot.

Le classement par pertinence recalculait `to_tsvector` par candidat : 674 ms sur un
mot fréquent, contre 0,2 ms pour le même filtre sans classement. Une colonne
matérialisée par source le ramène à 10 ms — encore faut-il la remplir, et c'est ici.

## Pourquoi en fond, et pas au démarrage

Parce que la variante qui remplissait toute seule (`GENERATED ALWAYS AS … STORED`)
réécrit la table sous **verrou exclusif** : mesuré à **7,55 s sur `datastore_rows`**
au volume de production. Sur une base partagée entre production et préproduction, ce
n'est pas un démarrage plus lent — c'est une interruption de service sur la table la
plus chargée, au moment précis d'un déploiement.

Le remplissage est donc **borné par tranche** (verrou par ligne, jamais sur la table)
et hors du chemin de démarrage, qui reste sous le healthcheck du deploy.

## Pourquoi la boucle NE S'ARRÊTE PAS quand tout est rempli

Elle devient la **réconciliation**. Le vecteur s'écrit dans le chemin d'écriture, mais
une écriture qui l'aurait raté laisse une ligne à `NULL` — le tour suivant la reprend.
C'est ce qui permet de se passer d'un déclencheur en base : l'intégrité vit dans le
code, et le rattrapage est le filet.

Rien ne peut mentir entre-temps : le classement lit `COALESCE(colonne, expression)`,
donc une ligne non remplie se classe exactement comme avant. **Aucun silence n'est
possible**, ce qui est la propriété qui a fait préférer cette forme à une bascule.

## Pourquoi une source à jour est revue de moins en moins souvent

Trouver les `NULL` n'est pas gratuit : la colonne n'a aucun index (`db/search.py`,
`rank_column_ddl`, et c'est voulu — l'écriture la touche deux fois par ligne, un index
lui retirerait ses mises à jour HOT). Quand moins de `_BATCH` lignes manquent, la
tranche lit donc la table ENTIÈRE pour ne rien trouver. Mesuré en production : sur la
table des lignes de tableau (plus de 750 000 lignes, 1,2 Go), un parcours complet toutes
les ~17 s, soit l'essentiel des lectures de la base, pendant des jours où la
réconciliation n'a rempli AUCUNE ligne — le maintien à l'écriture suffisait.

Donc chaque source a sa cadence : un tour vide double son attente, jusqu'à
`_PLAFOND_S` ; un tour qui remplit la ramène à `_POLL_S`. Une base neuve ou une colonne
fraîchement ajoutée se remplit au rythme d'avant ; une base à jour paie un parcours par
source tous les quarts d'heure. Le `COALESCE` couvre l'intervalle, sans rang faux.
"""
from __future__ import annotations

import asyncio
import logging
import time
from typing import Iterable, Optional

from starlette.concurrency import run_in_threadpool

from .db import search as _search
from .db._conn import _connect

logger = logging.getLogger(__name__)

# Rythme lent : le remplissage n'est pas interactif, et le `COALESCE` fait que
# l'absence de vecteur ne coûte que… ce que ça coûtait avant. Rien ne presse.
_POLL_S = 15
# Tranche : assez pour avancer, assez peu pour que le verrou reste au grain de la
# ligne. 43 782 lignes se rattrapent en une quinzaine de minutes à ce rythme, sans
# que personne ne s'en aperçoive.
_BATCH = 500
# Attente maximale d'une source dont les tours reviennent vides (cf. docstring) : la
# réconciliation reste vivante, sans relire une grande table toutes les 15 s.
_PLAFOND_S = 15 * 60


def prochaine_attente(attente: float, remplies: int) -> float:
    """L'attente avant le prochain tour d'une source : `_POLL_S` dès qu'elle a rempli
    une ligne, sinon le double de l'actuelle, borné à `_PLAFOND_S`. Pure."""
    if remplies:
        return _POLL_S
    return min(max(attente, _POLL_S) * 2, _PLAFOND_S)


def _backfill_round(tables: Optional[Iterable[str]] = None) -> dict:
    """Un tour SYNC (threadpool) : une tranche par source qui en a besoin.

    Une source par tour plutôt que tout d'un coup : deux transactions courtes valent
    mieux qu'une longue, et une source en erreur n'empêche pas les autres d'avancer.
    `tables` restreint le tour aux sources échues (défaut : toutes) ; le tour lui-même
    ne garde aucun état — la cadence vit dans la boucle.
    """
    faits: dict = {}
    for table in (_search.RANKED_SOURCES if tables is None else tables):
        try:
            with _connect() as conn:
                cur = conn.execute(_search.rank_backfill_sql(table, _BATCH))
                n = cur.rowcount or 0
        except Exception as e:  # noqa: BLE001 — table absente, droit manquant : on continue
            logger.warning("rank_backfill: %s ignorée (%s)", table, e)
            continue
        if n:
            faits[table] = n
    return faits


async def run_rank_backfill_loop(interval: int = _POLL_S) -> None:
    """La boucle, composée au lifespan (`server._bg_loops`).

    Séparée du worker d'extraction et de celui des embeddings, pour la raison qui vaut
    pour les trois : des domaines de panne disjoints. Celle-ci ne dépend d'aucun
    service tiers — elle ne fait que du SQL — donc rien ne doit pouvoir la taire."""
    logger.info("rank_backfill: démarré (poll %ss, plafond %ss, tranche %s).",
                interval, _PLAFOND_S, _BATCH)
    attente: dict[str, float] = {}
    echeance: dict[str, float] = {}
    while True:
        maintenant = time.monotonic()
        dues = [t for t in _search.RANKED_SOURCES if echeance.get(t, 0) <= maintenant]
        if dues:
            try:
                faits = await run_in_threadpool(_backfill_round, dues)
                if faits:
                    logger.info("rank_backfill: %s",
                                ", ".join(f"{t}+{n}" for t, n in faits.items()))
                fin = time.monotonic()
                for t in dues:
                    attente[t] = prochaine_attente(attente.get(t, interval), faits.get(t, 0))
                    echeance[t] = fin + attente[t]
            except Exception as e:  # noqa: BLE001 — un tour raté ne tue pas la boucle
                logger.warning("rank_backfill: tour en échec : %s", e)
        await asyncio.sleep(interval)
