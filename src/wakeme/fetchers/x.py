"""X (Twitter) accounts, through documented interfaces only.

1. The official **X API v2**, when a bearer token is configured.
2. Otherwise an **RSS bridge** the user runs or trusts: RSSHub (``/twitter/user/<name>``) or a
   Nitter-style instance (``/<name>/rss``).

There is deliberately no third option: x.com serves no readable page to a logged-out client, and
WakeMe does not work around that. Without either of the above the user gets an error that says what
to set up.
"""

from __future__ import annotations

import html
import os
import re
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from ..models import SourceType, XConfig
from .base import BaseFetcher, FetchError, FetchResult
from .rss import parse_feed

__all__ = ["XFetcher", "is_x_target", "parse_x_username", "x_feed_url"]

API_ROOT = "https://api.x.com/2"
MAX_POSTS = 10

NOT_CONFIGURED = (
    "Watching X (Twitter) needs one of: a free RSS bridge (your own RSSHub or a Nitter instance) set as "
    "WAKEME_X_RSS_BASE, or an official X API token set as X_BEARER_TOKEN. Both are also in the web UI "
    "under Settings → Sources. / 监控 X（推特）需要二选一：免费的 RSS 桥接地址（自建 RSSHub 或 Nitter，"
    "设置 WAKEME_X_RSS_BASE），或官方 X API 令牌（设置 X_BEARER_TOKEN）。也可以在网页「设置 → 信息源」里填写。"
)

_HOSTS = {"x.com", "www.x.com", "mobile.x.com", "twitter.com", "www.twitter.com", "mobile.twitter.com"}
_USERNAME_RE = re.compile(r"[A-Za-z0-9_]{1,15}")
#: First path segments of x.com that are pages, not accounts.
_RESERVED = {
    "about", "account", "compose", "download", "en", "explore", "hashtag", "home", "i", "intent", "jobs", "login",
    "logout", "messages", "notifications", "privacy", "search", "settings", "share", "signup", "tos",
}
#: Tabs of a profile page; they all mean "this account".
_PROFILE_TABS = {"with_replies", "media", "highlights", "articles"}
_STATUS_RE = re.compile(r"^https?://[^/]+/([A-Za-z0-9_]{1,15})/status/(\d+)")


def _path_parts(url: str) -> list[str] | None:
    """Path segments of an x.com / twitter.com URL (scheme optional), ``None`` for any other URL."""
    raw = url.strip()
    if not re.match(r"https?://", raw, re.IGNORECASE):
        if "://" in raw:
            return None
        raw = f"https://{raw}"
    try:
        parts = urlsplit(raw)
        host = (parts.hostname or "").lower()
    except ValueError:
        return None
    return [p for p in parts.path.split("/") if p] if host in _HOSTS else None


def is_x_target(url: str) -> bool:
    """``x://@user``, or an x.com / twitter.com URL that belongs to an account."""
    if url.strip().lower().startswith("x://"):
        return True
    parts = _path_parts(url)
    if not parts:
        return False
    name = parts[0].lstrip("@")
    return name.lower() not in _RESERVED and bool(_USERNAME_RE.fullmatch(name))


def parse_x_username(url: str) -> str:
    """``x://@OpenAI`` / ``x.com/OpenAI`` / ``https://twitter.com/OpenAI?lang=en`` -> ``"OpenAI"``."""
    raw = url.strip()
    if raw.lower().startswith("x://"):
        parts = [p for p in re.split(r"[/?#]", raw[4:]) if p]
    else:
        parts = _path_parts(raw) or []
        if parts and parts[0].lower() in _RESERVED:
            parts = []
    name = parts[0].lstrip("@") if parts else ""
    if not _USERNAME_RE.fullmatch(name):
        raise FetchError(f"Not an X account: {url} — use x://@username or https://x.com/username", url=url)
    if len(parts) > 1 and parts[1].lower() == "status":
        raise FetchError(
            f"{url} is a single post, which cannot be watched — watch the account instead: x://@{name}", url=url)
    if len(parts) > 1 and parts[1].lower() not in _PROFILE_TABS:
        raise FetchError(f"Not an X account page: {url} — use x://@{name}", url=url)
    return name


def x_feed_url(base: str, username: str) -> str:
    """The feed address for ``username`` on an RSS bridge.

    ``https://rsshub.example.com`` -> ``…/twitter/user/<name>``; a host containing ``nitter`` ->
    ``…/<name>/rss``; anything else can be spelled out with a ``{username}`` placeholder. A query
    string (such as RSSHub's ``?key=…``) is kept.
    """
    if "{username}" in base:
        return base.replace("{username}", username)
    parts = urlsplit(base)
    path = parts.path.rstrip("/")
    if "nitter" in (parts.hostname or ""):
        path = f"{path.removesuffix('/rss')}/{username}/rss"
    else:
        path = f"{path.removesuffix('/twitter/user')}/twitter/user/{username}"
    return urlunsplit((parts.scheme, parts.netloc, path, parts.query, ""))


def _day(value: str) -> str:
    """``2026-12-01`` from an ISO or RFC 2822 timestamp, ``""`` if it is neither."""
    try:
        when = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        try:
            when = parsedate_to_datetime(value)
        except (TypeError, ValueError):
            return ""
    if when.tzinfo is not None:
        when = when.astimezone(timezone.utc)
    return when.date().isoformat()


