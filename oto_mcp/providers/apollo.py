"""Registry declaration of the `apollo` connector.

Single home of its entry: `providers/__init__.py` AGGREGATES it (it does not
describe it). See `providers/_model.py` for the `Connector` contract.
"""
from __future__ import annotations

from ._model import _c

# apollo: no free tier: the client brings their key; a platform key only serves an org
# it was granted to, within `default_quota` per day when the grant sets none. An instance
# may keep its own key open to all (`OTO_CLES_PLATEFORME_OUVERTES`).
CONNECTOR = _c(
    "apollo", ["apollo"], auth_modes={"byo_user", "byo_org", "platform"}, keyed=True,
    secret_kind="api_key", default_quota=20,
    label="Apollo.io",
    help="B2B prospecting (organizations, people, job postings)",
    href="https://app.apollo.io",
)

CATEGORY = "Lead & company data"
PUBLISHER = "Apollo"
LOGO_DOMAIN = "apollo.io"

DESCRIPTION = (
    "B2B prospecting with Apollo.io: search organizations and "
    "people, read published job postings, enrich a contact or a "
    "company already found. Consumes the credits of the connected account. Requires "
    "an Apollo key: your own, your organization's, or a shared one where this "
    "instance provides it."
)

# The arguments that carry a message or its recipients: the call log keeps their
# fingerprint and size, never the value (`journal_messages.py`).
MESSAGES = {
    "apollo_act": "title note",
    "apollo_email": "subject body_html recipients",
    "apollo_sequence": "cc_emails bcc_emails emailer_steps",
}
