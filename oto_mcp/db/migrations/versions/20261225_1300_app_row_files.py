"""Apps : les fichiers joints à une LIGNE de tableau (`app_row_files`).

Une table NEUVE, née entière, et la trace des retraits (`app_row_file_deletions`) — le DDL est le fragment
`db/schema/apps.py::FICHIERS_DE_LIGNE`, exécuté tel quel. Les octets vont sur le
stockage média sous `app-files/<app_id>/` (l'app par laquelle le fichier est arrivé).

**Verrous.** `AccessExclusiveLock` sur la table neuve (vide) ; les clés étrangères vers
`user_datastores`, `apps` et `users` prennent un `ShareRowExclusiveLock` bref. `lock_timeout` 5 s.

**Ordre avec le code : indifférent, sauf pour l'export et l'effacement d'un périmètre.** Le
schéma du démarrage (`init_db`, joué sous le rôle applicatif par `oto-mcp base preparer`
avant la montée) pose la même table, et l'ancien code ne la lit pas. Mais elle manque à son
classement (`export_perimetre/classement.py`) : tant qu'il tourne sur cette base, exporter ou
effacer une org est refusé avant toute écriture (`ClassementIncomplet`). Ses droits sont dans `db/droits_du_role.py`, rejoués après la révision.

**Ni le tableau ni l'app supprimés ne laissent d'objet orphelin** : `ns_id` et `app_id`
sont `ON DELETE SET NULL` — la ligne de fichier reste, et la purge de maintenance
(`oto-mcp maintenance app-row-files`) retire son objet puis la ligne après le délai de
grâce, comme pour une ligne de tableau supprimée.

**Un compte effacé ne laisse pas son identifiant** : `uploaded_by` et `deleted_by`
désignent `users` en `ON DELETE SET NULL`.

Retour arrière : refusé tant que la table porte une ligne — elle garde la seule trace de
la clé de chaque objet, que le stockage garderait sans que rien ne le désigne. Vide, elle
part.

Révision : 20261225_1300_app_row_files
Précédente : 20261225_1200_objets_a_retirer
"""
from __future__ import annotations

from alembic import op

from oto_mcp.db.schema.apps import FICHIERS_DE_LIGNE

revision = "20261225_1300_app_row_files"
down_revision = "20261225_1200_objets_a_retirer"
branch_labels = None
depends_on = None

_ATTENTE_MAX = "SET LOCAL lock_timeout = '5s'"


def upgrade() -> None:
    op.execute(_ATTENTE_MAX)
    op.execute(FICHIERS_DE_LIGNE)


def downgrade() -> None:
    op.execute(_ATTENTE_MAX)
    n = op.get_bind().exec_driver_sql("SELECT count(*) FROM app_row_files").scalar()
    if n:
        raise RuntimeError(f"app_row_files porte {n} fichier(s) : retirer d'abord leurs objets "
                           "du stockage, cette table est la seule à en garder les clés")
    op.execute("DROP TABLE app_row_files")
    op.execute("DROP TABLE IF EXISTS app_row_file_deletions")
