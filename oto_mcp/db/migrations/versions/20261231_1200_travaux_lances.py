"""Qui a lancé un travail différé sous une clé que plusieurs orgs partagent.

Une table NEUVE, née vide, et ses deux index — le DDL est le fragment
`db/schema/usage.py::TRAVAUX_LANCES`, exécuté tel quel. Une table, et non une colonne :
hors d'Apify et de Higgsfield, un travail lancé sous une clé partagée ne laissait aucune
trace qui nomme son org.

**Verrous.** Aucun sur une table existante (aucune clé étrangère).

**Ordre avec le code : indifférent, sauf pour l'export et l'effacement d'un périmètre.** Le
démarrage pose la même table et l'ancien code ne la lit pas. Mais elle manque à son
classement (`export_perimetre/classement.py`) : tant qu'il tourne sur cette base (avant la
montée du code, ou après son retour), exporter ou effacer une org est refusé avant toute
écriture (`ClassementIncomplet`), et l'effacement reprend avec le nouveau code.

Retour arrière : retire la table. L'ancien code relit un travail par son seul identifiant.

Révision : 20261231_1200_travaux_lances
Précédente : 20261230_0900_don_a_allumer
"""
from __future__ import annotations

from alembic import op

from oto_mcp.db.schema.usage import TRAVAUX_LANCES

revision = "20261231_1200_travaux_lances"
down_revision = "20261230_0900_don_a_allumer"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(TRAVAUX_LANCES)


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS travaux_lances")
