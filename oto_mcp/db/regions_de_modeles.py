"""Where OpenRouter routes an org's open models — column `orgs.openrouter_region`.

`global` (default, every org before the setting) = the classic OpenRouter account,
`openrouter.ai`, hosts pinned by the catalogue; `eu` / `us` = OpenRouter's IN-REGION
routing (`eu.openrouter.ai` / `us.openrouter.ai`, Business plan): the prompt and the
completion are processed only by providers in that region, and a model OpenRouter has not
onboarded there fails rather than leave it. Set by an org admin
(`oto_org_settings domain=model_regions`). Applied at the claim
(`runner_jobs._route_openrouter`): the job carries `openrouter_region`, its pinned hosts
are dropped, and it runs on the `openrouter_business` key unless the org deposited its own
`openrouter` key.

**It replaces the China switch** (`orgs.allow_cn_models`, 12/11 → 30/11/2026): an org
that wants no host in China routes to `eu` or `us`. The revision
`20261130_1200_openrouter_region` moved every org that had turned China off to `us`; the
old column is no longer read nor written, and is dropped by a later revision once no
served code reads it (prod and preprod share the base). `COLONNE_CN` / `DDL_COLONNE_CN`
stay for that revision, the one that created it, and the boot.

The column is born in `CREATE TABLE orgs` (`db/schema/orgs.py`); an existing base gets
it from the revision or from the boot, same DDL (`DDL_ROUTE`), in either order.

Not flattened into `db.*` — callers write `db.regions_de_modeles.<fn>`.
"""
from __future__ import annotations

from typing import Optional

from ._conn import _connect

#: The retired China switch — no longer read nor written (see above).
COLONNE_CN = "allow_cn_models"
DDL_COLONNE_CN = (f"ALTER TABLE orgs ADD COLUMN IF NOT EXISTS {COLONNE_CN} "
                  "BOOLEAN NOT NULL DEFAULT TRUE")

COLONNE_ROUTE = "openrouter_region"
#: The routes, in the order a screen offers them. `global` first: the default.
ROUTES = ("global", "eu", "us")
DDL_ROUTE = (f"ALTER TABLE orgs ADD COLUMN IF NOT EXISTS {COLONNE_ROUTE} "
             "TEXT NOT NULL DEFAULT 'global' "
             f"CHECK ({COLONNE_ROUTE} IN ('global', 'eu', 'us'))")


def route_openrouter(org_id: Optional[int]) -> Optional[str]:
    """Where OpenRouter routes the org's open models: `global`, `eu` or `us`. `global`
    for no org; None for an org that does not exist."""
    if not org_id:
        return "global"
    with _connect() as conn:
        row = conn.execute(f"SELECT {COLONNE_ROUTE} AS v FROM orgs WHERE id = %s",
                           (int(org_id),)).fetchone()
    return None if row is None else (row["v"] or "global")


def poser_route_openrouter(org_id: int, route: str) -> bool:
    """Sets it. Raises `ValueError` on a route outside `ROUTES`; False if the org does
    not exist."""
    if route not in ROUTES:
        raise ValueError(f"unknown OpenRouter region {route!r} (one of {ROUTES})")
    with _connect() as conn:
        row = conn.execute(f"UPDATE orgs SET {COLONNE_ROUTE} = %s WHERE id = %s "
                           "RETURNING id", (route, int(org_id))).fetchone()
    return row is not None
