"""La clé métier d'une ligne, MATÉRIALISÉE : la colonne `bkey` et UN index unique.

**Pourquoi (19/12/2026).** Une clé métier déclarée (`schema.key`) était tenue par un
index unique PARTIEL par tableau, `ds_bkey_<ns>`, sur une expression de `data`. Ces index
naissaient et mouraient EN COURS DE REQUÊTE (pose et retrait de schéma, suppression d'un
tableau, maintenance) : du DDL émis par le service. Sous un rôle applicatif sans droit de
DDL (règle « Migrations » de la convention commune), ce DDL est refusé. Il n'y a plus
qu'un modèle :

- `datastore_rows.bkey text` : le texte de la clé métier de la ligne, NULL quand son
  tableau ne déclare pas de clé ou que la ligne n'en sert aucune valeur ;
- UN index unique partiel, `uq_datastore_rows_bkey (ns_id, bkey) WHERE bkey IS NOT NULL`,
  posé par révision (ou à la naissance d'une base neuve), jamais par le service.

**La valeur est celle de la règle de lecture**, `paths.bkey_index_expr` (oto#223), rendue
par une fonction SQL IMMUABLE et VERSIONNÉE, `datastore_cle_metier_v1(data, cle)`, tirée
du même gabarit (`paths._regle_texte`) : `"123"` et `{"valeur": "123", "comment": …}` sont
la même clé ; une case faite de couches seules n'en sert aucune. Changer la règle, c'est une
fonction `_v2` et une révision qui recalcule `bkey` : la colonne est STOCKÉE, une fonction
qui changerait sous elle la rendrait fausse sans un bruit. Le banc compare la fonction à la
règle, ligne à ligne.

**Remplie par des DÉCLENCHEURS, pas par le code** — la raison de `db/revision.py` et
`db/valeurs_servies.py` : prod et préprod partagent la base, la bascule bleu/vert sert deux
versions, et l'ANCIEN code écrit aussi. Seul PostgreSQL voit toutes les écritures :
- `datastore_rows_15_cle_metier` (`BEFORE INSERT OR UPDATE OF data, ns_id`) calcule
  `bkey` sur `NEW.data` et la clé que déclare le tableau, lue `FOR KEY SHARE` ;
- `user_datastores_cle_metier` (`AFTER UPDATE OF schema`, quand la clé change) recalcule
  les lignes du tableau en DML : d'abord toutes à NULL, puis à la nouvelle clé — en un seul
  passage, un échange de valeurs entre deux lignes heurterait l'index en cours de route
  (un index unique se vérifie ligne à ligne). Un doublon lève `UniqueViolation` dans
  l'`UPDATE` du schéma : le schéma n'est PAS écrit, l'appelant refuse en le nommant
  (`schema_ops`). Il prend d'abord `FOR UPDATE` sur la ligne du tableau : une écriture en
  vol (qui tient `FOR KEY SHARE`, comme une clé étrangère) se termine avant le recalcul, et
  la suivante attend la nouvelle clé. Aucune ligne n'échappe au recalcul.

La suppression d'un tableau supprime ses lignes en cascade : leurs entrées d'index partent
avec elles, rien d'autre à retirer.

**Les lignes nées avant** reçoivent leur `bkey` de la révision `REVISION`, par lots
(`remplir`), puis l'index est construit CONCURRENTLY sous le verdict commun
(`db/index_concurrent.py`) et la révision `REVISION_RETRAIT` retire les `ds_bkey_*`.
"""
from __future__ import annotations

import logging
from typing import Any, Callable, Optional

from .index_concurrent import IndexConcurrent, poser_au_demarrage, scalaire_de
from .paths import _regle_texte

logger = logging.getLogger(__name__)

TABLE = "datastore_rows"
COLONNE = "bkey"
#: La révision qui pose colonne, fonctions, déclencheurs, remplit et construit l'index.
REVISION = "20261219_0125_cle_metier_colonne"
#: La révision qui retire les `ds_bkey_<ns>` — après le code qui cesse de les poser.
REVISION_RETRAIT = "20261219_0130_retrait_ds_bkey"

#: La règle de la clé, en SQL. Versionnée : jamais `CREATE OR REPLACE`.
FONCTION = "datastore_cle_metier_v1"
DDL_FONCTION = (
    f"CREATE FUNCTION {FONCTION}(data jsonb, cle text) RETURNS text "
    "LANGUAGE sql IMMUTABLE STRICT PARALLEL SAFE AS $corps$ "
    "SELECT CASE WHEN cle = '' THEN NULL ELSE "
    + _regle_texte("(data->cle)", "data->>cle") + " END $corps$")
