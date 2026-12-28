"""La grammaire des requêtes — construire une clause, jamais l'exécuter.

Extrait de `db/datastore.py` sans un changement de comportement (#325). La couture est
franche : **ici tout est PUR**. Ces fonctions rendent `(sql, params)` et ne touchent
jamais une connexion — ce qui les rend testables sans base, et c'est ce qui a permis de
figer la plupart des pièges du filtrage par des tests rapides.

Elles s'appuient sur `paths` pour désigner une valeur, et les fonctions qui EXÉCUTENT
(`datastore_list_rows`, `datastore_aggregate`…) restent dans le module de données.

⚠️ L'invariant qui vaut pour tout ce fichier : **le nom d'une colonne est TOUJOURS un
paramètre**, jamais interpolé dans le SQL. La seule exception est le chemin de la clé
métier, qui doit matcher son index d'expression à la chaîne près — et elle est traitée
dans `paths`, avec un littéral échappé.
"""
from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any, Optional

if TYPE_CHECKING:
    from ..datastore.recherche import Recherche
    from .lecture_unique import Lecture
from .lecture_unique import data_une_fois_sql, valeurs_une_fois_sql
from .paths import (
    FIELD_VALUE_PARAM_SQL,
    LAYER_VALUE_PARAM_SQL,
    field_read_sql,
    leaf_read_sql,
    list_items_sql,
    split_layer,
    split_list_path,
)

__all__ = ["group_key"]


_DS_FILTER_OPS = {"contains", "eq", "ne", "in", "gt", "gte", "lt", "lte", "empty", "not_empty"}


_DS_CMP_SQL = {"gt": ">", "gte": ">=", "lt": "<", "lte": "<="}


_DS_NUM_RE = re.compile(r"^-?[0-9]+(\.[0-9]+)?$")  # numérique strict (pas de nan/1e5)


def _ds_text(val: Any) -> str:
    """Valeur de filtre → sa forme TEXTE telle que `data ->> champ` la rendrait (#306).

    `->>` extrait le JSON **en texte**, avec les conventions du JSON : un booléen y
    ressort `"true"`/`"false"` en minuscules. `str(True)` rend `"True"` — majuscule,
    convention Python — donc la comparaison était `"true" = "True"`, fausse pour
    chaque ligne. Zéro résultat, **sans erreur** : SQL compare deux chaînes valides
    qui ne coïncident jamais, et « aucune correspondance » est une réponse honnête à
    une question qui n'était pas celle qu'on posait. Mesuré : 0 ligne contre 29.

    Même famille pour un flottant entier — `str(1.0)` rend `"1.0"` là où un entier
    stocké ressort `"1"`.

    ⚠️ Une CHAÎNE passe telle quelle, et c'est délibéré : des appelants contournent
    aujourd'hui en envoyant `"true"` (le seul moyen d'obtenir le bon résultat). Le
    correctif ne doit pas transformer un piège silencieux en régression chez ceux
    qui avaient trouvé la parade — les deux formes matchent le même booléen stocké.
    """
    if isinstance(val, bool):        # AVANT le test int : en Python, bool ⊂ int
        return "true" if val else "false"
    if isinstance(val, float) and val.is_integer():
        return str(int(val))
    if val is None:
        # `data ->> champ` rend SQL NULL aussi bien pour un JSON `null` que pour une
        # clé absente : aucune comparaison textuelle ne peut les distinguer. On le
        # dit plutôt que de rendre un zéro que l'appelant lirait comme « aucune
        # ligne ne correspond ».
        raise ValueError(
            "valeur de filtre `null` : `data ->> champ` ne distingue pas un JSON "
            "`null` d'une clé absente, donc `eq`/`ne` ne peuvent pas y répondre — "
            "utiliser l'opérateur `empty` (ou `not_empty`).")
    return str(val)


# Colonnes MÉTA filtrables. Elles ne vivent PAS dans `data` : sans ce routage, un
# filtre « modifié depuis le 1er » partait en `data ->> '_updated_at'` = NULL et
# rendait ZÉRO ligne, sans la moindre erreur — un filtre muet est pire qu'un filtre
# absent. `order_by` les connaissait déjà (cf. `datastore_list_rows`), pas le WHERE.
_DS_META_TS_COLS = {"_updated_at": "updated_at", "_created_at": "created_at"}
_DS_META_TEXT_COLS = {"_id": "row_id"}
# Ops qui ont un sens sur une colonne NOT NULL : ni `empty`/`not_empty` (réponse
# connue d'avance), ni `contains` sur un instant. On REFUSE plutôt que de servir un
# résultat vide inexplicable.
_DS_META_TS_OPS = {"eq", "ne", "gt", "gte", "lt", "lte"}
_DS_META_TEXT_OPS = {"eq", "ne", "contains", "in"}
# Date seule (`2026-08-05`) vs instant (`2026-08-05T14:30`, suffixe tz optionnel).
_DS_DATE_ONLY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_DS_TS_RE = re.compile(
    r"^\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}(:\d{2}(\.\d+)?)?(Z|[+-]\d{2}:?\d{2})?$")


_DS_MAX_FILTERS = 30


def ds_filter_specs(filter: Optional[dict]) -> list[dict]:
    """`{col: valeur}` ou `{col: {op: valeur}}` → la liste `{field, op, value}` du
    moteur SQL (ops whitelistés par `_ds_filter_clauses`, qui lève sur inconnu).

    Une valeur scalaire reste une égalité (contrat historique) ; un dict ouvre les
    opérateurs déjà servis au dashboard — `contains`, `ne`, `in`, `gt/gte/lt/lte`,
    `empty`/`not_empty`. Sans ça, une question triviale (« quel post a une autrice
    prénommée Sylvie ? ») obligeait à dumper tout le namespace et à filtrer en
    local, alors que le SQL savait le faire.

    Vivait dans `datastore/core.py` (`_filter_specs`) jusqu'au 29/08/2026 (#517) :
    le périmètre de réservation déclaré au schéma se valide par la MÊME grammaire, et
    `schema.py` ne peut pas remonter vers le store. Déplacement pur, `core` garde le
    nom.
    """
    out: list[dict] = []
    for k, v in (filter or {}).items():
        if isinstance(v, dict):
            if len(v) != 1:
                raise ValueError(
                    f"filtre `{k}` : un seul opérateur par colonne "
                    f"(reçu {sorted(v)!r})")
            op, value = next(iter(v.items()))
            out.append({"field": k, "op": str(op), "value": value})
        else:
            out.append({"field": k, "op": "eq", "value": v})
    return out


