"""Hacker News fetcher via the Algolia HN Search API.

* ``hn://top``                      -> current front page
* ``hn://new``                      -> newest stories
* ``hn://search?q=llm+agents``      -> newest stories matching a query
* ``hn://search?q=rust&points=100`` -> ... with at least 100 points
* ``news.ycombinator.com/...``      -> treated as ``hn://top`` (``/newest`` -> new)
"""

from __future__ import annotations

from typing import Any
from urllib.parse import parse_qs, urlparse

from ..models import SourceType
from .base import BaseFetcher, FetchError, FetchResult

__all__ = ["HackerNewsFetcher", "parse_hn_url"]

ALGOLIA_ROOT = "https://hn.algolia.com/api/v1"


def parse_hn_url(url: str) -> dict[str, Any]:
    """Return ``{mode, query, min_points}`` for an ``hn://`` or news.ycombinator.com URL."""
    parsed = urlparse(url.strip())
    if parsed.scheme == "hn":
        mode = (parsed.netloc or parsed.path.strip("/") or "top").lower()
        qs = parse_qs(parsed.query)
    elif "ycombinator.com" in parsed.netloc or "hn.algolia.com" in parsed.netloc:
        qs = parse_qs(parsed.query)
        path = parsed.path.strip("/").lower()
        if qs.get("q") or qs.get("query"):
            mode = "search"
        elif path in ("newest", "new"):
            mode = "new"
        else:
            mode = "top"
    else:
        raise FetchError(f"Not a Hacker News URL: {url}", url=url)

    if mode in ("front", "front_page", "frontpage", "best"):
        mode = "top"
    if mode in ("newest", "latest"):
        mode = "new"
    if mode not in ("top", "new", "search", "show", "ask"):
        raise FetchError(f"Unknown hn:// mode {mode!r} (use top, new, search, show, ask)", url=url)
    query = (qs.get("q") or qs.get("query") or [""])[0].strip()
    if mode == "search" and not query:
        raise FetchError("hn://search requires ?q=<keywords>", url=url)
    points = (qs.get("points") or qs.get("min_points") or ["0"])[0]
    try:
        min_points = max(0, int(points))
    except ValueError:
        min_points = 0
    return {"mode": mode, "query": query, "min_points": min_points}


class HackerNewsFetcher(BaseFetcher):
    source_type = SourceType.HACKERNEWS

    def __init__(self, *args: Any, api_root: str = ALGOLIA_ROOT, hits: int = 30, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.api_root = api_root.rstrip("/")
        self.hits = hits

    async def fetch(self, url: str) -> FetchResult:
        spec = parse_hn_url(url)
        params: dict[str, Any] = {"hitsPerPage": self.hits}
        if spec["mode"] == "top":
            endpoint = f"{self.api_root}/search"
            params["tags"] = "front_page"
            title = "Hacker News · front page"
        elif spec["mode"] in ("show", "ask"):
            endpoint = f"{self.api_root}/search_by_date"
            params["tags"] = f"{spec['mode']}_hn"
            title = f"Hacker News · {spec['mode'].title()} HN"
        elif spec["mode"] == "new":
            endpoint = f"{self.api_root}/search_by_date"
            params["tags"] = "story"
            title = "Hacker News · newest"
        else:
            endpoint = f"{self.api_root}/search_by_date"
            params["tags"] = "story"
            params["query"] = spec["query"]
            title = f"Hacker News · “{spec['query']}”"
        if spec["min_points"]:
            params["numericFilters"] = f"points>={spec['min_points']}"

        data = await self.get_json(endpoint, params=params)
        hits = data.get("hits", []) if isinstance(data, dict) else []
        items: list[dict[str, Any]] = []
        lines: list[str] = []
        for hit in hits:
            story_title = (hit.get("title") or hit.get("story_title") or "").strip()
            if not story_title:
                continue
            object_id = str(hit.get("objectID") or hit.get("story_id") or "")
            hn_url = f"https://news.ycombinator.com/item?id={object_id}"
            item = {
                "title": story_title,
                "url": hit.get("url") or hn_url,
                "hn_url": hn_url,
                "points": int(hit.get("points") or 0),
                "num_comments": int(hit.get("num_comments") or 0),
                "author": hit.get("author") or "",
                "created_at": hit.get("created_at") or "",
                "id": object_id,
            }
            items.append(item)
            # Points/comments churn every minute; keep them out of the diffed text so the
            # L1 gate fires on *new stories*, not on vote counters.
            lines.append(f"• {story_title} — {item['url']}")
        return FetchResult(
            url=url,
            title=title,
            raw_text="\n".join(lines),
            items=items,
            metadata={
                "mode": spec["mode"],
                "query": spec["query"],
                "min_points": spec["min_points"],
                "item_count": len(items),
                "top_points": max((i["points"] for i in items), default=0),
            },
            source_type=self.source_type,
        )