SQL_FONCTION_PRESENTE = f"SELECT to_regprocedure('{FONCTION}(jsonb,text)')::text"

#: La clé que DÉCLARE un tableau, telle que les déclencheurs la lisent : vide = aucune.
CLE_DECLAREE = "NULLIF(schema->>'key', '')"

NOM_FONCTION_LIGNE = "datastore_rows_cle_metier"
#: `_15_` : avant `_20_revision` et `_25_valeurs` (ordre alphabétique des `BEFORE ROW`).
#: L'ordre est indifférent, aucun ne lit ce que l'autre écrit ; le préfixe le rend lisible.
NOM_DECLENCHEUR_LIGNE = "datastore_rows_15_cle_metier"
DDL_FONCTION_LIGNE = (
    f"CREATE OR REPLACE FUNCTION {NOM_FONCTION_LIGNE}() RETURNS trigger "
    "LANGUAGE plpgsql AS $$ DECLARE k text; BEGIN "
    "IF TG_OP = 'UPDATE' AND NEW.data IS NOT DISTINCT FROM OLD.data "
    "AND NEW.ns_id = OLD.ns_id THEN RETURN NEW; END IF; "
    f"SELECT {CLE_DECLAREE} INTO k FROM user_datastores WHERE id = NEW.ns_id FOR KEY SHARE; "
    f"NEW.{COLONNE} := {FONCTION}(NEW.data, k); "
    "RETURN NEW; END $$")
DDL_DECLENCHEUR_LIGNE = (
    f"CREATE TRIGGER {NOM_DECLENCHEUR_LIGNE} BEFORE INSERT OR UPDATE OF data, ns_id "
    f"ON {TABLE} FOR EACH ROW EXECUTE FUNCTION {NOM_FONCTION_LIGNE}()")

NOM_FONCTION_TABLEAU = "user_datastores_cle_metier"
NOM_DECLENCHEUR_TABLEAU = "user_datastores_cle_metier"
DDL_FONCTION_TABLEAU = (
    f"CREATE OR REPLACE FUNCTION {NOM_FONCTION_TABLEAU}() RETURNS trigger "
    "LANGUAGE plpgsql AS $$ DECLARE k text := NULLIF(NEW.schema->>'key', ''); BEGIN "
    "PERFORM 1 FROM user_datastores WHERE id = NEW.id FOR UPDATE; "
    f"UPDATE {TABLE} SET {COLONNE} = NULL "
    f"WHERE ns_id = NEW.id AND {COLONNE} IS NOT NULL; "
    "IF k IS NOT NULL THEN "
    f"UPDATE {TABLE} SET {COLONNE} = {FONCTION}(data, k) "
    f"WHERE ns_id = NEW.id AND {FONCTION}(data, k) IS NOT NULL; "
    "END IF; RETURN NULL; END $$")
DDL_DECLENCHEUR_TABLEAU = (
    f"CREATE TRIGGER {NOM_DECLENCHEUR_TABLEAU} AFTER UPDATE OF schema ON user_datastores "
    "FOR EACH ROW WHEN (NULLIF(OLD.schema->>'key', '') IS DISTINCT FROM "
    f"NULLIF(NEW.schema->>'key', '')) EXECUTE FUNCTION {NOM_FONCTION_TABLEAU}()")

DDL_COLONNE = f"ALTER TABLE {TABLE} ADD COLUMN IF NOT EXISTS {COLONNE} text"
SQL_COLONNE_PRESENTE = ("SELECT 1 FROM information_schema.columns "
                        f"WHERE table_name = '{TABLE}' AND column_name = '{COLONNE}'")


def _sql_declencheur_present(table: str, nom: str) -> str:
    return (f"SELECT 1 FROM pg_trigger WHERE tgrelid = '{table}'::regclass "
            f"AND tgname = '{nom}'")


#: Seuil par défaut du verdict : un btree sur deux colonnes courtes, partiel, se
#: construit vite ; au-delà de 100 000 lignes, le geste est manuel (§5.1).
INDEX = IndexConcurrent(nom="uq_datastore_rows_bkey", table=TABLE,
                        forme=f"(ns_id, {COLONNE}) WHERE {COLONNE} IS NOT NULL",
                        revision=REVISION, unique=True)

#: Le retour arrière : tout, dans l'ordre inverse de la pose (l'index d'abord, par
#: `index_concurrent.retirer_par_revision`).
DDL_RETRAIT = (
    f"DROP TRIGGER IF EXISTS {NOM_DECLENCHEUR_TABLEAU} ON user_datastores",
    f"DROP FUNCTION IF EXISTS {NOM_FONCTION_TABLEAU}()",
    f"DROP TRIGGER IF EXISTS {NOM_DECLENCHEUR_LIGNE} ON {TABLE}",
    f"DROP FUNCTION IF EXISTS {NOM_FONCTION_LIGNE}()",
    f"DROP FUNCTION IF EXISTS {FONCTION}(jsonb, text)",
    f"ALTER TABLE {TABLE} DROP COLUMN IF EXISTS {COLONNE}",
)