def _ds_meta_ts_clause(col: str, op: str, val: str) -> tuple[str, list]:
    """Fragment WHERE d'un filtre sur une colonne timestamptz méta.

    Une valeur DATE SEULE désigne la journée entière : « jusqu'au 5 » inclut le 5
    (sinon `<= '2026-08-05'` = minuit, et la journée saisie disparaît du résultat —
    le piège classique d'un filtre de date sur un timestamp). Une valeur avec heure
    se compare telle quelle. `col` vient de nos propres dicts (jamais de la saisie),
    la valeur reste paramétrée.

    ⚠️ « La journée » est celle du fuseau de la session PG (UTC en prod) : une ligne
    touchée à 23h30 à Paris compte pour le lendemain. Assumé tant qu'aucun fuseau
    utilisateur n'est déclaré nulle part — le jour où il l'est, c'est ICI que ça se
    règle (une borne, pas un décalage éparpillé dans les appelants)."""
    day = bool(_DS_DATE_ONLY_RE.match(val))
    if not day and not _DS_TS_RE.match(val):
        raise ValueError(
            f"valeur de date invalide `{val}` — attendu `AAAA-MM-JJ` "
            f"ou `AAAA-MM-JJTHH:MM`")
    if not day:
        sym = {"eq": "=", "ne": "<>"}.get(op) or _DS_CMP_SQL[op]
        return f"{col} {sym} %s::timestamptz", [val]
    lo, hi = "%s::timestamptz", "(%s::date + 1)::timestamptz"
    if op == "gte":
        return f"{col} >= {lo}", [val]
    if op == "lt":
        return f"{col} < {lo}", [val]
    if op == "gt":                       # après CE jour = à partir du lendemain
        return f"{col} >= {hi}", [val]
    if op == "lte":                      # jusqu'à CE jour inclus
        return f"{col} < {hi}", [val]
    window = f"({col} >= {lo} AND {col} < {hi})"
    return (window if op == "eq" else f"NOT {window}"), [val, val]


_DS_MAX_FIELDS_PER_FILTER = 50
_DS_MATCHES = ("any", "all")


def _ds_named_fields(value, quoi: str) -> list[str]:
    """Valide une liste de colonnes DÉCLARÉES par l'appelant (oto#22 barreau 1).

    Une notion vit souvent sur des colonnes numérotées (`contact1_fonction`,
    `contact2_fonction`…) : les interroger ensemble suppose de savoir lesquelles.
    L'appelant les NOMME — le serveur ne reconnaît aucune « famille » à l'orthographe
    d'un nom. Deviner `contact*` réintroduirait la convention de nommage qu'on vient
    de sortir des rôles, et ferait dépendre un résultat de l'orthographe des colonnes :
    une colonne renommée changerait un chiffre, sans que rien ne le signale.

    Une liste VIDE est refusée plutôt qu'ignorée : elle ne porterait sur rien, donc
    rendrait toutes les lignes — une réponse qui a l'air d'en être une."""
    if not isinstance(value, (list, tuple)) or not value:
        raise ValueError(
            f"`{quoi}` doit être une LISTE NON VIDE de noms de colonnes — vide, "
            f"le filtre ne porterait sur rien et rendrait toutes les lignes")
    if len(value) > _DS_MAX_FIELDS_PER_FILTER:
        raise ValueError(
            f"`{quoi}` : {len(value)} colonnes déclarées, maximum "
            f"{_DS_MAX_FIELDS_PER_FILTER}")
    for k in value:
        if not isinstance(k, str) or not k:
            raise ValueError(
                f"`{quoi}` contient une entrée non textuelle ({k!r}) — chaque "
                f"membre est un nom de colonne")
    return list(value)


def _ds_filter_targets(f: dict) -> list[str]:
    """Les colonnes qu'un filtre VISE : une (`field`) ou plusieurs (`fields`)."""
    field, fields = f.get("field"), f.get("fields")
    if fields is not None and field is not None:
        raise ValueError(
            "filtre : `field` et `fields` sont exclusifs — nommer UNE colonne, ou "
            "déclarer la liste des colonnes membres, jamais les deux")
    if fields is not None:
        return _ds_named_fields(fields, "fields")
    if not isinstance(field, str) or not field:
        raise ValueError("invalid filter: `field` manquant ou non textuel")
    return [field]


# Un GROUPE OU : `{"any": [[clauses…], [clauses…], …]}` — chaque branche est une liste
# de clauses en ET, le groupe vaut si UNE branche vaut, et il se croise en ET avec les
# autres clauses comme n'importe lequel (une clause parenthésée). Imbriquable
# (`_DS_MAX_PROFONDEUR`), compté feuille par feuille dans `_DS_MAX_FILTERS`. Une branche
# vide est refusée : elle vaudrait pour toutes les lignes, et le groupe avec elle.
_DS_GROUPE = "any"
_DS_MAX_BRANCHES = 20
_DS_MAX_PROFONDEUR = 3


def ds_est_un_groupe(f: Any) -> bool:
    """Une clause qui est un groupe OU (`{"any": [...]}`), pas un filtre de colonne."""
    return isinstance(f, dict) and _DS_GROUPE in f and "field" not in f and "fields" not in f


def ds_feuilles(filters: Optional[list], _profondeur: int = 0):
    """Les clauses de COLONNE d'une liste, à travers les groupes OU — ce que lisent les
    gardes qui ne regardent que des colonnes (amincissement, colonnes composites,
    dates). Valide la forme des groupes en passant : ValueError nommée."""
    for f in filters or []:
        if not ds_est_un_groupe(f):
            yield f
            continue
        if _profondeur >= _DS_MAX_PROFONDEUR:
            raise ValueError(f"filtre : des groupes `any` imbriqués sur plus de "
                             f"{_DS_MAX_PROFONDEUR} niveaux")
        if set(f) != {_DS_GROUPE}:
            raise ValueError("filtre : un groupe `any` ne porte que `any`, la liste de "
                             "ses branches")
        branches = f[_DS_GROUPE]
        if not isinstance(branches, list) or not branches:
            raise ValueError("filtre : `any` est une liste NON VIDE de branches — vide, "
                             "le groupe ne porterait sur rien")
        if len(branches) > _DS_MAX_BRANCHES:
            raise ValueError(f"filtre : `any` porte au plus {_DS_MAX_BRANCHES} branches")
        for b in branches:
            if not isinstance(b, list) or not b:
                raise ValueError("filtre : chaque branche de `any` est une liste NON VIDE "
                                 "de clauses (en ET) — vide, elle vaudrait pour toutes "
                                 "les lignes")
            yield from ds_feuilles(b, _profondeur + 1)


def ds_clauses_typees(filters: Optional[list], typer) -> Optional[list]:
    """`filters` où chaque clause de COLONNE passe par `typer` (une clause → une
    clause), à travers les groupes OU, la forme gardée."""
    if filters is None:
        return None
    return [{_DS_GROUPE: [ds_clauses_typees(b, typer) for b in f[_DS_GROUPE]]}
            if ds_est_un_groupe(f) else typer(f) for f in filters]


def _ds_filter_joiner(f: dict) -> str:
    """`any` (défaut) : une colonne qui satisfait suffit. `all` : toutes.

    Les deux sont nécessaires, et `all` n'est pas la négation d'`any` : « aucun des
    trois rangs n'a de contact » (`empty`+`all`) ne s'obtient pas en niant « au moins
    un rang a un contact ». Sans `all`, le complément d'une mesure serait inexprimable
    — et c'est en général la moitié qu'on cherche."""
    m = f.get("match") or "any"
    if m not in _DS_MATCHES:
        raise ValueError(
            f"filtre : `match` inconnu `{m}` — `any` (une colonne suffit, défaut) "
            f"ou `all` (toutes les colonnes déclarées)")
    return " OR " if m == "any" else " AND "


