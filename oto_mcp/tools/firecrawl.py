"""Firecrawl — read a web page the way a human sees it (firecrawl.dev).

Wraps `oto.tools.firecrawl.client.FirecrawlClient` (API v2). keyed `api_key`
(Bearer), byo-only (no platform key): each user/org connects THEIR account —
Firecrawl bills per credit.

Five gestures, from cheapest to most expensive:
- `firecrawl_map`: a site's URLs, without the content (scouting).
- `firecrawl_scrape`: ONE page as clean markdown (JS executed, nav stripped).
- `firecrawl_search`: web search + content of the results in one call.
- `firecrawl_crawl`: a whole domain — **asynchronous** (`firecrawl_crawl_status`).
- `firecrawl_extract`: structured data over N URLs — **asynchronous**.

Compared to its neighbors: `serper_scrape` returns a URL's raw HTML (cheaper, no
JS rendering), the `browser` connector reads pages behind a login. Firecrawl is
the path when you need clean markdown at the scale of a site.

Client calls are written out in plain form (`_client().scrape(…)`) and not dispatched
by name: that is what makes them verifiable by the version-skew probe.
"""
from __future__ import annotations

import re
from contextlib import contextmanager
from typing import Any, Optional
from urllib.parse import urlsplit

import requests
from fastmcp import FastMCP
from ..mcp_errors import McpError
from mcp.types import ErrorData, INVALID_PARAMS

from .. import access, egress, egress_transport, path_ids, travaux_lances, url_perimeter
from ..connectors import verify as connector_verify


def _bad(msg: str) -> McpError:
    return McpError(ErrorData(code=INVALID_PARAMS, message=msg))


#: Where the rest of a crawl is read: the `next` of an answer, `/v2/crawl/<id>?skip=<n>`.
_HOST = "api.firecrawl.dev"
#: A job's id (crawl, extraction): a UUID, the format Firecrawl documents for each.
_JOB_ID = re.compile(r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}", re.IGNORECASE)
_NEXT_PATH = re.compile(rf"/v2/crawl/(?i:{_JOB_ID.pattern})")


#: A crawl's address, the `url` its start returned: its id is the last segment.
_CRAWL = {_HOST: re.compile(r"/v2/crawl/([^/#]+)/?#")}


def _job(job_id: str, places=_CRAWL) -> str:
    """The job's id, which goes into the path of the call, or a refusal."""
    job_id = path_ids.written_in(job_id, places)
    if not _JOB_ID.fullmatch(job_id):
        raise _bad("`job_id`: not a Firecrawl job id (a UUID), not sent. Pass the `id` "
                   "the job's start returned, unchanged.")
    return job_id


def _next_slice(next_url: str) -> str:
    """`next_url` as it is SENT (prepared by `requests`, the only reading judged), or a
    refusal: https, this exact host, a crawl's own path."""
    try:
        sent = requests.Request("GET", next_url).prepare().url
        u = urlsplit(sent)
    except (requests.RequestException, ValueError):
        u = None
    if (u is None or u.scheme != "https" or u.netloc != _HOST
            or not _NEXT_PATH.fullmatch(u.path) or u.fragment):
        raise _bad("`next_url`: not the `next` of a crawl's answer "
                   f"(https://{_HOST}/v2/crawl/…), not read. Pass that value unchanged, "
                   "or `job_id` to read the crawl from its first page.")
    return sent


def _noter(job: Any) -> None:
    """A crawl or an extraction just started: who launched it."""
    travaux_lances.noter("firecrawl", job.get("id") if isinstance(job, dict) else None)


def _guarded(client):
    """The client on the guarded session, redirects not followed: a fixed public host,
    so no named exception (`egress.AUCUN`)."""
    egress_transport.pinned(client, connector="firecrawl", titulaire=egress.AUCUN)
    client.session.max_redirects = 0
    return client


