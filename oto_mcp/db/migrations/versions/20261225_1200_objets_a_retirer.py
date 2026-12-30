"""La file des objets du stockage à retirer (docs/projects.md, « Supprimer un fichier »).

Deux tables NEUVES, `objets_a_retirer` (et son index) et `objets_a_retirer_debut`, une ligne
qui dit depuis quand la file existe — le DDL est
`db/schema/stockage.py::OBJETS_A_RETIRER`, exécuté tel quel.

**Verrous.** Aucun sur une table existante (aucune clé étrangère).

**Ordre avec le code : indifférent, sauf pour l'export et l'effacement d'un périmètre.** Le
démarrage pose les mêmes tables et l'ancien code ne les lit pas. Mais elles manquent à son
classement (`export_perimetre/classement.py`) : tant qu'il tourne sur cette base (avant la
montée du code, ou après son retour), exporter ou effacer une org est refusé avant toute
écriture (`ClassementIncomplet`), et l'effacement reprend avec le nouveau code.

Retour arrière : retire les tables, et avec elle la clé des objets que le stockage a refusé
d'effacer. La vider d'abord (`oto-mcp maintenance app-files`).

Révision : 20261225_1200_objets_a_retirer
Précédente : 20261222_1200_lect_purge_definer
"""
from __future__ import annotations

from alembic import op

from oto_mcp.db.schema.stockage import OBJETS_A_RETIRER

revision = "20261225_1200_objets_a_retirer"
down_revision = "20261222_1200_lect_purge_definer"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(OBJETS_A_RETIRER)


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS objets_a_retirer")
    op.execute("DROP TABLE IF EXISTS objets_a_retirer_debut")