def _ds_filter_clauses(filters: Optional[list], lecture: "Lecture" = field_read_sql
                       ) -> tuple[list[str], list]:
    """Construit les fragments WHERE (combinés en AND) pour des filtres par colonne
    JSONB — **ou par colonne méta** (`_updated_at`/`_created_at`, dates système ;
    `_id`), routées vers la vraie colonne au lieu de `data ->>` (cf.
    `_DS_META_TS_COLS`). Champ paramétré + op whitelisté → pas d'injection. Les comparaisons
    ordonnées (`gt/gte/lt/lte`) sont numériques si la valeur EST numérique (cast
    gardé `::numeric`, les rows non numériques sont écartées), sinon textuelles —
    sauf sur une colonne DÉCLARÉE date, dont la clause porte ses `bornes` (#859) :
    là, on compare des instants (`_ds_date_predicate`). Lève `ValueError` sur un
    filtre malformé (→ 400 côté route).

    Un filtre vise UNE colonne (`field`) ou PLUSIEURS déclarées (`fields` + `match`,
    oto#22) : le prédicat est alors évalué sur chaque membre et les résultats joints
    en OR (`any`) ou en AND (`all`). Le filtre reste UN filtre — il se croise en AND
    avec les autres, comme n'importe lequel.

    `lecture` : comment lire la valeur d'une colonne — sur `data` par défaut, ou sur une
    valeur déjà évaluée (`lecture_unique.valeurs_une_fois_sql`)."""
    clauses: list[str] = []
    params: list = []
    if not filters:
        return clauses, params
    if len(filters) > _DS_MAX_FILTERS or sum(1 for _ in ds_feuilles(filters)) > _DS_MAX_FILTERS:
        raise ValueError("too many filters")
    for f in filters:
        if not isinstance(f, dict):
            raise ValueError("invalid filter")
        if ds_est_un_groupe(f):
            # Un groupe OU (`ds_feuilles` en a déjà validé la forme) : chaque branche en
            # ET, les branches en OU, le tout parenthésé — UNE clause pour le reste.
            ou: list[str] = []
            for b in f[_DS_GROUPE]:
                bs, bp = _ds_filter_clauses(b, lecture)
                if not bs:
                    # Une branche sans clause vaudrait pour TOUTES les lignes, et le
                    # groupe avec elle : jamais un `TRUE` de repli dans un OU.
                    raise ValueError("filtre : une branche de `any` ne produit aucune "
                                     "clause — elle vaudrait pour toutes les lignes")
                ou.append("(" + " AND ".join(bs) + ")")
                params.extend(bp)
            clauses.append("(" + " OR ".join(ou) + ")")
            continue
        targets = _ds_filter_targets(f)
        op, val = f.get("op"), f.get("value")
        if op not in _DS_FILTER_OPS:
            # Dire QUELS opérateurs existent : « invalid filter » nu obligeait à
            # deviner (ou à renoncer et tout rapatrier pour filtrer en local).
            raise ValueError(
                f"opérateur de filtre inconnu `{op}` sur la colonne "
                f"`{'`, `'.join(targets)}` — "
                f"disponibles : {', '.join(sorted(_DS_FILTER_OPS))}")
        joiner = _ds_filter_joiner(f)
        subs: list[str] = []
        subparams: list = []
        for field in targets:
            # #859 : une colonne DÉCLARÉE date porte ses bornes, posées par le store
            # (`datastore.dates.typer_les_clauses`) — elle se compare en instants.
            bornes = f.get("bornes") if field in (f.get("dates") or ()) else None
            clause, cparams = _ds_one_field_clause(field, op, val, bornes=bornes,
                                                   lecture=lecture)
            if clause is None:      # filtre inerte (ex. `in` sur une liste vide)
                continue
            subs.append(clause)
            subparams.extend(cparams)
        if not subs:
            continue
        # Une cible unique ne se parenthèse pas : la forme `field` porte tout
        # l'existant, et son fragment doit rester identique au caractère près.
        clauses.append(subs[0] if len(subs) == 1 else "(" + joiner.join(subs) + ")")
        params.extend(subparams)
    return clauses, params


def _refus_in_vide(field: str, val) -> ValueError:
    """Le refus d'un filtre `in` dont la liste ne porte aucune valeur utilisable
    (oto-backend#353).

    ⚠️ Ce filtre DISPARAISSAIT — `if not vals: return None, []` — et la requête rendait
    alors TOUT au lieu de rien : l'inverse exact de ce que `IN ()` veut dire. Une
    moisson de tableau entier a été vécue les 15-16/08 par ce chemin.

    ⚠️ **Pourquoi refuser plutôt que rendre zéro ligne**, alors que zéro serait la
    sémantique SQL juste : une liste vide est presque toujours un accident de
    l'appelant — une variable non remplie, une liste filtrée à zéro juste avant. Rendre
    zéro le laisserait conclure « cette donnée n'existe pas », ce qui est faux et
    silencieux ; refuser l'arrête là où il peut encore corriger. Le refus NOMME la
    colonne et ce qu'il a reçu, pour qu'il regarde sa variable plutôt que ses données.
    """
    return ValueError(
        f"filtre `{field}` : la liste de `in` ne porte aucune valeur "
        f"(reçu {val!r}). Rien n'a été lu — un `in` vide n'est pas une demande "
        f"lisible : selon la lecture, il rendrait TOUT le tableau ou rien. "
        f"Vérifie la liste que tu passes ; pour viser les lignes SANS valeur, "
        f"c'est `{{\"{field}\": {{\"empty\": true}}}}`.")


def _ds_one_field_clause(field: str, op: str, val, *,
                         bornes: Optional[list] = None,
                         lecture: "Lecture" = field_read_sql
                         ) -> tuple[Optional[str], list]:
    """Le prédicat sur UNE colonne — `(fragment, params)`. Depuis #353 il n'y a plus
    de forme « inerte » : un filtre qui ne peut pas restreindre LÈVE, il ne s'évapore
    inerte. Point unique : `fields` boucle dessus, il n'en existe pas de copie.

    `bornes` (#859) = la colonne est une date déclarée, et la valeur du filtre a été
    lue en périodes `[debut, fin]` (une par valeur) : le prédicat compare des instants
    (`_ds_date_predicate`), plus du texte. `lecture` : cf. `_ds_filter_clauses`."""
    if field in _DS_META_TS_COLS:
        if op not in _DS_META_TS_OPS:
            raise ValueError(
                f"opérateur `{op}` non applicable à `{field}` (date système, "
                f"toujours renseignée) — disponibles : "
                f"{', '.join(sorted(_DS_META_TS_OPS))}")
        return _ds_meta_ts_clause(_DS_META_TS_COLS[field], op, str(val))
    if field in _DS_META_TEXT_COLS:
        col = _DS_META_TEXT_COLS[field]
        if op not in _DS_META_TEXT_OPS:
            raise ValueError(
                f"opérateur `{op}` non applicable à `{field}` — disponibles : "
                f"{', '.join(sorted(_DS_META_TEXT_OPS))}")
        if op == "in":
            vals = [str(v) for v in (val if isinstance(val, list) else [val])
                    if v is not None and str(v) != ""]
            if not vals:
                raise _refus_in_vide(field, val)
            return f"{col} = ANY(%s)", [vals]
        if op == "contains":
            return f"{col} ILIKE %s", [f"%{val}%"]
        return f"{col} {'=' if op == 'eq' else '<>'} %s", [str(val)]
    # À partir d'ici, la colonne est lue par l'expression POLYMORPHE (#318) : elle
    # rend la valeur qu'elle soit plate ou à couches. Le champ y passe DEUX fois
    # (un `%s` par branche du COALESCE) — d'où `fp` plutôt que `field` répété à
    # la main, qui est l'endroit exact où un décalage de paramètres se glisse.
    #
    # Nom nu → la valeur ; `champ.source` → la couche. Une seule décision, ici, dont
    # toutes les branches héritent.
    chemin = split_list_path(field)
    if chemin is not None and chemin[1] is None:
        # `contacts[].email` — l'EXISTENCE est intrinsèque à la notation (oto#22 §12) :
        # « il existe un contact dont l'e-mail… ». `match` ne descend jamais ici, il
        # joint les cibles déclarées. C'est le SEUL chemin qui ne rend pas une valeur
        # scalaire, donc le seul qui ne peut pas passer par `field_read_sql`.
        colonne, _, reste = chemin
        V, fp = leaf_read_sql("_i.v", [], reste)
        # #353 : plus de `clause is None` à relayer — `_ds_leaf_predicate` rend
        # toujours un fragment depuis que le `in` vide LÈVE au lieu de disparaître.
        # Garder la branche laisserait croire qu'une clause peut encore s'évaporer.
        clause, cparams = _ds_leaf_predicate(V, fp, op, val, field)
        items, iparams = list_items_sql(colonne, "_i")
        return f"EXISTS (SELECT 1 FROM {items} WHERE {clause})", iparams + cparams
    V, fp = lecture(field)
    if bornes is not None:
        return _ds_date_predicate(V, fp, op, bornes, field, val)
    return _ds_leaf_predicate(V, fp, op, val, field)


