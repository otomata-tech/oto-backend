"""runner_jobs.claimed_at : l'instant de la dernière réservation d'un travail.

Une colonne NEUVE, nullable, sans défaut — le DDL est le fragment
`db/schema/runs.py::CLAIMED_AT`, exécuté tel quel (`ADD COLUMN IF NOT EXISTS`) : le
démarrage pose la même, une base où elle manque la reçoit sans qu'on la réécrive.

**Elle ne remplit rien.** Les travaux réservés avant elle restent à NULL : leur
réservation n'a été notée nulle part.

**Verrous.** `AccessExclusiveLock` bref sur `runner_jobs` (catalogue seul, aucune
réécriture : colonne nullable sans défaut). `lock_timeout` 5 s : la file est chaude, un
échec net qu'on rejoue vaut mieux qu'une attente qui bloquerait les réservations.

**Ordre avec le code : indifférent.** Le démarrage pose la colonne avant de servir ;
l'ancien code l'ignore.

Retour arrière : retire la colonne (la mesure qu'elle portait est perdue).

Révision : 20261222_1800_jobs_claimed_at
Précédente : 20261222_1200_lect_purge_definer
"""
from __future__ import annotations

from alembic import op

from oto_mcp.db.schema.runs import CLAIMED_AT

revision = "20261222_1800_jobs_claimed_at"
down_revision = "20261222_1200_lect_purge_definer"
branch_labels = None
depends_on = None

_ATTENTE_MAX = "SET LOCAL lock_timeout = '5s'"


def upgrade() -> None:
    op.execute(_ATTENTE_MAX)
    op.execute(CLAIMED_AT)


def downgrade() -> None:
    op.execute(_ATTENTE_MAX)
    op.execute("ALTER TABLE runner_jobs DROP COLUMN IF EXISTS claimed_at")
