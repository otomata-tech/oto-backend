"""La clé métier d'une ligne, dans SA table : `datastore_business_keys`, UN index unique.

La clé métier déclarée d'un tableau (`schema.key`) tient l'unicité de ses lignes et sert
le lookup d'un upsert. Elle vit dans une petite table, `(ns_id, row_id, bkey)` :

- clé primaire `(ns_id, row_id)` : au plus une clé par ligne ;
- UN index unique `(ns_id, bkey)` : deux lignes d'un tableau n'ont jamais la même clé ;
- une ligne dont le tableau ne déclare pas de clé, ou qui n'en sert aucune valeur, n'y a
  AUCUNE entrée.

**Pourquoi pas une colonne de `datastore_rows` (29/12/2026).** Elle y a vécu (`bkey`,
révision `REVISION` d'origine) : indexée, elle ôtait à ses réécritures la voie HOT, et
chaque ligne recalculée repayait les six index GIN de la table. Changer la clé d'un
tableau de 1 500 lignes prenait 30 s, dans la requête. Ici, changer la clé retire puis
repose les entrées du tableau, sans toucher à `datastore_rows` ni à un seul GIN.

**La valeur est celle de la règle de lecture**, `paths.bkey_index_expr` (oto#223), rendue
par une fonction SQL IMMUABLE et VERSIONNÉE, `datastore_cle_metier_v1(data, cle)`, tirée
du même gabarit (`paths._regle_texte`). Changer la règle, c'est une fonction `_v2` et une
révision qui recalcule la table : le banc compare la fonction à la règle, ligne à ligne.

**Tenue par des DÉCLENCHEURS, pas par le code** — la raison de `db/revision.py` : la
bascule bleu/vert sert deux versions, et l'ANCIEN code écrit aussi.
- `datastore_rows_40_cle_ecrire` (`AFTER INSERT OR UPDATE OF data, ns_id, row_id`) pose,
  change ou retire l'entrée de la ligne ;
- `datastore_rows_40_cle_retirer` (`AFTER DELETE`, par instruction) retire celles des
  lignes supprimées, cascade d'un tableau supprimé comprise ;
- `user_datastores_40_cle_recalculer` (`AFTER UPDATE OF schema`, quand la clé change)
  retire les entrées du tableau puis pose les neuves. Un doublon lève `UniqueViolation`
  dans l'`UPDATE` du schéma : le schéma n'est PAS écrit, l'appelant refuse en le nommant
  (`schema_ops`).

**Une écriture et un changement de clé au même instant.** Les deux premiers lisent la clé
du tableau `FOR KEY SHARE`, le troisième et le remplissage prennent `FOR UPDATE` sur la
même ligne : l'écriture en vol se termine avant le recalcul, qui la voit ; la suivante
attend, puis lit la nouvelle clé. Aucune ligne n'échappe au recalcul. La suppression prend
le même verrou : sans lui, un recalcul simultané reposerait l'entrée d'une ligne qui part.

**Pas de clé étrangère vers `datastore_rows`** : le remplissage verrouillerait alors chaque
ligne parente, c'est-à-dire réécrirait toutes ses pages.

**Droits.** Les déclencheurs s'exécutent sous le rôle qui écrit : la table reçoit, dans la
transaction qui la crée, les droits que `datastore_rows` accorde déjà (`DDL_DROITS`). Sans
quoi le service, sous son rôle applicatif, échouerait à écrire jusqu'au rejeu des droits.
"""
from __future__ import annotations

import logging
import time
from typing import Any, Callable, Optional

import psycopg
from psycopg.rows import tuple_row

from .index_concurrent import scalaire_de
from .paths import _regle_texte

logger = logging.getLogger(__name__)

LIGNES = "datastore_rows"
TABLE = "datastore_business_keys"
INDEX = "uq_datastore_business_keys"
#: La révision qui pose la table, ses déclencheurs, et la remplit.
REVISION = "20261219_0125_cle_metier_colonne"
#: La révision qui retire les `ds_bkey_<ns>` — après le code qui cesse de les poser.
REVISION_RETRAIT = "20261219_0130_retrait_ds_bkey"
#: La même pose, pour une base passée par la forme d'origine de `REVISION`.
REVISION_TABLE = "20261229_1500_cles_metier_table"
#: La relecture, et le rattrapage d'une base estampillée au-delà de `REVISION_TABLE` sans
#: l'avoir jouée.
REVISION_RELUE = "20261230_1930_cles_metier_relues"

