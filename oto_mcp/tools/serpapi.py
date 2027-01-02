"""SerpApi — multi-engine search (full scope of the SerpApi API).

Wraps `oto.tools.serpapi.SerpAPIClient`. A generic `serpapi_search` tool
reaches **any SerpApi engine** (all Google verticals + Bing,
DuckDuckGo, Yahoo, Baidu, Yandex, YouTube, Walmart, Amazon, eBay, Home Depot,
Apple App Store, Yelp, Naver, TripAdvisor, Brave, google_trends/finance/flights/
hotels/events/play…).

**Consolidated surface (ADR 0047 §Amendment applied to a connector)**: the
engine is an **`engine=` axis**, not one tool per engine — bing / youtube /
walmart / amazon / ebay / google_events share exactly the same
parameters (`query`, `country`, `language`, `location`, `page`, `count`,
`domain`), only their native NAMES differ, and `serpapi_search` translates them.
`serpapi_jobs` carries the business object "job posting" (op=search|details).
Verticals whose contract is NOT a keyword search remain separate tools —
their parameters do not overlap with the others':
`serpapi_google_trends` (data_type/date), `serpapi_google_finance` (window),
`serpapi_google_flights` (departure_id/arrival_id/dates, no `query`),
`serpapi_google_hotels` (check_in/check_out/adults).

⚠️ **An EMPTY result is never served again from a cache** (usage signal #456,
2026-08-27): SerpApi memorized zero-result answers for an hour —
and so did the Cloudflare edge cache in front of it — which turned a
momentary absence into a PERMANENT and false absence. On a connector that serves
as an activity indicator ("a company that is hiring is growing"), a frozen zero
is indistinguishable from a real absence, and a campaign that processes each row only
once has no way to recover. The guarantee is carried by the oto-core client
(`_empty_must_be_fresh`): a stale empty is redone by forcing
`no_cache`, a NON-empty keeps the right to the cache. It holds wherever the results
array is named — always for `serpapi_jobs`, on `results_key=` for
`serpapi_search`.

Key resolved per call via `access.resolve_api_key("serpapi")`: the caller's key
(`/account`), their team's or their org's, otherwise the platform key for who was granted
it, or for everyone on an instance that keeps it open (`OTO_CLES_PLATEFORME_OUVERTES`).
Without any, the call is refused with the link to the connector's card. Why SerpApi in addition
to Serper: SerpApi has dedicated engines that Serper does not (jobs, trends, finance,
flights, hotels, marketplaces…).
"""
from __future__ import annotations

from typing import Literal, Optional

from fastmcp import FastMCP
from ..mcp_errors import McpError
from mcp.types import ErrorData, INVALID_PARAMS

from .. import access, session_org, url_perimeter

# No `verify` probe here (otomata-tech/oto#69): the WHOLE SerpApi API
# authenticates by `api_key` in the QUERY STRING, with no alternative (confirmed in
# the account docs AND in `SerpAPIClient._request`, which does the same for
# the search itself) — `tests/test_no_secrets_in_query_string.py` forbids it
# rightly (#284: a key in a URL ends up in proxy logs and upstream history).
# No compliant call = no probe, see the rule set in the issue.

# --- translation of shared params to each engine's native name -----------------
# Only engines that DIVERGE from the Google/SerpApi convention are listed;
# any engine absent uses `_DEFAULT_PARAMS` (q / gl / hl / location), which
# covers google_events and all the google verticals.
_ENGINE_PARAMS: dict[str, dict[str, str]] = {
    "bing": {"query": "q", "country": "cc", "language": "setlang", "count": "count"},
    "youtube": {"query": "search_query", "country": "gl", "language": "hl"},
    "walmart": {"query": "query", "page": "page"},
    "amazon": {"query": "k", "domain": "amazon_domain", "page": "page"},
    "ebay": {"query": "_nkw", "domain": "ebay_domain", "page": "_pgn"},
}
_DEFAULT_PARAMS: dict[str, str] = {
    "query": "q", "country": "gl", "language": "hl", "location": "location",
}
# Historical defaults of the former typed tools — kept identical per engine.
_ENGINE_DEFAULTS: dict[str, dict] = {
    "bing": {"count": 10},
    "walmart": {"page": 1},
    "amazon": {"domain": "amazon.com", "page": 1},
    "ebay": {"domain": "ebay.com", "page": 1},
}
_SHARED_ORDER = ("query", "country", "language", "location", "page", "count", "domain")