def ordres_a_jouer(scalaire: Callable[[str], Optional[Any]]) -> list[str]:
    """Le DDL qui MANQUE — lu par le démarrage comme par la révision, un seul verdict.

    Le catalogue d'abord : `ADD COLUMN IF NOT EXISTS` prend son `AccessExclusiveLock` avant
    de constater qu'il n'a rien à faire, `CREATE TRIGGER` un `SHARE ROW EXCLUSIVE`
    (cf. `db/revision.py`). Les deux fonctions de déclencheur ne verrouillent aucune table :
    reposées à chaque fois, elles suivent le code. La fonction de la règle, elle, ne se
    repose JAMAIS (versionnée). Ordre : colonne, règle, fonctions, déclencheurs."""
    ordres = []
    if scalaire(SQL_COLONNE_PRESENTE) is None:
        ordres.append(DDL_COLONNE)
    if scalaire(SQL_FONCTION_PRESENTE) is None:
        ordres.append(DDL_FONCTION)
    ordres += [DDL_FONCTION_LIGNE, DDL_FONCTION_TABLEAU]
    if scalaire(_sql_declencheur_present(TABLE, NOM_DECLENCHEUR_LIGNE)) is None:
        ordres.append(DDL_DECLENCHEUR_LIGNE)
    if scalaire(_sql_declencheur_present("user_datastores", NOM_DECLENCHEUR_TABLEAU)) is None:
        ordres.append(DDL_DECLENCHEUR_TABLEAU)
    return ordres


def poser(conn) -> list[str]:
    """Colonne, fonctions, déclencheurs, index — sur la connexion DDL du démarrage.
    L'index suit le verdict CONCURRENTLY : construit ici sur une base neuve seulement ;
    une base servie le reçoit de sa révision ou à la main
    (`oto-mcp maintenance index-concurrents <révision>`). Rend les ordres joués."""
    ordres = ordres_a_jouer(scalaire_de(conn))
    for ordre in ordres:
        conn.execute(ordre)
    poser_au_demarrage(conn, INDEX)
    return ordres


# ── Le remplissage des lignes nées avant (révision `REVISION`) ─────────────────────

#: Les tableaux qui déclarent une clé : les seuls dont une ligne peut porter une `bkey`.
SQL_TABLEAUX_A_CLE = (f"SELECT id FROM user_datastores WHERE {CLE_DECLAREE} IS NOT NULL "
                      "ORDER BY id")
#: La borne haute d'un lot : le `row_id` du dernier de `n` lignes après `apres`.
SQL_BORNE_DU_LOT = (f"SELECT max(row_id) FROM (SELECT row_id FROM {TABLE} "
                    "WHERE ns_id = %s AND row_id > %s ORDER BY row_id LIMIT %s) t")
#: Un lot, en UNE instruction : la clé se relit `FOR KEY SHARE` (la même garde que le
#: déclencheur de ligne), donc un changement de clé concurrent attend la fin du lot, puis
#: recalcule tout — rien d'écrit ici ne survit à l'ancienne clé.
SQL_LOT = (f"WITH cle AS (SELECT {CLE_DECLAREE} AS k FROM user_datastores "
           "WHERE id = %s FOR KEY SHARE) "
           f"UPDATE {TABLE} r SET {COLONNE} = {FONCTION}(r.data, cle.k) FROM cle "
           "WHERE r.ns_id = %s AND r.row_id > %s AND r.row_id <= %s "
           f"AND r.{COLONNE} IS DISTINCT FROM {FONCTION}(r.data, cle.k)")
TAILLE_DU_LOT = 5000


def remplir(executer: Callable[[str, tuple], Any], lire: Callable[[str, tuple], list],
            *, lot: int = TAILLE_DU_LOT) -> dict:
    """Pose `bkey` sur les lignes des tableaux à clé qui ne la portent pas encore, par
    lots de `lot` lignes, un lot par transaction (l'appelant est en autocommit).

    Le déclencheur de ligne est posé AVANT : toute écriture concurrente est déjà juste,
    ce passage ne rattrape que l'existant. Idempotent : une ligne juste n'est pas
    réécrite. `executer(sql, params) -> nb de lignes`, `lire(sql, params) -> lignes`.
    Rend `{tableaux, lignes}`."""
    tableaux = [r[0] for r in lire(SQL_TABLEAUX_A_CLE, ())]
    total = 0
    for ns in tableaux:
        apres, n_ns = "", 0
        while True:
            borne = lire(SQL_BORNE_DU_LOT, (ns, apres, int(lot)))[0][0]
            if borne is None:
                break
            n_ns += executer(SQL_LOT, (ns, ns, apres, borne)) or 0
            apres = borne
        if n_ns:
            logger.info("clé métier : tableau %s, %d ligne(s) remplie(s)", ns, n_ns)
        total += n_ns
    return {"tableaux": len(tableaux), "lignes": total}