#: La forme d'origine de `REVISION` : la colonne `datastore_rows.bkey` et son index. Les
#: bases passées par elle les gardent, avec leurs déclencheurs, tant que la version d'avant
#: doit pouvoir resservir. Ce code ne les lit jamais.
ANCIENNE_COLONNE = "bkey"
ANCIEN_INDEX = "uq_datastore_rows_bkey"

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

DDL_TABLE = (f"CREATE TABLE {TABLE} (ns_id BIGINT NOT NULL, row_id TEXT NOT NULL, "
             "bkey TEXT NOT NULL, PRIMARY KEY (ns_id, row_id))")
DDL_INDEX = f"CREATE UNIQUE INDEX {INDEX} ON {TABLE} (ns_id, bkey)"
#: Les droits de DML que `datastore_rows` accorde (hors propriétaire et PUBLIC), recopiés.
DDL_DROITS = (
    "DO $$ DECLARE d record; BEGIN FOR d IN "
    "SELECT a.grantee::regrole AS qui, a.privilege_type AS quoi "
    "FROM pg_class c, aclexplode(c.relacl) a "
    f"WHERE c.oid = '{LIGNES}'::regclass AND a.grantee NOT IN (0, c.relowner) "
    "AND a.privilege_type IN ('SELECT', 'INSERT', 'UPDATE', 'DELETE') "
    f"LOOP EXECUTE format('GRANT %s ON {TABLE} TO %s', d.quoi, d.qui); END LOOP; END $$")
SQL_TABLE_PRESENTE = f"SELECT to_regclass('{TABLE}')::text"

#: Les entrées d'un ensemble de lignes, d'après la clé que déclare leur tableau.
_ENTREES = (f"SELECT ns_id, row_id, v FROM (SELECT r.ns_id, r.row_id, {FONCTION}(r.data, "
            f"NULLIF(d.schema->>'key', '')) AS v FROM {LIGNES} r JOIN user_datastores d "
            "ON d.id = r.ns_id WHERE NULLIF(d.schema->>'key', '') IS NOT NULL{filtre}) e "
            "WHERE v IS NOT NULL")

FONCTION_ECRIRE = "datastore_business_keys_ecrire"
FONCTION_RETIRER = "datastore_business_keys_retirer"
FONCTION_RECALCULER = "datastore_business_keys_recalculer"
#: Une écriture qui garde la clé de la ligne ne touche pas la table : l'entrée est déjà
#: juste, ou le remplissage la posera (il attend cette écriture, ou elle l'attend).
DDL_ECRIRE = (
    f"CREATE OR REPLACE FUNCTION {FONCTION_ECRIRE}() RETURNS trigger LANGUAGE plpgsql AS $$ "
    "DECLARE k text; v text; meme boolean := false; BEGIN "
    "IF TG_OP = 'UPDATE' THEN "
    "meme := NEW.ns_id = OLD.ns_id AND NEW.row_id = OLD.row_id; "
    "IF meme AND NEW.data IS NOT DISTINCT FROM OLD.data THEN RETURN NULL; END IF; "
    f"IF NOT meme THEN DELETE FROM {TABLE} WHERE ns_id = OLD.ns_id AND row_id = OLD.row_id; "
    "END IF; END IF; "
    f"SELECT {CLE_DECLAREE} INTO k FROM user_datastores WHERE id = NEW.ns_id FOR KEY SHARE; "
    f"v := {FONCTION}(NEW.data, k); "
    f"IF meme AND v IS NOT DISTINCT FROM {FONCTION}(OLD.data, k) THEN RETURN NULL; END IF; "
    "IF v IS NULL THEN "
    f"DELETE FROM {TABLE} WHERE ns_id = NEW.ns_id AND row_id = NEW.row_id; "
    f"ELSE INSERT INTO {TABLE} (ns_id, row_id, bkey) VALUES (NEW.ns_id, NEW.row_id, v) "
    "ON CONFLICT (ns_id, row_id) DO UPDATE SET bkey = EXCLUDED.bkey; "
    "END IF; RETURN NULL; END $$")
