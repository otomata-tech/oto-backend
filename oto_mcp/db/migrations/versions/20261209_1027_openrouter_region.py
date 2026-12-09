"""Where OpenRouter may route an org's open models — the org setting
`orgs.openrouter_regions` (`db/regions_de_modeles.py`).

A NEW column, `TEXT[] NOT NULL DEFAULT '{global}'` with a CHECK that every element is
`global`, `eu` or `us` — the DDL is `db/regions_de_modeles.py::DDL_ROUTE`, run as is.
`{global}` = every org before the setting: the classic OpenRouter account, hosts pinned
by the catalogue. Each open model runs in the first allowed region that serves it (eu,
us, global). Only an org admin changes it (`oto_org_settings domain=model_regions`).

Rewritten in place on 01/12/2026 (a single `openrouter_region TEXT` the day before):
never merged nor run on a shared base.

**Locks.** Brief `AccessExclusiveLock` on `orgs` (constant non-volatile default: catalog
only, no rewrite, PostgreSQL ≥ 11; the CHECK is validated on a table whose rows all
carry the default). `lock_timeout` 5 s: `orgs` is read on every request; a clean
failure, replayed.

**Order with the code: indifferent.** The boot adds the column before serving (same DDL,
under a catalog guard); old code ignores it.

**It replaces the China switch** (`orgs.allow_cn_models`): every org that had turned
China off (`allow_cn_models = FALSE`) is moved to `{us}` — the only region in which none
of its open models runs in China AND all of them are served — so the setting it chose
keeps holding. The old column is no longer read; a later revision drops it, once no
served code reads it.

Rollback: drops the column (every org back on the global route; `allow_cn_models` is
untouched, so the old code finds its setting again).

Révision : 20261209_1027_openrouter_region
Précédente : 20261207_1505_app_act_as
"""
from __future__ import annotations

from alembic import op

from oto_mcp.db.regions_de_modeles import COLONNE, COLONNE_ROUTE, DDL_ROUTE

revision = "20261209_1027_openrouter_region"
down_revision = "20261207_1505_app_act_as"
branch_labels = None
depends_on = None

_ATTENTE_MAX = "SET LOCAL lock_timeout = '5s'"


def upgrade() -> None:
    op.execute(_ATTENTE_MAX)
    op.execute(DDL_ROUTE)
    op.execute(f"UPDATE orgs SET {COLONNE_ROUTE} = ARRAY['us']::TEXT[] "
               f"WHERE {COLONNE} IS FALSE AND {COLONNE_ROUTE} = ARRAY['global']::TEXT[]")


def downgrade() -> None:
    op.execute(_ATTENTE_MAX)
    op.execute(f"ALTER TABLE orgs DROP COLUMN IF EXISTS {COLONNE_ROUTE}")