# ── Ce que la révision refuse, ce que la vérification relit ──────────────────────

#: Les clés en DOUBLON dans un tableau : l'index unique ne se construirait pas dessus.
SQL_DOUBLONS = (f"SELECT ns_id, {COLONNE} AS valeur, count(*) AS n FROM {TABLE} "
                f"WHERE {COLONNE} IS NOT NULL GROUP BY 1, 2 HAVING count(*) > 1 "
                "ORDER BY n DESC, 1, 2 LIMIT 20")

#: Les index `ds_bkey_<ns>` (et `_v2`, reste d'une pose coupée) de l'ancien modèle.
SQL_ANCIENS_INDEX = (
    "SELECT c.relname FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid "
    f"WHERE i.indrelid = '{TABLE}'::regclass "
    "AND c.relname ~ '^ds_bkey_[0-9]+(_v2)?$' ORDER BY c.relname")

#: Les lignes dont la `bkey` stockée n'est pas celle que la règle rend aujourd'hui. Seuls
#: les tableaux à clé se relisent, plus une `bkey` égarée ailleurs : une ligne d'un tableau
#: sans clé et sans `bkey` est juste par construction.
SQL_ECARTS = (f"SELECT r.ns_id, count(*) AS n FROM {TABLE} r "
              "JOIN user_datastores d ON d.id = r.ns_id "
              f"WHERE (NULLIF(d.schema->>'key', '') IS NOT NULL OR r.{COLONNE} IS NOT NULL) "
              f"AND r.{COLONNE} IS DISTINCT FROM "
              f"{FONCTION}(r.data, NULLIF(d.schema->>'key', '')) "
              "GROUP BY 1 ORDER BY 2 DESC LIMIT 20")


#: Toutes les lignes recalculées d'après la clé de leur tableau — l'import d'un
#: périmètre, versé déclencheurs suspendus, sur des lignes parties sans `bkey`.
SQL_RECALCUL = (f"UPDATE {TABLE} r SET {COLONNE} = "
                f"{FONCTION}(r.data, NULLIF(d.schema->>'key', '')) "
                "FROM user_datastores d WHERE d.id = r.ns_id "
                f"AND r.{COLONNE} IS DISTINCT FROM "
                f"{FONCTION}(r.data, NULLIF(d.schema->>'key', ''))")


class DoublonsDeCle(RuntimeError):
    """Des lignes d'un même tableau portent la même clé métier : l'index unique ne se
    construirait pas. Rien n'est fusionné en douce — la fusion est un acte."""

    def __init__(self, doublons: list) -> None:
        self.doublons = doublons
        exemples = ", ".join(f"tableau {ns} : {valeur!r}×{n}" for ns, valeur, n in doublons[:5])
        super().__init__(
            f"{len(doublons)} clé(s) métier en doublon ({exemples}) : l'index unique "
            f"{INDEX.nom} ne peut pas se construire. Fusionner d'abord, à blanc puis "
            "`--apply` : oto-mcp maintenance cles-en-doublon, puis rejouer "
            "oto-mcp migrer upgrade head.")


def refuser_les_doublons(lire: Callable[[str, tuple], list]) -> None:
    doublons = [tuple(r) for r in lire(SQL_DOUBLONS, ())]
    if doublons:
        raise DoublonsDeCle(doublons)


def verifier(conn) -> dict:
    """La vérification EN LECTURE SEULE (`oto-mcp maintenance key-indexes`) : l'index est
    là et valide, aucun `ds_bkey_*` ne survit, aucune ligne n'a une `bkey` fausse. Rend
    le relevé ; `ok` est faux dès qu'un des trois ne l'est pas."""
    valide = scalaire_de(conn)(INDEX.sql_validite)
    anciens = [r["relname"] for r in conn.execute(SQL_ANCIENS_INDEX).fetchall()]
    ecarts = [{"ns_id": int(r["ns_id"]), "lignes": int(r["n"])}
              for r in conn.execute(SQL_ECARTS).fetchall()]
    return {"index": "valide" if valide is True else ("invalide" if valide is False
                                                      else "absent"),
            "anciens_index": anciens, "ecarts": ecarts,
            "ok": valide is True and not anciens and not ecarts}
