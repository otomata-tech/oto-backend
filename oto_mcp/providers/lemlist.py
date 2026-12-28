"""Registry declaration for the `lemlist` connector.

Single home of its entry: `providers/__init__.py` AGGREGATES it (it does not
describe it). See `providers/_model.py` for the `Connector` contract.
"""
from __future__ import annotations

from ._model import _c

CONNECTOR = _c(
    "lemlist", ["lemlist"], auth_modes={"byo_user", "byo_org"}, keyed=True,
    secret_kind="api_key",
    label="Lemlist", help="cold outreach, signals and website visitors",
    href="https://app.lemlist.com",
    # Three modules for ONE connector, for readability rather than scope:
    # `lemlist` holds the campaign and its leads, `lemlist_crm` everything else
    # (CRM, inbox, unsubscribes, signals, settings), `lemlist_lignes` the single
    # action that pushes a table's rows BY REFERENCE. The namespace stays
    # `lemlist` everywhere — it is the namespace, not the file name, that the
    # gate reads (`namespace_of`).
    modules=("lemlist", "lemlist_crm", "lemlist_lignes"),
)

CATEGORY = "Outreach"
PUBLISHER = "lemlist"
LOGO_DOMAIN = "lemlist.com"

DESCRIPTION = (
    "Lemlist cold outreach campaigns: create and run a campaign, "
    "manage its leads, plus the rest of the account (native CRM, inbox, "
    "unsubscribes, signals including the companies visiting your website, "
    "settings) in a separate module."
)

# The arguments that carry a message or its recipients: the call log keeps their
# fingerprint and size, never the value (`journal_messages.py`).
MESSAGES = {
    "lemlist_act": "message subject cc",
    "lemlist_add_lead_variables": "variables",
    "lemlist_campaign": "email",
    "lemlist_create_lead": (
        "email first_name last_name phone linkedin_url icebreaker custom_variables"),
    "lemlist_inbox": "content subject cc attachments source_metadata draft",
    "lemlist_lead": "email fields variables audio",
    "lemlist_sequence": "step",
    "lemlist_task": "title message images videos",
}
