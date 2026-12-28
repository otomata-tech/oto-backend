## prerequisite — waalaxy API key

generate an API key in Waalaxy (app → Settings → [CRM Sync](https://app.waalaxy.com/settings/crm-sync) → Generate API key — see the [API doc](https://docs.waalaxy.com/introduction)), then paste it into oto (format `zpka_…`). It is only displayed once (revoke + regenerate in the same place).
- **Advanced plan** (or above) for the full API: prospects, campaigns, statistics, templates, imports, settings. On a lower plan, only the lists, the running/paused campaigns and importing prospects work (Waalaxy's older routes)
- a key can be **read-only**: `waalaxy(op="account")` answers `canWrite`; importing with it is refused (403 FORBIDDEN)
- byo-only: no shared oto key — one key = ONE Waalaxy seat, hence ONE LinkedIn account

## usage — read waalaxy

`waalaxy` reads and changes nothing. Lists answer one page `{items, hasMore, total}`: next page = `offset` + `limit` (≤ 100). Prospect searches leave out `headline` and `customVariables`, template lists their text/body: `full=true` keeps them, and so does the single-item op.
- "which lists do I have?" → `waalaxy(op="lists")` — the `id` is the `prospect_list_id` of the other ops (the do-not-contact list is the one with `doNotContact: true`)
- "find my connected prospects not yet in a campaign" → `waalaxy(op="prospects", prospect_list_id="...", filters={"connectionStatus": ["connected"], "inCampaign": false}, limit=100)`; filter values via `waalaxy(op="filter_options", filter="company")`
- "how are my campaigns doing?" → `waalaxy(op="campaigns")`, then `waalaxy(op="campaign", campaign_id="...")` (prospects by status, per step) and `waalaxy(op="campaign_prospects", campaign_id="...")`
- "my results last month" → `waalaxy(op="stats", date_from="2026-11-01", date_to="2026-11-30")` (LinkedIn acceptance/reply rates, email delivery/open/reply, email finder); day by day: `waalaxy(op="daily_stats", action_type="linkedin_invitation", date_from=...)`
- "was their email found?" → `waalaxy(op="email_search", prospect_id="...")`; credits left: `waalaxy(op="credits")`
- "is my import over?" → `waalaxy(op="current_import")`

## usage — import prospects

`waalaxy_prospect` is the only tool that writes (any plan): "import these 40 LinkedIn profiles into list X and start them in campaign Y" → `waalaxy_prospect(op="add", prospect_list_id="...", campaign_id="...", prospects=[{"url": "https://www.linkedin.com/in/jane-doe", "customProfile": {"firstName": "Jane", "email": "jane@acme.com", "company": {"name": "Acme"}}, "customVariables": [{"label": "pain", "value": "…"}]}, ...])` — max 100 per call; `dry_run=true` shows the payload. Lists, campaigns and templates are created and changed in Waalaxy. The `campaign_id` is the `id` of a running or paused campaign; `customProfile` only fills the empty fields of an existing prospect, unless `should_overwrite_custom_profile_data=true`.

## note — pitfalls & limits

- **a write without an answer may have gone through**: when the network cuts or Waalaxy errors during an import, look at the list in Waalaxy before importing again
- limits per Waalaxy account: 60 requests/min, imports 30/hour. A read retries a short wait by itself; a long one comes back as an error with the wait in seconds
- **importing answers 200 even if ALL the prospects failed**: read `failed` in the receipt (`{total, imported, enrolled, failed: [{index, url, code, message}], items: [...]}`). Frequent codes: `duplicated_prospect` (pass `move_duplicates_to_other_list=true` or `can_create_duplicates=true`), `max_limit_crm` (the plan's CRM quota), `already_in_campaign`, `prospect_does_not_match_preconditions`
- `waalaxy(op="lists"|"campaigns")` falls back to Waalaxy's older routes below the Advanced plan (`"api": "legacy"` in the answer); every other op says the plan is needed. The older route does not tell running campaigns from paused ones: filtering by `state` there is refused
- `waalaxy_prospect_list` and `waalaxy_campaign` are still served (older routes, any plan)
- Waalaxy enriches a profile from LinkedIn on import (headline, region, company…): what you pass is mostly for what LinkedIn does not have (email)
