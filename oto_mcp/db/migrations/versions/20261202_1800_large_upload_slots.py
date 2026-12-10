"""Les dépôts de gros fichiers ouverts, une ligne par dépôt (docs/projects.md §Gros fichiers).

Une table NEUVE, `large_upload_slots` — le DDL est
`db/schema/projects.py::GROS_DEPOTS_OUVERTS`, exécuté tel quel. Une ligne est posée sous
le verrou de l'org avant d'ouvrir un dépôt au stockage, et retirée à sa clôture, à son
abandon ou passée sa vie : le plafond de dépôts ouverts d'une org s'y compte.

**Verrous.** Aucun sur une table existante (la clé étrangère vers `projects` prend un
verrou bref, sans réécriture).

**Ordre avec le code : indifférent.** Le démarrage pose la table avant de servir (même
DDL) ; l'ancien code l'ignore.

Retour arrière : retire la table. Les dépôts en cours ne sont plus comptés : chacun
reste clôturable par son lien, et la boucle abandonne ceux que plus aucun lien ne clôt.

Révision : 20261202_1800_large_upload_slots
Précédente : 20261202_1148_cause_blocages
"""
from __future__ import annotations

from alembic import op

from oto_mcp.db.schema.projects import GROS_DEPOTS_OUVERTS

revision = "20261202_1800_large_upload_slots"
down_revision = "20261202_1148_cause_blocages"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(GROS_DEPOTS_OUVERTS)


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS large_upload_slots")
