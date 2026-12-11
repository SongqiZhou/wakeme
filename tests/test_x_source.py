"""X (Twitter) accounts: detection, the official API, RSS bridges and helpful errors."""

from __future__ import annotations

from typing import Any, Callable

import httpx
import pytest

from conftest import mock_client, run, web_call
from wakeme.config import load_config, redact_config
from wakeme.engine import WatchEngine
from wakeme.fetchers import FetchError, detect_source_type, fetch_url, parse_x_username
from wakeme.fetchers.x import x_feed_url
from wakeme.models import AppConfig, SourceType, XConfig
from wakeme.planner import HeuristicPlanner
from wakeme.utils import domain_of
from wakeme.web.app import create_app

BASE = "https://rsshub.example.com"


def fetch(url: str, handler: Callable[[httpx.Request], httpx.Response], x: XConfig | None) -> Any:
    async def go() -> Any:
        async with mock_client(handler) as client:
            return await fetch_url(url, client=client, x_config=x)

    return run(go())


def unreachable(request: httpx.Request) -> httpx.Response:
    raise AssertionError(f"unexpected request: {request.url}")


# ======================================================================= detection
@pytest.mark.parametrize("url", [
    "x://@OpenAI", "x://OpenAI", "https://x.com/OpenAI", "x.com/OpenAI", "https://twitter.com/OpenAI?lang=en",
    "http://www.twitter.com/OpenAI/", "https://mobile.x.com/OpenAI/media", "https://x.com/@OpenAI",
])
def test_accounts_are_detected(url: str) -> None:
    assert detect_source_type(url) == SourceType.X and parse_x_username(url) == "OpenAI"


@pytest.mark.parametrize("url", [
    "https://x.com/home", "https://x.com/search?q=ai", "https://x.com/i/lists/1", "https://x.com/", "https://netflix.com/OpenAI",
    "https://x.com.evil.example/OpenAI", "https://developer.x.com/en/docs",
])
def test_other_pages_are_not(url: str) -> None:
    assert detect_source_type(url) == SourceType.WEB


@pytest.mark.parametrize("url", ["x://", "x://@way_too_long_username", "x://@a/b", "x://@a-b"])
def test_bad_accounts_are_explained(url: str) -> None:
    with pytest.raises(FetchError, match="X account"):
        parse_x_username(url)


def test_single_posts_point_to_the_account() -> None:
    with pytest.raises(FetchError, match="x://@OpenAI"):
        parse_x_username("https://x.com/OpenAI/status/123")


@pytest.mark.parametrize("prompt", [
    "盯紧x://@OpenAI，发布新模型就叫醒我", "Watch x.com/OpenAI for launches", "Tell me when @OpenAI tweets about a new model",
    "推特上 @OpenAI 发新模型就提醒我",
])
def test_planner(prompt: str) -> None:
    watch = HeuristicPlanner().plan(prompt)
    assert watch.source_type == SourceType.X and watch.name == "@OpenAI on X" and "x" in watch.tags
    assert [parse_x_username(u) for u in watch.urls] == ["OpenAI"]
    assert domain_of("x://@OpenAI") == "x:@OpenAI"


# ======================================================================= official API
def api(likes: int = 1, token: str = "TOKEN", tweets: list[dict[str, Any]] | None = None,
        ) -> tuple[Callable[[httpx.Request], httpx.Response], list[httpx.Request]]:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        assert request.headers["Authorization"] == f"Bearer {token}" and request.url.host == "api.x.com"
        if request.url.path == "/2/users/by/username/OpenAI":
            return httpx.Response(200, json={"data": {"id": "42", "name": "OpenAI Inc", "username": "OpenAI"}})
        assert request.url.path == "/2/users/42/tweets"
        return httpx.Response(200, json={"data": tweets if tweets is not None else [
            {"id": "9", "text": "GPT &amp; friends\nare here", "created_at": "2026-12-01T10:00:00.000Z",
             "public_metrics": {"like_count": likes, "retweet_count": likes * 2}}]})

    return handler, seen


def test_api_fetch_ignores_like_counts() -> None:
    handler, seen = api(likes=777)
    result = fetch("x://@OpenAI", handler, XConfig(bearer_token="TOKEN", rss_base_url=BASE))  # the API wins
    assert dict(seen[1].url.params) == {"max_results": "10", "tweet.fields": "created_at,public_metrics"}
    assert result.source_type == SourceType.X and result.title == "OpenAI Inc (@OpenAI) on X"
    assert result.raw_text == "• [2026-12-01] GPT & friends are here — https://x.com/OpenAI/status/9"
    assert result.items[0]["public_metrics"]["like_count"] == 777
    assert fetch("x://@OpenAI", api(likes=9999)[0], XConfig(bearer_token="TOKEN")).raw_text == result.raw_text


def test_api_without_posts() -> None:
    assert "No posts yet" in fetch("x://@OpenAI", api(tweets=[])[0], XConfig(bearer_token="TOKEN")).raw_text


@pytest.mark.parametrize(("answer", "message"), [
    (httpx.Response(401, json={}), "X_BEARER_TOKEN"), (httpx.Response(429, json={}), "rate limit"),
    (httpx.Response(200, json={"errors": [{"detail": "Could not find user"}]}), "Could not find user"),
    (httpx.Response(200, json=[]), "unexpected"), (httpx.Response(200, json={"data": {"id": "../evil"}}), "not found"),
])
def test_api_errors(answer: httpx.Response, message: str) -> None:
    with pytest.raises(FetchError, match=message) as err:
        fetch("x://@OpenAI", lambda request: answer, XConfig(bearer_token="TOPSECRET"))
    assert "TOPSECRET" not in str(err.value)


