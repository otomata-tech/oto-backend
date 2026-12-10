"""Registry declaration of the `google_docs` connector — Google Docs, on the Google account.

Sole home of its entry: `providers/__init__.py` AGGREGATES it. See `providers/_model.py` for
the `Connector` contract.
"""
from __future__ import annotations

from ._model import _decrit

# google_docs: read and edit a Google Doc in place (its structure with indices, insert text
# or an image, replace a text everywhere, delete a range). Served by the GENERIC READER of
# its description (`tools/decrits.py`): no `tools/google_docs.py`, the library's engine runs
# the description (auth `oauth2_user`, one host, `docs.googleapis.com`).
#
# A person's consent BORROWED from the `drive` card: the call signs with the access token of
# the caller's Google account under that card, whose scope `drive` the Docs API accepts for
# reading and writing (`auth/google.SCOPE_IMPLIES`). No scope of its own, no consent of its
# own: every account that authorized Drive serves it at once, its link state and its
# "connect" action are the card's (`auth/google._declarer_les_emprunteurs`), and an org or
# team that disables Drive loses it too (`activation_gate.refus_de_la_carte_pretee`).
# Two access levels, read in the description: `read` and `full` (the default), set by an
# org admin under this connector's own name.
#
# A Word file stored in Drive is not a Google Doc: refused by name
# (`office_file_not_supported`). The comments of a document are Drive's: `google_drive`.
CONNECTOR = _decrit(
    "google_docs",
    help="read a Google Doc with the indices of each paragraph, insert text or an image, "
         "replace a text everywhere, delete a range; on your Google account, with the "
         "authorization you gave Google Drive",
    href="https://docs.google.com",
    google_service="drive",
)

CATEGORY = "Workspace"
PUBLISHER = "Google"
LOGO_DOMAIN = "docs.google.com"
DESCRIPTION = (
    "Your Google Docs, edited in place on your Google account: read the structure of a "
    "document, insert text or an image, replace a text everywhere, delete a range. It uses "
    "the authorization you already gave Google Drive: nothing more to connect."
)