# Les formes qu'une case de date peut porter en base, en motifs POSIX (pas de `\d`
# côté PostgreSQL) : la date à sa précision (année, mois, jour) que l'écriture stocke
# telle quelle (#859), et l'instant ISO — la forme canonique `…Z`, et celles d'avant la
# normalisation (offset, fraction, sans secondes, sans fuseau, séparateur espace).
_DATE_ANNEE_RE = "^[0-9]{4}$"
_DATE_MOIS_RE = "^[0-9]{4}-[0-9]{2}$"
_DATE_JOUR_RE = "^[0-9]{4}-[0-9]{2}-[0-9]{2}$"
_DATE_INSTANT_RE = ("^[0-9]{4}-[0-9]{2}-[0-9]{2}[T ][0-9]{2}:[0-9]{2}"
                    "(:[0-9]{2}([.][0-9]+)?)?(Z|[+-][0-9]{2}(:?[0-9]{2})?)?$")


def date_debut_sql(value_sql: str) -> str:
    """Le DÉBUT de période d'une case de date, en `timestamptz` — NULL si elle n'en
    est pas une. La valeur n'apparaît qu'UNE fois (sous-requête), donc ses paramètres
    aussi : l'appelant passe `value_params` une fois par occurrence de ce fragment.

    Une date imprécise est lue à son premier instant UTC (`2026-09` = le 1ᵉʳ à
    minuit) ; une date nue aussi (`T00:00:00Z` explicite, plus le fuseau de la
    session). Un instant SANS fuseau (forme d'avant la normalisation) est lu dans le
    fuseau de la session — UTC en prod, ce que l'écriture suppose aussi.

    ⚠️ Le motif ne valide pas le calendrier (`2026-02-31` le passe) : c'est
    `pg_input_is_valid` (PostgreSQL 16+) qui garde le cast, sans quoi UNE case
    invalide ferait échouer la requête entière."""
    return ("(SELECT CASE WHEN pg_input_is_valid(_d.s, 'timestamptz') "
            "THEN _d.s::timestamptz END FROM (SELECT CASE "
            f"WHEN _x.v ~ '{_DATE_ANNEE_RE}' THEN _x.v || '-01-01T00:00:00Z' "
            f"WHEN _x.v ~ '{_DATE_MOIS_RE}' THEN _x.v || '-01T00:00:00Z' "
            f"WHEN _x.v ~ '{_DATE_JOUR_RE}' THEN _x.v || 'T00:00:00Z' "
            f"WHEN _x.v ~ '{_DATE_INSTANT_RE}' THEN _x.v END AS s "
            f"FROM (SELECT {value_sql} AS v) _x) _d)")


def _ds_date_predicate(V: str, fp: list, op: str, bornes: list,
                       field: str = "?", val=None) -> tuple:
    """Le prédicat d'une colonne DATE (#859) : la case lue à son début de période
    (`date_debut_sql`), la borne du filtre sur sa période entière `[debut, fin[`
    (`datastore.dates.bornes_du_filtre`) — un instant est un point.

    `gte` = à partir du début de la borne ; `lte` = jusqu'à sa FIN (`lte 2026-09-04`
    couvre la journée) ; `gt` = après sa fin ; `lt` = avant son début ; `eq` = la case
    commence DANS la borne ; `ne` = le contraire, cases sans date comprises (comme le
    `IS DISTINCT FROM` textuel) ; `in` = l'une des bornes."""
    D = date_debut_sql(V)

    def _dans(lo: str, hi: str) -> tuple:
        if lo == hi:
            return f"{D} = %s::timestamptz", fp + [lo]
        return (f"({D} >= %s::timestamptz AND {D} < %s::timestamptz)",
                fp + [lo] + fp + [hi])

    if op == "in":
        if not bornes:
            raise _refus_in_vide(field, val)
        parts = [_dans(lo, hi) for lo, hi in bornes]
        return ("(" + " OR ".join(p for p, _ in parts) + ")",
                [x for _, ps in parts for x in ps])
    (lo, hi), = bornes
    if op == "eq":
        return _dans(lo, hi)
    if op == "ne":
        clause, params = _dans(lo, hi)
        return f"NOT COALESCE({clause}, FALSE)", params
    point = lo == hi
    if op == "gte":
        return f"{D} >= %s::timestamptz", fp + [lo]
    if op == "lt":
        return f"{D} < %s::timestamptz", fp + [lo]
    if op == "gt":
        return (f"{D} > %s::timestamptz", fp + [lo]) if point else (
            f"{D} >= %s::timestamptz", fp + [hi])
    if op == "lte":
        return (f"{D} <= %s::timestamptz", fp + [lo]) if point else (
            f"{D} < %s::timestamptz", fp + [hi])
    raise ValueError(f"opérateur `{op}` non applicable à une date (`{field}`)")


def _ds_leaf_predicate(V: str, fp: list, op: str, val,
                       field: str = "?") -> tuple:
    """Le prédicat sur une FEUILLE déjà résolue — `(fragment, params)`.

    Séparé de la résolution du chemin pour que les deux vivent au même endroit quel
    que soit le niveau : une colonne, une couche, l'attribut d'un item de liste. Sans
    cette séparation, interroger une liste aurait demandé une seconde copie de toute
    la logique d'opérateurs, et les deux auraient divergé au premier ajout."""
    if op in ("empty", "not_empty"):
        # ⚠️ La VALEUR compte. `{"empty": false}` se lit « pas vide » — c'est
        # la seule lecture possible d'un booléen, et un agent l'écrira. Elle
        # était JETÉE : les deux sens rendaient le même jeu de lignes, donc
        # « quelles valeurs n'ont pas de provenance ? » et son contraire
        # répondaient pareil, sans erreur. Défaut antérieur aux couches — il
        # valait déjà sur une colonne plate.
        veut_vide = (op == "empty") == (val is not False)
        return (f"({V} IS NULL OR {V} = '')" if veut_vide
                else f"({V} IS NOT NULL AND {V} <> '')"), fp + fp
    if op == "in":
        vals = [_ds_text(v) for v in (val if isinstance(val, list) else [val])
                if v is not None and str(v) != ""]
        if not vals:
            raise _refus_in_vide(field, val)
        return f"{V} = ANY(%s)", fp + [vals]
    if op == "contains":
        return f"{V} ILIKE %s", fp + [f"%{_ds_text(val)}%"]
    if op == "eq":
        return f"{V} = %s", fp + [_ds_text(val)]
    if op == "ne":
        return f"({V} IS DISTINCT FROM %s)", fp + [_ds_text(val)]
    # gt/gte/lt/lte
    sym = _DS_CMP_SQL[op]
    sval = _ds_text(val)
    if _DS_NUM_RE.match(sval):
        return (f"({V} ~ '^-?[0-9]+(\\.[0-9]+)?$' "
                f"AND ({V})::numeric {sym} %s::numeric)"), fp + fp + [sval]
    return f"{V} {sym} %s", fp + [sval]


