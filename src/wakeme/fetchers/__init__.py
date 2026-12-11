"""Fetchers: auto-detect a target's source type and retrieve it as a :class:`FetchResult`."""

from __future__ import annotations

import re
from typing import Any, Mapping
from urllib.parse import urlparse

import httpx

from ..models import SourceType, XConfig
from .base import (
    DEFAULT_TIMEOUT,
    DEFAULT_USER_AGENT,
    MAX_RESPONSE_BYTES,
    BaseFetcher,
    FetchError,
    FetchResult,
    ResponseTooLargeError,
)
from .github import GitHubReleasesFetcher, parse_github_repo
from .hn import HackerNewsFetcher, parse_hn_url
from .local import LocalFetcher, is_local_target, resolve_local_path
from .reddit import RedditFetcher, parse_reddit_url
from .rss import RSSFetcher, parse_feed
from .web import WebFetcher, parse_html
from .x import XFetcher, is_x_target, parse_x_username

__all__ = [
    "BaseFetcher",
    "FetchError",
    "FetchResult",
    "ResponseTooLargeError",
    "WebFetcher",
    "RSSFetcher",
    "GitHubReleasesFetcher",
    "HackerNewsFetcher",
    "RedditFetcher",
    "LocalFetcher",
    "XFetcher",
    "FETCHERS",
    "detect_source_type",
    "normalize_target",
    "get_fetcher",
    "fetch_url",
    "parse_feed",
    "parse_html",
    "parse_github_repo",
    "parse_hn_url",
    "parse_reddit_url",
    "parse_x_username",
    "resolve_local_path",
]

FETCHERS: dict[SourceType, type[BaseFetcher]] = {
    SourceType.WEB: WebFetcher,
    SourceType.RSS: RSSFetcher,
    SourceType.GITHUB_RELEASES: GitHubReleasesFetcher,
    SourceType.HACKERNEWS: HackerNewsFetcher,
    SourceType.REDDIT: RedditFetcher,
    SourceType.LOCAL: LocalFetcher,
    SourceType.X: XFetcher,
}

_GITHUB_REPO_PATH_RE = re.compile(
    r"^/[^/]+/[^/]+/?(?:releases(?:/.*)?|tags/?)?$", re.IGNORECASE
)
_FEED_HINT_RE = re.compile(
    r"(\.rss|\.atom|/feed/?$|/rss/?$|/atom/?$|feed\.xml|atom\.xml|rss\.xml|index\.xml|/feeds?/|[?&]format=rss)",
    re.IGNORECASE,
)
_BARE_DOMAIN_RE = re.compile(r"^[a-z0-9-]+(\.[a-z0-9-]+)+(:\d+)?(/.*)?$", re.IGNORECASE)


def normalize_target(url: str) -> str:
    """Add ``https://`` to bare domains (``example.com/pricing``); leave everything else intact."""
    raw = url.strip().strip("<>\"'")
    if "://" in raw or raw.lower().startswith("file:"):
        return raw
    if is_local_target(raw):
        return raw
    if _BARE_DOMAIN_RE.match(raw):
        return f"https://{raw}"
    return raw


def detect_source_type(url: str) -> SourceType:
    """Guess the right fetcher for a target URL / shorthand."""
    raw = url.strip()
    lower = raw.lower()
    if lower.startswith("github://"):
        return SourceType.GITHUB_RELEASES
    if lower.startswith("hn://"):
        return SourceType.HACKERNEWS
    if lower.startswith("reddit://"):
        return SourceType.REDDIT
    if is_x_target(raw):
        return SourceType.X
    if is_local_target(raw):
        return SourceType.LOCAL
    parsed = urlparse(normalize_target(raw))
    host = parsed.netloc.lower().removeprefix("www.")
    if host == "github.com" and _GITHUB_REPO_PATH_RE.match(parsed.path or "/"):
        return SourceType.GITHUB_RELEASES
    if host in ("news.ycombinator.com", "hn.algolia.com"):
        return SourceType.HACKERNEWS
    if host.endswith("reddit.com") and parsed.path.lower().startswith("/r/"):
        return SourceType.REDDIT
    if _FEED_HINT_RE.search(parsed.path + ("?" + parsed.query if parsed.query else "")):
        return SourceType.RSS
    return SourceType.WEB


def get_fetcher(
    source_type: SourceType | str,
    *,
    timeout: float = DEFAULT_TIMEOUT,
    max_bytes: int = MAX_RESPONSE_BYTES,
    user_agent: str | None = None,
    headers: Mapping[str, str] | None = None,
    client: httpx.AsyncClient | None = None,
    x_config: XConfig | None = None,
) -> BaseFetcher:
    st = SourceType(source_type)
    cls = FETCHERS[st]
    kwargs: dict[str, Any] = {
        "timeout": timeout,
        "max_bytes": max_bytes,
        "headers": headers,
        "client": client,
    }
    if user_agent:
        kwargs["user_agent"] = user_agent
    if st == SourceType.X:
        kwargs["config"] = x_config
    return cls(**kwargs)


async def fetch_url(
    url: str,
    source_type: SourceType | str | None = None,
    *,
    timeout: float = DEFAULT_TIMEOUT,
    max_bytes: int = MAX_RESPONSE_BYTES,
    user_agent: str | None = DEFAULT_USER_AGENT,
    headers: Mapping[str, str] | None = None,
    client: httpx.AsyncClient | None = None,
    x_config: XConfig | None = None,
) -> FetchResult:
    """Fetch any supported target. ``source_type=None`` auto-detects from the URL.

    A watch whose ``source_type`` is generic (``web``) but whose URL is clearly a
    shorthand (``github://``, ``hn://``, ``file://``) still routes to the right fetcher.
    ``x_config`` says how to read X accounts (default: ``$X_BEARER_TOKEN`` / ``$WAKEME_X_RSS_BASE``).
    """
    target = normalize_target(url)
    detected = detect_source_type(target)
    st = SourceType(source_type) if source_type else detected
    if st == SourceType.WEB and detected != SourceType.WEB:
        st = detected
    if st in (SourceType.WEB, SourceType.RSS) and detected in (
        SourceType.GITHUB_RELEASES, SourceType.HACKERNEWS, SourceType.REDDIT, SourceType.LOCAL, SourceType.X
    ) and urlparse(target).scheme not in ("http", "https"):
        st = detected
    fetcher = get_fetcher(
        st,
        timeout=timeout,
        max_bytes=max_bytes,
        user_agent=None if st == SourceType.REDDIT else user_agent,
        headers=headers,
        client=client,
        x_config=x_config,
    )
    return await fetcher.fetch(target)
