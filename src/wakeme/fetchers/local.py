"""Local file fetcher — watch log files, exported price sheets, or run deterministic demos."""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse
from urllib.request import url2pathname

from ..models import SourceType
from ..signals import extract_prices, extract_versions
from .base import BaseFetcher, FetchError, FetchResult, ResponseTooLargeError
from .web import _clean_lines, json_to_text, looks_like_feed, parse_html

__all__ = ["LocalFetcher", "resolve_local_path"]

TEXT_SUFFIXES = {".txt", ".md", ".markdown", ".log", ".csv", ".tsv", ".yaml", ".yml", ".rst", ""}
HTML_SUFFIXES = {".html", ".htm", ".xhtml"}
FEED_SUFFIXES = {".xml", ".rss", ".atom"}


def resolve_local_path(url: str) -> Path:
    """``file:///tmp/a.html`` / ``~/notes.md`` / ``./prices.json`` -> absolute Path."""
    raw = url.strip()
    if raw.lower().startswith("file:"):
        parsed = urlparse(raw)
        path_part = parsed.path
        if parsed.netloc and parsed.netloc not in ("", "localhost"):
            path_part = f"//{parsed.netloc}{parsed.path}"  # UNC-style
        path = Path(url2pathname(unquote(path_part)))
    else:
        path = Path(raw)
    return path.expanduser().resolve()


class LocalFetcher(BaseFetcher):
    source_type = SourceType.LOCAL

    def _read(self, path: Path) -> bytes:
        if not path.exists():
            raise FetchError(f"Local file not found: {path}", url=str(path))
        if not path.is_file():
            raise FetchError(f"Not a regular file: {path}", url=str(path))
        size = path.stat().st_size
        if size > self.max_bytes:
            raise ResponseTooLargeError(
                f"Local file too large: {size:,} bytes > {self.max_bytes:,} cap", url=str(path)
            )
        with path.open("rb") as fh:
            return fh.read(self.max_bytes + 1)

    async def fetch(self, url: str) -> FetchResult:
        path = resolve_local_path(url)
        try:
            content = await asyncio.to_thread(self._read, path)
        except OSError as exc:
            raise FetchError(f"Cannot read {path}: {exc}", url=url) from exc
        suffix = path.suffix.lower()
        stat = path.stat()
        base_meta: dict[str, Any] = {
            "path": str(path),
            "bytes": len(content),
            "mtime": stat.st_mtime,
            "suffix": suffix,
        }

        if suffix in FEED_SUFFIXES or (suffix not in HTML_SUFFIXES and looks_like_feed(content)):
            from .rss import parse_feed

            result = parse_feed(content, url)
            result.metadata.update(base_meta)
            result.source_type = self.source_type
            return result

        if suffix in HTML_SUFFIXES:
            parsed = parse_html(content, path.as_uri())
            return FetchResult(
                url=url,
                title=parsed["title"] or path.name,
                raw_text=parsed["text"],
                metadata={
                    **base_meta,
                    "description": parsed["description"],
                    "links": parsed["links"],
                    "prices": parsed["prices"],
                    "versions": parsed["versions"],
                },
                source_type=self.source_type,
            )

        text = content.decode("utf-8", errors="replace")
        items: list[dict[str, Any]] = []
        if suffix == ".json":
            try:
                data = json.loads(text)
            except ValueError as exc:
                raise FetchError(f"Invalid JSON in {path}: {exc}", url=url) from exc
            if isinstance(data, list):
                items = [d if isinstance(d, dict) else {"value": d} for d in data[:200]]
            text = json_to_text(data)
        else:
            text = "\n".join(_clean_lines(text))
        return FetchResult(
            url=url,
            title=path.name,
            raw_text=text,
            items=items,
            metadata={
                **base_meta,
                "prices": extract_prices(text),
                "versions": extract_versions(text),
            },
            source_type=self.source_type,
        )


def is_local_target(url: str) -> bool:
    raw = url.strip()
    if raw.lower().startswith("file:"):
        return True
    if "://" in raw:
        return False
    if raw.startswith(("/", "./", "../", "~", ".\\")) or (len(raw) > 2 and raw[1] == ":" and raw[2] in "\\/"):
        return True
    try:
        return os.path.exists(os.path.expanduser(raw)) and not raw.startswith("www.")
    except (OSError, ValueError):
        return False
