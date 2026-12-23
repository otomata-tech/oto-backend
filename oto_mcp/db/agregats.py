"""Exécuter un agrégat d'un tableau en lisant chaque ligne UNE fois.

Un agrégat lit forcément toutes les lignes qu'il compte : ce qui se paie par ligne est
tout son coût. La forme directe (`query._build_aggregate`) relit `data` jusqu'à sept fois
par emploi d'une colonne (`paths._REGLE_VALEUR`), et PostgreSQL la détoaste à chaque
fois. `source_unique` la remplace, quand les colonnes lues sont simples, par la source de
`lecture_unique` : `data` détoastée une fois, chaque valeur évaluée une fois.

Plusieurs agrégats du MÊME tableau, sous les MÊMES filtres, peuvent partager cette
lecture (`executer_ensemble`) : un écran d'app qui compte six colonnes lit le tableau une
fois, pas six. Ne se partagent que des COMPTES par une colonne simple (`cle_de_fusion`)."""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import TYPE_CHECKING, Any, Optional

if TYPE_CHECKING:
    from ..datastore.recherche import Recherche
from ._conn import _connect
from .lecture_unique import Lecture, valeurs_une_fois_sql
from .query import (_build_aggregate, _ds_filter_clauses, _ds_where, group_key,
                    thinnable_order_key, thinnable_read_keys)

__all__: list[str] = []


def _cles_lues(group_by, metrics: Optional[list]) -> Optional[set]:
    """Les colonnes que le regroupement et les métriques lisent, ou None quand l'une
    n'est pas une colonne simple (union, liste, couche) : la forme directe la sert."""
    champs = [group_by] if group_by else []
    conditions: list = []
    for m in metrics or []:
        if not isinstance(m, dict):
            return None
        if m.get("field"):
            champs.append(m["field"])
        if m.get("where"):
            if not isinstance(m["where"], (list, tuple)):
                return None
            _ds_filter_clauses(list(m["where"]))        # mal formée : lève, comme plus bas
            conditions.extend(m["where"])
    cles: set = set()
    for champ in champs:
        cle = thinnable_order_key(champ) if isinstance(champ, str) else None
        if cle is None:
            return None
        cles.add(cle)
    if conditions:
        lues = thinnable_read_keys(None, conditions)
        if lues is None:
            return None
        cles |= lues
    return cles


def _source(ns_id: int, cles: set, q: Optional["Recherche"], filters: Optional[list]
            ) -> Optional[tuple[tuple[str, str, list], Lecture]]:
    """La source qui porte la valeur de `cles` et des colonnes que les filtres lisent —
    None s'il n'y en a aucune.

    Un filtre qui ne lit pas `data` (`_id`, dates de la ligne), qu'on ne sait pas isoler
    (couche, chemin de liste) et `q` restent à la source, où un index peut les servir ;
    les autres lisent la valeur déjà évaluée."""
    dedans: list = []
    apres: list = []
    cles = set(cles)
    for f in filters or []:
        lues = thinnable_read_keys(None, [f])
        (dedans if lues is None else apres).append(f)
        cles |= lues or set()
    if not cles:
        return None
    ou, ou_params = _ds_where(ns_id, q, dedans)
    table, params, lecture = valeurs_une_fois_sql(sorted(cles), ou, ou_params)
    clauses, clauses_params = _ds_filter_clauses(apres, lecture)
    where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    return (table, where, params + clauses_params), lecture


def source_unique(ns_id: int, group_by, metrics: Optional[list], q: Optional["Recherche"],
                  filters: Optional[list]) -> Optional[tuple[tuple[str, str, list], Lecture]]:
    """`(source, lecture)` à passer à `_build_aggregate`, ou None quand la forme directe
    reste la bonne : une colonne qui n'est pas simple, aucune colonne lue (compter les
    lignes ne lit pas `data`), ou une entrée mal formée — c'est elle qui la refuse, avec
    son message."""
    try:
        _ds_where(ns_id, q, filters)      # mal formé, ou trop de filtres : lève
        cles = _cles_lues(group_by, metrics)
        return None if cles is None else _source(ns_id, cles, q, filters)
    except ValueError:
        return None


@dataclass(frozen=True)
class AgregatPret:
    """UN agrégat construit, donc validé (`_build_aggregate` lève sur une entrée mal
    formée) : il ne reste qu'à l'exécuter."""
    ns_id: int
    group_by: Any
    sql: str
    params: tuple
    noms: tuple          # `(alias SQL, nom servi)` par métrique, dans l'ordre demandé
    limit: int
    filters: Optional[list]
    #: Deux agrégats de même clé lisent les mêmes lignes et ne diffèrent que par la
    #: colonne comptée ; None = il ne partage sa lecture avec personne.
    cle_de_fusion: Optional[tuple] = None

    def groupe(self, valeur, mesures: dict) -> dict:
        """UN groupe tel que l'appelant le lit : sa valeur, puis ses métriques."""
        d: dict = {group_key(self.group_by): valeur} if self.group_by else {}
        for alias, nom in self.noms:
            v = mesures[alias]
            d[nom] = float(v) if isinstance(v, Decimal) else v
        return d


