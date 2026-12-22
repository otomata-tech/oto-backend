## prerequisite — a metricool user token

in Metricool, open **Account settings → API** and copy the **user token**, then paste it into oto. Reference: [Metricool API guide](https://help.metricool.com/basic-guide-for-api-integration-r97af.md).
- the API is on the **Advanced and Custom plans** only: on another plan, Metricool answers 403
- one token per **account**: it opens every brand the account owns or is shared on, read and write, and cannot be narrowed
- regenerating the token in Metricool revokes the old one (the connector then answers 401)
- your own token only: no shared oto token — the brands and networks are your own
- the "test connection" button reads the token's account: no side effect

## usage — brands, planner, statistics

`metricool` reads (and copies a media into Metricool, `prepare_media`), `metricool_act` schedules, reschedules and deletes posts; each call names its function in `op`. Every function but `get_account` takes the account's `user_id`, and most the brand's `blog_id`.

- "which brands do I have" → `metricool(op="get_account")` for the `userId`, then `metricool(op="list_brands", user_id=<userId>)`: each brand's `id` is its `blog_id`, `networksData` its connected networks
- "what is planned in December" → `metricool(op="list_scheduled_posts", user_id=…, blog_id=…, start="2026-12-01T00:00:00", end="2026-12-31T23:59:59", timezone="Europe/Paris")`
- "when should I post on Instagram" → `metricool(op="get_best_times", user_id=…, blog_id=…, network="instagram")`
- "how many followers did we gain in November" → `metricool(op="get_metric_total", user_id=…, blog_id=…, network="instagram", subject="account", metric="followers_gained", from="2026-11-01T00:00:00", to="2026-11-30T23:59:59")`; `get_metric_timeline` gives the series day by day
- "how did our LinkedIn posts perform" → `metricool(op="list_linkedin_posts", user_id=…, blog_id=…, from=…, to=…)`; `list_instagram_posts` for Instagram
- "schedule this post with this image" → `metricool(op="prepare_media", user_id=…, blog_id=…, url="https://…/visual.jpg")`, then `metricool_act(op="create_scheduled_post", user_id=…, blog_id=…, publication_date="2026-12-10T09:30:00", timezone="Europe/Paris", text="…", providers=[{"network": "linkedin"}], media=[<url from prepare_media>], auto_publish=true)`
- "move it to Friday" → `metricool_act(op="reschedule_post", user_id=…, blog_id=…, post_id=…, publication_date="…", timezone="Europe/Paris")`; `delete_scheduled_post` cancels it

## note — publishing, dates and limits

- ⚠️ **a post with `auto_publish` goes out to the public** on the chosen networks at its date; rescheduling it earlier publishes it earlier; `draft=true` keeps it in the planner only
- deleting a post that heads a thread deletes the whole thread; a post already published stays on the network
- **dates are local times without offset** (`2026-12-10T09:30:00`), read in `timezone` (IANA, `Europe/Paris`)
- **no pagination**: a `page.next` in an answer means more items — narrow the period
- the e-mails of a post's creator, its approval data and notes, and the picture addresses of published posts never come back
- not served: posts of Facebook, TikTok and X in the statistics (Metricool answers them as CSV files), competitors, hashtag tracker, approvals, brand management, reports, paid promotion of a post — done in the Metricool app