# ======================================================================= RSS bridges
def feed(*items: tuple[str, str]) -> bytes:
    body = "".join(f"<item><title>{title}</title><link>{link}</link><description>{title}</description>"
                   "<pubDate>Tue, 01 Dec 2026 10:00:00 GMT</pubDate></item>" for title, link in items)
    return f'<?xml version="1.0"?><rss version="2.0"><channel><title>t</title>{body}</channel></rss>'.encode()


@pytest.mark.parametrize(("base", "expected"), [
    (BASE, f"{BASE}/twitter/user/OpenAI"), (BASE + "/", f"{BASE}/twitter/user/OpenAI"),
    (BASE + "/twitter/user", f"{BASE}/twitter/user/OpenAI"), (BASE + "?key=K", f"{BASE}/twitter/user/OpenAI?key=K"),
    ("https://nitter.example.com", "https://nitter.example.com/OpenAI/rss"),
    ("https://birds.example.com/{username}/rss", "https://birds.example.com/OpenAI/rss"),
])
def test_bridge_urls(base: str, expected: str) -> None:
    assert x_feed_url(base, "OpenAI") == expected


@pytest.mark.parametrize(("base", "link"), [
    (BASE, "https://x.com/OpenAI/status/9"), ("https://nitter.example.com", "https://nitter.example.com/OpenAI/status/9#m"),
])
def test_bridges_give_the_same_text(base: str, link: str) -> None:
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        return httpx.Response(200, content=feed(("New model", link)))

    result = fetch("https://twitter.com/OpenAI", handler, XConfig(rss_base_url=base))
    assert seen == [x_feed_url(base, "OpenAI")]
    assert result.raw_text == "• [2026-12-01] New model — https://x.com/OpenAI/status/9"
    assert result.metadata["mode"] == "rss" and result.title == "@OpenAI on X"


@pytest.mark.parametrize("answer", [httpx.Response(503), httpx.Response(200, content=b"<html>"), httpx.Response(200, content=feed())])
def test_bridge_errors_do_not_quote_the_address(answer: httpx.Response) -> None:
    with pytest.raises(FetchError, match="X RSS bridge") as err:
        fetch("x://@OpenAI", lambda request: answer, XConfig(rss_base_url=BASE + "?key=TOPSECRET"))
    assert "TOPSECRET" not in str(err.value)


# ======================================================================= configuration
def test_unconfigured_error_is_bilingual_and_says_what_to_do() -> None:
    with pytest.raises(FetchError) as err:
        fetch("x://@OpenAI", unreachable, XConfig())
    for needle in ("WAKEME_X_RSS_BASE", "X_BEARER_TOKEN", "RSSHub", "Settings → Sources", "监控 X"):
        assert needle in str(err.value)


def test_environment_and_redaction(monkeypatch: pytest.MonkeyPatch) -> None:
    env = {"X_BEARER_TOKEN": "AAAA-TOPSECRET-BBBB", "WAKEME_X_RSS_BASE": f"{BASE}?key=TOPSECRET"}
    config = load_config(use_file=False, env=env)
    assert config.x.backend() == "api" and "TOPSECRET" not in repr(config)
    assert redact_config(config)["x"] == {"bearer_token": "AAAA••••••BBB", "rss_base_url": f"{BASE}/••••••"}
    monkeypatch.setenv("WAKEME_X_RSS_BASE", BASE)  # used when fetch_url is called without a config
    result = fetch("x://@OpenAI", lambda request: httpx.Response(200, content=feed(("a", "https://x.com/a/status/1"))), None)
    assert result.metadata["mode"] == "rss"


def test_settings_hot_reload_reaches_the_engine(config: AppConfig, storage: Any) -> None:
    client = mock_client(api(token="NEWTOKEN")[0])
    app = create_app(config, engine=WatchEngine(config, storage, http_client=client))
    watch = web_call(app, "POST", "/api/watches", json={"prompt": "Watch x://@OpenAI", "run_baseline": True}).json()
    assert watch["baseline"][0]["status"] == "error" and "X_BEARER_TOKEN" in watch["baseline"][0]["error"]

    saved = web_call(app, "PUT", "/api/settings", json={"x_bearer_token": "NEWTOKEN", "x_rss_base_url": BASE})
    assert "NEWTOKEN" not in saved.text
    assert saved.json()["sources"]["x"] == {"configured": True, "backend": "api", "masked": "••••••", "rss_base_url": BASE}
    assert load_config().x.bearer_token == "NEWTOKEN"
    run_result = web_call(app, "POST", f"/api/watches/{watch['watch']['id']}/run", json={}).json()
    assert run_result["results"][0]["status"] == "baseline"

    web_call(app, "PUT", "/api/settings", json={"x_rss_base_url": ""})  # emptied in the form = removed
    assert app.config.x.rss_base_url is None and app.config.x.bearer_token == "NEWTOKEN"
    web_call(app, "PUT", "/api/settings", json={"clear_secrets": ["x_bearer_token"]})
    assert load_config().x.backend() is None
