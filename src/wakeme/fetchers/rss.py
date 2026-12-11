"""RSS 2.0 / RSS 1.0 (RDF) / Atom feed fetcher using only the stdlib XML parser."""

from __future__ import annotations

import xml.etree.ElementTree as ET
from typing import Any

from ..models import SourceType
from ..signals import extract_prices, extract_versions
from ..utils import truncate
from .base import BaseFetcher, FetchError, FetchResult
from .web import html_to_text

__all__ = ["RSSFetcher", "parse_feed"]

MAX_ITEMS = 30
SUMMARY_CHARS = 280


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1].lower() if isinstance(tag, str) else ""


def _child(elem: ET.Element, *names: str) -> ET.Element | None:
    wanted = {n.lower() for n in names}
    for child in elem:
        if _local(child.tag) in wanted:
            return child
    return None


def _text(elem: ET.Element | None) -> str:
    if elem is None:
        return ""
    return "".join(elem.itertext()).strip()


def _atom_link(entry: ET.Element) -> str:
    fallback = ""
    for child in entry:
        if _local(child.tag) != "link":
            continue
        href = child.attrib.get("href", "").strip()
        rel = child.attrib.get("rel", "alternate")
        if rel == "alternate" and href:
            return href
        fallback = fallback or href
    return fallback


def _parse_item(elem: ET.Element, atom: bool) -> dict[str, Any]:
    title = html_to_text(_text(_child(elem, "title")))
    if atom:
        link = _atom_link(elem)
        published = _text(_child(elem, "published", "updated"))
        summary_raw = _text(_child(elem, "summary", "content"))
        guid = _text(_child(elem, "id")) or link
        author_el = _child(elem, "author")
        author = _text(_child(author_el, "name")) if author_el is not None else ""
    else:
        link = _text(_child(elem, "link"))
        published = _text(_child(elem, "pubdate", "date", "published", "updated"))
        summary_raw = _text(_child(elem, "description", "encoded", "summary"))
        guid = _text(_child(elem, "guid")) or link
        author = _text(_child(elem, "author", "creator"))
    categories = [
        (c.attrib.get("term") or _text(c)).strip()
        for c in elem
        if _local(c.tag) in ("category", "subject")
    ]
    return {
        "title": title or "(untitled)",
        "link": link,
        "published": published,
        "summary": truncate(html_to_text(summary_raw).replace("\n", " "), SUMMARY_CHARS),
        "id": guid,
        "author": author,
        "categories": [c for c in categories if c][:8],
    }


def parse_feed(content: bytes | str, url: str = "") -> FetchResult:
    """Parse RSS/Atom bytes into a :class:`FetchResult` (raises :class:`FetchError`)."""
    raw = content.encode("utf-8") if isinstance(content, str) else content
    head = raw[:4096].lower()
    if b"<!entity" in head:
        raise FetchError("Refusing to parse feed with inline DTD entities", url=url)
    try:
        root = ET.fromstring(raw)
    except ET.ParseError as exc:
        raise FetchError(f"Malformed feed XML: {exc}", url=url) from exc

    kind = _local(root.tag)
    items: list[dict[str, Any]] = []
    feed_title = ""
    if kind == "feed":  # Atom
        feed_title = _text(_child(root, "title"))
        for entry in root:
            if _local(entry.tag) == "entry":
                items.append(_parse_item(entry, atom=True))
        fmt = "atom"
    elif kind in ("rss", "rdf"):
        channel = _child(root, "channel")
        if channel is not None:
            feed_title = _text(_child(channel, "title"))
        container_items = channel if (channel is not None and kind == "rss") else root
        for elem in container_items.iter():
            if _local(elem.tag) == "item":
                items.append(_parse_item(elem, atom=False))
        fmt = "rss2" if kind == "rss" else "rss1"
    else:
        raise FetchError(f"Unrecognised feed root <{kind}>", url=url)

    items = items[:MAX_ITEMS]
    lines: list[str] = []
    for item in items:
        line = f"• {item['title']}"
        if item["link"]:
            line += f" — {item['link']}"
        lines.append(line)
        if item["summary"]:
            lines.append(f"  {item['summary']}")
    text = "\n".join(lines)
    return FetchResult(
        url=url,
        title=html_to_text(feed_title) or url,
        raw_text=text,
        items=items,
        metadata={
            "feed_format": fmt,
            "item_count": len(items),
            "latest_item": items[0]["title"] if items else None,
            "prices": extract_prices(text),
            "versions": extract_versions(text),
        },
        source_type=SourceType.RSS,
    )


class RSSFetcher(BaseFetcher):
    source_type = SourceType.RSS

    async def fetch(self, url: str) -> FetchResult:
        payload = await self.http_get(
            url, headers={"Accept": "application/rss+xml, application/atom+xml, application/xml;q=0.9, */*;q=0.5"}
        )
        result = parse_feed(payload.content, url)
        result.status_code = payload.status_code
        result.metadata["final_url"] = payload.url
        return result
