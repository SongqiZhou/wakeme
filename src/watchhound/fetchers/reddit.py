"""Reddit subreddit fetcher via the public ``.json`` listing endpoint."""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import parse_qs, urlparse

from ..models import SourceType
from ..utils import truncate
from .base import BaseFetcher, FetchError, FetchResult

__all__ = ["RedditFetcher", "parse_reddit_url"]

REDDIT_ROOT = "https://www.reddit.com"
REDDIT_USER_AGENT = "python:watchhound:v0.1.0 (local-first web intelligence agent; polite polling)"
_SUB_RE = re.compile(r"^[A-Za-z0-9_]{2,32}$")
_SORTS = {"hot", "new", "top", "rising"}


def parse_reddit_url(url: str) -> dict[str, str]:
    """``reddit://LocalLLaMA/new`` or ``reddit.com/r/LocalLLaMA/top?t=day`` -> spec."""
    parsed = urlparse(url.strip() if "://" in url else f"https://{url.strip()}")
    qs = parse_qs(parsed.query)
    if parsed.scheme == "reddit":
        parts = [p for p in (parsed.netloc + parsed.path).split("/") if p]
        if parts and parts[0].lower() == "r":
            parts = parts[1:]
    elif "reddit.com" in parsed.netloc:
        parts = [p for p in parsed.path.split("/") if p]
        if len(parts) < 2 or parts[0].lower() != "r":
            raise FetchError(f"Only subreddit URLs are supported (reddit.com/r/<sub>): {url}", url=url)
        parts = parts[1:]
    else:
        raise FetchError(f"Not a Reddit URL: {url}", url=url)
    if not parts or not _SUB_RE.match(parts[0]):
        raise FetchError(f"Invalid subreddit in {url}", url=url)
    sub = parts[0]
    sort = parts[1].lower() if len(parts) > 1 and parts[1].lower() in _SORTS else "new"
    period = (qs.get("t") or ["day"])[0]
    return {"subreddit": sub, "sort": sort, "t": period}


class RedditFetcher(BaseFetcher):
    source_type = SourceType.REDDIT

    def __init__(self, *args: Any, api_root: str = REDDIT_ROOT, limit: int = 25, **kwargs: Any) -> None:
        kwargs.setdefault("user_agent", REDDIT_USER_AGENT)
        super().__init__(*args, **kwargs)
        self.api_root = api_root.rstrip("/")
        self.limit = limit

    async def fetch(self, url: str) -> FetchResult:
        spec = parse_reddit_url(url)
        endpoint = f"{self.api_root}/r/{spec['subreddit']}/{spec['sort']}.json"
        params: dict[str, Any] = {"limit": self.limit, "raw_json": 1}
        if spec["sort"] == "top":
            params["t"] = spec["t"]
        data = await self.get_json(endpoint, params=params)
        children = (data.get("data") or {}).get("children", []) if isinstance(data, dict) else []
        items: list[dict[str, Any]] = []
        lines: list[str] = []
        for child in children:
            post = child.get("data") or {}
            title = (post.get("title") or "").strip()
            if not title:
                continue
            permalink = f"https://www.reddit.com{post.get('permalink', '')}"
            item = {
                "title": title,
                "url": post.get("url_overridden_by_dest") or post.get("url") or permalink,
                "permalink": permalink,
                "score": int(post.get("score") or 0),
                "num_comments": int(post.get("num_comments") or 0),
                "author": post.get("author") or "",
                "created_utc": post.get("created_utc"),
                "flair": post.get("link_flair_text") or "",
                "stickied": bool(post.get("stickied")),
                "selftext": truncate((post.get("selftext") or "").replace("\n", " "), 240),
            }
            items.append(item)
            flair = f"[{item['flair']}] " if item["flair"] else ""
            lines.append(f"• {flair}{title} — {permalink}")
            if item["selftext"]:
                lines.append(f"  {item['selftext']}")
        return FetchResult(
            url=url,
            title=f"r/{spec['subreddit']} · {spec['sort']}",
            raw_text="\n".join(lines),
            items=items,
            metadata={**spec, "item_count": len(items)},
            source_type=self.source_type,
        )
