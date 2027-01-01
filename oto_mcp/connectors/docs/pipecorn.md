## prerequisite — a Pipecorn API key

create a key in Pipecorn (Settings → API keys) and paste it into oto. Reference: [Pipecorn authentication](https://docs.pipecorn.com/essentials/authentication).
- a **test key** (`pc_test_…`) answers every lookup with sample data and spends nothing: a good way to try the connector before your live key
- your own key: every lookup spends **your** Pipecorn credits; each organization or person sets its own key

## usage — a phone, an email, a profile, a company

- a lookup is **asynchronous**: `pipecorn(...)` submits it and answers at once with an `enrichment_id`; `pipecorn(op="result", enrichment_id=…, find=[…])` reads it (free) — `done: false` while Pipecorn is still looking, read again a few seconds later (usually under a minute)
- "find Jane's mobile" → `pipecorn(find=["phone"], linkedin_url="https://www.linkedin.com/in/jane-doe/", phone_type="mobile")`, then `op="result"`
- "her work email" → `pipecorn(find=["email"], linkedin_url=…)`, or without a profile `pipecorn(find=["email"], firstname="Jane", lastname="Doe", domain="acme.com")`
- both at once → `find=["email", "phone"]`: one lookup, each result billed when found
- phones from some countries only → `phone_country_codes=["FR", "BE"]`
- "how many credits are left?" → `pipecorn(op="credits")`: `credits.enrichment` is what lookups spend
- "what does Jane do now?" → `pipecorn(op="person", linkedin_url=…)`: current title and company (with its domain), past positions, tenure — no email nor phone
- "tell me about acme.com" → `pipecorn(op="company", domain="acme.com")`: industry, headcount and its growth, department headcount, revenue range, headquarters, funding, web traffic
- "what does acme.com run?" → `pipecorn(op="stack", domain="acme.com")`: technologies with a confidence
- "is acme.com hiring salespeople in France?" → `pipecorn(op="jobs", domain="acme.com", job_title_keywords=["sales"], job_country_codes=["FR"], limit=20)`: open postings with their hiring team — billed per job, so bound `limit`
- "who works in sales at Acme?" → `pipecorn(op="people", company_linkedin_url="https://www.linkedin.com/company/acme/", job_titles=["sales"], limit=20)`: a search in Pipecorn's people database, answered at once with a `search_id`; `pipecorn(op="people_result", search_id=…)` reads the people (free) — full names, current titles, LinkedIn profiles, never an email nor a phone. It needs the company's LinkedIn page (not its domain) and at least one people filter (`job_titles`, `seniority_levels`, `functions`, locations)
- "how many CFOs in France?" → `pipecorn(op="people_preview", job_titles=["cfo"], included_locations=["country:fr"])`: the count and 25 of them, at once, free
- "SaaS companies of 51 to 200 people in France" → `pipecorn(op="companies", keyword="saas", company_size=["51-200"], included_locations=["country:fr"], limit=100)`: an import from Pipecorn's companies database, answered at once with a `list_id`; `pipecorn(op="companies_result", list_id=…)` reads the companies (free) — name, website, domain, LinkedIn page, industry, location, headcount. French NAF codes work too: `naf_codes=["62.01Z"]`
- "how many?" first → `pipecorn(op="companies_preview", …same filters…)`: the count and 25 of them, at once, free
- "VPs of sales in France, as my persona says" → `pipecorn_act(op="create_search", persona_id=…, included_locations=["country:fr"], max_people=50)`: CREATES a people search on your Pipecorn account by the full set of database filters (titles or a persona, names, locations, industries, current companies, functions, seniorities, tenure, company sizes, keyword), answered with a `search_id`; read it with `op="people_result"` — each person carries the `lead_id` the status update takes
- "my searches / lists / personas" → `pipecorn(op="searches")` (`enriched=False`: all of them), `op="lists"`, `op="personas"`, `op="persona", persona_id=…` — free, paged with `per_page` and `cursor`
- change them with `pipecorn_act`: `op="create_search"` (above), `op="update_lead_status"` (qualify or disqualify leads of a search, with a `reason`), `op="delete_search"`, `op="create_list"` (companies by name, domain, country or LinkedIn page; read with `op="companies_result"`), `op="update_list"` (append companies), `op="create_persona"`, `op="update_persona"` (what you give replaces), `op="delete_persona"`
- a call list, all on Pipecorn: companies (`op="companies"`) → each one's LinkedIn page → its people (`op="people"`) → each person's mobile (`find=["phone"]`, `phone_type="mobile"`) — only the mobiles found are billed
- for the people at a company, prefer `waterfall_people`: Pipecorn's people database is its first step, submitted and read for you, then the other sources
- for a contact, prefer the waterfalls: Pipecorn is the first step of `waterfall_phone` and `waterfall_email` (submitted and read for you, up to 20 s, then your other providers), and a step of `waterfall_person`, `waterfall_company`, `waterfall_tech`. Their table modes (`op="update_rows"`) leave the asynchronous phone and email lookups out

## note — what can mislead

- you pay **per result found**, in Pipecorn credits: 3 a work email, 30 a phone (only a **mobile**), 1 a profile or a company, 1 per job posting; a technology stack is 3 per request, found or not. A miss costs nothing. A contact lookup is billed when it finishes; `pipecorn_credits` says what a lookup cost, and reading a result again costs nothing more
- in `waterfall_email` and `waterfall_phone`, a Pipecorn lookup still running after its 20 s is read once more at the end: an email or a mobile it finds is **billed even if another provider found first**
- a **third party's personal email** is never looked up: `find=["personal_email"]` is refused, whatever the key; the profile, company and job lookups come without any email or phone
- the people searches (`op="people"`, `"people_result"`, `"people_preview"`) and the company searches (`op="companies"`, `"companies_result"`, `"companies_preview"`) spend **no credit**: they draw on your Pipecorn plan's extraction and import limits, the previews on nothing
- the account's searches, lists and personas (`op="searches"`, `"lists"`, `"personas"`, `"persona"` and every `pipecorn_act` op) always need **your own** Pipecorn key: they belong to the account behind the key. They spend **no credit** (a list's matching and `create_search` draw on the plan's import and extraction limits); `create_search` extracts 25 people unless you set `max_people`, 500 at most: each person draws one unit of your plan's daily extraction quota — check the count first with `op="people_preview"`, free
- the profile, technology and job lookups need **your own** Pipecorn key; the company lookup and the searches too, unless this instance serves them on its shared key
- pass the same `find` to `op="result"` as to the submission: only what was asked is counted
- a lookup can end `failed` when the credits ran out while it ran: nothing found, nothing billed
- a miss is **not an error**: empty fields, `phone_status: "not_found"`
- a number comes back as Pipecorn writes it, with or without its `+`: no country is guessed for it
- `phone_type="mobile"` keeps looking until a provider has a mobile and drops landlines; without it, a landline can come back, unbilled
- a number your Pipecorn workspace suppressed comes back as the text `"Contacts not shared"`, not a number
- a lookup is **never retried** automatically
