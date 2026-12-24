"""Apps : les fichiers joints à une LIGNE de tableau (`app_row_files`).

Une table NEUVE, née entière — le DDL est le fragment
`db/schema/apps.py::FICHIERS_DE_LIGNE`, exécuté tel quel. Les octets vont sur le
stockage média sous `app-files/<app_id>/` (l'app par laquelle le fichier est arrivé).

**Verrous.** `AccessExclusiveLock` sur la table neuve (vide) ; les clés étrangères vers
`user_datastores` et `apps` prennent un `ShareRowExclusiveLock` bref. `lock_timeout` 5 s.

**Ordre avec le code : indifférent.** Le schéma du démarrage (`init_db`, joué sous le rôle
applicatif par `oto-mcp base preparer` avant la montée) pose la même table ; l'ancien code
l'ignore. Ses droits sont dans `db/droits_du_role.py`, rejoués après la révision.

**Ni le tableau ni l'app supprimés ne laissent d'objet orphelin** : `ns_id` et `app_id`
sont `ON DELETE SET NULL` — la ligne de fichier reste, et la purge de maintenance
(`oto-mcp maintenance app-row-files`) retire son objet puis la ligne après le délai de
grâce, comme pour une ligne de tableau supprimée.

Retour arrière : retire la table (les objets restent sur le stockage — les purger
d'abord).

Révision : 20261223_1513_app_row_files
Précédente : 20261222_1200_lect_purge_definer
"""
from __future__ import annotations

from alembic import op

from oto_mcp.db.schema.apps import FICHIERS_DE_LIGNE

revision = "20261223_1513_app_row_files"
down_revision = "20261222_1200_lect_purge_definer"
branch_labels = None
depends_on = None

_ATTENTE_MAX = "SET LOCAL lock_timeout = '5s'"


def upgrade() -> None:
    op.execute(_ATTENTE_MAX)
    op.execute(FICHIERS_DE_LIGNE)


def downgrade() -> None:
    op.execute(_ATTENTE_MAX)
    op.execute("DROP TABLE IF EXISTS app_row_files")
