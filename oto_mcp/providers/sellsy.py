"""Registry declaration of the `sellsy` connector.

Sole home of its entry: `providers/__init__.py` AGGREGATES it (it does not
describe it). See `providers/_model.py` for the `Connector` contract.
"""
from __future__ import annotations

from ._model import CredentialField, _c

# sellsy: CRM + FR sales management (CRM and invoicing in the same
# account). Two ways in, ONE vault row (`auth/sellsy.py`):
# - "Connect Sellsy": OAuth2 authorization code + PKCE with the instance's
#   public Sellsy app (`connector_flow` declared there, `app_ready_scopes`): the
#   row holds `{"refresh_token"}` and `meta.auth="oauth"`. Offered only once the
#   instance's app is set (`client_id` + `client_secret`, platform settings);
# - the form below: a "personal" access from the developer portal
#   (client_credentials) — always offered, the ONLY way in on an instance without
#   that app, and kept as is for connections made before.
# Multi-field, not keyed: the call key is a derived token, not the stored
# secret. byo-only — a Sellsy account belongs to a company, there is no
# platform key to share.
CONNECTOR = _c(
    "sellsy", ["sellsy"], auth_modes={"byo_user", "byo_org"},
    secret_kind="fields", label="Sellsy",
    help="CRM + FR sales management (third parties, opportunities, quotes, invoices, payments)",
    href="https://www.sellsy.fr", credential_fields=(
        CredentialField("client_id", "Client ID", secret=True,
                        help="a Personal access: Sellsy → Settings → Developer "
                             "portal → API V2"),
        CredentialField("client_secret", "Client Secret", secret=True),
    ),
)

CATEGORY = "CRM"
PUBLISHER = "Sellsy"
LOGO_DOMAIN = "sellsy.com"

DESCRIPTION = (
    "A company's CRM and sales management in Sellsy: third parties, "
    "opportunities, quotes, invoices and payments, in the same account. Connect "
    "with a personal access from the Sellsy developer portal (client ID + secret), "
    "or by signing in to Sellsy where this instance's Sellsy app is set up."
)
