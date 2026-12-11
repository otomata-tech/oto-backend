## prerequisite — an onoff business api key

in the Onoff **B2B Console**, an admin opens **Integrations → API keys**, creates a key and copies it, then pastes it into oto. Reference: [Onoff Business API](https://docs.onoffbusiness.com/api/introduction).
- the API is offered on the **MAX plan** only
- one key acts on the **whole organization**: every member, number, call, SMS and contact
- up to 10 keys per organization; deleting one frees a slot (the connector then answers 401)
- your own key only: no shared oto key — these are your own calls and texts
- the "test connection" button lists the call tags: no side effect

## usage — calls, transcriptions, SMS, contacts

`onoff` reads, `onoff_act` acts; each call names its function in `op`.

- "who are our members" → `onoff(op="list_members", limit=100)`: each `id` is the `member_id` the calls, SMS and contacts are read by
- "Jane's calls last week" → `onoff(op="list_calls", member_id=<id>, start_date="2026-12-01", end_date="2026-12-07")`
- "what was said on this call" → `onoff(op="get_call", call_id=<id from list_calls>)`: note, tags, and when Onoff's AI ran, `callTranscription` (summary, who said what, action items) and `callEvaluation`
- "her texts this week" → `onoff(op="list_messages", member_id=…, start_date=…, end_date=…)`, then `onoff(op="list_thread_messages", thread_id=<threadIdRef>, member_id=…)` for one conversation
- "who is +33…" → `onoff(op="list_contacts", member_id=…, search="+33…")`
- "missed calls in November" → `onoff(op="get_statistics", start_date="2026-11-01", end_date="2026-12-01", timezone="Europe/Paris")`
- "add this contact to Jane's phone" → `onoff_act(op="create_contact", member_id=…, first_name="…", phone_numbers=[{"type": "mobile", "phoneNumber": "+33…"}])`
- "new call tag" → `onoff_act(op="create_call_tag", tag_name="Urgent", tag_color="#FF0000")`

## note — members, pages and limits

- ⚠️ **`update_contact` replaces the contact's phone numbers** with those given: read it with `get_contact` first and send back what must stay
- calls, SMS and contacts belong to **one member**: `member_id` is required
- **pages**: lists answer `nextOffset`, passed back as `offset`; for SMS, the last item's `nextOffset`
- dates are `YYYY-MM-DD`
- calls, transcriptions, SMS and contacts carry **personal data**: read only what the task needs
- rate limit: **2 requests per second, bursts of 4** (429 above)
- not served: recordings, voicemails and the monthly report (pre-signed links), sending an SMS or placing a call (no API for it), member, number and department management, deleting contacts or tags — done in the Onoff app or the B2B Console