def _upstream_message(e) -> str:
    status = e.status_code
    if status in (401, 403):
        return (f"Firecrawl rejected the API key (HTTP {status}) — check the key "
                "configured on this connector (Firecrawl: Dashboard → API Keys).")
    if status == 402:
        return ("Firecrawl: credits exhausted or plan insufficient (402) — top up "
                "the account, or reduce the scope (limit, formats).")
    if status == 404:
        return f"Firecrawl: resource not found (404) — check the job id. {e.body}"
    if status == 429:
        return "Firecrawl: too many requests (429) — retry in a moment."
    if status in (500, 502, 503, 504):
        return f"Firecrawl is temporarily unavailable (HTTP {status}) — retry later."
    return f"Firecrawl refused the request (HTTP {status}): {e.body}"


def _verify(fields: dict, config: dict | None = None) -> None:  # noqa: ARG001
    """"Test the connection" probe: a `map` of example.com, the cheapest
    authenticated call (no page rendering)."""
    from oto.tools.firecrawl.client import FirecrawlClient
    _guarded(FirecrawlClient(api_key=fields["key"])).map_site("https://example.com", limit=1)


def register(mcp: FastMCP) -> None:
    from oto.tools.common.errors import UpstreamHTTPError
    from oto.tools.firecrawl.client import FirecrawlClient

    connector_verify.register("firecrawl", _verify)

    def _client() -> FirecrawlClient:
        key, _ = access.resolve_api_key("firecrawl")
        return _guarded(FirecrawlClient(api_key=key))

    @contextmanager
    def _upstream():
        """Translate a Firecrawl refusal into an actionable tool error."""
        try:
            yield
        except ValueError as e:
            raise _bad(str(e))
        except UpstreamHTTPError as e:
            raise _bad(_upstream_message(e))
        except requests.TooManyRedirects:
            raise _bad("Firecrawl answered with a redirect, not followed — retry later.")

    # --- scouting -----------------------------------------------------------

    @mcp.tool()
    def firecrawl_map(
        url: str,
        search: Optional[str] = None,
        limit: Optional[int] = None,
        include_subdomains: Optional[bool] = None,
        sitemap: Optional[str] = None,
    ) -> dict:
        """List every URL of a site WITHOUT fetching page content — fast and cheap.

        Use this before crawling: it shows what the site contains, so you can scrape
        only the pages that matter instead of paying for a full crawl.

        Returns: `{success, links: [{url, title?, description?}]}`.

        Args:
            url: site root (e.g. `https://acme.com`) — refused if under the
                project's `excluded_url_prefixes`, which also drop matching links.
            search: keep only URLs matching this term (e.g. "pricing", "careers").
            limit: max URLs (API default 5000).
            include_subdomains: also list `blog.acme.com` (API default true).
            sitemap: `"include"` (default) | `"skip"` | `"only"`.
        """
        per = url_perimeter.perimeter_of_call()
        url_perimeter.refuse_if_excluded(url, per)
        with _upstream():
            result = _client().map_site(url, search=search, limit=limit,
                                        include_subdomains=include_subdomains,
                                        sitemap=sitemap)
        return url_perimeter.filter_results(result, per)

    # --- one page -----------------------------------------------------------

    @mcp.tool()
    def firecrawl_scrape(
        url: str,
        formats: Optional[list] = None,
        only_main_content: Optional[bool] = None,
        include_tags: Optional[list[str]] = None,
        exclude_tags: Optional[list[str]] = None,
        wait_for: Optional[int] = None,
        actions: Optional[list[dict]] = None,
        max_age: Optional[int] = None,
        mobile: Optional[bool] = None,
        proxy: Optional[str] = None,
    ) -> dict:
        """Fetch ONE page as clean markdown (JavaScript rendered, nav/ads stripped).

        Returns — `{success, data: {markdown?, html?, links?, screenshot?, json?,
            metadata: {title, description, sourceURL, statusCode, …}}}`.

        Args:
            url: the page — refused if under the project's `excluded_url_prefixes`.
            formats: outputs wanted, default `["markdown"]`. Also accepts the API's
                object form — `[{"type": "json", "schema": {...}}]` extracts
                structured data in the same call, `[{"type": "screenshot",
                "fullPage": true}]` returns an image, `["links"]` the outgoing links.
            only_main_content: strip nav/footer/ads (default true).
            include_tags / exclude_tags: CSS selectors to keep / drop.
            wait_for: milliseconds to wait before capture (JS-populated pages).
            actions: interactions before capture, e.g.
                `[{"type": "click", "selector": "#accept"}, {"type": "wait",
                "milliseconds": 1000}, {"type": "scroll", "direction": "down"}]` —
                how you get past a cookie wall or a "load more" button.
            max_age: accept a cached version up to N milliseconds old — much faster
                and cheaper than a fresh render when the page is stable.
            proxy: `"basic"` | `"stealth"` | `"auto"` — stealth costs more, use it
                only when a site blocks the basic fetch.
        """
        url_perimeter.refuse_if_excluded(url, url_perimeter.perimeter_of_call())
        with _upstream():
            return _client().scrape(
                url, formats=formats, only_main_content=only_main_content,
                include_tags=include_tags, exclude_tags=exclude_tags,
                wait_for=wait_for, actions=actions, max_age=max_age,
                mobile=mobile, proxy=proxy)

    # --- search ----------------------------------------------------------

    @mcp.tool()
    def firecrawl_search(
        query: str,
        limit: Optional[int] = None,
        sources: Optional[list] = None,
        categories: Optional[list] = None,
        tbs: Optional[str] = None,
        location: Optional[str] = None,
        country: Optional[str] = None,
        include_domains: Optional[list[str]] = None,
        exclude_domains: Optional[list[str]] = None,
        scrape_options: Optional[dict] = None,
    ) -> dict:
        """Search the web and, if asked, return each result's full content.
        Under a project with `excluded_url_prefixes`, matching results are dropped
        and counted.

        Returns: `{success, data: {web?, news?, images?}, creditsUsed}`.

        Args:
            query: max 500 chars; supports `"exact phrase"`, `-excluded`, `site:`,
                `filetype:`.
            limit: results wanted (default 10, max 100).
            sources: `[{"type": "web"}]` (default), `"news"`, `"images"`.
            categories: `[{"type": "github"|"research"|"pdf"}]`.
            tbs: time filter, e.g. `"qdr:d"` (24h), `"qdr:w"`, `"qdr:m"`.
            include_domains / exclude_domains: restrict / drop domains (mutually
                exclusive on Firecrawl's side).
            scrape_options: pass `{"formats": ["markdown"]}` to get each result's
                page content — without it you only get title/description/url.
        """
        with _upstream():
            result = _client().search(
                query, limit=limit, sources=sources, categories=categories,
                tbs=tbs, location=location, country=country,
                include_domains=include_domains, exclude_domains=exclude_domains,
                scrape_options=scrape_options)
        return url_perimeter.filter_results(result, url_perimeter.perimeter_of_call())

    # --- crawl (asynchronous) -------------------------------------------------

    @mcp.tool()
    def firecrawl_crawl(
        url: str,
        limit: Optional[int] = None,
        include_paths: Optional[list[str]] = None,
        exclude_paths: Optional[list[str]] = None,
        max_discovery_depth: Optional[int] = None,
        crawl_entire_domain: Optional[bool] = None,
        allow_subdomains: Optional[bool] = None,
        sitemap: Optional[str] = None,
        delay: Optional[float] = None,
        prompt: Optional[str] = None,
        scrape_options: Optional[dict] = None,
    ) -> dict:
        """Start crawling a whole site. ASYNCHRONOUS — returns a job id.

        Poll `firecrawl_crawl_status(job_id)` until `status == "completed"`. ALWAYS
        set `limit`: the API default is 10000 pages, and each page burns credits.

        Returns: `{success, id, url}`.

        Args:
            url: start URL — refused if under the project's `excluded_url_prefixes`
                (matching pages are also dropped from `firecrawl_crawl_status`).
            limit: max pages to crawl — the one guard that caps the bill.
            include_paths / exclude_paths: regexes on the path (e.g. `["/blog/.*"]`).
            max_discovery_depth: how deep to follow links from the start URL.
            crawl_entire_domain: leave the start URL's subtree (default false).
            allow_subdomains: also crawl `blog.acme.com` (default false).
            delay: seconds between requests — slower, but avoids being blocked.
            prompt: plain-language brief Firecrawl turns into crawl options.
            scrape_options: per-page scrape settings, same keys as
                `firecrawl_scrape` but camelCase (e.g. `{"formats": ["markdown"],
                "onlyMainContent": true}`).
        """
        url_perimeter.refuse_if_excluded(url, url_perimeter.perimeter_of_call())
        with _upstream():
            job = _client().crawl(
                url, limit=limit, include_paths=include_paths,
                exclude_paths=exclude_paths, max_discovery_depth=max_discovery_depth,
                crawl_entire_domain=crawl_entire_domain,
                allow_subdomains=allow_subdomains, sitemap=sitemap,
                delay=delay, prompt=prompt, scrape_options=scrape_options)
        _noter(job)
        return job

    @mcp.tool()
    def firecrawl_crawl_status(
        job_id: Optional[str] = None,
        next_url: Optional[str] = None,
    ) -> dict:
        """Check a crawl and read the pages extracted so far.

        Returns — `{status: scraping|completed|failed, total, completed, creditsUsed,
            next?, data: [pages]}`.

        Args:
            job_id: id returned by `firecrawl_crawl`.
            next_url: the `next` URL from a previous response. Responses are capped
                at 10 MB, so a large crawl comes in slices — pass `next` back here
                to get the following one (it supersedes `job_id`).
        """
        if next_url:
            next_url = _next_slice(next_url)
        elif job_id:
            job_id = _job(job_id)
        with _upstream():
            result = _client().crawl_status(crawl_id=job_id, next_url=next_url)
        return url_perimeter.filter_results(result, url_perimeter.perimeter_of_call())

    @mcp.tool()
    def firecrawl_cancel_crawl(job_id: str) -> dict:
        """Stop a running crawl — halts credit consumption immediately."""
        job_id = _job(job_id)
        with _upstream():
            return _client().cancel_crawl(job_id)

    # --- structured extraction (asynchronous) ---------------------------------

    @mcp.tool()
    def firecrawl_extract(
        urls: list[str],
        prompt: Optional[str] = None,
        schema: Optional[dict] = None,
        enable_web_search: Optional[bool] = None,
        show_sources: Optional[bool] = None,
    ) -> dict:
        """Extract structured data across several pages. ASYNCHRONOUS — returns a job id.

        Poll `firecrawl_extract_status(job_id)`. For a single page, a
        `firecrawl_scrape` with `formats=[{"type": "json", "schema": {...}}]` is
        synchronous and cheaper.

        Returns: `{success, id}`.

        Args:
            urls: pages to read; a trailing `/*` widens to the whole site
                (e.g. `["https://acme.com/*"]`). The batch is refused if one is
                under the project's `excluded_url_prefixes`.
            prompt: what you're looking for, in plain language.
            schema: JSON Schema of the wanted output — far more reliable than a
                prompt alone, and it makes the result directly usable.
            enable_web_search: let Firecrawl look beyond the given URLs.
        """
        url_perimeter.refuse_if_any_excluded(urls, url_perimeter.perimeter_of_call())
        with _upstream():
            job = _client().extract(
                urls, prompt=prompt, schema=schema,
                enable_web_search=enable_web_search, show_sources=show_sources)
        _noter(job)
        return job

    @mcp.tool()
    def firecrawl_extract_status(job_id: str) -> Any:
        """Read an extraction job: `{success, status, data?, sources?}`."""
        job_id = _job(job_id, places={})
        with _upstream():
            return _client().extract_status(job_id)
