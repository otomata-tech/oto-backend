"""Registry declaration of the `serpapi` connector.

Single home of its entry: `providers/__init__.py` AGGREGATES it (it does not
describe it). See `providers/_model.py` for the `Connector` contract.
"""
from __future__ import annotations

from ._model import _c

# serpapi: multi-engine search (full scope — all Google verticals
# + Bing/YouTube/Walmart/Amazon/eBay/… + Google Jobs). keyed api_key. No free tier
# since 21/12/2026: the client brings their key; a platform key only serves an org
# it was granted to, within `default_quota` per day.
CONNECTOR = _c(
    "serpapi", ["serpapi"], auth_modes={"byo_user", "byo_org", "platform"}, keyed=True,
    secret_kind="api_key", default_quota=200,
    label="SerpApi",
    help="to query an engine OTHER than Google — Bing, YouTube, Amazon, "
         "Walmart, eBay, Jobs, Scholar…",
    href="https://serpapi.com",
)

CATEGORY = "Web search & scraping"
PUBLISHER = "SerpApi"
LOGO_DOMAIN = "serpapi.com"

DESCRIPTION = (
    "Query an engine OTHER than Google: Bing, YouTube, Amazon, Walmart, "
    "eBay, job postings (Jobs), Google Scholar… the full multi-"
    "engine scope of SerpApi. Requires your own SerpApi key, or your "
    "organization's."
)
