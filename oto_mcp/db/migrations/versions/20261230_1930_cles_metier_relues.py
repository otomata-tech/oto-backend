"""La table des clés métier relue, et remplie là où elle ne l'est pas.

Deux révisions sont nées en parallèle après `20261225_1300_app_row_files`, et chacune a pu
être jouée seule : `20261229_1500_cles_metier_table` et `20261230_0900_don_a_allumer`. La file
les range dans l'ordre des heures. Une base estampillée à la première joue la seconde. Une base
estampillée à la SECONDE passe pour avoir joué la première : Alembic ne la jouera jamais.
Cette révision la rattrape (`db/cle_metier.py`, `completer`) :

- table absente, sans ses déclencheurs, vide ou incomplète : la pose de `20261229_1500`
  (mêmes verrous, même refus sur doublons, même reprise) ;
- table juste : une lecture, aucune écriture.

**Refuse** (`TableIncomplete`) si un écart reste après le remplissage : la base n'est pas
estampillée, et le geste est nommé.

**Ordre avec le code : AVANT le tag.** Le code cherche une ligne par sa clé dans la table. Un
schéma préparé par ce code devant une table vide et des lignes à clé refuse aussi
(`cle_metier.poser`).

**Retour arrière** : rien ; la table se retire à `20261229_1500`.

Révision : 20261230_1930_cles_metier_relues
Précédente : 20261230_0900_don_a_allumer
"""
from __future__ import annotations

import logging

from alembic import op

from oto_mcp.db import cle_metier

logger = logging.getLogger(__name__)

revision = cle_metier.REVISION_RELUE
down_revision = "20261230_0900_don_a_allumer"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.get_context().autocommit_block():
        fait = cle_metier.completer(op.get_bind().connection.dbapi_connection)
    if fait is None:
        logger.info("clé métier : table relue, rien à poser")
    else:
        logger.info("clé métier : %d entrée(s) posée(s) pour %d tableau(x) à clé",
                    fait["lignes"], fait["tableaux"])


def downgrade() -> None:
    pass
