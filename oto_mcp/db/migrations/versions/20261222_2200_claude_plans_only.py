"""Claude on members' accounts only: the org setting `orgs.claude_plans_only`
(`db/modeles_eteints.py`).

A NEW column, `BOOLEAN NOT NULL DEFAULT FALSE` — the DDL is
`db/modeles_eteints.py::DDL_COMPTES_SEULS`, run as is. FALSE = every org before the
setting: nothing changes until an org admin turns it on.

⚠️ **Run it BEFORE the code is served.** The new code reads the column at every agent
occurrence, every claim and every catalogue; served without it, those reads fail with
`UndefinedColumn` for every org. Where the boot still plays the schema it adds the same
column; under an application role it doesn't. The old code ignores it.

**Locks.** Brief `AccessExclusiveLock` on `orgs` (constant non-volatile default: catalog
only, no rewrite, PostgreSQL ≥ 11). `lock_timeout` 5 s: `orgs` is read on every request;
a clean failure, replayed.

Rollback: drops the column, AFTER going back to the old code (paid Claude is open again
wherever it was closed by this setting).

Révision : 20261222_2200_claude_plans_only
Précédente : 20261222_1200_lect_purge_definer
"""
from __future__ import annotations

from alembic import op

from oto_mcp.db.modeles_eteints import COLONNE_COMPTES_SEULS, DDL_COMPTES_SEULS

revision = "20261222_2200_claude_plans_only"
down_revision = "20261222_1200_lect_purge_definer"
branch_labels = None
depends_on = None

_ATTENTE_MAX = "SET LOCAL lock_timeout = '5s'"


def upgrade() -> None:
    op.execute(_ATTENTE_MAX)
    op.execute(DDL_COMPTES_SEULS)


def downgrade() -> None:
    op.execute(_ATTENTE_MAX)
    op.execute(f"ALTER TABLE orgs DROP COLUMN IF EXISTS {COLONNE_COMPTES_SEULS}")
