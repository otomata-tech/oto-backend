"""Le refus de recevoir par courriel les alertes de ses agents.

Une table NEUVE, née entière : `agent_alert_email_optouts`
(`db/schema/users.py::AGENT_ALERT_EMAIL_OPTOUTS`) — posée aussi par le démarrage
(`CREATE TABLE IF NOT EXISTS` de l'assemblage), même DDL.

**Verrous.** Aucun sur une table existante (la FK vers `users` prend un verrou
partagé bref sur `users`, le temps de la création).

**Ordre avec le code : indifférent.** L'ancien code ignore la table ; le nouveau la lit
vide tant que personne n'a refusé — tout le monde reçoit, comme avant.

Retour arrière : retire la table. Les refus se perdent — les personnes qui avaient
refusé recevraient de nouveau les alertes.

Révision : 20261202_1000_refus_alertes
Précédente : 20261129_1200_lectures_sensibles
"""
from __future__ import annotations

from alembic import op

from oto_mcp.db.schema.users import AGENT_ALERT_EMAIL_OPTOUTS

revision = "20261202_1000_refus_alertes"
down_revision = "20261129_1200_lectures_sensibles"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(AGENT_ALERT_EMAIL_OPTOUTS)


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS agent_alert_email_optouts")