DDL_RETIRER = (
    f"CREATE OR REPLACE FUNCTION {FONCTION_RETIRER}() RETURNS trigger LANGUAGE plpgsql AS $$ "
    "BEGIN PERFORM 1 FROM user_datastores WHERE id IN (SELECT ns_id FROM parties) "
    "ORDER BY id FOR KEY SHARE; "
    f"DELETE FROM {TABLE} c USING parties p WHERE c.ns_id = p.ns_id AND c.row_id = p.row_id; "
    "RETURN NULL; END $$")
DDL_RECALCULER = (
    f"CREATE OR REPLACE FUNCTION {FONCTION_RECALCULER}() RETURNS trigger LANGUAGE plpgsql AS $$ "
    "BEGIN PERFORM 1 FROM user_datastores WHERE id = NEW.id FOR UPDATE; "
    f"DELETE FROM {TABLE} WHERE ns_id = NEW.id; "
    f"INSERT INTO {TABLE} (ns_id, row_id, bkey) "
    + _ENTREES.format(filtre=" AND r.ns_id = NEW.id") + "; RETURN NULL; END $$")

#: (table, nom, ordre) — dans l'ordre de la pose.
DECLENCHEURS = (
    (LIGNES, "datastore_rows_40_cle_ecrire",
     f"CREATE TRIGGER datastore_rows_40_cle_ecrire AFTER INSERT OR UPDATE OF data, ns_id, "
     f"row_id ON {LIGNES} FOR EACH ROW EXECUTE FUNCTION {FONCTION_ECRIRE}()"),
    (LIGNES, "datastore_rows_40_cle_retirer",
     f"CREATE TRIGGER datastore_rows_40_cle_retirer AFTER DELETE ON {LIGNES} "
     "REFERENCING OLD TABLE AS parties FOR EACH STATEMENT "
     f"EXECUTE FUNCTION {FONCTION_RETIRER}()"),
    ("user_datastores", "user_datastores_40_cle_recalculer",
     "CREATE TRIGGER user_datastores_40_cle_recalculer AFTER UPDATE OF schema ON "
     "user_datastores FOR EACH ROW WHEN (NULLIF(OLD.schema->>'key', '') IS DISTINCT FROM "
     f"NULLIF(NEW.schema->>'key', '')) EXECUTE FUNCTION {FONCTION_RECALCULER}()"),
)

#: Le retour arrière de la table. La fonction de la règle reste : l'ancienne forme s'en sert.
DDL_RETRAIT = (
    *(f"DROP TRIGGER IF EXISTS {nom} ON {table}" for table, nom, _ in DECLENCHEURS),
    *(f"DROP FUNCTION IF EXISTS {f}()" for f in (FONCTION_ECRIRE, FONCTION_RETIRER,
                                                 FONCTION_RECALCULER)),
    f"DROP TABLE IF EXISTS {TABLE}",
)
#: Le retrait de l'ancienne forme (colonne, index, déclencheurs, fonctions).
DDL_RETRAIT_ANCIENNE_FORME = (
    "DROP TRIGGER IF EXISTS user_datastores_cle_metier ON user_datastores",
    "DROP FUNCTION IF EXISTS user_datastores_cle_metier()",
    f"DROP TRIGGER IF EXISTS datastore_rows_15_cle_metier ON {LIGNES}",
    "DROP FUNCTION IF EXISTS datastore_rows_cle_metier()",
    f"ALTER TABLE {LIGNES} DROP COLUMN IF EXISTS {ANCIENNE_COLONNE}",
)
DDL_RETRAIT_FONCTION = f"DROP FUNCTION IF EXISTS {FONCTION}(jsonb, text)"


def ordres_de_la_table(scalaire: Callable[[str], Optional[Any]]) -> list[str]:
    """Le DDL qui MANQUE, sans aucun verrou sur une table servie : la règle, la table et
    son index (vides), ses droits, les fonctions des déclencheurs (reposées à chaque fois,
    elles suivent le code)."""
    ordres = []
    if scalaire(SQL_FONCTION_PRESENTE) is None:
        ordres.append(DDL_FONCTION)
    if scalaire(SQL_TABLE_PRESENTE) is None:
        ordres += [DDL_TABLE, DDL_INDEX, DDL_DROITS]
    return ordres + [DDL_ECRIRE, DDL_RETIRER, DDL_RECALCULER]


