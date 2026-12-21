"""Registry declaration of the `mento` connector.

Sole home of its entry: `providers/__init__.py` AGGREGATES it (it does not
describe it). See `providers/_model.py` for the `Connector` contract.
"""
from __future__ import annotations

from ._model import _c

# mento: the meeting recordings of a person on mento.cc — metadata, participants,
# transcript, minutes written by an agent, headline once finalised. READ-ONLY: the
# token's only scope is `read:recordings`.
#
# ON BEHALF OF THE PERSON: each one signs in with their own mento.cc account (OAuth 2.0
# authorization code with PKCE, `auth/mento.py`) and the token reads what THEY see —
# their personal meetings and those of their teams. No organization key, no platform
# key. The OAuth application is the platform's: `client_id` at PLATFORM scope of
# `connector_settings` and `client_secret` in the vault (`auth/app_instance`), set by
# the operator. No credential field: the stored secret is the refresh token. The host
# is fixed: no egress guard to set.
#
# Its description lives in the connectors library (`connectors/mento/connector.yaml`):
# `tools/mento.py` serves the same five functions, names, arguments and texts.
CONNECTOR = _c(
    "mento", ["mento"],
    auth_modes={"byo_user"},
    # Consent comes from the person's mento.cc account, not from their org.
    personal_session=True, secret_kind="oauth",
    label="mento",
    help="your recorded meetings on mento.cc, read-only — metadata, participants, "
         "transcripts, minutes and headlines",
    href="https://mento.cc",
)

CATEGORY = "Calls & meetings"
PUBLISHER = "mento"
LOGO_DOMAIN = "mento.cc"

DESCRIPTION = (
    "mento.cc keeps the meeting recordings of the signed-in person: metadata, "
    "participants, transcript, minutes written by an agent, and a headline (title and "
    "summary) once the meeting is finalised. Read only. The person sees their personal "
    "meetings and those of the teams they belong to. You sign in with mento."
)
