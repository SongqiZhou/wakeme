"""GitHub Releases fetcher (public REST API, optional ``GITHUB_TOKEN``)."""

from __future__ import annotations

import os
import re
from typing import Any

from ..models import SourceType
from ..signals import compare_versions, extract_versions, parse_version
from ..utils import truncate
from .base import BaseFetcher, FetchError, FetchResult

__all__ = ["GitHubReleasesFetcher", "parse_github_repo"]

API_ROOT = "https://api.github.com"
BODY_CHARS = 600
_REPO_RE = re.compile(
    r"^(?:github://|(?:https?://)?(?:www\.)?github\.com/)"
    r"(?P<owner>[A-Za-z0-9](?:[A-Za-z0-9-]{0,38}))/(?P<repo>[A-Za-z0-9._-]+?)(?:\.git)?(?:[/?#].*)?$",
    re.IGNORECASE,
)


def parse_github_repo(url: str) -> tuple[str, str]:
    """``github.com/openai/codex/releases`` / ``github://openai/codex`` -> ``("openai", "codex")``."""
    match = _REPO_RE.match(url.strip())
    if not match:
        raise FetchError(f"Not a GitHub repository URL: {url}", url=url)
    return match.group("owner"), match.group("repo")


class GitHubReleasesFetcher(BaseFetcher):
    source_type = SourceType.GITHUB_RELEASES

    def __init__(self, *args: Any, api_root: str = API_ROOT, per_page: int = 5, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.api_root = api_root.rstrip("/")
        self.per_page = per_page

    def _api_headers(self) -> dict[str, str]:
        headers = {
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
        if token:
            headers["Authorization"] = f"Bearer {token}"
        return headers

    async def fetch(self, url: str) -> FetchResult:
        owner, repo = parse_github_repo(url)
        endpoint = f"{self.api_root}/repos/{owner}/{repo}/releases"
        releases = await self.get_json(
            endpoint, headers=self._api_headers(), params={"per_page": self.per_page}
        )
        if not isinstance(releases, list):
            message = releases.get("message") if isinstance(releases, dict) else "unexpected payload"
            raise FetchError(f"GitHub API error for {owner}/{repo}: {message}", url=url)

        items: list[dict[str, Any]] = []
        lines: list[str] = []
        mode = "releases"
        for rel in releases:
            if rel.get("draft"):
                continue
            tag = str(rel.get("tag_name") or "").strip()
            name = str(rel.get("name") or tag).strip()
            body = truncate((rel.get("body") or "").replace("\r", ""), BODY_CHARS)
            item = {
                "tag": tag,
                "name": name,
                "published_at": rel.get("published_at") or rel.get("created_at") or "",
                "url": rel.get("html_url") or f"https://github.com/{owner}/{repo}/releases/tag/{tag}",
                "prerelease": bool(rel.get("prerelease")),
                "author": (rel.get("author") or {}).get("login", ""),
                "body": body,
            }
            items.append(item)
            header = f"## {tag}"
            if name and name != tag:
                header += f" — {name}"
            if item["prerelease"]:
                header += " [pre-release]"
            if item["published_at"]:
                header += f" (published {item['published_at'][:10]})"
            lines.append(header)
            lines.extend(f"  {ln.strip()}" for ln in body.splitlines() if ln.strip())

        if not items:
            # Many repos only push tags — fall back so the watch is still useful.
            mode = "tags"
            tags = await self.get_json(
                f"{self.api_root}/repos/{owner}/{repo}/tags",
                headers=self._api_headers(),
                params={"per_page": self.per_page},
            )
            for tag in tags if isinstance(tags, list) else []:
                tag_name = str(tag.get("name") or "")
                items.append({
                    "tag": tag_name,
                    "name": tag_name,
                    "published_at": "",
                    "url": f"https://github.com/{owner}/{repo}/releases/tag/{tag_name}",
                    "prerelease": False,
                    "author": "",
                    "body": "",
                })
                lines.append(f"## {tag_name} (tag)")

        stable = [i["tag"] for i in items if not i["prerelease"] and parse_version(i["tag"])]
        latest = None
        for tag in stable:
            if latest is None or compare_versions(tag, latest) > 0:
                latest = tag
        text = "\n".join(lines) or f"No releases published yet for {owner}/{repo}."
        return FetchResult(
            url=url,
            title=f"{owner}/{repo} releases",
            raw_text=text,
            items=items,
            metadata={
                "repo": f"{owner}/{repo}",
                "mode": mode,
                "latest_tag": items[0]["tag"] if items else None,
                "latest_version": latest or (items[0]["tag"] if items else None),
                "versions": extract_versions(text),
                "html_url": f"https://github.com/{owner}/{repo}/releases",
            },
            source_type=self.source_type,
        )