def _ds_where(ns_id: int, q: Optional["Recherche"], filters: Optional[list]
              ) -> tuple[str, list]:
    """Clause WHERE partagée par list/count/agrégat (même filtrage → total cohérent).

    `q` = la recherche VALIDÉE (`datastore.recherche.recherche`), jamais la saisie
    brute : la portée voyage avec les mots, aucun étage ne peut la perdre en route.
    Chaque mot matche par le sens OU par fragment (#307), construction partagée avec
    `oto_search` (`db/search.py::lignes_trouvees_sql`)."""
    where = "WHERE ns_id = %s"
    params: list = [ns_id]
    if q:
        from .search import lignes_trouvees_sql  # lazy : search → projects → datastore
        clause, qparams = lignes_trouvees_sql(q)
        where += f" AND {clause}"
        params.extend(qparams)
    fclauses, fparams = _ds_filter_clauses(filters)
    for c in fclauses:
        where += f" AND {c}"
    params.extend(fparams)
    return where, params


_NUMERIC_RE = r'^\s*-?[0-9]+(\.[0-9]+)?\s*$'

def _order_guards(value_sql: str, value_params: list, order_type: str,
                  options) -> tuple:
    """Les trois prédicats d'un tri typé (#336), fragments + params appariés :
    `(vide, vide_p, conforme, conforme_p, typé, typé_p)`.

    Partagés entre l'ORDER BY et le compteur d'écart — deux copies divergeraient
    exactement comme le filtre et le tri avaient divergé (le même champ juste à
    une question, faux à l'autre)."""
    vide = f"({value_sql} IS NULL OR {value_sql} = '')"
    vide_p = list(value_params) * 2
    if order_type == "number":
        # La même garde que le filtre : caster une valeur non numérique ferait
        # échouer la requête ENTIÈRE — le CASE ne caste que ce qui est conforme.
        conforme = f"{value_sql} ~ %s"
        conforme_p = list(value_params) + [_NUMERIC_RE]
        typed = f"({value_sql})::numeric"
        typed_p = list(value_params)
    elif order_type == "enum":
        conforme = f"{value_sql} = ANY(%s::text[])"
        conforme_p = list(value_params) + [list(options or [])]
        typed = f"array_position(%s::text[], {value_sql})"
        typed_p = [list(options or [])] + list(value_params)
    else:
        # date/datetime — le tri était TEXTUEL, sur l'idée qu'« ISO trie juste par
        # l'alphabet ». C'est vrai d'un seul format dans un seul fuseau, et faux
        # dès qu'une colonne en mélange deux (oto-backend#859) : un DÉCALAGE horaire
        # range à l'envers (`…T23:00:00+02:00`, 21 h UTC, passe après `…T22:00:00Z`),
        # et `conforme = TRUE` déclarait toute valeur rangeable — le compteur d'écart
        # restait à zéro par construction.
        # On range donc par le DÉBUT DE PÉRIODE (`date_debut_sql`), la même lecture
        # que les filtres : un instant, ou le premier instant UTC d'une date
        # imprécise (`2026`, `2026-09`, `2026-09-04`). Est conforme ce qui s'y lit ;
        # le reste va au bloc suivant, et le compteur le dit.
        typed = date_debut_sql(value_sql)
        typed_p = list(value_params)
        conforme = f"{typed} IS NOT NULL"
        conforme_p = list(value_params)
    return vide, vide_p, conforme, conforme_p, typed, typed_p


def typed_order_keys_sql(value_sql: str, value_params: list, order_type: str,
                         options, direction: str) -> tuple[str, list]:
    """Les clés d'un tri typé (#336), SANS départage : trois blocs, dans cet ordre
    quel que soit le sens — conformes (triés selon le type, ASC/DESC demandé), puis
    non conformes (bloc alphabétique : une valeur qu'on ne sait pas ranger ne
    s'intercale pas et ne prend jamais la tête), puis vides (une absence n'est pas
    une donnée mal rangée). Un tri à plusieurs clés les enchaîne, puis départage une
    seule fois (`datastore_list_rows`)."""
    vide, vide_p, conforme, conforme_p, typed, typed_p = _order_guards(
        value_sql, value_params, order_type, options)
    sql = (f"CASE WHEN {vide} THEN 2 WHEN {conforme} THEN 0 ELSE 1 END, "
           f"CASE WHEN NOT {vide} AND {conforme} THEN {typed} END {direction}, "
           f"{value_sql} ASC")
    params = (vide_p + conforme_p                      # bloc sélecteur
              + vide_p + conforme_p + typed_p          # valeur typée
              + list(value_params))                    # bloc alphabétique
    return sql, params


def typed_order_sql(value_sql: str, value_params: list, order_type: str,
                    options, direction: str) -> tuple[str, list]:
    """L'ORDER BY d'un tri typé (#336) : ses clés (`typed_order_keys_sql`), puis le
    départage par `row_id` dans le sens demandé."""
    sql, params = typed_order_keys_sql(value_sql, value_params, order_type, options,
                                       direction)
    return f"{sql}, row_id {direction}", params


def order_health_sql(value_sql: str, value_params: list, order_type: str,
                     options) -> tuple[str, list]:
    """Les deux compteurs d'écart du tri typé — `off_type` et `empty` — en une
    projection `COUNT(*) FILTER`, sur le même WHERE que la page (le compteur
    décrit le JEU filtré entier, jamais la page — sinon il ment dès la page 2)."""
    vide, vide_p, conforme, conforme_p, _t, _tp = _order_guards(
        value_sql, value_params, order_type, options)
    sql = (f"COUNT(*) FILTER (WHERE NOT {vide} AND NOT {conforme}) AS off_type, "
           f"COUNT(*) FILTER (WHERE {vide}) AS empty")
    return sql, vide_p + conforme_p + vide_p


def cles_de_tri_une_fois(value_col: str, order_type: str, options) -> tuple[str, list]:
    """La valeur TYPÉE d'un tri (#336) en UNE colonne : NULL quand la case n'est pas
    conforme. `value_col` = une valeur déjà évaluée (`lecture_unique`), sans paramètre.

    Conforme et typé viennent de `_order_guards`, jamais recopiés. Le bloc s'en déduit :
    vide → 2, typée non NULL → 0, sinon 1 — le même que `typed_order_keys_sql`, parce que
    les trois valeurs typées sont non NULL dès que la case est conforme (un `numeric`, un
    rang d'option, un instant)."""
    _v, _vp, conforme, conforme_p, typed, typed_p = _order_guards(
        value_col, [], order_type, options)
    if order_type in ("number", "enum"):
        # Le CASE garde le cast : une case non numérique ne l'atteint jamais.
        return f"CASE WHEN {conforme} THEN {typed} END", conforme_p + typed_p
    return typed, typed_p       # une date non lisible est déjà NULL (`date_debut_sql`)


