"""Registry declaration of the `skipcall` connector.

Sole home of its entry: `providers/__init__.py` AGGREGATES it (it does not
describe it). See `providers/_model.py` for the `Connector` contract.
"""
from __future__ import annotations

from ._model import _decrit

# skipcall: French parallel / power dialer — the workspaces of an API key and their
# members, phone numbers, contacts (with notes and tasks), the calls with their AI
# transcription and summary, the sequences (the call lists the dialer works through)
# with their contacts and result tags, and the activity statistics. A neighbour of
# `aircall`, `allo` and `onoff` by trade. Served by the GENERIC READER of its
# description (`tools/decrits.py`): no `tools/skipcall.py`, the library's engine runs
# the description (auth `bearer`, key `sc_…`). Label, namespace, modes and the credential
# field are read in the description: `byo_user` and `byo_org`, no platform key (the calls
# and contacts are the customer's own). The key is kept under `key`, resolved by
# `access.resolve_api_key`.
#
# The pair splits on the description's classes: `skipcall` reads, `skipcall_act` creates
# and edits contacts, notes, tasks and sequences, loads contacts into a sequence and tags
# them; taking contacts out of a sequence (their result tags there are dropped) and
# archiving one (it leaves the reps' lists) are `destroy` (derived into
# `tools/effets.py`, never written there). Nothing places a call or sends an
# SMS: a rep runs the sequence in Skipcall. Call audio is not served.
CONNECTOR = _decrit(
    "skipcall",
    help="parallel dialer: contacts, call lists (sequences), call results, AI "
         "transcriptions and summaries, tasks and activity statistics",
    href="https://skipcall.io",
    key_help="Skipcall → Settings → API keys: create a key (sc_…), choose the workspaces "
             "it reaches and read-only or read-write, then copy it. A read-only key "
             "refuses every write; a key reaching several workspaces names one to create "
             "anything. Revoke it there at any time.",
)

CATEGORY = "Calls & meetings"
PUBLISHER = "Skipcall"
LOGO_DOMAIN = "skipcall.io"

DESCRIPTION = (
    "Parallel dialer with Skipcall: read your contacts, call lists (sequences) and "
    "their results, each call with its AI transcription and summary, keyword search "
    "across calls, tasks and the team's activity statistics; create and update "
    "contacts (one or a thousand at once), load them into a sequence, tag the outcome, "
    "add notes and callbacks. Your own workspace API key."
)

# The arguments whose shape the account decides: the call log keeps their field names and sizes,
# never the values (`journal_valeurs.py`).
VALEURS_LIBRES = {
    "skipcall": "filters",
    "skipcall_act": "custom_fields",
}
