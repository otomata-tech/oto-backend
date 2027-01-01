"""La clé métier d'une ligne dans sa table (`datastore_business_keys`), sous UN index unique.

La clé métier déclarée d'un tableau (`schema.key`) était tenue par un index unique
partiel PAR TABLEAU (`ds_bkey_<ns>`), que le service créait et supprimait en cours de
requête. Cette révision pose le modèle qui ne demande plus aucun DDL au service
(`db/cle_metier.py`, `installer`) : la table et son index, la fonction de la règle
`datastore_cle_metier_v1`, trois déclencheurs, puis le remplissage.

**Réécrite le 29/12/2026.** Sa première forme posait la clé dans une colonne de
`datastore_rows` ; les bases qui l'ont jouée reçoivent la table par
`20261229_1500_cles_metier_table`. L'identifiant garde le mot « colonne » : le changer
rendrait leur estampille inconnue. Une base où la première forme s'est interrompue rejoue
celle-ci sans rien défaire.

**Refuse sur des doublons** (`DoublonsDeCle`, avec la commande de fusion), AVANT de poser un
déclencheur : rien n'est fusionné en douce, et aucune écriture n'est encore concernée.

**Verrous.**
- table, index, droits, fonctions : aucun sur une table servie ;
- chaque déclencheur : `SHARE ROW EXCLUSIVE` bref sur `datastore_rows` ou
  `user_datastores`, dans sa transaction, attente bornée à 2 s, 30 essais ;
- remplissage : aucune ligne de `datastore_rows` n'est écrite ni verrouillée ; un lot de
  500 lignes verrouille la ligne de SON tableau dans `user_datastores`, et seules les
  écritures de ce tableau attendent, le temps du lot.

**Coût.** Deux lectures des lignes des tableaux à clé (doublons, remplissage) et une petite
table écrite. Interrompue, elle se rejoue et ne pose que ce qui manque.

**Ordre avec le code : AVANT le tag.** Le code de ce lot cherche une ligne par sa clé dans
la table : servi avant le remplissage, il ne retrouverait pas les lignes nées avant.
L'ancien code, lui, l'ignore, et ses écritures la tiennent par les déclencheurs.

**Retour arrière** : retire la table, ses déclencheurs, ses fonctions, et ce qui resterait
de la première forme. Les `ds_bkey_<ns>` sont encore là tant que la révision suivante n'a
pas tourné.

Révision : 20261219_0125_cle_metier_colonne
Précédente : 20261217_1500_apps_arbres
"""
from __future__ import annotations

import logging

from alembic import op

from oto_mcp.db import cle_metier

logger = logging.getLogger(__name__)

revision = cle_metier.REVISION
down_revision = "20261217_1500_apps_arbres"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.get_context().autocommit_block():
        fait = cle_metier.installer(op.get_bind().connection.dbapi_connection)
    logger.info("clé métier : %d entrée(s) posée(s) pour %d tableau(x) à clé, plus long "
                "lot %s s", fait["lignes"], fait["tableaux"], fait["plus_long_lot_s"])


def downgrade() -> None:
    op.execute("SET LOCAL lock_timeout = '5s'")
    for ordre in (*cle_metier.DDL_RETRAIT, *cle_metier.DDL_RETRAIT_ANCIENNE_FORME,
                  cle_metier.DDL_RETRAIT_FONCTION):
        op.execute(ordre)