def thinnable_order_key(order_by: str) -> Optional[str]:
    """`order_by` désigne-t-il une colonne SIMPLE (ni couche — `champ.comment` —
    ni chemin de liste — `contacts[0].email`) ? Rend la clé JSONB à isoler dans
    la CTE mince du tri typé (`thin_read_cte_sql`), sinon `None` — pas
    d'optimisation plutôt qu'une optimisation fausse sur une forme qu'elle ne
    sait pas amincir à une seule clé."""
    if split_list_path(order_by) is not None:
        return None
    base, layer = split_layer(order_by)
    if layer is not None:
        return None
    return base


def thinnable_read_keys(order_by: Optional[str],
                        filters: Optional[list]) -> Optional[set]:
    """Les clés JSONB de premier niveau à isoler pour lire `order_by` ET tous les
    champs référencés par `filters` — `None` si l'un d'eux n'est pas amincissable
    (couche, chemin de liste) ; une colonne MÉTA (`_id`, `_created_at`…) n'est pas
    dans `data`, elle est ignorée plutôt que de faire échouer l'amincissement."""
    keys: set = set()
    if order_by:
        k = thinnable_order_key(order_by)
        if k is None:
            return None
        keys.add(k)
    for f in ds_feuilles(filters):
        for field in _ds_filter_targets(f):
            if field in _DS_META_TS_COLS or field in _DS_META_TEXT_COLS:
                continue
            if split_list_path(field) is not None:
                return None
            base, layer = split_layer(field)
            if layer is not None:
                return None
            keys.add(base)
    return keys or None


def thin_read_cte_sql(ns_id: int, q: Optional["Recherche"], filters: Optional[list],
                      order_by: Optional[str] = None
                      ) -> Optional[tuple[str, list, str, list]]:
    """La CTE MATÉRIALISÉE qui isole les colonnes lues par un tri typé ET/OU des
    filtres, avant `typed_order_sql`/`order_health_sql`/`_ds_filter_clauses`
    (oto-backend#980 — un mécanisme DISTINCT du convoi du GIL, mesuré deux fois :
    dans l'ORDER BY d'abord, puis dans le WHERE des filtres, même cause).

    `field_read_sql` lit `data` 7 fois par évaluation. `typed_order_sql` l'appelle
    8 fois (56 références par ligne triée) et `order_health_sql` 5 fois (35) — sur
    un vivier réel (8 910 lignes, `data` ~3,9 Ko compressés donc TOASTé), mesuré à
    924 000 blocs lus pour une page de 50 lignes triées (3 861 sans tri), `LIMIT 1`
    coûtant pareil que `LIMIT 50`. Un filtre par colonne relit `data` à chaque
    référence de la même façon — mesuré séparément à 14 références sur un jeu de
    filtres réel, DEUX fois par appel (page + COUNT). PostgreSQL DÉTOASTE `data` à
    CHAQUE référence, sans jamais mettre en cache.

    N'extraire QUE les colonnes utiles, une fois, dans une CTE `MATERIALIZED`
    (sans ce mot-clé le planner DÉPLIE la sous-requête et le gain disparaît —
    mesuré en production) fait tomber toutes ces relectures à UNE SEULE lecture
    de `data` PAR LIGNE, quel que soit le nombre de colonnes amincies. Trois formes
    se sont succédé, et chaque mesure reste vraie de ce qu'elle comparait :

    1. #1009 : un `CASE WHEN data ? k THEN jsonb_build_object(k, data->k)` PAR colonne,
       combinés par `||`. Il relit `data` DEUX fois par colonne (`data ? k`, `data->k`).
    2. `jsonb_each(data)` filtré par la liste des clés : UN détoastage. Mesuré en prod,
       `COUNT` filtré : 670 ms/238k blocs (sans amincissement) → 506 ms/161k (forme 1)
       → 372 ms/43k (forme 2). Elle gagnait par ses lectures de TOAST ; mais elle
       déroule TOUTES les colonnes de la ligne pour en garder une ou deux, et ce calcul
       domine dès que `data` est petite (non TOASTée) ou large.
    3. Celle-ci : `data` détoastée une fois (`lecture_unique.data_une_fois_sql`), puis
       chaque clé cherchée dans la valeur en mémoire. Un seul détoastage, comme 2, et
       aucune colonne déroulée. Banc local du 22/12/2026, ~43 000 lignes, CPU de la seule
       CTE pour une colonne : 180 → 72 ms (lignes légères, ~22 colonnes), 702 → 318 ms
       (TOASTées, ~90 colonnes), à blocs égaux entre 2 et 3.

    Une clé ABSENTE de `data` reste absente de `s.data` (`FILTER (WHERE r.d ? k)`), donc
    `s.data->k` y est un NULL SQL ; un `null` JSON stocké reste un `null` JSON. Un simple
    `jsonb_build_object(k, r.d->k)` confondrait les deux.

    ⚠️ **`q` (recherche plein texte) a besoin de `data` ENTIER** — dès qu'il est
    posé, aucune CTE mince n'est construite (`None`), comportement inchangé : la
    recherche substring sur tout le JSON ne se prête à aucun amincissement à
    quelques clés.

    Rend `None` quand rien n'est amincissable (`thinnable_read_keys`). Sinon
    `(cte_sql, cte_params, where_sql, where_params)` :
    - `cte_sql` se préfixe à une requête `WITH <cte_sql>, …` qui référence `s`
      comme SEULE table de son FROM — `ns_id` y est déjà filtré, `data` y est
      DÉJÀ amincie. `field_read_sql`/`typed_order_sql`/`order_health_sql` y
      fonctionnent SANS AUCUN changement : leur `data->%s` littéral désigne
      alors la colonne mince de `s`.
    - `where_sql`/`where_params` portent les FILTRES (`filters`), à poser APRÈS
      la CTE — `FROM s {where_sql}` — PAS dans la CTE elle-même : les évaluer
      contre `s.data` (déjà mince) est précisément ce qui évite de relire `data`
      une fois par filtre sur les 8 910 lignes AVANT toute réduction."""
    keys = thinnable_read_keys(order_by, filters) if not q else None
    if not keys:
        return None
    # `created_at`/`updated_at` portés ici aussi (colonnes physiques, pas JSONB, aucun
    # détoastage) : un tri sur une colonne MÉTA doit pouvoir se faire SANS rejoindre
    # `datastore_rows` dans cette même portée — `dr.data` (entier) et `s.data` (mince)
    # rendraient `data` AMBIGU si les deux étaient dans le même FROM.
    cte = (
        "s AS MATERIALIZED (SELECT row_id, created_at, updated_at, "
        "(SELECT COALESCE(jsonb_object_agg(_k.k, r.d->_k.k) FILTER (WHERE r.d ? _k.k), "
        "'{}'::jsonb) FROM unnest(%s::text[]) AS _k(k)) AS data "
        f"FROM {data_une_fois_sql('WHERE ns_id = %s')})"
    )
    params: list = [sorted(keys), ns_id]
    where_clauses, where_params = _ds_filter_clauses(filters)
    where_sql = ("WHERE " + " AND ".join(where_clauses)) if where_clauses else ""
    return cte, params, where_sql, where_params


