"""datastore_rows : retrait des index de clé métier par tableau (`ds_bkey_<ns>`).

La révision précédente (`20261219_0125_cle_metier_colonne`) a posé la colonne `bkey` et
l'index unique `uq_datastore_rows_bkey (ns_id, bkey)`, qui imposent la même unicité sur la
même valeur. Les `ds_bkey_<ns>` (un par tableau à clé, plus un `_v2` qu'une pose coupée
aurait laissé) ne servent plus que l'ancien code : celle-ci les retire, un par un,
`DROP INDEX CONCURRENTLY`.

**Refuse sans l'index neuf** : tant que `uq_datastore_rows_bkey` n'est pas posé et VALIDE,
retirer les anciens laisserait les tableaux sans unicité. Elle lève en nommant la révision
à jouer d'abord.

**Coût et verrous.** Un `DROP INDEX CONCURRENTLY` par index (un par tableau à clé) : il
attend la fin des transactions qui utilisent la table, sans bloquer ni lectures ni
écritures (`ShareUpdateExclusiveLock`, puis le verrou exclusif sur le seul index), attente
bornée à 5 min. Aucune lecture des lignes.

**Ordre avec le code : APRÈS le tag** du code qui ne pose plus d'index (une révision qui
retire se joue après le code qui cesse de lire, docs/instance-cible.md). L'ancien code,
s'il servait encore, en reposerait un à la prochaine pose de clé — sans dégât (même
valeur), et `oto-mcp maintenance key-indexes` le nommerait. Une instance cible la joue à
sa montée, avant de démarrer le code neuf.

**Retour arrière** : repose un `ds_bkey_<ns>` par tableau à clé, sur l'expression de
lecture (`paths.bkey_index_expr`), CONCURRENTLY — l'état que l'ancien code attend.

Révision : 20261219_0130_retrait_ds_bkey
Précédente : 20261219_0125_cle_metier_colonne
"""
from __future__ import annotations

from alembic import op
from psycopg import sql as _sql

from oto_mcp.db import cle_metier
from oto_mcp.db.index_concurrent import ATTENTE_MAX, ATTENTE_RENDUE
from oto_mcp.db.paths import bkey_index_expr

revision = cle_metier.REVISION_RETRAIT
down_revision = cle_metier.REVISION
branch_labels = None
depends_on = None


class IndexNeufAbsent(RuntimeError):
    """L'index unique de `bkey` n'est pas posé et valide : rien n'est retiré."""


def upgrade() -> None:
    with op.get_context().autocommit_block():
        bind = op.get_bind()
        if bind.exec_driver_sql(cle_metier.INDEX.sql_validite).scalar() is not True:
            raise IndexNeufAbsent(
                f"{cle_metier.INDEX.nom} n'est pas posé et valide : retirer les "
                "`ds_bkey_<ns>` laisserait les tableaux sans unicité de clé. Jouer "
                f"d'abord la révision {cle_metier.REVISION} (et son geste manuel s'il "
                "est demandé).")
        anciens = [r[0] for r in bind.exec_driver_sql(cle_metier.SQL_ANCIENS_INDEX)]
        bind.exec_driver_sql(ATTENTE_MAX)
        try:
            for nom in anciens:
                # Le nom vient du catalogue et du motif `^ds_bkey_[0-9]+(_v2)?$` : sûr.
                bind.exec_driver_sql(f'DROP INDEX CONCURRENTLY IF EXISTS "{nom}"')
        finally:
            bind.exec_driver_sql(ATTENTE_RENDUE)


def downgrade() -> None:
    with op.get_context().autocommit_block():
        bind = op.get_bind()
        tableaux = bind.exec_driver_sql(
            "SELECT id, schema->>'key' FROM user_datastores "
            "WHERE NULLIF(schema->>'key', '') IS NOT NULL ORDER BY id").fetchall()
        bind.exec_driver_sql(ATTENTE_MAX)
        try:
            for ns_id, cle in tableaux:
                expr = bkey_index_expr(cle)
                ordre = _sql.SQL(
                    "CREATE UNIQUE INDEX CONCURRENTLY IF NOT EXISTS {n} ON datastore_rows "
                    "(({e})) WHERE ns_id = {ns} AND {e} IS NOT NULL").format(
                        n=_sql.Identifier(f"ds_bkey_{int(ns_id)}"), e=expr,
                        ns=_sql.Literal(int(ns_id)))
                bind.exec_driver_sql(ordre.as_string(bind.connection.dbapi_connection))
        finally:
            bind.exec_driver_sql(ATTENTE_RENDUE)
