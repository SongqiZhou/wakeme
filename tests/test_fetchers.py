"""Fetchers: source auto-detection, HTML stripping, feeds, APIs, local files, size cap, errors.

Every HTTP call goes through ``httpx.MockTransport`` — the conftest kill-switch blocks real sockets.
"""

from __future__ import annotations

import json
from pathlib import Path
from urllib.parse import parse_qs

import httpx
import pytest

from conftest import mock_client, run
from watchhound.fetchers import (
    FetchError,
    LocalFetcher,
    ResponseTooLargeError,
    detect_source_type,
    fetch_url,
    normalize_target,
    parse_feed,
    parse_github_repo,
    parse_hn_url,
    parse_reddit_url,
)
from watchhound.fetchers.base import MAX_RESPONSE_BYTES
from watchhound.models import SourceType


# ------------------------------------------------------------------ detection
@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://linear.app/pricing", SourceType.WEB),
        ("example.com/pricing", SourceType.WEB),
        ("https://blog.example.com/feed", SourceType.RSS),
        ("https://example.com/atom.xml", SourceType.RSS),
        ("https://example.com/news.rss", SourceType.RSS),
        ("github://openai/codex", SourceType.GITHUB_RELEASES),
        ("https://github.com/openai/codex", SourceType.GITHUB_RELEASES),
        ("https://github.com/openai/codex/releases", SourceType.GITHUB_RELEASES),
        ("https://github.com/openai/codex/issues/12", SourceType.WEB),
        ("hn://top", SourceType.HACKERNEWS),
        ("https://news.ycombinator.com/newest", SourceType.HACKERNEWS),
        ("reddit://LocalLLaMA", SourceType.REDDIT),
        ("https://www.reddit.com/r/rust/top?t=day", SourceType.REDDIT),
        ("file:///tmp/prices.json", SourceType.LOCAL),
        ("./notes.md", SourceType.LOCAL),
    ],
)
def test_detect_source_type(url: str, expected: SourceType) -> None:
    assert detect_source_type(url) == expected


def test_normalize_target_adds_scheme_only_to_bare_domains() -> None:
    assert normalize_target("example.com/pricing") == "https://example.com/pricing"
    assert normalize_target("https://example.com") == "https://example.com"
    assert normalize_target("github://a/b") == "github://a/b"
    assert normalize_target("<https://x.io/a>") == "https://x.io/a"


def test_url_parsers() -> None:
    assert parse_github_repo("https://github.com/astral-sh/uv/releases") == ("astral-sh", "uv")
    assert parse_github_repo("github://openai/codex.git") == ("openai", "codex")
    with pytest.raises(FetchError):
        parse_github_repo("https://gitlab.com/a/b")
    assert parse_hn_url("hn://search?q=rust&points=100") == {"mode": "search", "query": "rust", "min_points": 100}
    assert parse_hn_url("https://news.ycombinator.com/")["mode"] == "top"
    with pytest.raises(FetchError):
        parse_hn_url("hn://search")
    assert parse_reddit_url("reddit://LocalLLaMA/top?t=week") == {"subreddit": "LocalLLaMA", "sort": "top", "t": "week"}
    with pytest.raises(FetchError):
        parse_reddit_url("https://www.reddit.com/user/someone")


# ------------------------------------------------------------------ web
HTML_PAGE = """<!doctype html>
<html><head>
  <title>Acme Cloud — Pricing</title>
  <meta name="description" content="Plans for every team">
  <style>.price{color:red}</style>
  <script>window.__CSRF__ = "secret-token"; trackEverything();</script>
</head>
<body>
  <nav><a href="/">Home</a> <a href="/blog">Blog nav link</a></nav>
  <div class="cookie-banner">We use cookies to improve your experience</div>
  <div id="newsletter-popup" class="popup">Subscribe to our newsletter!</div>
  <main>
    <h1>Acme Cloud Pricing</h1>
    <div class="plan"><h2>Pro</h2><p class="price">$99/mo</p></div>
    <p>Version v1.4.2 released</p>
    <a href="/docs/changelog">Read the changelog</a>
    <div style="display:none">hidden tracking pixel text</div>
    <!-- build 8f3a2c -->
  </main>
  <aside>Related posts sidebar</aside>
  <footer>© 2026 Acme Inc. All rights reserved.</footer>
  <noscript>Enable JavaScript</noscript>
</body></html>"""


