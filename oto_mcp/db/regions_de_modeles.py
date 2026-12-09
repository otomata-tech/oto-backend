"""Where OpenRouter may route an org's open models — column `orgs.openrouter_regions`,
a SET of `global`, `eu`, `us` (01/12/2026; a single route the day before, never served).

`global` = the classic OpenRouter account, `openrouter.ai`, hosts pinned by the catalogue;
`eu` / `us` = OpenRouter's IN-REGION routing (`eu.openrouter.ai` / `us.openrouter.ai`,
Business plan): the prompt and the completion are processed only by providers in that
region, and a model OpenRouter has not onboarded there fails rather than leave it.
Default `{global}`, every org before the setting. Set by an org admin
(`oto_org_settings domain=model_regions`).

**Each model, its first region** (oto-backend#2055, 01/12/2026): an open model runs in the FIRST
allowed region that serves it, in the fixed order eu, us, global
(`runner_models.region_du_modele`). `{eu, us}` → DeepSeek Flash in the EU, V4 Pro and
MiniMax in the US. A model no allowed region serves — or any open model when the set is
EMPTY — is not offered, cannot be set, and a queued job on it is stopped at the claim.
Applied at the claim (`runner_jobs._route_openrouter`): the job carries ONE
`openrouter_region` (`eu`|`us`), its pinned hosts are dropped, and it runs on the
`openrouter_business` key unless the org deposited its own `openrouter` key — decided
per job, from that job's model.

**It replaces the China switch** (`orgs.allow_cn_models`, 12/11 → 30/11/2026): an org
that wants no host in China allows `eu` and/or `us` only. The revision
`20261209_1027_openrouter_region` moved every org that had turned China off to `{us}`;
the old column is no longer read nor written, and is dropped by a later revision once no
served code reads it (prod and preprod share the base). `COLONNE` / `DDL_COLONNE`
stay for that revision, the one that created it, and the boot.

The column is born in `CREATE TABLE orgs` (`db/schema/orgs.py`); an existing base gets
it from the revision or from the boot, same DDL (`DDL_ROUTE`), in either order.

Not flattened into `db.*` — callers write `db.regions_de_modeles.<fn>`.
"""
from __future__ import annotations

from typing import Optional

from ._conn import _connect

#: The retired China switch — no longer read nor written (see above).
COLONNE = "allow_cn_models"
DDL_COLONNE = (f"ALTER TABLE orgs ADD COLUMN IF NOT EXISTS {COLONNE} "
                  "BOOLEAN NOT NULL DEFAULT TRUE")

COLONNE_ROUTE = "openrouter_regions"
#: The routes, in the order of PREFERENCE (`runner_models.ROUTES`) — the order every
#: read returns them in.
ROUTES = ("eu", "us", "global")
DDL_ROUTE = (f"ALTER TABLE orgs ADD COLUMN IF NOT EXISTS {COLONNE_ROUTE} "
             "TEXT[] NOT NULL DEFAULT '{global}' "
             f"CHECK ({COLONNE_ROUTE} <@ ARRAY['global', 'eu', 'us']::TEXT[])")


def _ordonnees(regions) -> list[str]:
    """`regions` deduplicated, in the order of preference."""
    vues = set(regions or ())
    return [r for r in ROUTES if r in vues]


def regions_openrouter(org_id: Optional[int]) -> Optional[list[str]]:
    """The regions the org allows for its open models, in the order of preference
    (`eu`, `us`, `global`) — possibly EMPTY. `["global"]` for no org; None for an org
    that does not exist."""
    if not org_id:
        return ["global"]
    with _connect() as conn:
        row = conn.execute(f"SELECT {COLONNE_ROUTE} AS v FROM orgs WHERE id = %s",
                           (int(org_id),)).fetchone()
    return None if row is None else _ordonnees(row["v"])


def poser_regions_openrouter(org_id: int, regions) -> bool:
    """Sets them (deduplicated; empty allowed). Raises `ValueError` on a region outside
    `ROUTES`; False if the org does not exist."""
    inconnues = sorted(set(regions or ()) - set(ROUTES))
    if inconnues:
        raise ValueError(f"unknown OpenRouter region(s) {inconnues} (among {ROUTES})")
    with _connect() as conn:
        row = conn.execute(f"UPDATE orgs SET {COLONNE_ROUTE} = %s::TEXT[] WHERE id = %s "
                           "RETURNING id", (_ordonnees(regions), int(org_id))).fetchone()
    return row is not None
