"""Generic web page fetcher: HTML -> clean text + title + prices + versions + key links."""

from __future__ import annotations

import json
import re
import warnings
from typing import Any
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup, MarkupResemblesLocatorWarning
from bs4.element import Comment, Tag

from ..models import SourceType
from ..signals import extract_prices, extract_versions
from .base import BaseFetcher, FetchResult

__all__ = ["WebFetcher", "parse_html", "html_to_text", "json_to_text", "looks_like_feed"]

STRIP_TAGS = (
    "script", "style", "noscript", "template", "svg", "canvas", "iframe", "object",
    "embed", "nav", "footer", "aside", "form[role=search]", "dialog",
)
BOILERPLATE_RE = re.compile(
    r"(?:^|[\s_-])(?:ads?|advert\w*|adsbygoogle|sponsor\w*|promo-?banner|cookie\w*|consent|gdpr|"
    r"newsletter|subscribe-?box|popup|modal|social|share|sharing|breadcrumbs?|skip-?link|"
    r"site-?footer|site-?nav|navbar|sidebar|related-?posts?|comments?-?section|"
    r"outbrain|taboola|disqus)(?:$|[\s_-])",
    re.IGNORECASE,
)
BOILERPLATE_ROLES = {"navigation", "contentinfo", "complementary", "search", "dialog", "alert"}
BLOCK_TAGS = {
    "p", "div", "section", "article", "main", "header", "li", "ul", "ol", "dl", "dt", "dd",
    "table", "tr", "td", "th", "thead", "tbody", "h1", "h2", "h3", "h4", "h5", "h6",
    "blockquote", "pre", "figure", "figcaption", "details", "summary", "address", "hr",
    "label", "option", "caption",
}
_WS_RE = re.compile(r"[ \t\r\f\v  -​　]+")
MAX_LINKS = 40


def _is_boilerplate(tag: Tag) -> bool:
    attrs = tag.attrs or {}
    if str(attrs.get("aria-hidden", "")).lower() == "true":
        return True
    if str(attrs.get("role", "")).lower() in BOILERPLATE_ROLES:
        return True
    if "hidden" in attrs and tag.name not in ("input",):
        return True
    style = str(attrs.get("style", "")).replace(" ", "").lower()
    if "display:none" in style or "visibility:hidden" in style:
        return True
    classes = attrs.get("class") or []
    if isinstance(classes, str):
        classes = [classes]
    ident = " ".join([*classes, str(attrs.get("id", ""))])
    return bool(ident.strip()) and bool(BOILERPLATE_RE.search(ident))


def _clean_lines(text: str) -> list[str]:
    lines: list[str] = []
    for raw in text.splitlines():
        line = _WS_RE.sub(" ", raw).strip()
        if not line:
            continue
        if lines and lines[-1] == line:
            continue
        lines.append(line)
    return lines


def parse_html(html: str | bytes, base_url: str = "") -> dict[str, Any]:
    """Parse HTML into ``{title, text, links, prices, versions, description}``."""
    markup: str | bytes = html
    if isinstance(html, bytes):
        try:
            markup = html.decode("utf-8")
        except UnicodeDecodeError:
            markup = html
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", MarkupResemblesLocatorWarning)
        soup = BeautifulSoup(markup, "lxml")

    title = ""
    if soup.title and soup.title.string:
        title = _WS_RE.sub(" ", soup.title.string).strip()
    description = ""
    meta = soup.find("meta", attrs={"name": "description"}) or soup.find(
        "meta", attrs={"property": "og:description"}
    )
    if isinstance(meta, Tag) and meta.get("content"):
        description = _WS_RE.sub(" ", str(meta.get("content"))).strip()

    for comment in soup.find_all(string=lambda s: isinstance(s, Comment)):
        comment.extract()
    for selector in STRIP_TAGS:
        for tag in soup.select(selector):
            tag.decompose()
    for tag in list(soup.find_all(True)):
        if getattr(tag, "decomposed", False) or tag.attrs is None:
            continue
        if tag.name in ("html", "body", "main", "article"):
            continue
        if _is_boilerplate(tag):
            tag.decompose()

    if not title:
        h1 = soup.find("h1")
        if h1:
            title = _WS_RE.sub(" ", h1.get_text(" ")).strip()

    links: list[dict[str, str]] = []
    seen: set[str] = set()
    root = soup.body or soup
    for anchor in root.find_all("a", href=True):
        href = str(anchor.get("href", "")).strip()
        if not href or href.startswith(("#", "javascript:", "mailto:", "tel:", "data:")):
            continue
        absolute = urljoin(base_url, href) if base_url else href
        text = _WS_RE.sub(" ", anchor.get_text(" ")).strip()
        if not text or absolute in seen:
            continue
        seen.add(absolute)
        links.append({"text": text[:120], "url": absolute})
        if len(links) >= MAX_LINKS:
            break

    for br in root.find_all("br"):
        br.replace_with("\n")
    for tag in root.find_all(BLOCK_TAGS):
        tag.insert_before("\n")
        tag.insert_after("\n")
    lines = _clean_lines(root.get_text())
    text = "\n".join(lines)
    return {
        "title": title,
        "description": description,
        "text": text,
        "links": links,
        "prices": extract_prices(text),
        "versions": extract_versions(text),
    }


