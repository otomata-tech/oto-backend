"""Registry declaration of the `companies_house` connector.

Sole home of its entry: `providers/__init__.py` AGGREGATES it (it does not
describe it). See `providers/_model.py` for the `Connector` contract.
"""
from __future__ import annotations

from ._model import _decrit

# companies_house: the UK register of companies (Companies House Public Data API),
# the UK neighbour of `sirene` / `fr`: search and advanced search (SIC code,
# status, type, location, incorporation date), the company profile, officers and
# their appointments elsewhere, persons with significant control, filing history,
# charges, insolvency, disqualified officers. Read only, free. Served by the
# GENERIC READER of its description (`tools/decrits.py`): no `tools/companies_house.py`,
# the library's engine runs it. One tool, `companies_house`, whose `op` is the
# function.
#
# Auth `api_key`: the key alone is the Authorization header, kept under `key`
# and resolved by `access.resolve_api_key`.
#
# Free public data, like `sirene`: the platform key is OPEN to every org, no daily
# quota. The register's own limit (600 requests / 5 minutes per key) is declared in
# the description (`rate_limit`): the engine paces calls per key and process; a
# 429 is retried, then named `rate_limited`. An org that runs big batches posts its
# own key (byo_org) to get its own allowance.
CONNECTOR = _decrit(
    "companies_house",
    help="UK companies: search by SIC code and location, profile, officers, beneficial owners, "
         "filings, charges, insolvency (free)",
    href="https://developer.company-information.service.gov.uk",
    key_help="developer.company-information.service.gov.uk → sign in → Your applications → "
             "Create an application (Live) → Create new key → REST. Free.",
    platform_key_open=True, default_quota=0,
)

CATEGORY = "Public data"
PUBLISHER = "Companies House"
LOGO_DOMAIN = "gov.uk"

DESCRIPTION = (
    "The official UK register of companies (Companies House): build lists of UK "
    "companies by SIC code, status, type, location and incorporation date; read a "
    "company's profile (status, address, SIC codes, accounts and confirmation "
    "statement dates), its officers and their other appointments, its persons "
    "with significant control, its filing history, charges and insolvency cases; "
    "search officers and disqualified directors. Free; carries no headcount nor "
    "turnover."
)
