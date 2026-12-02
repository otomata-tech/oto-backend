"""Where OpenRouter routes an org's open models — the org setting
`orgs.openrouter_region` (`db/regions_de_modeles.py`).

A NEW column, `TEXT NOT NULL DEFAULT 'global'` with a CHECK on `global|eu|us` — the DDL
is `db/regions_de_modeles.py::DDL_ROUTE`, run as is. `global` = every org before the
setting: the classic OpenRouter account, hosts pinned by the catalogue. Only an org admin
changes it (`oto_org_settings domain=model_regions`).

**Locks.** Brief `AccessExclusiveLock` on `orgs` (constant non-volatile default: catalog
only, no rewrite, PostgreSQL ≥ 11; the CHECK is validated on a table whose rows all
carry the default). `lock_timeout` 5 s: `orgs` is read on every request; a clean
failure, replayed.

**Order with the code: indifferent.** The boot adds the column before serving (same DDL,
under a catalog guard); old code ignores it.

**It replaces the China switch** (`orgs.allow_cn_models`): every org that had turned
China off (`allow_cn_models = FALSE`) is moved to `us` — the route on which none of its
open models runs in China — so the setting it chose keeps holding. The old column is no
longer read; a later revision drops it, once no served code reads it.

Rollback: drops the column (every org back on the global route; `allow_cn_models` is
untouched, so the old code finds its setting again).

Révision : 20261130_1200_openrouter_region
Précédente : 20261129_1200_lectures_sensibles
"""
from __future__ import annotations

from alembic import op

from oto_mcp.db.regions_de_modeles import COLONNE_CN, COLONNE_ROUTE, DDL_ROUTE

revision = "20261130_1200_openrouter_region"
down_revision = "20261129_1200_lectures_sensibles"
branch_labels = None
depends_on = None

_ATTENTE_MAX = "SET LOCAL lock_timeout = '5s'"


def upgrade() -> None:
    op.execute(_ATTENTE_MAX)
    op.execute(DDL_ROUTE)
    op.execute(f"UPDATE orgs SET {COLONNE_ROUTE} = 'us' "
               f"WHERE {COLONNE_CN} IS FALSE AND {COLONNE_ROUTE} = 'global'")


def downgrade() -> None:
    op.execute(_ATTENTE_MAX)
    op.execute(f"ALTER TABLE orgs DROP COLUMN IF EXISTS {COLONNE_ROUTE}")
