"""Registry declaration of the `waalaxy` connector.

Single home of its entry: `providers/__init__.py` AGGREGATES it (it does not
describe it). See `providers/_model.py` for the `Connector` contract.
"""
from __future__ import annotations

from ._model import CredentialField, _c

# waalaxy: LinkedIn prospecting automation. Public API `/v1` (Advanced
# plan): lists, prospects, campaigns, stats, templates, imports, settings,
# billing — served by `waalaxy` / `waalaxy_act`; plus the 4 deprecated
# routes (any plan with a key) behind the historical tools and the
# fallbacks. keyed api_key (Bearer zpka_…, app → Settings → CRM Sync),
# byo-only: one key = ONE Waalaxy seat (= one LinkedIn account), a platform
# key would make no sense.
CONNECTOR = _c(
    "waalaxy", ["waalaxy"], auth_modes={"byo_user", "byo_org"}, keyed=True,
    secret_kind="api_key", label="Waalaxy",
    help="LinkedIn prospecting: lists, prospects, campaigns and their "
         "statistics in Waalaxy",
    href="https://app.waalaxy.com", credential_fields=(
        CredentialField("key", "API key (zpka_…)", secret=True,
                        help="Waalaxy → Settings → CRM Sync → Generate API key "
                             "(Advanced plan for everything beyond importing)"),
    ),
)

CATEGORY = "Outreach"
PUBLISHER = "Waalaxy"
LOGO_DOMAIN = "waalaxy.com"

DESCRIPTION = (
    "Run Waalaxy LinkedIn and email prospecting from agents: search and "
    "update prospects, manage lists, create, pause and follow campaigns "
    "with their statistics, templates, cloud imports from LinkedIn and the "
    "email finder. Needs the Waalaxy Advanced plan; on lower plans, only "
    "lists, running campaigns and importing prospects are available."
)
