"""Le journal des lectures sensibles d'un connecteur, et sa conservation par org (#2029).

Deux tables NEUVES, nées entières : `lectures_sensibles` et
`lectures_sensibles_conservation` (`db/schema/lectures_sensibles.py::LECTURES_SENSIBLES`)
— posées aussi par le démarrage (`CREATE TABLE IF NOT EXISTS` de l'assemblage), même DDL.
Aucune FK. Le journal est en ajout seul, tenu par la BASE : un déclencheur refuse UPDATE
et DELETE hors de la purge datée (`FONCTION_AJOUT_SEUL` et
`DECLENCHEUR_AJOUT_SEUL_SI_ABSENT`, dans `db/lectures_sensibles.py` ; le démarrage pose
les mêmes par `poser_ajout_seul`). La conservation est la durée posée par la plateforme
pour chaque org (180 jours au moins), lue par la purge de maintenance
(`oto-mcp maintenance lectures-sensibles`).

**Verrous.** Aucun sur une table existante (le déclencheur se pose sur une table neuve).

**Ordre avec le code : indifférent.** Aucun outil n'est marqué dans ce lot : rien n'écrit
la table ; la route de service et la purge la lisent, l'ancien code l'ignore.

Retour arrière : retire les deux tables. Le journal se perd — à ne jouer qu'avant le
premier outil marqué.

Révision : 20261129_1200_lectures_sensibles
Précédente : 20261125_1700_responsables
"""
from __future__ import annotations

from alembic import op

from oto_mcp.db.lectures_sensibles import (DECLENCHEUR_AJOUT_SEUL_SI_ABSENT,
                                           FONCTION_AJOUT_SEUL, NOM_FONCTION_AJOUT_SEUL)
from oto_mcp.db.schema.lectures_sensibles import LECTURES_SENSIBLES

revision = "20261129_1200_lectures_sensibles"
down_revision = "20261125_1700_responsables"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(LECTURES_SENSIBLES)
    op.execute(FONCTION_AJOUT_SEUL)
    op.execute(DECLENCHEUR_AJOUT_SEUL_SI_ABSENT)


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS lectures_sensibles_conservation")
    op.execute("DROP TABLE IF EXISTS lectures_sensibles")
    op.execute(f"DROP FUNCTION IF EXISTS {NOM_FONCTION_AJOUT_SEUL}()")