def declencheurs_a_poser(scalaire: Callable[[str], Optional[Any]]) -> list[tuple[str, str]]:
    """`(table, ordre)` des déclencheurs absents : `CREATE TRIGGER` prend un `SHARE ROW
    EXCLUSIVE`, qu'on ne demande pas pour rien."""
    return [(table, ordre) for table, nom, ordre in DECLENCHEURS
            if scalaire(f"SELECT 1 FROM pg_trigger WHERE tgrelid = '{table}'::regclass "
                        f"AND tgname = '{nom}'") is None]


def poser(conn) -> list[str]:
    """Table, fonctions, déclencheurs, sur la connexion DDL du démarrage. Une base servie
    est REMPLIE par sa révision (`installer`), pas ici : la table vide devant des lignes à
    clé lève `TableIncomplete`, et la transaction de l'appelant n'écrit rien. Rend les
    ordres joués."""
    scalaire = scalaire_de(conn)
    ordres = ordres_de_la_table(scalaire) + [o for _, o in declencheurs_a_poser(scalaire)]
    for ordre in ordres:
        conn.execute(ordre)
    # APRÈS les déclencheurs : leur verrou a attendu les écritures en vol, donc on les voit.
    if scalaire(SQL_VIDE_A_TORT):
        raise TableIncomplete("elle est vide alors que des lignes portent une clé")
    return ordres


# ── La pose sur une base servie (révisions `REVISION` et `REVISION_TABLE`) ─────────

#: Les clés en DOUBLON dans un tableau : la table ne se remplirait pas.
SQL_DOUBLONS = ("SELECT ns_id, v AS valeur, count(*) AS n FROM ("
                + _ENTREES.format(filtre="")
                + ") t GROUP BY 1, 2 HAVING count(*) > 1 ORDER BY n DESC, 1, 2 LIMIT 20")
#: Les tableaux qui déclarent une clé : les seuls dont une ligne peut avoir une entrée.
SQL_TABLEAUX_A_CLE = (f"SELECT id FROM user_datastores WHERE {CLE_DECLAREE} IS NOT NULL "
                      "ORDER BY id")
#: La borne haute d'un lot : le `row_id` du dernier de `n` lignes après `apres`.
SQL_BORNE_DU_LOT = (f"SELECT max(row_id) FROM (SELECT row_id FROM {LIGNES} "
                    "WHERE ns_id = %s AND row_id > %s ORDER BY row_id LIMIT %s) t")
SQL_VERROU_DU_TABLEAU = "SELECT 1 FROM user_datastores WHERE id = %s FOR UPDATE"
SQL_LOT = (f"INSERT INTO {TABLE} (ns_id, row_id, bkey) "
           + _ENTREES.format(filtre=" AND r.ns_id = %s AND r.row_id > %s AND r.row_id <= %s")
           + " ON CONFLICT (ns_id, row_id) DO NOTHING")
#: Toutes les lignes — l'import d'un périmètre, versé déclencheurs suspendus.
SQL_RECALCUL = (f"INSERT INTO {TABLE} (ns_id, row_id, bkey) " + _ENTREES.format(filtre="")
                + " ON CONFLICT (ns_id, row_id) DO NOTHING")
#: Aucune entrée, alors qu'une ligne au moins en demande une. S'arrête à la première.
SQL_VIDE_A_TORT = (f"SELECT NOT EXISTS (SELECT 1 FROM {TABLE}) "
                   f"AND EXISTS ({_ENTREES.format(filtre='')})")
TAILLE_DU_LOT = 500
#: Un `CREATE TRIGGER` en attente fait attendre les écritures arrivées après lui : son
#: attente est courte, et il se retente.
ATTENTE_DECLENCHEUR = "2s"
ATTENTE_LOT = "5s"
ESSAIS = 30
PAUSE_ENTRE_ESSAIS_S = 2.0


