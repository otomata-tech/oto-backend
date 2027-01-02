"""Lire `data` une fois par ligne, et la VALEUR d'une colonne une fois par ligne.

Deux coûts se cumulaient sur un grand tableau trié, filtré ou compté
(oto-backend#980 et suites) :

- **`data` relue** : PostgreSQL détoaste une colonne à CHAQUE référence, sans cache.
  `data || '{}'::jsonb` rend `data` détoastée, et `OFFSET 0` interdit au planificateur
  de déplier la sous-requête : `r.d->k` lit ensuite une valeur déjà en mémoire, quel que
  soit le nombre de colonnes ;
- **la règle de valeur rejouée** : `paths._REGLE_VALEUR` lit la case jusqu'à sept fois, et
  un tri typé l'écrivait huit fois, ses compteurs cinq. Ici elle est écrite UNE fois par
  colonne, et filtres, tri et compteurs lisent son résultat, une colonne SQL `v<i>`.

Ce module CONSTRUIT des fragments, il n'exécute rien (comme `query`, `paths`). Les règles
n'y sont pas recopiées : la valeur vient de `leaf_read_sql`, la conformité d'un tri typé de
`query._order_guards`."""
from __future__ import annotations

from typing import Callable

from .paths import leaf_read_sql, split_layer

__all__: list[str] = []

#: Une lecture de colonne : son nom → `(fragment SQL, paramètres)`, comme `field_read_sql`.
Lecture = Callable[[str], tuple[str, list]]


def data_une_fois_sql(where_sql: str) -> str:
    """La source `r` des lignes de `where_sql`, `data` détoastée UNE fois dans `r.d`.

    Pas une projection de ligne : `d` ne se sert jamais tel quel, l'appelant rejoint
    `datastore_rows` pour servir la ligne avec son `rev`. D'où `d` hors de l'ordre des
    colonnes d'une ligne, que `test_revision_de_ligne` prend pour une ligne servie."""
    return ("(SELECT row_id, data || '{}'::jsonb AS d, created_at, updated_at "
            f"FROM datastore_rows {where_sql} OFFSET 0) r")


def valeurs_une_fois_sql(cles: list[str], where_sql: str, where_params: list
                         ) -> tuple[str, list, Lecture]:
    """`(source, params, lecture)` : la source `s` des lignes de `where_sql`, qui porte
    `row_id`, `created_at`, `updated_at` et la VALEUR de chaque colonne de `cles`,
    évaluée une fois. `lecture` rend la colonne SQL de la valeur d'une clé : elle prend la
    place de `field_read_sql` là où `s` prend celle de `datastore_rows`.

    `cles` = des colonnes de premier niveau (`query.thinnable_read_keys`) : ni couche, ni
    chemin de liste. Une clé absente donne une case NULL, un `null` JSON une case `null` ;
    la règle de valeur rend NULL pour les deux, comme sur `data`.

    ⚠️ Les `OFFSET 0` portent le gain : sans eux le planificateur déplie les
    sous-requêtes et réécrit la règle entière à chaque emploi de `v<i>`."""
    cases = ", ".join(f"r.d->%s AS c{i}" for i in range(len(cles)))
    # `leaf_read_sql(…, None)` lit la case elle-même, par la règle de toute colonne.
    valeurs = ", ".join(f"{leaf_read_sql(f'c.c{i}', [], None)[0]} AS v{i}"
                        for i in range(len(cles)))
    source = (f"(SELECT row_id, created_at, updated_at, {valeurs} FROM "
              f"(SELECT row_id, created_at, updated_at, {cases} "
              f"FROM {data_une_fois_sql(where_sql)} OFFSET 0) c OFFSET 0) s")
    rang = {k: i for i, k in enumerate(cles)}

    def lecture(champ: str) -> tuple[str, list]:
        # Un champ hors de `cles` est une erreur de construction : KeyError, jamais une
        # colonne lue comme vide.
        return f"s.v{rang[split_layer(champ)[0]]}", []

    return source, [*cles, *where_params], lecture