def test_web_fetcher_strips_boilerplate() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, html=HTML_PAGE)

    async def go():
        async with mock_client(handler) as client:
            return await fetch_url("https://acme.example/pricing", client=client, user_agent="TestUA/1.0")

    result = run(go())
    text = result.raw_text
    assert result.source_type == SourceType.WEB
    assert result.title == "Acme Cloud — Pricing"
    assert result.status_code == 200
    for kept in ("Acme Cloud Pricing", "Pro", "$99/mo", "Version v1.4.2 released", "Read the changelog"):
        assert kept in text
    for stripped in ("trackEverything", "secret-token", "color:red", "Blog nav link", "cookies",
                     "newsletter", "hidden tracking", "build 8f3a2c", "Related posts", "All rights reserved",
                     "Enable JavaScript"):
        assert stripped not in text, stripped
    meta = result.metadata
    assert meta["description"] == "Plans for every team"
    assert [p["raw"] for p in meta["prices"]] == ["$99"]
    assert meta["versions"] == ["v1.4.2"]
    assert {"text": "Read the changelog", "url": "https://acme.example/docs/changelog"} in meta["links"]
    assert seen[0].headers["user-agent"] == "TestUA/1.0"


def test_web_fetcher_handles_json_and_plain_text() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api":
            return httpx.Response(200, json={"b": 2, "a": {"price": "$5"}})
        return httpx.Response(200, text="line one\n\n  line   two  ", headers={"content-type": "text/plain"})

    async def go():
        async with mock_client(handler) as client:
            return (await fetch_url("https://x.example/api", client=client),
                    await fetch_url("https://x.example/notes.txt", client=client))

    api, plain = run(go())
    assert api.raw_text.index('"a"') < api.raw_text.index('"b"')  # sorted, diff-stable
    assert api.metadata["prices"][0]["amount"] == 5.0
    assert plain.raw_text == "line one\nline two"


# ------------------------------------------------------------------ feeds
RSS_FEED = b"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:dc="http://purl.org/dc/elements/1.1/"><channel>
  <title>Acme Engineering</title>
  <item><title>Acme 2.0 is here</title><link>https://acme.example/blog/2-0</link>
    <description>&lt;p&gt;We shipped &lt;b&gt;v2.0.0&lt;/b&gt; today.&lt;/p&gt;</description>
    <pubDate>Sat, 12 Dec 2026 01:40:00 GMT</pubDate><guid>post-2</guid><category>release</category>
    <dc:creator>alice</dc:creator></item>
  <item><title>Faster queries</title><link>https://acme.example/blog/faster</link></item>
</channel></rss>"""

ATOM_FEED = b"""<?xml version="1.0" encoding="utf-8"?>
<feed xmlns="http://www.w3.org/2005/Atom">
  <title>Release notes</title>
  <entry>
    <title>v3.1.0 released</title>
    <link rel="self" href="https://x.example/self"/>
    <link rel="alternate" href="https://x.example/v3.1.0"/>
    <id>urn:x:3.1.0</id><updated>2026-12-12T00:00:00Z</updated>
    <summary>Now 20% cheaper at $8/mo</summary>
    <author><name>bob</name></author>
    <category term="pricing"/>
  </entry>