class DoublonsDeCle(RuntimeError):
    """Des lignes d'un même tableau portent la même clé métier : l'unicité ne se poserait
    pas. Rien n'est fusionné en douce — la fusion est un acte."""

    def __init__(self, doublons: list) -> None:
        self.doublons = doublons
        exemples = ", ".join(f"tableau {ns} : {n} lignes" for ns, _, n in doublons[:5])
        super().__init__(
            f"{len(doublons)} clé(s) métier en doublon ({exemples}) : {TABLE} ne peut pas "
            "se remplir. Fusionner d'abord, à blanc puis `--apply` : oto-mcp maintenance "
            "cles-en-doublon, puis rejouer oto-mcp migrer upgrade head.")


class TableIncomplete(RuntimeError):
    """La table ne dit pas ce que disent les lignes : servie telle quelle, un upsert ne
    retrouverait pas ses lignes et l'unicité ne tiendrait plus."""

    def __init__(self, constat: str) -> None:
        super().__init__(
            f"{TABLE} : {constat}. Ne pas servir cette base : jouer d'abord, depuis l'arbre "
            "de cette version, oto-mcp migrer upgrade head. Si c'est ce geste qui refuse, "
            "lire oto-mcp maintenance key-indexes.")


def refuser_les_doublons(conn: psycopg.Connection) -> None:
    with conn.cursor(row_factory=tuple_row) as cur:
        doublons = cur.execute(SQL_DOUBLONS).fetchall()
    if doublons:
        raise DoublonsDeCle(doublons)


def _en_reessayant(conn: psycopg.Connection, attente: str, geste: Callable[[], Any]) -> Any:
    """`geste` dans SA transaction, attente d'un verrou bornée, retenté `ESSAIS` fois."""
    for essai in range(1, ESSAIS + 1):
        try:
            with conn.transaction():
                conn.execute(f"SET LOCAL lock_timeout = '{attente}'")
                return geste()
        except (psycopg.errors.LockNotAvailable, psycopg.errors.DeadlockDetected):
            if essai == ESSAIS:
                raise
            time.sleep(PAUSE_ENTRE_ESSAIS_S)


def installer(conn: psycopg.Connection, *, lot: int = TAILLE_DU_LOT) -> dict:
    """Pose et remplit la table sur une base SERVIE. `conn` : psycopg, en autocommit.

    Dans l'ordre : la table et les fonctions (aucun verrou sur une table servie) ; le refus
    des doublons, avant qu'une écriture ne dépende de la table ; chaque déclencheur dans sa
    transaction ; puis le remplissage. Les déclencheurs ne naissent pas ensemble : une
    entrée posée entre deux a pu manquer un changement de clé ou une suppression, donc la
    table se vide avant d'être remplie dès qu'un déclencheur vient d'être posé.

    Interrompue, elle se rejoue : une entrée présente n'est pas réécrite. Finie, elle se
    relit : un écart lève `TableIncomplete`, et la révision n'est pas estampillée."""
    def scalaire(sql: str) -> Any:
        ligne = conn.cursor(row_factory=tuple_row).execute(sql).fetchone()
        return ligne and ligne[0]

    with conn.transaction():
        for ordre in ordres_de_la_table(scalaire):
            conn.execute(ordre)
    refuser_les_doublons(conn)
    manquants = declencheurs_a_poser(scalaire)
    for _, ordre in manquants:
        _en_reessayant(conn, ATTENTE_DECLENCHEUR, lambda ordre=ordre: conn.execute(ordre))
    if manquants:
        conn.execute(f"DELETE FROM {TABLE}")
    try:
        fait = remplir(conn, lot=lot)
    except psycopg.errors.UniqueViolation:
        refuser_les_doublons(conn)
        raise
    conn.execute(f"ANALYZE {TABLE}")
    refuser_les_ecarts(conn)
    return fait


def completer(conn: psycopg.Connection) -> Optional[dict]:
    """La table relue, et posée ou remplie si elle ne l'est pas. `None` : rien à faire."""
    def scalaire(sql: str) -> Any:
        ligne = conn.cursor(row_factory=tuple_row).execute(sql).fetchone()
        return ligne and ligne[0]

    if (scalaire(SQL_TABLE_PRESENTE) is not None and not declencheurs_a_poser(scalaire)
            and not _ecarts(conn)):
        return None
    return installer(conn)


