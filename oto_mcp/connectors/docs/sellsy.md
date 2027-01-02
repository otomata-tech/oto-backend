## prerequisite — connect with Sellsy

On the connector card, click **Connect**: Sellsy's sign-in page opens (single sign-on included), you consent, and you come back to oto connected. Choose the level first: **Personal** (calls act as you), or **Org** / **Team** for an admin connecting the company's Sellsy account for everyone. Nothing to create or paste on the Sellsy side.

A connection set for a **team** or the **organization** gives its members what the person who signs in sees in Sellsy. Removing the connection here leaves the authorization at Sellsy: an administrator of the Sellsy account removes the integration there, among the account's connected applications.

The calls carry the rights of the Sellsy user who signed in: a missing right shows up as an `HTTP 403` refusal at call time. An admin of the Sellsy account is the safest choice for an org-level connection.

A connection unused for **60 days** expires (Sellsy's refresh token lifetime): the card then says to reconnect. The Sellsy account's administrators can see and suspend the oto integration in Sellsy at any time.

**Without "Connect"** (the instance's Sellsy app is not set up, or for a connection made before): **Use your own key instead** takes a **personal** API V2 access — in Sellsy, **Settings → Developer portal → API V2 → create an access**, type *personal*, then paste its **Client ID** and **Client Secret** (shown only once). Tick the rights (scopes) the agent will need.

byo only: a Sellsy account belongs to a company, there is no key shared by oto.

## usage — CRM and invoicing in the same conversation

Sellsy holds both ends: who the clients are, and what they are invoiced.
- "which companies were created this month?" → `sellsy_third_party` (op `search`)
- "who is Acme for us?" → `sellsy_search` (full text, all objects)
- "where does the pipeline stand?" → `sellsy_opportunity`, then op `move` to change step
- "list the unpaid invoices" → `sellsy_document` (kind `invoice`, op `search`, filter `status`)
- "make a quote for this client" → `sellsy_document` (kind `estimate`, op `create`) — it is born as a draft
- "which items are in the catalog?" → `sellsy_item`; "the VAT rates, the staff members" → `sellsy_ref`

Identifiers (pipeline step, tax, staff member, custom field) are read with `sellsy_ref` — never guess them.

## note — writing without breaking things

Two reflexes are worth knowing before letting the agent write.

**Dry run.** `op="create"` accepts `dry_run=true`: Sellsy validates the body and persists nothing. Useful before a serial creation, since required fields vary from one account to another (numbering, custom fields).

**Validating is irreversible.** A created document is a draft; `op="validate"` on an invoice or a credit note freezes its number and makes it accounting-relevant. Reserve it for a human decision. A quote, by contrast, simply changes state (`op="status"`).

Sellsy quotas are counted per second, minute, day and month **for the whole Sellsy account, shared by every integration connected to it**, and **every request counts, even in error**: prefer `filters` + `fields` over a wide `all_pages`. When Sellsy answers `429`, oto waits and retries on its own (until the next second or minute, 65 s at most per request); an exhausted **day** or **month** quota is not retried — the error says which, and nothing can succeed before it resets. A `502`/`503`/`504` is retried on reads only, never on a creation.