def _cle_de_fusion(ns_id: int, group_by, metrics: Optional[list], q, filters, limit: int
                   ) -> Optional[tuple]:
    """La clé sous laquelle un agrégat partage sa lecture, ou None. Seulement un compte de
    lignes (`count`, `count_rows`, sans champ ni condition) par UNE colonne simple, sans
    recherche. Les filtres se comparent tels que PostgreSQL les reçoit, texte et
    paramètres (`repr` : en Python, `1 == True`) : le périmètre de lignes d'un lecteur y
    est déjà. Écrits dans un autre ordre, ils ne se fusionnent pas."""
    if (q or not isinstance(group_by, str) or not group_by
            or thinnable_order_key(group_by) != group_by
            or not all(m.get("op") in ("count", "count_rows")
                       and not m.get("field") and not m.get("where") for m in metrics or [])):
        return None
    ou, params = _ds_where(ns_id, None, filters)
    return ns_id, limit, ou, repr(params)


def preparer(ns_id: int, *, group_by=None, metrics: Optional[list] = None,
             q: Optional["Recherche"] = None, filters: Optional[list] = None,
             limit: int = 1000) -> AgregatPret:
    """Construit l'agrégat sans rien lire. Lève `ValueError` sur une entrée mal formée."""
    unique = source_unique(ns_id, group_by, metrics, q, filters)
    if unique is None:
        sql, params, noms = _build_aggregate(ns_id, group_by, metrics, q, filters, limit)
    else:
        source, lecture = unique
        sql, params, noms = _build_aggregate(ns_id, group_by, metrics, q, filters, limit,
                                             lecture=lecture, source=source)
    return AgregatPret(
        ns_id=ns_id, group_by=group_by, sql=sql, params=tuple(params), noms=tuple(noms),
        limit=limit, filters=filters,
        cle_de_fusion=_cle_de_fusion(ns_id, group_by, metrics, q, filters, limit))


def executer(pret: AgregatPret) -> list[dict]:
    with _connect() as conn:
        lignes = conn.execute(pret.sql, pret.params).fetchall()
    return [pret.groupe(r.get("grp"), r) for r in lignes]


def _sql_ensemble(pret: AgregatPret, colonnes: list[str]) -> tuple[str, list]:
    """Le compte de chaque colonne de `colonnes` en UNE lecture, sous les filtres de
    `pret` : `(i, v, n)`, la colonne `i` = `colonnes[i]`, ses `limit` premiers groupes
    dans l'ordre d'un agrégat seul (`n` décroissant, puis la valeur, NULL en dernier).

    `GROUPING SETS` plutôt qu'une ligne déroulée par colonne (`count_by`) : une table de
    hachage par colonne, aucune ligne intermédiaire. Chaque colonne coupe ensuite SES
    groupes par un tri borné ; un `row_number()` les trierait tous. `GROUPING` dit de
    quelle colonne vient un groupe : c'est ce qui sépare le groupe des valeurs NULL d'une
    colonne simplement pas regroupée. Banc du 22/12/2026, six colonnes dont une à 43 000
    valeurs : 90 ms, contre 176 déroulée et 100 par six agrégats seuls."""
    (table, where, params), lecture = _source(pret.ns_id, set(colonnes), None, pret.filters)
    vals = [lecture(c)[0] for c in colonnes]
    portees = ", ".join(f"{v} AS g{i}" for i, v in enumerate(vals))
    # Le masque de GROUPING : un bit par colonne, la dernière au poids faible, à 0 pour la
    # colonne regroupée.
    n = len(vals)
    tous = (1 << n) - 1
    branches = " UNION ALL ".join(
        f"(SELECT {i} AS i, g{i} AS v, n FROM g WHERE masque = {tous ^ (1 << (n - 1 - i))} "
        f"ORDER BY n DESC, v ASC LIMIT %s)" for i in range(n))
    sql = (f"WITH g AS MATERIALIZED (SELECT GROUPING({', '.join(vals)}) AS masque, {portees}, "
           f"COUNT(*) AS n FROM {table} {where} "
           f"GROUP BY GROUPING SETS ({', '.join(f'({v})' for v in vals)})) "
           f"SELECT i, v, n FROM ({branches}) t ORDER BY i, n DESC, v ASC")
    return sql, params + [pret.limit] * n


def executer_ensemble(prets: list[AgregatPret]) -> list[list[dict]]:
    """Les groupes de chaque agrégat, dans l'ordre reçu, en UNE requête : ce que
    `executer` rendrait de chacun. Tous portent la même `cle_de_fusion`, non nulle."""
    cles = {p.cle_de_fusion for p in prets}
    if len(cles) != 1 or None in cles:
        raise ValueError("agrégats qui ne lisent pas les mêmes lignes")
    colonnes = list(dict.fromkeys(p.group_by for p in prets))
    sql, params = _sql_ensemble(prets[0], colonnes)
    with _connect() as conn:
        lignes = conn.execute(sql, tuple(params)).fetchall()
    comptes: dict[str, list] = {c: [] for c in colonnes}
    for r in lignes:
        comptes[colonnes[r["i"]]].append((r["v"], r["n"]))
    # Sans champ ni condition, chaque métrique vaut le nombre de lignes du groupe.
    return [[p.groupe(v, {alias: n for alias, _ in p.noms}) for v, n in comptes[p.group_by]]
            for p in prets]