def register(mcp: FastMCP) -> None:
    from oto.tools.serpapi.client import SerpAPIClient

    def _client() -> tuple[SerpAPIClient, bool]:
        key, is_platform = access.resolve_api_key("serpapi")
        return SerpAPIClient(api_key=key), is_platform

    def _run(method: str, **kwargs) -> dict:
        """Resolve the key, call the client method, count platform usage."""
        client, is_platform = _client()
        result = getattr(client, method)(**kwargs)
        if is_platform:
            session_org.note_call_trace(units=1)
        return result

    def _bad(msg: str) -> McpError:
        return McpError(ErrorData(code=INVALID_PARAMS, message=msg))

    def _need(value, name: str, op: str):
        """Mandatory argument for THIS op — actionable error, never a fallback."""
        if value is None:
            raise _bad(f"op='{op}' requires {name}")
        return value

    def _shared_params(engine: str, **supplied) -> dict:
        """Translate the shared arguments into the native names of `engine`.

        An argument with no known equivalent for this engine is REFUSED (never
        sent under a guessed name: a badly named filter would be silently
        ignored by SerpApi and would return a wrong result without an error).
        """
        spec = _ENGINE_PARAMS.get(engine, _DEFAULT_PARAMS)
        defaults = _ENGINE_DEFAULTS.get(engine, {})
        out: dict = {}
        for name in _SHARED_ORDER:
            value = supplied.get(name)
            if value is None:
                value = defaults.get(name)
            if value is None:
                continue
            native = spec.get(name)
            if native is None:
                raise _bad(
                    f"`{name}` has no known equivalent for engine='{engine}' — "
                    f"pass it in `params` under the name this engine expects "
                    f"(see serpapi.com).")
            out[native] = value
        return out

    # --- search: the full scope, one engine per call -------------------------
    @mcp.tool()
    def serpapi_search(
        engine: str,
        query: Optional[str] = None,
        country: Optional[str] = None,
        language: Optional[str] = None,
        location: Optional[str] = None,
        page: Optional[int] = None,
        count: Optional[int] = None,
        domain: Optional[str] = None,
        params: Optional[dict] = None,
        max_results: Optional[int] = None,
        results_key: Optional[str] = None,
    ) -> dict:
        """SerpApi search — reach ANY SerpApi engine through the `engine=` axis.

        The shared arguments (`query`, `country`, `language`, `location`, `page`,
        `count`, `domain`) are translated into each engine's own parameter names;
        `params` stays the raw escape hatch for anything else (and for engines
        with no shortcut). Returns the raw SerpApi JSON payload. Under a project
        with `excluded_url_prefixes`, matching results are dropped and counted.

        Engines with a mapped shortcut (native `query` name in parentheses):

        - **bing** (`q`) — Bing web search. Returns 'organic_results'.
          `country` = market/country code (Bing `cc`, e.g. "us", "fr"),
          `language` = UI language (Bing `setlang`), `count` = number of results
          (default 10).
        - **youtube** (`search_query`) — YouTube search: videos, channels,
          playlists for a query. `language` = interface language (`hl`),
          `country` = country code (`gl`).
        - **walmart** (`query`) — Walmart product search. Returns
          'organic_results' (products with price, rating, seller). `page` =
          result page (default 1).
        - **amazon** (`k`) — Amazon product search. Returns 'organic_results'
          (products, price, rating, ASIN). `domain` = Amazon domain, e.g.
          "amazon.com", "amazon.fr" (default "amazon.com"); `page` = result page.
        - **ebay** (`_nkw`) — eBay product search. Returns 'organic_results'
          (listings, price, condition, shipping). `domain` = eBay domain, e.g.
          "ebay.com", "ebay.fr" (default "ebay.com"); `page` = result page
          (eBay `_pgn`).
        - **google_events** (`q`) — Google Events: local/online events for a
          query, e.g. "tech conferences in Paris". `location` = geographic
          location (e.g. "Paris, France"), `language` = interface language
          (`hl`), `country` = country code (`gl`).
        - **any other engine** — Google/SerpApi convention: `query`→`q`,
          `country`→`gl`, `language`→`hl`, `location`→`location`.
          `page`/`count`/`domain` have no portable equivalent: on an engine
          without a shortcut they are REFUSED rather than silently sent under a
          guessed name — pass them in `params` under the name that engine expects.

        Dedicated tools cover the verticals whose contract is NOT a keyword
        search: `serpapi_jobs` (Google Jobs), `serpapi_google_trends`,
        `serpapi_google_finance`, `serpapi_google_flights`,
        `serpapi_google_hotels`. They stay reachable here via `engine=` + `params=`.

        Args:
            engine: SerpApi engine id. Common values —
                Google verticals: google, google_images, google_news, google_maps,
                google_local, google_videos, google_shopping, google_scholar,
                google_patents, google_lens, google_autocomplete, google_trends,
                google_finance, google_flights, google_hotels, google_events,
                google_play, google_jobs, google_reverse_image, google_ai_overview.
                Other engines: bing, duckduckgo, yahoo, baidu, yandex, brave,
                youtube, ebay, walmart, amazon, home_depot, apple_app_store, yelp,
                naver, tripadvisor.
            query: search query, mapped to the engine's own query parameter.
            country: country/market restriction, mapped per engine.
            language: interface/UI language, mapped per engine.
            location: geographic location (e.g. "Paris, France").
            page: result page — walmart, amazon, ebay.
            count: number of results — bing.
            domain: marketplace domain — amazon, ebay.
            params: engine-specific params, e.g. {"q": "pizza", "gl": "us", "hl": "en"}.
                See serpapi.com docs for each engine's parameters. Merged LAST:
                a key given here overrides the value derived from the arguments above.
            max_results: with `results_key`, auto-paginate up to this many. No-op
                if the engine returns no `serpapi_pagination.next_page_token`.
            results_key: result array to paginate/cap (e.g. "organic_results").
                Naming it also buys the empty-result freshness guarantee: an
                empty array is then re-issued rather than served from cache, and
                the payload gains an `oto_freshness` block (`age_seconds`,
                `refetched`). Without it the payload passes through untouched —
                the client will not guess which array carries the answer.
        """
        payload = _shared_params(
            engine, query=query, country=country, language=language,
            location=location, page=page, count=count, domain=domain)
        payload.update(params or {})
        return url_perimeter.filter_results(
            _run("search", engine=engine, params=payload,
                 max_results=max_results, results_key=results_key),
            url_perimeter.perimeter_of_call())

    # --- job postings (Google Jobs) ------------------------------------------
    @mcp.tool()
    def serpapi_jobs(
        op: Literal["search", "details"] = "search",
        query: Optional[str] = None,
        company: Optional[str] = None,
        location: Optional[str] = None,
        country: Optional[str] = None,
        language: str = "en",
        max_results: int = 50,
        no_cache: bool = False,
        job_id: Optional[str] = None,
    ) -> dict:
        """Google Jobs — live job postings (job-board sourcing).

        `op` :
        - **"search"** (default) : search Google Jobs for live job postings.
          Returns the SerpApi payload incl. `jobs_results` (each with a `job_id`
          usable in op="details") and an `oto_freshness` block — `age_seconds`
          (how old the answer actually is: ~0 = just scraped, a large value = a
          cache served it) and `refetched` (whether a stale empty was re-issued
          for you). **An empty `jobs_results` is always freshly observed**, so a
          zero here can be read as a real absence of postings.
        - **"details"** : fetch the full detail of one job posting by its Google
          Jobs `job_id` (apply options, full description) — `job_id` comes from
          op="search".

        Args:
            op: search (default) | details.
            query: op="search" — free-text job query, e.g. "data engineer Paris",
                "senior python remote". Preferred for general sourcing.
            company: op="search" — shortcut: if `query` is omitted, searches
                "<company> jobs".
            location: op="search" — e.g. "Paris, France".
            country: op="search" — 2-letter code, e.g. "fr", "us" (Google `gl`).
            language: op="search" — language code (Google `hl`).
            max_results: op="search" — max postings (pagination handled).
            no_cache: op="search" — force a fresh scrape even when the answer is
                NOT empty (slower: 5-20 s instead of ~0 s). You do NOT need it to
                trust a zero — an empty result is never served from cache.
            job_id: op="details" — Google Jobs job id, from op="search".
        """
        if op == "search":
            if query is None and company is None:
                raise _bad("op='search' requires query or company")
            return _run(
                "search_jobs", query=query, company=company, location=location,
                country=country, language=language, max_results=max_results,
                no_cache=no_cache)

        if op == "details":
            return _run("get_job_details", job_id=_need(job_id, "job_id", op))

        raise _bad("op must be 'search' or 'details'")

    # --- verticals with their own contract (disjoint params, not mergeable) --
    @mcp.tool()
    def serpapi_google_trends(
        query: str,
        data_type: str = "TIMESERIES",
        country: Optional[str] = None,
        date: Optional[str] = None,
    ) -> dict:
        """Google Trends via SerpApi — interest over time / by region for a term.

        Args:
            query: term(s), comma-separated for comparison (Trends `q`).
            data_type: TIMESERIES (interest over time), GEO_MAP (by region),
                RELATED_QUERIES, RELATED_TOPICS.
            country: geo restriction (e.g. "US", "FR"); omit for worldwide.
            date: time range, e.g. "today 12-m", "2021-01-01 2021-12-31".
        """
        params: dict = {"q": query, "data_type": data_type}
        if country:
            params["geo"] = country
        if date:
            params["date"] = date
        return _run("search", engine="google_trends", params=params)

    @mcp.tool()
    def serpapi_google_finance(query: str, window: Optional[str] = None) -> dict:
        """Google Finance via SerpApi — quote/markets for a ticker or symbol.

        Args:
            query: ticker, e.g. "GOOGL:NASDAQ", "BTC-USD" (Finance `q`).
            window: chart range, e.g. "1D", "5D", "1M", "6M", "1Y", "5Y", "MAX".
        """
        params: dict = {"q": query}
        if window:
            params["window"] = window
        return _run("search", engine="google_finance", params=params)

    @mcp.tool()
    def serpapi_google_flights(
        departure_id: str,
        arrival_id: str,
        outbound_date: str,
        return_date: Optional[str] = None,
        currency: str = "USD",
        country: Optional[str] = None,
    ) -> dict:
        """Google Flights via SerpApi — flight options between two airports.

        Args:
            departure_id: origin airport/city code, e.g. "CDG", "PAR".
            arrival_id: destination code, e.g. "JFK", "NYC".
            outbound_date: YYYY-MM-DD.
            return_date: YYYY-MM-DD for round-trip; omit for one-way (set type=2).
            currency: ISO currency, e.g. "USD", "EUR".
            country: country code (`gl`).
        """
        params: dict = {
            "departure_id": departure_id, "arrival_id": arrival_id,
            "outbound_date": outbound_date, "currency": currency,
        }
        if return_date:
            params["return_date"] = return_date
        else:
            params["type"] = 2  # one-way
        if country:
            params["gl"] = country
        return _run("search", engine="google_flights", params=params)

    @mcp.tool()
    def serpapi_google_hotels(
        query: str,
        check_in_date: str,
        check_out_date: str,
        adults: int = 2,
        currency: str = "USD",
        country: Optional[str] = None,
    ) -> dict:
        """Google Hotels via SerpApi — hotel/property options for a destination.

        Args:
            query: destination/search, e.g. "Paris hotels" (Hotels `q`).
            check_in_date: YYYY-MM-DD.
            check_out_date: YYYY-MM-DD.
            adults: number of adults.
            currency: ISO currency.
            country: country code (`gl`).
        """
        params: dict = {
            "q": query, "check_in_date": check_in_date,
            "check_out_date": check_out_date, "adults": adults, "currency": currency,
        }
        if country:
            params["gl"] = country
        return _run("search", engine="google_hotels", params=params)
