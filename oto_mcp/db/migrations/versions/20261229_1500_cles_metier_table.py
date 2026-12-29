"""La clé métier sort de `datastore_rows` : `datastore_business_keys`, sur une base servie.

`20261219_0125_cle_metier_colonne` posait la clé métier dans la colonne `bkey` de
`datastore_rows`. Indexée, elle faisait repayer à chaque ligne recalculée tous les index de
la table : changer la clé d'un tableau de 1 500 lignes prenait 30 s. Cette révision pose, sur
une base passée par là, ce que `20261219_0125` pose désormais d'emblée
(`db/cle_metier.py`, `installer`) : mêmes verrous, même refus sur doublons, même reprise.
Sur une base montée par la forme actuelle de `20261219_0125` (elle n'a jamais eu
`uq_datastore_rows_bkey`), il n'y a rien à faire.

**La colonne `bkey`, son index et ses deux déclencheurs restent** : la version d'avant y
cherche une ligne par sa clé, et doit pouvoir resservir. Ils restent justes quel que soit le
code qui écrit. Tant qu'ils sont là, changer une clé coûte donc encore ce qu'il coûtait ;
leur retrait est la révision du tag suivant.

**Ordre avec le code : AVANT le tag**, comme `20261219_0125`.

**Retour arrière** : retire la table, ses déclencheurs et ses fonctions, seulement là où
cette révision les a posés. La version d'avant n'en a pas besoin : elle marche sur la base
montée.

Révision : 20261229_1500_cles_metier_table
Précédente : 20261225_1300_app_row_files
"""
from __future__ import annotations

import logging

from alembic import op

from oto_mcp.db import cle_metier

logger = logging.getLogger(__name__)

revision = cle_metier.REVISION_TABLE
down_revision = "20261225_1300_app_row_files"
branch_labels = None
depends_on = None


def _passee_par_la_colonne() -> bool:
    return op.get_bind().exec_driver_sql(
        cle_metier.SQL_ANCIEN_INDEX_VALIDE).scalar() is not None


def upgrade() -> None:
    if not _passee_par_la_colonne():
        return
    with op.get_context().autocommit_block():
        fait = cle_metier.installer(op.get_bind().connection.dbapi_connection)
    logger.info("clé métier : %d entrée(s) posée(s) pour %d tableau(x) à clé, plus long "
                "lot %s s", fait["lignes"], fait["tableaux"], fait["plus_long_lot_s"])


def downgrade() -> None:
    if not _passee_par_la_colonne():
        return
    op.execute("SET LOCAL lock_timeout = '5s'")
    for ordre in cle_metier.DDL_RETRAIT:
        op.execute(ordre)
