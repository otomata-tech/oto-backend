"""Registry declaration of the `google_slides` connector — Google Slides, on the Google account.

Sole home of its entry: `providers/__init__.py` AGGREGATES it. See `providers/_model.py` for
the `Connector` contract.
"""
from __future__ import annotations

from ._model import _decrit

# google_slides: read and edit a Google Slides presentation in place (each slide with the
# object ids and the text of its shapes, tables and speaker notes; replace a text everywhere
# or on some slides, insert or delete text in a shape, add, duplicate or delete a slide).
# Served by the GENERIC READER of its description (`tools/decrits.py`): no
# `tools/google_slides.py`, the library's engine runs the description (auth `oauth2_user`,
# one host, `slides.googleapis.com`). The library's Slides client (`tools/google/slides`,
# service account) is not what serves it.
#
# A person's consent BORROWED from the `drive` card, as `google_docs`: the call signs with the
# access token of the caller's Google account under that card, whose scope `drive` the Slides
# API accepts for reading and writing (`auth/google.SCOPE_IMPLIES`). No scope of its own, no
# consent of its own: every account that authorized Drive serves it at once, its link state
# and its "connect" action are the card's (`auth/google._declarer_les_emprunteurs`), and an
# org or team that disables Drive loses it too (`activation_gate.refus_de_la_carte_pretee`).
# Two access levels, read in the description: `read` and `full` (the default), set by an org
# admin under this connector's own name.
#
# Deleting text or a slide is sensitive (`effect: destroy`): served under `google_slides_act`
# behind its confirmation. The comments of a presentation are Drive's: `google_drive`.
CONNECTOR = _decrit(
    "google_slides",
    help="read a Google Slides presentation with the ids and text of each slide, replace a "
         "text everywhere, insert or delete text in a shape, add, duplicate or delete a "
         "slide; on your Google account, with the authorization you gave Google Drive",
    href="https://slides.google.com",
    google_service="drive",
)

CATEGORY = "Workspace"
PUBLISHER = "Google"
LOGO_DOMAIN = "slides.google.com"
DESCRIPTION = (
    "Your Google Slides presentations, edited in place on your Google account: read the text "
    "of each slide, replace a text everywhere, insert or delete text in a shape, add, "
    "duplicate or delete a slide. It uses the authorization you already gave Google Drive: "
    "nothing more to connect."
)
