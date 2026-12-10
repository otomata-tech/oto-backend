"""Registry declaration of the `alma` connector.

Sole home of its entry: `providers/__init__.py` AGGREGATES it (it does not
describe it). See `providers/_model.py` for the `Connector` contract.
"""
from __future__ import annotations

from ._model import _decrit

# alma: buy now pay later for merchants — the payments of a merchant account with their
# installment plans, fees and refunds, and the balance transactions that settle them into
# payouts. A neighbour of `gocardless` by trade (payments collected for a merchant), read
# only. Served by the GENERIC READER of its description (`tools/decrits.py`): no
# `tools/alma.py`, the library's engine runs the description (auth `api_key`, header
# `Authorization: Alma-Auth <key>`). Label, namespace, modes and the credential field are
# read in the description: `byo_org` only, no platform key (the key opens the merchant's
# own payments, and can move money: Alma's keys carry no scope). The key is kept under
# `key`, resolved by `access.resolve_api_key`.
#
# One tool, `alma`, read only: the description declares no write and no act side.
# Customer identity, addresses, the seller and the merchant's free-form data are stripped
# by the description itself (`output.strip`).
#
# SEVERAL NAMED ACCOUNTS PER ORG: one merchant key per site (a parent account and its
# establishments each have their own key). Nothing to declare for it: a single stored key
# (`secret_kind="api_key"`) is multi-account by DERIVATION (`Connector.auth_multi_account`),
# so each key set at the org tier carries its own `account` name and a call picks one with
# `_account="<name>"` (the single answer: `connectors.cardinality.is_multi_account`).
CONNECTOR = _decrit(
    "alma",
    help="Buy now pay later: payments of a merchant account, their installment plans, "
         "fees and refunds, and the balance transactions that settle them",
    href="https://almapay.com",
    key_help="Alma dashboard → Settings → API configuration: copy the live API key of the "
             "merchant account. It carries no scope (the same key can move money); oto "
             "only reads with it. One key per merchant account: set each one as a named "
             "account of the org.",
)

CATEGORY = "Finance"
PUBLISHER = "Alma"
LOGO_DOMAIN = "almapay.com"

DESCRIPTION = (
    "Buy now pay later with Alma, read only: the payments of a merchant account "
    "(split, deferred and credit payments) with their installment plans, fees and "
    "refunds, and the balance transactions that settle them into payouts. Customer "
    "identity and addresses never reach the agent. One merchant API key per account, "
    "set at the org level: several sites, several named accounts."
)