def _metric_filter_sql(m: dict, lecture: "Lecture" = field_read_sql) -> tuple[str, list]:
    """Le `FILTER (WHERE …)` d'une métrique conditionnelle (oto#22 barreau 1).

    Une métrique porte sa propre condition, dans la MÊME grammaire que `filters`
    (`fields` multi-champs compris). C'est ce qui permet de compter DEUX populations
    dans une seule requête — le total et le sous-ensemble — donc d'obtenir un taux
    sans recouper deux appels dont les périmètres peuvent diverger sans le dire."""
    spec = m.get("where")
    if not spec:
        return "", []
    if not isinstance(spec, (list, tuple)):
        raise ValueError(
            "agrégat : `where` d'une métrique = une LISTE de filtres, même "
            "grammaire que `filters`")
    fc, fp = _ds_filter_clauses(list(spec), lecture)
    if not fc:
        return "", []
    return " FILTER (WHERE " + " AND ".join(fc) + ")", fp


def _metric_label(m: dict, defaut: str, pris: set) -> str:
    """Le nom sous lequel la métrique ressort. `label` explicite, sinon dérivé.

    Le dérivé est DÉDOUBLONNÉ : deux `count` (le total et le conditionnel) portaient
    sinon la même clé, et la seconde écrasait la première à la construction du dict —
    un résultat qui a l'air complet, avec une métrique en moins."""
    nom = m.get("label") or defaut
    if not isinstance(nom, str) or not nom:
        raise ValueError("agrégat : `label` doit être un nom non vide")
    base, out, i = nom, nom, 2
    while out in pris:
        out = f"{base}_{i}"
        i += 1
    pris.add(out)
    return out


def _group_fields(group_by) -> Optional[list]:
    """Les colonnes d'un regroupement en UNION, ou None pour un group_by ordinaire."""
    if isinstance(group_by, (list, tuple)):
        return _ds_named_fields(group_by, "group_by")
    return None


def group_key(group_by) -> Optional[str]:
    """La clé sous laquelle la valeur du groupe ressort. Pour une union, elle nomme
    les colonnes mises en commun — la valeur vient de l'une d'elles, et laquelle n'a
    pas de sens : c'est le principe même du « tous rangs confondus »."""
    if isinstance(group_by, (list, tuple)):
        return "|".join(group_by)
    return group_by


def _items_path(field) -> Optional[tuple]:
    """`(colonne, attribut)` quand `field` vise TOUS les items d'une colonne-liste
    (`contacts[].fonction`), sinon None — un rang nommé reste une valeur par ligne."""
    chemin = split_list_path(field) if isinstance(field, str) else None
    if chemin is None or chemin[1] is not None:
        return None
    return chemin[0], chemin[2]


def _metric_across_items(op: str, colonne: str, attribut: str,
                         fsql: str, fparams: list) -> tuple[str, list]:
    """Une métrique sur `contacts[].attr` quand la requête n'est PAS déroulée sur
    cette liste (agrégat global, ou groupé par une colonne de la ligne) — oto#22.

    Chaque ligne réduit ses éléments dans une sous-requête, puis l'agrégat externe
    réduit les lignes : la somme, le minimum et le maximum se composent ainsi, et la
    moyenne se recompose en somme des sommes sur somme des comptes — une moyenne de
    moyennes par ligne pèserait une fiche à un contact autant qu'une fiche à quatre.
    Dérouler la liste dans le FROM aurait multiplié les lignes pour TOUTES les autres
    métriques de l'appel : un `count` voisin se serait mis à compter des items."""
    items, iparams = list_items_sql(colonne, "_m")
    V, vp = leaf_read_sql("_m.v", [], attribut)
    num, nump = f"CASE WHEN {V} ~ %s THEN ({V})::numeric END", vp + [_NUMERIC_RE] + vp

    def par_ligne(agg: str, expr: str, eparams: list) -> tuple[str, list]:
        return f"(SELECT {agg}({expr}) FROM {items})", eparams + iparams

    if op == "count":
        sub, sp = par_ligne("COUNT", V, vp)
        return f"COALESCE(SUM({sub}){fsql}, 0)", sp + fparams
    if op == "avg":
        somme, sp = par_ligne("SUM", num, nump)
        compte, cp = par_ligne("COUNT", num, nump)
        return (f"(SUM({somme}){fsql} / NULLIF(SUM({compte}){fsql}, 0))",
                sp + fparams + cp + fparams)
    sub, sp = par_ligne(op.upper(), num, nump)
    return f"{op.upper()}({sub}){fsql}", sp + fparams


#: `count_by` : valeurs servies par colonne, par défaut et au plus. Au-delà, la colonne
#: le dit (`truncated`) — jamais une liste coupée qui aurait l'air complète.
COUNT_BY_VALUES_DEFAUT = 50
COUNT_BY_VALUES_MAX = 500


def _build_count_by(ns_id: int, fields, q: Optional["Recherche"],
                    filters: Optional[list], values_limit: int
                    ) -> tuple[str, list, list[str]]:
    """Construit `(sql, params, champs)` du comptage de N colonnes en UNE passe — PUR.

    Le besoin mesuré : un écran qui affiche les compteurs de 20 à 30 colonnes (valeurs
    et vides, sous les filtres de la vue) les demandait un `group_by` à la fois, et
    chaque appel relisait tout le jeu filtré — en détoastant `data` à chaque référence
    (`field_read_sql` la lit 7 fois, cf. `thin_read_cte_sql`).

    Ici `data` est lue UNE fois par ligne, et la valeur de chaque colonne comptée (ou
    filtrée) évaluée UNE fois (`lecture_unique.valeurs_une_fois_sql`), puis chaque ligne
    est déroulée en (colonne, valeur) par un `LATERAL (VALUES …)`, comme l'union de
    `group_by`, et le regroupement se fait sur la paire. `q` lit `data` entière : il
    filtre à la source, avant cette lecture ; un filtre qui n'est pas amincissable
    (couche, chemin de liste) aussi.

    Par colonne : les `values_limit` valeurs les plus fréquentes, le nombre de vides
    (absente, `null` ou `""` — un vide est un vide, quelle que soit sa forme stockée),
    le nombre de valeurs DISTINCTES et le total, qui vaut le nombre de lignes du jeu
    filtré. `champs` donne l'ordre : la colonne `i` du résultat est `champs[i]`.

    Une colonne se nomme NUE : une couche (`champ.comment`) ou un chemin de liste
    (`contacts[].x`) ne désigne pas « la valeur de la colonne » — refusés en le
    disant, plutôt que comptés sous une forme que personne n'a demandée."""
    champs = _ds_named_fields(fields, "count_by")
    for k in champs:
        if "." in k or "[" in k:
            raise ValueError(
                f"`count_by` : `{k}` n'est pas un nom de colonne nu — on compte les "
                f"valeurs d'une colonne, pas d'une couche ni des items d'une liste "
                f"(pour ceux-là : `group_by`, une colonne par appel)")
    if len(set(champs)) != len(champs):
        doublons = sorted({k for k in champs if champs.count(k) > 1})
        raise ValueError(f"`count_by` nomme deux fois {', '.join(doublons)} — "
                         f"une colonne se compte une fois")
    fkeys = thinnable_read_keys(None, filters) if filters else set()
    dedans, apres = (filters, None) if fkeys is None else (None, filters)
    where_in, wparams_in = _ds_where(ns_id, q, dedans)
    source, sparams, lecture = valeurs_une_fois_sql(
        sorted(set(champs) | (fkeys or set())), where_in, wparams_in)
    fclauses, fparams = _ds_filter_clauses(apres, lecture)
    where_apres = ("WHERE " + " AND ".join(fclauses)) if fclauses else ""
    vals = ", ".join(f"({i}, {lecture(k)[0]})" for i, k in enumerate(champs))
    sql = (
        f"WITH u AS (SELECT _u.i, NULLIF(_u.v, '') AS v FROM {source}, "
        f"LATERAL (VALUES {vals}) AS _u(i, v) {where_apres}), "
        "g AS (SELECT i, v, COUNT(*) AS n FROM u GROUP BY i, v), "
        "r AS (SELECT i, v, n, "
        "row_number() OVER (PARTITION BY i, (v IS NULL) ORDER BY n DESC, v ASC) AS rk, "
        "COUNT(*) FILTER (WHERE v IS NOT NULL) OVER (PARTITION BY i) AS distinct_n, "
        "SUM(n) OVER (PARTITION BY i) AS total_n FROM g) "
        "SELECT i, v, n, distinct_n, total_n FROM r WHERE v IS NULL OR rk <= %s "
        "ORDER BY i, (v IS NULL), n DESC, v ASC")
    params = sparams + fparams + [values_limit]
    return sql, params, champs


