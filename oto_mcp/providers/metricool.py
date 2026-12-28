"""Registry declaration of the `metricool` connector.

Sole home of its entry: `providers/__init__.py` AGGREGATES it (it does not
describe it). See `providers/_model.py` for the `Connector` contract.
"""
from __future__ import annotations

from ._model import _decrit

# metricool: social media management — the brands of an account and their connected
# networks, the planner (list, schedule, reschedule, delete posts), the best hours to
# publish and the statistics per network. A neighbour of `instagram_meta` by trade
# (publishing and statistics on social networks), but through one tool for every
# network. Served by the GENERIC READER of its description (`tools/decrits.py`): no
# `tools/metricool.py`, the library's engine runs the description (auth `api_key`,
# header `X-Mc-Auth`). Label, namespace, modes and the credential field are read in
# the description: `byo_user` and `byo_org`, no platform key (the token opens the
# customer's own brands). The token is kept under `key`, resolved by
# `access.resolve_api_key`.
#
# The pair splits on the description's classes: `metricool` reads, plus `prepare_media`
# (a write that copies a media into Metricool's storage, kept on the read side by its
# `act: false`); `metricool_act` schedules, reschedules and deletes posts. Scheduling
# or rescheduling a post that goes out to the public is `send`, deleting a scheduled
# post is `destroy` (derived into `tools/effets.py`, never written there).
CONNECTOR = _decrit(
    "metricool",
    help="Social media management: brands and their networks, the post planner, "
         "best hours to publish and statistics per network",
    href="https://metricool.com",
    key_help="Metricool → Account settings → API: copy the user token (Advanced or "
             "Custom plan only). It opens every brand of the account, read and "
             "write, and cannot be narrowed; regenerating it there revokes the old one.",
)

CATEGORY = "Marketing & SEO"
PUBLISHER = "Metricool"
LOGO_DOMAIN = "metricool.com"

DESCRIPTION = (
    "Social media management with Metricool: read the brands of your account and "
    "their connected networks, the posts of the planner, the best hours to publish, "
    "and the statistics of each network (metric series and totals, Instagram and "
    "LinkedIn posts with their figures); schedule, reschedule or delete posts on "
    "Instagram, Facebook, LinkedIn, X, TikTok, YouTube, Pinterest, Threads, Bluesky "
    "and Google Business Profile. Your own account's user token."
)

# The arguments that carry a message or its recipients: the call log keeps their
# fingerprint and size, never the value (`journal_messages.py`).
MESSAGES = {
    "metricool_act": (
        "text first_comment_text media media_alt_text instagram_data facebook_data "
        "linkedin_data tiktok_data youtube_data pinterest_data twitter_data gmb_data"),
}
