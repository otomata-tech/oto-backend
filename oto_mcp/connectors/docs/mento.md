## prerequisite — a mento.cc account

oto reads **your own** mento.cc account: you sign in with mento and authorize oto.

- the account must be active (access granted after the waiting list) and the current terms of use accepted on [me.mento.cc](https://me.mento.cc)
- oto sees what **you** see: your personal meetings and those of the teams you belong to
- read-only (`read:recordings`): nothing is renamed, tagged, shared or deleted
- the connection lasts until you remove it or mento.cc revokes it; if it lapses, the card says « reconnect »

## setup — the application and the callback URL

operator only. Register oto as an application (traditional web application) at the mento.cc sign-in provider, with the scopes `openid`, `offline_access` and `read:recordings` and access to the API resource `https://mento.cc/api`. Declare this redirect URI for the application, byte for byte:

{{callback:/api/mento/oauth/callback}}

then a platform admin sets the two values, once per base: `POST /api/admin/connectors/settings`, one call per value, in the JSON body — never in the address, in a command's arguments or in a conversation with an agent:

- `{"op": "set", "connector": "mento", "key": "client_id", "value": "…"}`
- `{"op": "set", "connector": "mento", "key": "client_secret", "value": "…"}`

until they are set, the card stays visible and « connect » refuses **naming the missing key**. `client_secret` is a real secret: never returned by an API, never logged. Each instance has its own callback URL — declare each one.

## usage — meetings, search, transcripts

- `mento(op="list_meetings")` — the meetings you see, latest first; filters `from` / `to` (days, YYYY-MM-DD, `to` excluded), `participant`, `team`, `tag`, `has` / `lacks`; meetings to finalise: `has="transcript", lacks="headline"`
- `op="search_meetings", q="…"` — looks in the transcripts (web search syntax: words, `"exact phrase"`, `or`, `-excluded`) and in titles and headlines; each item carries the matching passages
- `op="get_meeting", id=…` — one meeting, with how it was transcribed and its minutes
- `op="get_transcript", id=…` — the transcript, whole or a slice (`from` / `to` as seconds, mm:ss or hh:mm:ss)
- `op="get_me"` — the account the sign-in acts as

lists and searches answer `{items, next_cursor, pages}`, 50 meetings a page; `cursor=next_cursor` reads the next one, `all_pages=true` follows up to 5 pages. An argument an op does not read is refused, never dropped.

by default the lists are tightened: each meeting's headline keeps its title and summary; its author and date come with `get_meeting`. `full=True` returns each meeting as mento.cc sends it.

## note — what is not here

no minutes text, no shares, no exports, no audio file, no writing (title, tags, headline, minutes): the mento client and its own MCP server cover them.
