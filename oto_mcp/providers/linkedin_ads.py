"""Registry declaration of the `linkedin_ads` connector — the LinkedIn ad accounts a
person can read, through LinkedIn's Advertising API, and — at the `full` access level,
closed by default — the Matched Audiences they manage (DMP segments).

Sole home of its entry: `providers/__init__.py` AGGREGATES it (it does not
describe it). See `providers/_model.py` for the `Connector` contract.
"""
from __future__ import annotations

from ._model import _c

# Same situation as `meta_ads` and `jefacture`: the instance's LinkedIn application
# (Developer Portal, Advertising API product approved by LinkedIn), its `client_id` at
# PLATFORM scope of `connector_settings` and its `client_secret` in the vault
# (`auth/app_instance`), the flow hosted by oto
# (`auth/linkedin_ads.py`). ON BEHALF OF THE PERSON: each one signs in with their own
# LinkedIn account, and the token reads the ad accounts on which THEY hold a Campaign
# Manager role — an agency auditing a prospect's account asks the prospect for a
# VIEWER role first.
#
# Read-only BY ITS SCOPES at the default `read` level (`r_ads`, `r_ads_reporting`,
# never `rw_ads`): even a bug in a tool cannot change an ad account. The `full` level
# (ACCESS_LEVELS below) adds `rw_dmp_segments` — Matched Audiences only: segments and
# their members (email hashed, the other fields in clear), never a campaign, a budget or a bid. Not the LinkedIn connectors already served
# (`linkedin_unipile`: the member's session; `aiark`, `apify`: profile data) — none of
# them reads Campaign Manager.
CONNECTOR = _c(
    "linkedin_ads", ["linkedin_ads"],
    modules=("linkedin_ads", "linkedin_ads_act"),
    auth_modes={"byo_user"},
    # Consent comes from the person's LinkedIn account, not from their org.
    personal_session=True, secret_kind="oauth",
    # A LinkedIn refusal may quote what it was sent (a contact of an audience): the call
    # log and Sentry keep the code of an error, never its message (`lectures_sensibles`).
    erreurs_tues=True,
    label="LinkedIn Ads",
    help="The LinkedIn ad accounts you have a role on (Campaign Manager): campaign "
         "groups, campaigns with their budgets and targeting, ads, and their "
         "performance; read-only by default. Where the organization opens it, also your "
         "Matched Audiences: contact lists (the email is sent hashed; names, title, "
         "company and country in clear) and company lists. You sign in with LinkedIn.",
    href="https://www.linkedin.com/campaignmanager",
)

CATEGORY = "Marketing & SEO"
# Who receives the call: LinkedIn — its official Marketing API, its consent page.
PUBLISHER = "LinkedIn"
LOGO_DOMAIN = "linkedin.com"

DESCRIPTION = (
    "LinkedIn advertising through LinkedIn's official Advertising API: the ad accounts "
    "you have a Campaign Manager role on, their campaign groups, campaigns (budget, "
    "bid, objective, targeting) and ads (status, review, serving holds), and "
    "performance reports (impressions, clicks, spend, conversions, leads) by campaign, "
    "ad, day or audience (job function, seniority, company size, country). Read-only by "
    "default — nothing is created, edited, paused or spent. At the `full` access level "
    "(off unless the instance opens it): Matched Audiences — create an audience on an "
    "account, add or remove contacts (the email is sent SHA-256 hashed; names, title, "
    "company and country are sent in clear) or companies, follow its matching, delete it. Campaigns, budgets and bids stay untouched."
)

# Access levels (connectors repo, `docs/conception/niveaux-d-acces.md`), DATA read by
# `connectors.access_levels`. `read` is the consent of before the levels, byte for byte
# (`oto.tools.linkedin_ads.auth.SCOPES`): every token already issued keeps serving, and
# it is the DEFAULT — nobody reconnects, nothing widens without an org admin's gesture.
# `full` = `auth.AUDIENCE_SCOPES`, a SUPERSET of `read` on purpose: LinkedIn voids a
# person's previous token when they consent to another scope set, so an audiences-only
# consent would kill their reporting; the superset keeps one token for both, in the same
# vault row. `rw_dmp_segments` is a separate LinkedIn product granted per application:
# `full` stays closed by the instance switch `LINKEDIN_ADS_AUDIENCES` until LinkedIn
# grants it to the instance's app (a consent asking an ungranted scope fails at LinkedIn).
# Widening needs a new consent (the card's "connect" again): a token granted at `read`
# lacks `rw_dmp_segments`, which the audience ops check on the row before calling.
R_ADS, R_ADS_REPORTING, RW_DMP_SEGMENTS = "r_ads", "r_ads_reporting", "rw_dmp_segments"
_READ_OPS = ("account_roles", "list_accounts", "get_account", "list_campaign_groups",
             "get_campaign_group", "list_campaigns", "get_campaign", "list_creatives",
             "get_creative")
AUDIENCE_READ_OPS = ("list_audiences", "audience_status")
AUDIENCE_ACT_OPS = ("create_audience", "add_members", "remove_members", "delete_audience")
ACCESS_LEVELS = {
    "levels": {"read": (R_ADS, R_ADS_REPORTING),
               "full": (R_ADS, R_ADS_REPORTING, RW_DMP_SEGMENTS)},
    "default": "read",
    "instance_gates": {"full": "LINKEDIN_ADS_AUDIENCES"},
    "tools": {
        "linkedin_ads": {**{op: (R_ADS,) for op in _READ_OPS},
                         "analytics": (R_ADS_REPORTING,),
                         **{op: (RW_DMP_SEGMENTS,) for op in AUDIENCE_READ_OPS}},
        "linkedin_ads_act": {op: (RW_DMP_SEGMENTS,) for op in AUDIENCE_ACT_OPS},
    },
}