def remplir(conn: psycopg.Connection, *, lot: int = TAILLE_DU_LOT) -> dict:
    """Pose les entrées qui manquent, par lots de `lot` lignes, un lot par transaction.

    Un lot verrouille la ligne de SON tableau, puis lit : les écritures en vol y sont
    validées et vues, les suivantes attendent la fin du lot. Sans ce verrou, un lot pourrait
    reposer l'entrée d'une ligne qu'on supprime ou qu'on vide au même instant. Seules les
    écritures du tableau en cours attendent, le temps d'un lot."""
    with conn.cursor(row_factory=tuple_row) as cur:
        tableaux = [r[0] for r in cur.execute(SQL_TABLEAUX_A_CLE).fetchall()]
        total, plus_long = 0, 0.0
        for ns in tableaux:
            apres = ""
            while True:
                borne = cur.execute(SQL_BORNE_DU_LOT, (ns, apres, int(lot))).fetchone()[0]
                if borne is None:
                    break

                def poser_le_lot() -> tuple[int, float]:
                    cur.execute(SQL_VERROU_DU_TABLEAU, (ns,))
                    debut = time.monotonic()
                    n = cur.execute(SQL_LOT, (ns, apres, borne)).rowcount
                    return n, time.monotonic() - debut

                n, duree = _en_reessayant(conn, ATTENTE_LOT, poser_le_lot)
                total, plus_long, apres = total + n, max(plus_long, duree), borne
    return {"tableaux": len(tableaux), "lignes": total, "plus_long_lot_s": round(plus_long, 2)}


# ── Ce que la vérification relit ─────────────────────────────────────────────────

SQL_INDEX_VALIDE = ("SELECT i.indisvalid FROM pg_index i "
                    f"WHERE i.indexrelid = to_regclass('{INDEX}')")
SQL_ANCIEN_INDEX_VALIDE = ("SELECT i.indisvalid FROM pg_index i "
                           f"WHERE i.indexrelid = to_regclass('{ANCIEN_INDEX}')")

#: Les index `ds_bkey_<ns>` (et `_v2`, reste d'une pose coupée) du premier modèle.
SQL_ANCIENS_INDEX = (
    "SELECT c.relname FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid "
    f"WHERE i.indrelid = '{LIGNES}'::regclass "
    "AND c.relname ~ '^ds_bkey_[0-9]+(_v2)?$' ORDER BY c.relname")

#: Les entrées qui ne sont pas celles que la règle rend : fausses, manquantes, ou restées
#: d'une ligne disparue.
SQL_ECARTS = ("SELECT ns_id, count(*) AS n FROM (" + _ENTREES.format(filtre="")
              + f") e FULL JOIN {TABLE} c USING (ns_id, row_id) "
              "WHERE e.v IS DISTINCT FROM c.bkey GROUP BY 1 ORDER BY 2 DESC LIMIT 20")


def _ecarts(conn: psycopg.Connection) -> list:
    """Une seule requête, donc un seul instant : juste même sous écritures."""
    return conn.cursor(row_factory=tuple_row).execute(SQL_ECARTS).fetchall()


def refuser_les_ecarts(conn: psycopg.Connection) -> None:
    ecarts = _ecarts(conn)
    if ecarts:
        exemples = ", ".join(f"tableau {ns} : {n}" for ns, n in ecarts[:5])
        raise TableIncomplete(f"entrées fausses ou manquantes après remplissage ({exemples})")


def verifier(conn) -> dict:
    """La vérification EN LECTURE SEULE (`oto-mcp maintenance key-indexes`) : l'index est
    là et valide, aucun `ds_bkey_*` ne survit, aucune entrée n'est fausse. Rend le relevé ;
    `ok` est faux dès qu'un des trois ne l'est pas."""
    valide = scalaire_de(conn)(SQL_INDEX_VALIDE)
    anciens = [r["relname"] for r in conn.execute(SQL_ANCIENS_INDEX).fetchall()]
    ecarts = [{"ns_id": int(r["ns_id"]), "lignes": int(r["n"])}
              for r in conn.execute(SQL_ECARTS).fetchall()]
    return {"index": "valide" if valide is True else ("invalide" if valide is False
                                                      else "absent"),
            "anciens_index": anciens, "ecarts": ecarts,
            "ok": valide is True and not anciens and not ecarts}
