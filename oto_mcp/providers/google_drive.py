"""Registry declaration of the `google_drive` connector — the comments of a Google Drive file.

Sole home of its entry: `providers/__init__.py` AGGREGATES it. See `providers/_model.py` for
the `Connector` contract.
"""
from __future__ import annotations

from ._model import _decrit

# google_drive: the COMMENTS of a Drive file (a Google Doc, Sheet or Slides, or any file),
# read with their replies and anchors, and answered. Served by the GENERIC READER of the
# library's Google Drive description (`tools/decrits.py`), but only two of its functions,
# named here (`fonctions`): the files themselves stay with the hand-written `drive_file` and
# `drive_act` (`tools/drive.py`), which serving the whole description would double. Two
# tools: `google_drive` (`list_comments`) and `google_drive_act` (`reply_comment`, which
# Google notifies to the author of the comment: `envoyer`).
#
# A person's consent BORROWED from the `drive` card, as `google_docs`: the scope `drive`
# covers both levels of the description (`drive` implies `drive.readonly`, by its own
# `scope_implies`); no scope or consent of its own, the card's link state and "connect"
# action, and disabling Drive cuts it. The label is not the description's ("Google Drive"
# is the card's).
CONNECTOR = _decrit(
    "google_drive",
    help="the comments of a Drive file (Google Doc, Sheet or Slides): read them with their "
         "replies and the text they are anchored on, reply, resolve; on your Google account, "
         "with the authorization you gave Google Drive",
    href="https://drive.google.com",
    google_service="drive",
    fonctions=("list_comments", "reply_comment"),
    label="Google Drive comments",
)

CATEGORY = "Workspace"
PUBLISHER = "Google"
LOGO_DOMAIN = "drive.google.com"
DESCRIPTION = (
    "The comments of your Google Drive files, on your Google account: read the comments of a "
    "Doc, Sheet or Slides with their replies and the text they point at, reply to one (its "
    "author is notified) and resolve it. It uses the authorization you already gave Google "
    "Drive: nothing more to connect."
)
