## prerequisite — a role on the ad account in Campaign Manager

oto reads the LinkedIn ad accounts **you** have a role on: you sign in with LinkedIn and authorize oto.

- by default (access level `read`) the token only asks `r_ads` and `r_ads_reporting`: **read-only by construction** — nothing can be created, edited, paused or spent, whatever the agent does. Matched Audiences is a separate, opt-in level (`full`, see below)
- oto sees an ad account only if **your** LinkedIn member has a role on it in Campaign Manager. **VIEWER is enough** (and is the right one for an audit)
- to read someone else's account (a client, a prospect): its owner opens Campaign Manager → the account → **Manage access** → adds your LinkedIn member as **Viewer**. Then `linkedin_ads(op="account_roles")` lists it
- the sign-in lasts until it expires or you remove it from your LinkedIn settings (permitted services); when it lapses, the card says « reconnect »

## setup — the LinkedIn application and the callback URL

operator only. Create an app on the **LinkedIn Developer Portal**, associated with the company's LinkedIn Page, and request the **Advertising API** product (Products tab → access form; LinkedIn reviews it). Once approved, the Auth tab lists `r_ads` and `r_ads_reporting`. Declare this redirect URL there, byte for byte:

{{callback:/api/linkedin_ads/oauth/callback}}

then a platform admin sets the two values, once per base: `POST /api/admin/connectors/settings`, one call per value, in the JSON body — never in the address, in a command's arguments or in a conversation with an agent:

- `{"op": "set", "connector": "linkedin_ads", "key": "client_id", "value": "…"}`
- `{"op": "set", "connector": "linkedin_ads", "key": "client_secret", "value": "…"}`

until they are set, the card stays visible and « connect » refuses **naming the missing key**. `client_secret` is a real secret: never returned by an API, never logged. Each instance has its own callback URL — declare each one.

- with programmatic refresh tokens (granted to approved Marketing API apps), a sign-in lasts a year; without, it lasts the 60 days of one access token
- the app's call limits are **shared by every org**: they are shown in the app's Analytics tab, and LinkedIn emails the app admins at 75 %

## usage — accounts, campaigns, ads, performance

read-only. One tool, `linkedin_ads`, the read in `op`.

- `op="account_roles"` first: the ad accounts you have a role on, with the role; the digits of `urn:li:sponsoredAccount:…` are the `account_id` of every other read
- `op="list_campaign_groups"` / `list_campaigns` / `list_creatives` — the account's tree. A campaign comes with its objective, cost type, bid (`unitCost`), `dailyBudget` / `totalBudget`, schedule, serving statuses and a `targeting_summary`; `full=True` gives the raw `targetingCriteria`. A creative comes with `isServing`, `servingHoldReasons` and its review status
- `op="analytics"` — performance: `pivots=["CAMPAIGN"]`, `start="2026-01-01"`, `account_ids=[…]`. One pivot may be an audience one (`MEMBER_JOB_FUNCTION`, `MEMBER_SENIORITY`, `MEMBER_COMPANY_SIZE`, `MEMBER_INDUSTRY`, `MEMBER_COUNTRY_V2`, `MEMBER_COMPANY`), alone; up to 3 non-audience pivots together. `time_granularity` ALL, MONTHLY, YEARLY, or DAILY over at most 92 days
- lists come one page per call (`next_page_token` → `page_token`)

calls are paced **per person** — the app's quota is shared — and a refusal says how long to wait. One report with several ids and a coarse granularity beats a loop of small ones.

## note — what these numbers are

- amounts are in the **account currency** (`costInLocalCurrency`); `costInUsd` exists too
- an **empty** report means no activity **or** no access to that data: LinkedIn does not refuse, it answers nothing — check `account_roles`
- audience pivots are approximate (privacy), keep only the top 100 values per creative per day, drop values under 3 events, and lag 24-48 h; `approximateMemberReach` is not available with them, nor beyond 92 days
- LinkedIn keeps performance data (account, campaign, ad) 10 years, audience data 2 years
- `pivotValues` are URNs (`urn:li:sponsoredCampaign:…`, `urn:li:organization:…`, `urn:li:geo:…`): match campaign and creative URNs with the list reads; names of geo, title or company URNs are not resolved here

## setup — Matched Audiences (access level `full`, opt-in)

push contacts or companies to a LinkedIn audience to target them in campaigns. **Off by default — three locks, then LinkedIn's own role rule:**

- the **instance**: the `full` level exists only where the instance sets `LINKEDIN_ADS_AUDIENCES` — to turn on once LinkedIn has granted the **Matched Audiences** product (scope `rw_dmp_segments`, Developer Portal → the app → Products) to the instance's application. Elsewhere setting `full` is refused (`access_level_off_on_instance`) and the card keeps asking read-only
- the **org**: an org admin sets `full` (`oto_connector_access_level(op="set", scope="org", name="linkedin_ads", level="full")`)
- the **person**: re-authorize from this card (click connect again). The consent then asks `r_ads`, `r_ads_reporting` **and** `rw_dmp_segments` — one token for reads and audiences; LinkedIn voids the previous token of that person, so the reads keep working only because the new consent includes them. A sign-in consented read-only is refused with « reconnect » before anything is sent
- ⚠️ **one LinkedIn member, several orgs**: LinkedIn keeps ONE token per member for this application and voids the previous one when the scope set changes. Signing in at `full` in org B voids the same person's `read` sign-in in org A (and back again): the other org's card turns to « reconnect » at its next call (HTTP 401), and reconnecting there voids this one in turn. The same holds across instances that share one LinkedIn application (e.g. prod and preprod). A person who uses LinkedIn Ads in several orgs should have the same access level in all of them — then the scope set does not change and both sign-ins keep working
- on LinkedIn: managing audiences needs a Campaign Manager role **other than VIEWER** on the account (Campaign manager, Account manager…)

## usage — audiences: create, add, remove, delete

- `linkedin_ads_act(op="create_audience", account_id=…, name=…, audience_type="USER")` — or `COMPANY`; wait ~5 s before adding members. If LinkedIn accepts without giving an id, the call is refused and says so: look for the name with `linkedin_ads(op="list_audiences")` before creating again
- `linkedin_ads_act(op="add_members", segment_id=…, members=[{email, firstName, lastName, title, company, country}])` — at most 5,000 per call; the **email is hashed (SHA-256, lowercased, no spaces) before it leaves**, never sent in clear; an already hashed SHA-256 hex is accepted. ⚠️ **Only the email is hashed**: first name, last name, title, company and country are sent to LinkedIn **in clear** — leave them out if the email is enough. Companies: `companies=[{companyName, organizationUrn, companyWebsiteDomain, companyEmailDomain, companyPageUrl}]`, at least one key each. The receipt counts `succeeded`, `unconfirmed` (positions LinkedIn said nothing about: send those entries again, repeating is harmless) and `failed`
- `op="remove_members"` takes the **same identifiers** as the addition; `op="delete_audience"` deletes the audience (refused by LinkedIn while an active campaign uses it). Every op takes `dry_run=true`: all checks, a preview, nothing written
- follow the matching with `linkedin_ads(op="list_audiences", account_id=…)` and `op="audience_status", segment_id=…`

## note — what LinkedIn does with an audience

- matching takes up to **48 h** (status BUILDING → READY); a campaign can target an audience once **300 members** matched
- an audience no campaign uses for **30 days** is archived
- per-person limits: 600 requests per minute on people, 300 on companies, plus daily ones — oto paces each person below that and never retries a 429
- the org remains responsible for the legal basis of sending its contacts to LinkedIn (GDPR)

