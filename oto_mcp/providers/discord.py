"""Registry declaration of the `discord` connector.

Sole home of its entry: `providers/__init__.py` AGGREGATES it (it does not
describe it). See `providers/_model.py` for the `Connector` contract.
"""
from __future__ import annotations

from ._model import _decrit

# discord: post a message to a channel of a Discord server, under the organization's
# own bot. A neighbour of `slack` by trade (a team's messaging, where agents report),
# for the teams that live on Discord rather than Slack. Posting only: the reads are
# the bot's identity (the probe), its servers and their channels, to find where to
# post; reading messages is left out (it needs a privileged intent the server owner
# switches on). Served by the GENERIC READER of its description (`tools/decrits.py`):
# no `tools/discord.py`, the library's engine runs the description (auth `api_key`,
# header `Authorization: Bot <token>`). Label, namespace, modes and the credential
# field are read in the description: `byo_org` and `byo_user`, no platform key (the
# bot posts in the customer's own server). The token is kept under `key`, resolved by
# `access.resolve_api_key`.
#
# The pair splits on the description's classes: `discord` reads, `discord_act` posts.
# Posting a message is `send` (derived into `tools/effets.py`, never written there),
# and the description sends `allowed_mentions` with no parse: no message ever pings
# @everyone, @here, a role or a person.
CONNECTOR = _decrit(
    "discord",
    help="Post messages to the channels of your Discord server under your own bot, "
         "list its servers and channels",
    href="https://discord.com",
    key_help="Discord developer portal → your application → Bot → Reset Token, then copy "
             "the bot token. Invite the bot to your server (OAuth2 → URL Generator, scope "
             "`bot`, permissions View Channels and Send Messages). Resetting the token "
             "there revokes the old one.",
)

CATEGORY = "Communication"
PUBLISHER = "Discord"
LOGO_DOMAIN = "discord.com"

DESCRIPTION = (
    "Discord messaging: post a message to a channel of your server under your own "
    "bot's name (agents' reports, alerts, daily digests), and list the servers the bot "
    "is in and their channels. Mentions never ping anyone. Posting only: the bot does "
    "not read messages. Your organization's own bot token."
)
