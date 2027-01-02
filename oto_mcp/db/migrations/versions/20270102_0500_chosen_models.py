"""The models an org admin chose explicitly: `orgs.chosen_models` (`db/modeles_eteints.py`).

A NEW column, `TEXT[] NOT NULL DEFAULT '{}'` — the DDL is
`db/modeles_eteints.py::DDL_CHOISIS`, run as is. Empty = nothing chosen yet.

⚠️ **Run it BEFORE the code is served.** The new code reads the column wherever a model
is judged; served without it, those reads fail with `UndefinedColumn`. Where the boot
still plays the schema it adds the same column. The old code ignores it.

**Locks.** Brief `AccessExclusiveLock` on `orgs` (constant default: catalog only, no
rewrite). `lock_timeout` 5 s: a clean failure, replayed.

Rollback: drops the column, AFTER going back to the old code.

Révision : 20270102_0500_chosen_models
Précédente : 20270102_0400_claude_plans_only
"""
from __future__ import annotations

from alembic import op

from oto_mcp.db.modeles_eteints import COLONNE_CHOISIS, DDL_CHOISIS

revision = "20270102_0500_chosen_models"
down_revision = "20270102_0400_claude_plans_only"
branch_labels = None
depends_on = None

_ATTENTE_MAX = "SET LOCAL lock_timeout = '5s'"


def upgrade() -> None:
    op.execute(_ATTENTE_MAX)
    op.execute(DDL_CHOISIS)


def downgrade() -> None:
    op.execute(_ATTENTE_MAX)
    op.execute(f"ALTER TABLE orgs DROP COLUMN IF EXISTS {COLONNE_CHOISIS}")
