## prerequisite — a skipcall api key

in Skipcall, open **Settings → API keys**, create a key (`sc_…`), choose the workspaces it reaches and its access (read-only or read-write), copy it, then paste it into oto. Reference: [Skipcall API](https://docs.skipcall.app/api-reference/introduction).
- the API is included in every Skipcall plan
- a **read-only** key refuses every write (403); a key reaching **several workspaces** names one in `workspace_id` to create a contact, a task or a sequence
- revoking the key in Skipcall cuts the connector (401)
- your own key only: no shared oto key — these are your own calls and contacts
- the "test connection" button reads the key itself (`get_me`): no side effect

## usage — contacts, call lists, call results

`skipcall` reads, `skipcall_act` acts; each call names its function in `op`.

- "what does this key reach" → `skipcall(op="get_me")`
- "our call lists" → `skipcall(op="list_sequences", limit=100)`; "how did this campaign go" → `skipcall(op="get_sequence_stats", sequence_id=…)`
- "who answered in this list" → `skipcall(op="list_sequence_contacts", sequence_id=…, status="CONNECTED")`
- "calls this week" → `skipcall(op="list_calls", filters={"createdAt": {"op": "between", "from": "2026-12-14", "to": "2026-12-18"}})`
- "what was said" → `skipcall(op="get_call_transcription", call_id=…)`, or many at once `skipcall(op="list_call_summaries", started_after="2026-12-14")`
- "calls mentioning a competitor" → `skipcall(op="search_calls", query="…")`
- "the team's figures this month" → `skipcall(op="get_team_performance", started_after="2026-12-01")`
- "load these prospects into a call list" → `skipcall_act(op="upsert_contacts", contacts=[{"firstName": "…", "lastName": "…", "phoneNumbers": ["+33…"], "sequenceId": "…"}])`, then `skipcall(op="get_contacts_bulk_job", job_id=…)`
- "meeting booked" → `skipcall_act(op="tag_sequence_contact", sequence_id=…, contact_id=…, tag_ids=[<id from list_tags>])`
- "call her back Monday" → `skipcall_act(op="create_task", scheduled_at="2026-12-21T10:00:00+01:00", contact_ids=[…])`

## note — pages, limits and what is not served

- ⚠️ **`remove_sequence_contacts` drops the contacts' result tags** in that sequence (confirmation asked)
- ⚠️ `update_contact` with `phone_numbers` **replaces all** the contact's numbers: read it with `get_contact` first
- nothing here dials or sends an SMS: a rep runs the sequence in Skipcall
- **pages**: `page` from 1, `totalPages` in the answer
- rate limit: **100 requests a minute** per organization (1,000 on Expert), **30** on calls lists, searches and summaries, **10** on bulk calls; summaries and searches cover **90 days** at most
- bulk jobs run one at a time per organization: read the job until `DONE`
- calls, transcriptions and contacts carry **personal data**: read only what the task needs
- not served: call audio (recordings, voicemail clips), SMS, deletes, tag and custom-field administration — done in the Skipcall app
- derived from the public Skipcall API reference, never exercised with a real key
