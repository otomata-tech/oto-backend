## prerequisite — waalaxy API key

generate an API key in Waalaxy (app → Settings → [CRM Sync](https://app.waalaxy.com/settings/crm-sync) → Generate API key — see the [API doc](https://docs.waalaxy.com/introduction)), then paste it into oto (format `zpka_…`). It is only displayed once (revoke + regenerate in the same place).
- **Advanced plan** (or above) for the full API: prospects, campaigns, statistics, templates, imports, settings. On a lower plan, only the lists, the running/paused campaigns and importing prospects work (Waalaxy's older routes)
- a key can be **read-only**: `waalaxy(op="account")` answers `canWrite`; its writes are refused (403 FORBIDDEN)
- byo-only: no shared oto key — one key = ONE Waalaxy seat, hence ONE LinkedIn account

## usage — read and drive waalaxy

two tools: `waalaxy` reads (changes nothing), `waalaxy_act` changes (asks for confirmation in most MCP clients). Lists answer one page `{items, hasMore, total}`: next page = `offset` + `limit` (≤ 100). Prospect searches leave out `headline` and `customVariables`, template lists their text/body: `full=true` keeps them, and so does the single-item op.
- "which lists do I have?" → `waalaxy(op="lists")` — the `id` is the `prospect_list_id` of the other ops (the do-not-contact list is the one with `doNotContact: true`)
- "find my connected prospects not yet in a campaign" → `waalaxy(op="prospects", prospect_list_id="...", filters={"connectionStatus": ["connected"], "inCampaign": false}, limit=100)`; filter values via `waalaxy(op="filter_options", filter="company")`
- "how are my campaigns doing?" → `waalaxy(op="campaigns")`, then `waalaxy(op="campaign", campaign_id="...")` (prospects by status, per step) and `waalaxy(op="campaign_prospects", campaign_id="...")`
- "my results last month" → `waalaxy(op="stats", date_from="2026-11-01", date_to="2026-11-30")` (LinkedIn acceptance/reply rates, email delivery/open/reply, email finder); day by day: `waalaxy(op="daily_stats", action_type="linkedin_invitation", date_from=...)`
- "import these 40 LinkedIn profiles into list X and start them in campaign Y" → `waalaxy_act(op="import_prospects", prospect_list_id="...", campaign_id="...", prospects=[{"linkedinUrl": "https://www.linkedin.com/in/jane-doe", "firstName": "Jane", "email": "jane@acme.com", "company": "Acme", "customVariables": [{"label": "pain", "value": "…"}]}, ...])` — max 100 per call; `dry_run=true` shows the payload
- "launch a campaign" → `waalaxy(op="sequence_templates")` (each step says what it needs) → `waalaxy_act(op="create_message_template", template={"type": "message", "name": "...", "text": "Hi {{firstName}}…"})` → `waalaxy_act(op="create_campaign", name="...", sequence_template_id="...", steps=[{"stepId": "3", "messageTemplateId": "..."}], prospect_list_id="...")` — ⚠️ it starts sending at once; try `dry_run=true` first
- "pause / resume campaign X" → `waalaxy_act(op="set_campaign_state", campaign_id="...", state="paused"|"running")`; stop for good → `op="archive_campaign"`
- "mark them interested / do not contact / delete" → `waalaxy_act(op="set_state")`, `op="set_do_not_contact"`, `op="delete_prospects"` — the last two need `prospects_in_campaign`, to ask the user
- "find their email" → `waalaxy_act(op="request_email", prospect_id="...")` (spends 1 Waalaxy email finder credit, given back if nothing is found), then `waalaxy(op="email_search", prospect_id="...")`; credits left: `waalaxy(op="credits")`
- "import the people who liked this post" → `waalaxy_act(op="import_from_linkedin", kind="post_reactions", url="...", quantity=200, prospect_list_id="...")`, follow with `waalaxy(op="current_import")`

## note — pitfalls & limits

- limits per Waalaxy account: 60 requests/min, bulk writes (import, move, do-not-contact, delete, add to campaign) 30/hour, 20 campaigns and 20 cloud imports a day, one import at a time, email finder 20/min and 300/day. A short wait is retried by the connector; a long one comes back as an error with the wait in seconds
- **importing answers 200 even if ALL the prospects failed**: read `failed` in the receipt (`{api, total, imported, enrolled, failed: [{index, url, code, message}], items: [{index, url, status, prospect_id}]}`). Frequent codes: `duplicated_prospect` (pass `move_duplicates=true` or `allow_duplicates=true`), `max_limit_crm` (the plan's CRM quota), `already_in_campaign`, `prospect_does_not_match_preconditions`
- `waalaxy(op="lists"|"campaigns")` and `waalaxy_act(op="import_prospects")` fall back to Waalaxy's older routes below the Advanced plan (`"api": "legacy"` in the answer); every other op says the plan is needed
- `delete_list` deletes the list AND its prospects; `delete_prospects` too; `archive_campaign` can never be undone; `replace_working_settings` replaces every day (a day left out becomes a day off) — use `dry_run=true` to see the current state first
- the historical tools `waalaxy_prospect_list`, `waalaxy_campaign` and `waalaxy_prospect(op="add")` are still served (older routes, any plan); `waalaxy_prospect` keeps fields the newer import drops (phone numbers, region, birthday, overwrite flags)
- Waalaxy enriches a profile from LinkedIn on import (headline, region, company…): what you pass is mostly for what LinkedIn does not have (email)
