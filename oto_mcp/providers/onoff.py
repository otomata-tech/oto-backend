"""Registry declaration of the `onoff` connector.

Sole home of its entry: `providers/__init__.py` AGGREGATES it (it does not
describe it). See `providers/_model.py` for the `Connector` contract.
"""
from __future__ import annotations

from ._model import _decrit

# onoff: Onoff Business telephony — members and their numbers, departments, call
# logs and a call's metadata (note, tags, AI transcription and evaluation), call
# tags, SMS logs and threads, a member's contacts, the organization's statistics.
# A neighbour of `aircall` and `allo` by trade. Served by the GENERIC READER of its
# description (`tools/decrits.py`): no `tools/onoff.py`, the library's engine runs
# the description (auth `api_key`, header `x-api-key`). Label, namespace, modes and
# the credential field are read in the description: `byo_user` and `byo_org`, no
# platform key (the calls and texts are the customer's own). The key is kept under
# `key`, resolved by `access.resolve_api_key`.
#
# The pair splits on the description's classes: `onoff` reads, `onoff_act` creates
# contacts and call tags and edits them; rewriting a contact (its phone numbers
# replaced) is `destroy` (derived into `tools/effets.py`, never written there).
# Nothing sends a call or an SMS: Onoff's API has no such endpoint. Recordings,
# voicemails and the monthly report are not served (pre-signed addresses).
CONNECTOR = _decrit(
    "onoff",
    help="business telephony: call logs, AI transcriptions and evaluations, SMS, "
         "contacts, numbers and statistics",
    href="https://www.onoffbusiness.com",
    key_help="Onoff B2B Console → Integrations → API keys (an admin, MAX plan only): "
             "create a key and copy it. It acts on every member, number, call, SMS "
             "and contact of the organization; up to 10 keys, deleting one frees a slot.",
)

CATEGORY = "Calls & meetings"
PUBLISHER = "Onoff"
LOGO_DOMAIN = "onoffbusiness.com"

DESCRIPTION = (
    "Business telephony with Onoff: read your members' call logs, a call's note, tags, "
    "AI transcription and evaluation, SMS logs and threads, contacts, numbers, "
    "departments and call statistics; create and edit contacts and call tags. Your "
    "own organization API key (MAX plan)."
)