def html_to_text(fragment: str | None) -> str:
    """Strip tags from a small HTML fragment (feed summaries, release notes)."""
    if not fragment:
        return ""
    if "<" not in fragment and "&" not in fragment:
        return _WS_RE.sub(" ", fragment).strip()
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", MarkupResemblesLocatorWarning)
        soup = BeautifulSoup(fragment, "lxml")
    for br in soup.find_all("br"):
        br.replace_with("\n")
    for tag in soup.find_all(BLOCK_TAGS):
        tag.insert_after("\n")
    return "\n".join(_clean_lines(soup.get_text()))


def json_to_text(data: Any, max_chars: int = 200_000) -> str:
    """Stable, diff-friendly rendering of JSON (sorted keys, one value per line)."""
    text = json.dumps(data, indent=2, sort_keys=True, ensure_ascii=False, default=str)
    return text[:max_chars]


def looks_like_feed(content: bytes | str, content_type: str = "") -> bool:
    ct = content_type.lower()
    if any(t in ct for t in ("rss", "atom")):
        return True
    head = (content[:600].decode("utf-8", "ignore") if isinstance(content, bytes) else content[:600]).lower()
    return ("<rss" in head or "<feed" in head or "<rdf:rdf" in head) and "<html" not in head


class WebFetcher(BaseFetcher):
    """Fetches arbitrary web pages (and transparently handles JSON APIs and feeds)."""

    source_type = SourceType.WEB

    async def fetch(self, url: str) -> FetchResult:
        payload = await self.http_get(url)
        ctype = payload.content_type
        if "json" in ctype:
            try:
                data = json.loads(payload.text())
            except ValueError:
                data = None
            if data is not None:
                text = json_to_text(data)
                return FetchResult(
                    url=url,
                    title=urlparse(url).netloc,
                    raw_text=text,
                    metadata={
                        "content_type": ctype,
                        "final_url": payload.url,
                        "bytes": len(payload.content),
                        "prices": extract_prices(text),
                        "versions": extract_versions(text),
                    },
                    status_code=payload.status_code,
                    source_type=self.source_type,
                )
        if looks_like_feed(payload.content, ctype) or ("xml" in ctype and "html" not in ctype):
            from .rss import parse_feed

            result = parse_feed(payload.content, url)
            result.status_code = payload.status_code
            result.metadata.setdefault("final_url", payload.url)
            return result

        if "text/plain" in ctype or "markdown" in ctype:
            text = "\n".join(_clean_lines(payload.text()))
            return FetchResult(
                url=url,
                title=urlparse(url).path.rsplit("/", 1)[-1] or urlparse(url).netloc,
                raw_text=text,
                metadata={
                    "content_type": ctype,
                    "final_url": payload.url,
                    "bytes": len(payload.content),
                    "prices": extract_prices(text),
                    "versions": extract_versions(text),
                },
                status_code=payload.status_code,
                source_type=self.source_type,
            )

        parsed = parse_html(payload.content, payload.url)
        return FetchResult(
            url=url,
            title=parsed["title"] or urlparse(url).netloc,
            raw_text=parsed["text"],
            items=[],
            metadata={
                "content_type": ctype,
                "final_url": payload.url,
                "bytes": len(payload.content),
                "description": parsed["description"],
                "links": parsed["links"],
                "prices": parsed["prices"],
                "versions": parsed["versions"],
            },
            status_code=payload.status_code,
            source_type=self.source_type,
        )
