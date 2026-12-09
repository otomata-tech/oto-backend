"""Registry declaration of the `openrouter_business` key carrier.

Single home of its entry: `providers/__init__.py` AGGREGATES it (it does not
describe it). See `providers/_model.py` for the `Connector` contract.
"""
from __future__ import annotations

from ._model import _c

# ⚠️ The SAME carrier as `openrouter` (`providers/openrouter.py`), for a DIFFERENT
# OpenRouter account: one on the Business plan, the only one OpenRouter serves on its
# in-region endpoints (`eu.openrouter.ai`, `us.openrouter.ai`). A separate carrier, not a
# second key of `openrouter`, because the two accounts are not billed alike (OpenRouter
# takes a different fee on each one's credits): the grant, its daily quota and each
# turn's journal line name the key that paid (`tours_au_cout`), and the commerce prices
# them apart.
#
# Never named by a worker: a worker claims `openrouter` jobs; the claim moves a JOB whose
# model resolves to `eu` or `us` (the first region its org allows that serves it,
# `orgs.openrouter_regions`), for an org that deposited no `openrouter` key of its own,
# onto this carrier (`runner_jobs._route_openrouter`). An org may deposit its own Business key
# here too — it is then preferred to ours, as for any carrier.
CONNECTOR = _c(
    "openrouter_business", [], kind="credential", auth_modes={"byo_org", "platform"},
    keyed=True, default_quota=0, platform_key_open=False,
    grant_quota_unit="micro-dollars (US$ 0.000001) of model cost",
    cardinality="mono",
    secret_kind="api_key", label="OpenRouter (EU / US routing)",
    help="OpenRouter key of a Business account, used for the open models when the "
         "organization routes them in the EU or the US (Organization › Models). Without "
         "one, a platform key granted to the organization is used and billed.",
    href="https://openrouter.ai/settings/keys",
)

CATEGORY = "AI & automation"
PUBLISHER = "OpenRouter"
LOGO_DOMAIN = "openrouter.ai"
