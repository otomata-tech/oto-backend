## prerequisite — a Companies House REST API key (free)

the UK register of companies answers with a free key. The platform key serves every org; an org that runs large batches sets its own, to get its own allowance.

- at developer.company-information.service.gov.uk: sign in, Your applications, Create an application (environment Live), then Create new key, type REST; paste the key here
- "test the connection" runs one search on a fixed name
- 600 requests per 5 minutes per key: the calls are paced, and a 429 is retried, then named `rate_limited`

## usage — find UK companies, then read who runs and owns them

one tool, `companies_house`, whose `op` is the function. Every op is a free read.

- "UK software companies in Manchester" → `companies_house(op="advanced_search_companies", sic_codes=["62012"], location="Manchester", company_status=["active"], size=500)`: `hits` is the total, advance `start_index` by `size` until it reaches `hits` (5,000 per call at most)
- "the company called Acme" → `companies_house(op="search_companies", q="Acme")`
- "its profile" → `companies_house(op="get_company", company_number="01234567")`: status, address, SIC codes, accounts and confirmation statement dates, `has_charges`, `has_insolvency_history`
- "its directors" → `op="list_officers", register_type="directors"`: current ones have no `resigned_on`
- "the director's other companies" → `op="get_officer_appointments", officer_id=…` (the id is in `links.officer.appointments` of an officer)
- "who owns it" → `op="list_persons_with_significant_control"`
- "what changed lately" → `op="list_filing_history", category=["officers"]` (or `capital`, `mortgage`, `accounts`)
- "its lenders" → `op="list_charges"`; "is it in liquidation" → `op="get_insolvency"`

## note — what the register holds, and what it does not

- a company number has 8 characters: keep the leading zeros (`00445790`), or the prefix (`SC`, `NI`, `OC`, `FC`…) and 6 digits; without them the register answers 404
- no headcount, no turnover: `accounts.last_accounts.type` (micro-entity, small, full, group) only hints at the size
- officers and owners carry the month and year of birth, never the day, and a service address
- no charge or no person with significant control = an empty list, and an unknown company number answers the same there: check `get_company` first (`has_charges`); no insolvency case or no PSC statement = the named refusal `no_insolvency` / `no_statement`, not an error
- filed documents (accounts PDF and XBRL) and the live stream of changes are not served by this connector