</feed>"""


def test_rss2_feed_parsing() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=RSS_FEED, headers={"content-type": "application/rss+xml"})

    async def go():
        async with mock_client(handler) as client:
            return await fetch_url("https://acme.example/feed", client=client)

    result = run(go())
    assert result.source_type == SourceType.RSS
    assert result.title == "Acme Engineering"
    assert result.metadata["feed_format"] == "rss2"
    assert result.metadata["item_count"] == 2
    first = result.items[0]
    assert first["title"] == "Acme 2.0 is here"
    assert first["summary"] == "We shipped v2.0.0 today."
    assert first["author"] == "alice" and first["categories"] == ["release"] and first["id"] == "post-2"
    assert result.raw_text.splitlines()[0] == "• Acme 2.0 is here — https://acme.example/blog/2-0"
    assert "v2.0.0" in result.metadata["versions"]


def test_atom_feed_parsing() -> None:
    result = parse_feed(ATOM_FEED, "https://x.example/atom.xml")
    assert result.metadata["feed_format"] == "atom"
    entry = result.items[0]
    assert entry["link"] == "https://x.example/v3.1.0"  # rel=alternate wins
    assert entry["author"] == "bob" and entry["categories"] == ["pricing"]
    assert entry["published"] == "2026-12-12T00:00:00Z"
    assert result.metadata["prices"][0]["amount"] == 8.0


def test_feed_rejects_entities_and_garbage() -> None:
    with pytest.raises(FetchError, match="DTD"):
        parse_feed(b'<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "b">]><rss></rss>')
    with pytest.raises(FetchError, match="Malformed"):
        parse_feed(b"<rss><channel>")
    with pytest.raises(FetchError, match="Unrecognised"):
        parse_feed(b"<html></html>")


def test_web_fetcher_transparently_parses_feeds() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=ATOM_FEED, headers={"content-type": "application/atom+xml"})

    async def go():
        async with mock_client(handler) as client:
            return await fetch_url("https://x.example/updates", client=client)

    assert run(go()).metadata["feed_format"] == "atom"


# ------------------------------------------------------------------ APIs
def test_github_releases_fetcher() -> None:
    releases = [
        {"tag_name": "v2.1.0-rc.1", "name": "RC", "prerelease": True, "published_at": "2026-12-11T10:00:00Z",
         "body": "Release candidate", "html_url": "https://github.com/openai/codex/releases/tag/v2.1.0-rc.1"},
        {"tag_name": "v2.0.0", "name": "Codex 2.0", "prerelease": False, "published_at": "2026-12-10T10:00:00Z",
         "body": "Big release\r\n- new agent mode", "author": {"login": "octo"}},
        {"tag_name": "v9.9.9", "draft": True, "body": "secret draft"},
        {"tag_name": "v1.9.0", "name": "v1.9.0", "prerelease": False, "published_at": "2026-11-01T10:00:00Z"},
    ]
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        assert request.url.host == "api.github.com"
        assert request.url.path == "/repos/openai/codex/releases"
        return httpx.Response(200, json=releases)

    async def go():
        async with mock_client(handler) as client:
            return await fetch_url("https://github.com/openai/codex", client=client)

    result = run(go())
    assert result.source_type == SourceType.GITHUB_RELEASES
    assert [i["tag"] for i in result.items] == ["v2.1.0-rc.1", "v2.0.0", "v1.9.0"]  # draft skipped
    assert result.metadata["latest_version"] == "v2.0.0"  # newest *stable*
    assert result.metadata["latest_tag"] == "v2.1.0-rc.1"
    assert "## v2.0.0 — Codex 2.0 (published 2026-12-10)" in result.raw_text
    assert "[pre-release]" in result.raw_text and "secret draft" not in result.raw_text
    assert seen[0].headers["accept"] == "application/vnd.github+json"
    assert seen[0].url.params["per_page"] == "5"
    assert "authorization" not in seen[0].headers


def test_github_falls_back_to_tags_and_uses_token(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GITHUB_TOKEN", "ghp_test")

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["authorization"] == "Bearer ghp_test"
        if request.url.path.endswith("/releases"):
            return httpx.Response(200, json=[])
        return httpx.Response(200, json=[{"name": "v0.3.0"}, {"name": "v0.2.0"}])

    async def go():
        async with mock_client(handler) as client:
            return await fetch_url("github://acme/tool", client=client)

    result = run(go())
    assert result.metadata["mode"] == "tags"
    assert result.metadata["latest_version"] == "v0.3.0"
    assert "## v0.3.0 (tag)" in result.raw_text


def _hn_hit(i: int, points: int) -> dict:
    return {"objectID": str(i), "title": f"Story {i}", "url": f"https://s{i}.example", "points": points,
            "num_comments": 3, "author": "pg", "created_at": "2026-12-12T00:00:00Z"}


def test_hackernews_top_and_search() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"hits": [_hn_hit(1, 250), _hn_hit(2, 120), {"objectID": "3", "title": ""}]})

    async def go():
        async with mock_client(handler) as client:
            return (await fetch_url("hn://top", client=client),
                    await fetch_url("hn://search?q=llm+agents&points=100", client=client))

    top, search = run(go())
    assert seen[0].url.path == "/api/v1/search" and seen[0].url.params["tags"] == "front_page"
    assert seen[1].url.path == "/api/v1/search_by_date"
    assert seen[1].url.params["query"] == "llm agents"
    assert seen[1].url.params["numericFilters"] == "points>=100"
    assert top.metadata["item_count"] == 2 and top.metadata["top_points"] == 250
    assert top.raw_text.splitlines() == ["• Story 1 — https://s1.example", "• Story 2 — https://s2.example"]
    assert "250" not in top.raw_text  # vote counters stay out of the diffed text
    assert search.title == "Hacker News · “llm agents”"


def test_reddit_json_listing() -> None:
    seen: list[httpx.Request] = []
    listing = {"data": {"children": [
        {"data": {"title": "New 70B model drops", "permalink": "/r/LocalLLaMA/comments/abc/x/", "score": 900,
                  "num_comments": 120, "author": "u1", "link_flair_text": "News", "selftext": "Weights\nare out"}},
        {"data": {"title": "", "permalink": "/r/LocalLLaMA/comments/zzz/"}},
    ]}}

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=listing)

    async def go():
        async with mock_client(handler) as client:
            return await fetch_url("reddit://LocalLLaMA", client=client)

    result = run(go())
    assert seen[0].url.path == "/r/LocalLLaMA/new.json"
    assert seen[0].url.params["raw_json"] == "1"
    assert seen[0].headers["user-agent"].startswith("python:watchhound")
    assert result.metadata["item_count"] == 1
    assert result.raw_text.splitlines() == [
        "• [News] New 70B model drops — https://www.reddit.com/r/LocalLLaMA/comments/abc/x/",
        "  Weights are out",
    ]


# ------------------------------------------------------------------ local
def test_local_fetcher_html_text_and_json(tmp_path: Path) -> None:
    (tmp_path / "page.html").write_text(HTML_PAGE, encoding="utf-8")
    (tmp_path / "notes.md").write_text("# Notes\n\n\nPrice now $12  \n", encoding="utf-8")
    (tmp_path / "prices.json").write_text(json.dumps([{"sku": "pro", "price": 99}]), encoding="utf-8")

    html = run(fetch_url((tmp_path / "page.html").as_uri()))
    assert html.source_type == SourceType.LOCAL
    assert "Acme Cloud Pricing" in html.raw_text and "trackEverything" not in html.raw_text
    assert html.title == "Acme Cloud — Pricing"

    md = run(fetch_url(str(tmp_path / "notes.md")))
    assert md.raw_text == "# Notes\nPrice now $12"
    assert md.metadata["prices"][0]["amount"] == 12.0

    data = run(LocalFetcher().fetch(str(tmp_path / "prices.json")))
    assert data.items == [{"sku": "pro", "price": 99}]
    assert '"price": 99' in data.raw_text


def test_local_fetcher_errors(tmp_path: Path) -> None:
    with pytest.raises(FetchError, match="not found"):
        run(fetch_url(f"file://{tmp_path}/missing.html"))
    big = tmp_path / "big.txt"
    big.write_bytes(b"x" * 4096)
    with pytest.raises(ResponseTooLargeError):
        run(LocalFetcher(max_bytes=2048).fetch(str(big)))
    (tmp_path / "bad.json").write_text("{nope", encoding="utf-8")
    with pytest.raises(FetchError, match="Invalid JSON"):
        run(LocalFetcher().fetch(str(tmp_path / "bad.json")))


# ------------------------------------------------------------------ limits & errors
def test_response_size_cap_declared_length() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"a" * (MAX_RESPONSE_BYTES + 1), headers={"content-type": "text/html"})

    async def go():
        async with mock_client(handler) as client:
            return await fetch_url("https://huge.example/", client=client)

    with pytest.raises(ResponseTooLargeError, match="too large"):
        run(go())
    assert MAX_RESPONSE_BYTES == 2 * 1024 * 1024


def test_response_size_cap_streamed_without_length() -> None:
    async def chunks():
        for _ in range(5):
            yield b"b" * 1024

    def handler(request: httpx.Request) -> httpx.Response:
        # An async generator body has no Content-Length, so the cap must trip mid-stream.
        return httpx.Response(200, content=chunks(), headers={"content-type": "text/html"})

    async def go():
        async with mock_client(handler) as client:
            return await fetch_url("https://stream.example/", client=client, max_bytes=2048)

    with pytest.raises(ResponseTooLargeError, match="exceeded"):
        run(go())


def test_http_404_raises_fetch_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, text="nope")

    async def go():
        async with mock_client(handler) as client:
            return await fetch_url("https://gone.example/page", client=client)

    with pytest.raises(FetchError) as info:
        run(go())
    assert info.value.status_code == 404
    assert "HTTP 404" in str(info.value)


def test_transport_errors_become_fetch_errors() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    async def go():
        async with mock_client(handler) as client:
            return await fetch_url("https://down.example/", client=client)

    with pytest.raises(FetchError, match="ConnectError"):
        run(go())


def test_invalid_json_api_raises_fetch_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="<html>rate limited</html>")

    async def go():
        async with mock_client(handler) as client:
            return await fetch_url("hn://top", client=client)

    with pytest.raises(FetchError, match="Invalid JSON"):
        run(go())


def test_network_kill_switch_is_active() -> None:
    """Sanity check: a fetch without a mock client must never reach the internet."""
    with pytest.raises(RuntimeError, match="network access is disabled"):
        run(fetch_url("https://example.com/"))


def test_query_params_are_encoded() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"hits": []})

    async def go():
        async with mock_client(handler) as client:
            return await fetch_url("hn://search?q=c%2B%2B+jobs", client=client)

    run(go())
    assert parse_qs(seen[0].url.query.decode())["query"] == ["c++ jobs"]


def test_parse_html_utf8_bytes_without_meta_charset() -> None:
    from watchhound.fetchers.web import parse_html

    raw = "<html><title>定价 — 实时追踪</title><body><p>Pro — 50% 降价至 ¥49</p></body></html>".encode("utf-8")
    parsed = parse_html(raw)
    assert parsed["title"] == "定价 — 实时追踪"
    assert "Pro — 50% 降价至 ¥49" in parsed["text"]
    assert "â€" not in parsed["text"]
