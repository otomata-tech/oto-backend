"""L'effort de raisonnement qu'un agent ou un passage DÉCLARE (docs/runner-et-automatisations.md
§L'agent peut DÉCLARER son effort).

Deux colonnes NEUVES, nullables, sans défaut — les DDL sont
`db/runner_triggers.py::DDL_COLONNE_EFFORT` et `db/runner_fleets.py::DDL_COLONNE_EFFORT`,
exécutés tels quels : `runner_triggers.effort TEXT` et `runner_fleets.effort TEXT`. NULL =
l'effort du catalogue (`runner_models`), l'état de tout agent et de tout passage d'avant.

**Verrous.** `AccessExclusiveLock` bref sur `runner_triggers` puis `runner_fleets` (colonne
nullable sans défaut : catalogue seul, aucune réécriture). `lock_timeout` 5 s : un échec
net, qu'on rejoue.

**Ordre avec le code : indifférent.** Le démarrage pose les colonnes avant de servir
(`ADD COLUMN IF NOT EXISTS`, même DDL, sous garde de catalogue) ; l'ancien code les ignore.

Retour arrière : retire les deux colonnes. Les efforts déclarés se perdent : chaque agent
revient à celui du catalogue.

Révision : 20261209_0735_effort_agents
Précédente : 20261207_1505_app_act_as
"""
from __future__ import annotations

from alembic import op

from oto_mcp.db import runner_fleets, runner_triggers

revision = "20261209_0735_effort_agents"
down_revision = "20261207_1505_app_act_as"
branch_labels = None
depends_on = None

_ATTENTE_MAX = "SET LOCAL lock_timeout = '5s'"


def upgrade() -> None:
    op.execute(_ATTENTE_MAX)
    op.execute(runner_triggers.DDL_COLONNE_EFFORT)
    op.execute(runner_fleets.DDL_COLONNE_EFFORT)


def downgrade() -> None:
    op.execute(_ATTENTE_MAX)
    op.execute(f"ALTER TABLE runner_fleets DROP COLUMN IF EXISTS {runner_fleets.COLONNE_EFFORT}")
    op.execute(f"ALTER TABLE runner_triggers DROP COLUMN IF EXISTS "
               f"{runner_triggers.COLONNE_EFFORT}")