def _one_line(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


class XFetcher(BaseFetcher):
    source_type = SourceType.X

    def __init__(self, *args: Any, config: XConfig | None = None, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        if config is None:
            config = XConfig(
                bearer_token=os.environ.get("X_BEARER_TOKEN") or None,
                rss_base_url=os.environ.get("WAKEME_X_RSS_BASE") or None,
            )
        self.config = config

    async def fetch(self, url: str) -> FetchResult:
        username = parse_x_username(url)
        backend = self.config.backend()
        if backend == "api":
            name, posts = await self._from_api(username, url)
        elif backend == "rss":
            name, posts = await self._from_bridge(username, url)
        else:
            raise FetchError(NOT_CONFIGURED, url=url)
        # One line per post, and no like / repost counts: they change by the minute and would make
        # every check look like news. They stay available in ``items``.
        lines = []
        for post in posts:
            day = _day(post["published_at"])
            lines.append(f"• {f'[{day}] ' if day else ''}{post['text']} — {post['url']}")
        return FetchResult(
            url=url,
            title=f"{name} (@{username}) on X" if name and name.lower() != username.lower() else f"@{username} on X",
            raw_text="\n".join(lines) or f"No posts yet from @{username}.",
            items=posts,
            metadata={
                "username": username,
                "mode": backend,
                "item_count": len(posts),
                "latest_item": posts[0]["text"] if posts else None,
                "html_url": f"https://x.com/{username}",
            },
            source_type=self.source_type,
        )

    # -------------------------------------------------------- official API v2
    async def _api(self, path: str, username: str, url: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        try:
            payload = await self.get_json(
                f"{API_ROOT}{path}", headers={"Authorization": f"Bearer {self.config.bearer_token}"}, params=params)
        except FetchError as exc:
            reason = {
                401: "the bearer token was rejected — check X_BEARER_TOKEN / Settings → Sources",
                402: "the X developer account is out of credits",
                403: "this token's access level does not allow reading posts",
                404: f"@{username} was not found",
                429: "rate limit reached — use a longer interval",
            }.get(exc.status_code or 0, str(exc))
            raise FetchError(f"X API: {reason}", url=url, status_code=exc.status_code) from exc
        if not isinstance(payload, dict):
            raise FetchError("X API: unexpected response", url=url)
        if "data" not in payload and payload.get("errors"):
            error = payload["errors"][0] if isinstance(payload["errors"], list) else {}
            detail = error.get("detail") or error.get("title") if isinstance(error, dict) else None
            raise FetchError(f"X API: {detail or f'cannot read @{username}'}", url=url)
        return payload

    async def _from_api(self, username: str, url: str) -> tuple[str, list[dict[str, Any]]]:
        user = (await self._api(f"/users/by/username/{username}", username, url)).get("data") or {}
        user_id = str(user.get("id") or "")
        if not user_id.isdigit():
            raise FetchError(f"X API: @{username} was not found", url=url)
        payload = await self._api(f"/users/{user_id}/tweets", username, url, {
            "max_results": MAX_POSTS, "tweet.fields": "created_at,public_metrics",
        })
        posts = [{
            "id": str(tweet.get("id") or ""),
            "text": _one_line(html.unescape(str(tweet.get("text") or ""))),
            "url": f"https://x.com/{username}/status/{tweet.get('id')}",
            "published_at": str(tweet.get("created_at") or ""),
            "public_metrics": tweet.get("public_metrics") or {},
        } for tweet in payload.get("data") or []]
        return str(user.get("name") or ""), posts

    # ------------------------------------------------------------- RSS bridge
    async def _from_bridge(self, username: str, url: str) -> tuple[str, list[dict[str, Any]]]:
        base = str(self.config.rss_base_url)
        try:
            payload = await self.http_get(x_feed_url(base, username), headers={
                "Accept": "application/rss+xml, application/atom+xml, application/xml;q=0.9, */*;q=0.5"})
            feed = parse_feed(payload.content, url)
        except FetchError as exc:
            # The bridge address may carry an access key, so name the problem without quoting it.
            if exc.status_code:
                reason = f"it answered HTTP {exc.status_code}"
            elif exc.url == url:
                reason = "it did not return a feed"
            else:
                reason = "it could not be reached"
            raise FetchError(
                f"X RSS bridge: {reason} for @{username} — check WAKEME_X_RSS_BASE / Settings → Sources",
                url=url, status_code=exc.status_code) from None
        posts = []
        for item in feed.items[:MAX_POSTS]:
            text, summary = _one_line(item["title"]), _one_line(item["summary"])
            if summary and (text == "(untitled)" or text.endswith(("…", "..."))):
                text = summary
            link = _STATUS_RE.match(item["link"])
            posts.append({
                "id": link.group(2) if link else item["id"],
                "text": text,
                # Nitter links to itself; point at the post on x.com whatever the bridge.
                "url": f"https://x.com/{link.group(1)}/status/{link.group(2)}" if link else item["link"],
                "published_at": item["published"],
            })
        if not posts:
            # Broken bridges answer with an empty feed; storing that would look like every post vanished.
            raise FetchError(f"X RSS bridge: the feed for @{username} is empty", url=url)
        return "", posts