def _build_aggregate(ns_id: int, group_by, metrics: Optional[list],
                     q: Optional["Recherche"], filters: Optional[list],
                     limit: int, lecture: "Lecture" = field_read_sql,
                     source: Optional[tuple[str, str, list]] = None
                     ) -> tuple[str, list, list]:
    """Construit `(sql, params, names)` de l'agrégat — PUR (aucun I/O), testable sans PG.
    `names` = `[(alias_sql, nom_lisible)]`. Ordre des `%s` : colonnes SELECT (group +
    métriques, filtres de métrique inclus) puis LATERAL puis WHERE puis LIMIT —
    l'ordre de `params` doit suivre EXACTEMENT.
    Les noms de champs passent en PARAMÈTRES, jamais interpolés (anti-injection) —
    DEUX fois chacun depuis #318, un par branche du COALESCE qui lit une colonne
    plate ou à couches. L'ordre de `sparams` en dépend.

    `group_by` accepte une LISTE de colonnes (oto#22) : leurs valeurs sont alors mises
    en commun, une ligne contribuant une occurrence par colonne renseignée — la
    « répartition tous rangs confondus ». Le dégroupement passe par un `LATERAL
    (VALUES …)`, dont les paramètres s'insèrent entre ceux du SELECT et ceux du WHERE.

    `group_by: "contacts[].fonction"` (oto#22) déroule la colonne-liste : chaque ITEM
    de chaque ligne retenue est une occurrence, par un `LATERAL jsonb_array_elements`
    placé au même endroit. Même vocabulaire que l'union : `count` compte les
    occurrences (les contacts), `count_rows` les lignes (les fiches). Une métrique sur
    un attribut de la MÊME liste se lit sur l'item courant ; sur une autre liste, le
    grain serait ambigu, et c'est refusé en le nommant.

    `source` + `lecture` : une source qui porte déjà la valeur de chaque colonne lue,
    `(FROM, WHERE, paramètres des deux)`, et la façon de l'y lire
    (`agregats.source_unique`, colonnes simples seulement). Par défaut, `data` se lit sur
    la table, à chaque emploi."""
    metrics = metrics or [{"op": "count"}]
    pooled = _group_fields(group_by)
    select, sparams, names = [], [], []  # noms lisibles alignés sur les alias mN
    lateral, lparams = "", []
    deroule = None  # la colonne-liste dont chaque item est une occurrence
    if pooled:
        vals = []
        for k in pooled:
            _v, _vp = field_read_sql(k)
            vals.append(f"({_v})")
            lparams.extend(_vp)
        lateral = " , LATERAL (VALUES " + ", ".join(vals) + ") AS _u(v)"
        select.append("_u.v AS grp")
    elif group_by:
        chemin = _items_path(group_by)
        if chemin:
            deroule = chemin[0]
            items, lparams = list_items_sql(deroule, "_el")
            lateral = f" , LATERAL {items}"
            _v, _vp = leaf_read_sql("_el.v", [], chemin[1])
        else:
            _v, _vp = lecture(group_by)
        select.append(f"{_v} AS grp")
        sparams.extend(_vp)
    pris: set = set()
    for i, m in enumerate(metrics):
        op = str(m.get("op", "")).lower()
        field = m.get("field")
        alias = f"m{i}"
        fsql, fparams = _metric_filter_sql(m, lecture)
        if op == "count" and not field:
            select.append(f"COUNT(*){fsql} AS {alias}")
            sparams.extend(fparams)
            names.append((alias, _metric_label(m, "count", pris)))
        elif op == "count_rows":
            # Sous une union, `count` compte les OCCURRENCES (deux contacts sur la
            # même fiche font deux) : le nombre de FICHES est une autre question, et
            # les confondre donne un chiffre plausible et faux. Hors union et hors liste
            # déroulée, une ligne SQL est une ligne du tableau (`PRIMARY KEY (ns_id,
            # row_id)`) : les deux coïncident, et `COUNT(*)` n'a rien à trier.
            compte = "COUNT(DISTINCT row_id)" if lateral else "COUNT(*)"
            select.append(f"{compte}{fsql} AS {alias}")
            sparams.extend(fparams)
            names.append((alias, _metric_label(m, "count_rows", pris)))
        elif op in ("count", "sum", "avg", "min", "max"):
            if not field:
                raise ValueError(f"agrégat: op '{op}' exige un `field`")
            chemin = _items_path(field)
            if chemin and chemin[0] != deroule:
                if deroule is not None:
                    raise ValueError(
                        f"agrégat : `{field}` parcourt `{chemin[0]}` alors que "
                        f"`group_by` déroule `{deroule}` — une occurrence est un item "
                        f"de `{deroule}`, et les items d'une autre liste n'ont pas de "
                        f"rang commun avec lui. Mesure un attribut de `{deroule}[]`, "
                        f"ou fais un appel par liste.")
                expr, eparams = _metric_across_items(op, chemin[0], chemin[1],
                                                     fsql, fparams)
                select.append(f"{expr} AS {alias}")
                sparams.extend(eparams)
            else:
                # Sur la liste déroulée, l'attribut se lit sur l'item COURANT.
                _v, _vp = (leaf_read_sql("_el.v", [], chemin[1]) if chemin
                           else lecture(field))
                if op == "count":
                    select.append(f"COUNT({_v}){fsql} AS {alias}")
                    sparams.extend(_vp + fparams)
                else:
                    select.append(
                        f"{op.upper()}(CASE WHEN {_v} ~ %s "
                        f"THEN ({_v})::numeric END){fsql} AS {alias}")
                    sparams.extend(_vp + [_NUMERIC_RE] + _vp + fparams)
            names.append((alias, _metric_label(m, f"{op}_{field}", pris)))
        else:
            raise ValueError(
                f"agrégat: op inconnu {op!r} (count|count_rows|sum|avg|min|max)")
    if source is None:
        table = "datastore_rows"
        where, wparams = _ds_where(ns_id, q, filters)
    else:
        table, where, wparams = source
    if pooled:
        # Un rang vide ou absent n'est pas un contact : il ne fabrique pas un groupe.
        where += " AND _u.v IS NOT NULL AND _u.v <> ''"
    sql = f"SELECT {', '.join(select)} FROM {table}{lateral} {where}"
    params = sparams + lparams + wparams
    if group_by:
        sql += " GROUP BY grp ORDER BY m0 DESC NULLS LAST, grp ASC"
    sql += " LIMIT %s"
    params.append(limit)
    return sql, params, names
