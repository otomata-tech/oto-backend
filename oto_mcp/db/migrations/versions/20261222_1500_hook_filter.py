"""Le FILTRE des livraisons d'un webhook (`oto_mcp/hook_filtre.py`,
docs/runner-et-automatisations.md §Filtrer à la réception).

Une colonne NEUVE, nullable, sans défaut — le DDL est
`db/runner_triggers.py::DDL_COLONNE_HOOK_FILTER`, exécuté tel quel :
`runner_triggers.hook_filter JSONB` (une liste de clauses, ou `{"any_of": [...]}`).
NULL = aucun filtre, l'état de tout agent d'avant. Jamais un secret.

**Verrous.** `AccessExclusiveLock` bref sur `runner_triggers` (colonne nullable sans
défaut : catalogue seul, aucune réécriture). `lock_timeout` 5 s : un échec net, qu'on
rejoue.

**Ordre avec le code : indifférent.** Le démarrage pose la colonne avant de servir
(`ADD COLUMN IF NOT EXISTS`, même DDL, sous garde de catalogue) ; l'ancien code l'ignore
(il enfile tout, comme avant).

Retour arrière : retire la colonne. Les filtres posés se perdent : ces agents
reçoivent alors tout, comme avant (des runs en plus, aucun événement perdu).

Révision : 20261222_1500_hook_filter
Précédente : 20261222_1200_lect_purge_definer
"""
from __future__ import annotations

from alembic import op

from oto_mcp.db import runner_triggers

revision = "20261222_1500_hook_filter"
down_revision = "20261222_1200_lect_purge_definer"
branch_labels = None
depends_on = None

_ATTENTE_MAX = "SET LOCAL lock_timeout = '5s'"


def upgrade() -> None:
    op.execute(_ATTENTE_MAX)
    op.execute(runner_triggers.DDL_COLONNE_HOOK_FILTER)


def downgrade() -> None:
    op.execute(_ATTENTE_MAX)
    op.execute(f"ALTER TABLE runner_triggers DROP COLUMN IF EXISTS "
               f"{runner_triggers.COLONNE_HOOK_FILTER}")
