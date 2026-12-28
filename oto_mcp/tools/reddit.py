"""Reddit read-only — posts, subreddits & comments with engagement metrics.

Backed by the **redditapis.com** REST proxy (bearer token) : score, num_comments,
upvote_ratio, real publication date, working `after` pagination, and the native
nested comment tree. Reddit's official Data API is closed to self-serve
registration (Responsible Builder Policy, late 2025) and the anonymous JSON is
IP-blocked — this proxy is the working path. Key resolved per call : member/org
key first, else the shared platform key (metered by daily quota).
"""
from __future__ import annotations

import re
from typing import Optional

from fastmcp import FastMCP

from .. import access, path_ids, session_org
from ..connectors import verify as connector_verify


def _verify(fields: dict, config: dict | None = None) -> None:
    """"Test the connection" probe — otomata-tech/oto#69. Covers `auth` ONLY.

    `GET /api/reddit/search/communities` (already in the client —
    `search_subreddits`), a generic search (`q="a"`, `limit=1`) that does not
    depend on any existing target: the redditapis.com gateway exposes neither
    `/me` nor a balance. Like `hunter`/`folk`, this probe does NOT count against the
    platform quota (`units` is only noted by the real
    tools, never by `_verify` — same precedent).

    **Authenticated ≠ usable** (class oto#69): `RedditClient._get` already raises
    on a refusal (`RuntimeError` if the body carries `error` on a 200, otherwise
    `raise_for_status`) — nothing finer to distinguish, a redditapis key
    carries the whole scope of its quota.
    """
    from oto.tools.reddit import RedditClient

    RedditClient(api_key=fields["key"]).search_subreddits("a", limit=1)


#: A post's id: base 36, at most the thirteen digits of a 64-bit number.
_POST_ID = re.compile(r"[0-9A-Za-z]{1,13}")

_GALLERY = re.compile(r"/gallery/([^/#]+)/?#")
#: Two other addresses of a post: its short link, and its gallery page.
_PLACES = {"redd.it": re.compile(r"/([^/#]+)/?#"),
           "reddit.com": _GALLERY, "www.reddit.com": _GALLERY}
#: A share link: only Reddit knows which post it leads to.
_SHARE_LINK = re.compile(r"(?:https?://)?[^/?#]*/(?:r|u|user)/[^/?#]+/s/", re.IGNORECASE)
_SHARE_HINT = ("This is a share link, which does not carry the post's id: open it in a browser "
               "and copy the /r/…/comments/… address it leads to.")


def _post_id(url_or_id: str) -> str:
    """The post's id, out of its address (permalink, `redd.it` short link, gallery) or its
    fullname (`t3_…`)."""
    value, hint = path_ids.written_in(url_or_id, _PLACES), ""
    if _SHARE_LINK.match(value):
        hint = _SHARE_HINT
    elif "/comments/" in value:
        value = re.split(r"[/?#]", value.split("/comments/", 1)[1], maxsplit=1)[0]
    return path_ids.segment("url_or_id", value.removeprefix("t3_"), form=_POST_ID,
                            source="the post's address, its /r/…/comments/… permalink, or its id",
                            hint=hint)


def register(mcp: FastMCP) -> None:
    from oto.tools.reddit import RedditClient

    connector_verify.register("reddit", _verify)

    def _client() -> tuple[RedditClient, bool]:
        key, is_platform = access.resolve_api_key("reddit")
        return RedditClient(api_key=key), is_platform

    @mcp.tool()
    def reddit_subreddit(
        name: str,
        sort: str = "hot",
        limit: int = 25,
        time: Optional[str] = None,
        after: Optional[str] = None,
    ) -> dict:
        """List posts from a subreddit, with votes and comment counts.

        Returns items with score, num_comments, upvote_ratio, created (ISO), and
        a top-level `after` cursor (null when there is no further page).

        Args:
            name: Subreddit name (without /r/).
            sort: hot|new|top|rising|controversial.
            limit: Max posts (capped at 100).
            time: hour|day|week|month|year|all (only with sort=top|controversial).
            after: Pagination cursor from a previous call's `after`.
        """
        client, is_platform = _client()
        result = client.subreddit(name, sort=sort, limit=limit, time=time, after=after)
        if is_platform:
            session_org.note_call_trace(units=1)
        return result

    @mcp.tool()
    def reddit_search(
        query: str,
        subreddit: Optional[str] = None,
        sort: str = "relevance",
        time: str = "all",
        limit: int = 25,
        after: Optional[str] = None,
    ) -> dict:
        """Search Reddit posts. If `subreddit` is set, restricts to that sub.

        Args:
            query: Search query.
            subreddit: Subreddit name to restrict the search to (optional).
            sort: relevance|hot|top|new|comments.
            time: hour|day|week|month|year|all.
            limit: Max results (capped at 100).
            after: Pagination cursor from a previous call's `after`.
        """
        client, is_platform = _client()
        result = client.search(
            query, subreddit=subreddit, sort=sort, time=time, limit=limit, after=after
        )
        if is_platform:
            session_org.note_call_trace(units=1)
        return result

    @mcp.tool()
    def reddit_search_subreddits(query: str, limit: int = 25) -> dict:
        """Discover subreddits by name/description match, with subscriber counts.

        Returns items with name, title, description, and `subscribers` (to filter
        out low-signal communities).
        """
        client, is_platform = _client()
        result = client.search_subreddits(query, limit=limit)
        if is_platform:
            session_org.note_call_trace(units=1)
        return result

    @mcp.tool()
    def reddit_post(
        url_or_id: str,
        comment_limit: int = 100,
        depth: int = 5,
    ) -> dict:
        """Fetch a Reddit post and its nested comment tree.

        Comments come back nested (each with its `replies`), with score and author.

        Args:
            url_or_id: Full reddit URL, /r/sub/comments/... permalink, or bare post id.
            comment_limit: Max number of comments to return.
            depth: Max depth of the reply tree walked (0 = top-level comments only).
        """
        post_id = _post_id(url_or_id)
        client, is_platform = _client()
        result = client.post(post_id, comment_limit=comment_limit, depth=depth)
        if is_platform:
            session_org.note_call_trace(units=1)
        return result
