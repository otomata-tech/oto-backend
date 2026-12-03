"""Registry declaration of the `alma` connector.

Sole home of its entry: `providers/__init__.py` AGGREGATES it (it does not
describe it). See `providers/_model.py` for the `Connector` contract.
"""
from __future__ import annotations

from ._model import _decrit

# alma: buy now, pay later for merchants (split, deferred and credit payments) —
# the payments of a merchant account with their installment plans, fees and
# refunds, and the balance transactions that settle them into payouts. A
# neighbour of `qonto` by trade (Finance, read only). Served by the GENERIC
# READER of its description (`tools/decrits.py`): no `tools/alma.py`, the
# library's engine runs the description (auth `api_key`, header
# `Authorization: Alma-Auth <key>`). Label, namespace, modes and the credential
# field are read in the description: `byo_org` only, no platform key (the key
# opens the organization's own merchant account). The key is kept under `key`,
# resolved by `access.resolve_api_key`.
#
# Read only: every function of the description is `read`, so the reader serves
# `alma` alone, never an `alma_act`.
#
# ⚠️ Alma's API keys carry no scope: the same key can create, cancel, capture or
# refund a payment. The description serves none of those routes, and strips from
# every payment the customer's identity, the addresses, the seller, the
# merchant's free-form data (`custom_data`, `cart`) and the open addresses.
CONNECTOR = _decrit(
    "alma",
    help="buy now, pay later: payments, installment plans, fees, refunds and payouts, read only",
    href="https://almapay.com",
    key_help="Alma dashboard → Settings → API configuration: copy the live API key. "
             "It opens the whole merchant account (and its child accounts) and cannot "
             "be narrowed to reading: oto only reads with it.",
)

CATEGORY = "Finance"
PUBLISHER = "Alma"
LOGO_DOMAIN = "almapay.com"

DESCRIPTION = (
    "Buy now, pay later with Alma: read the payments of your merchant account with "
    "their installment plans, fees and refunds, and the balance transactions that "
    "settle them into payouts, read only. The customer's identity and addresses "
    "never come back. Your organization's own API key."
)
