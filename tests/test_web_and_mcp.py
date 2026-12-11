"""Radar Command Center (pure ASGI, via httpx.ASGITransport) and the stdio MCP server."""

from __future__ import annotations

import io
import json
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any, AsyncIterator

import httpx
import pytest
from rich.console import Console

from conftest import FakeWeb, run
from wakeme import __version__
from wakeme.engine import WatchEngine
from wakeme.mcp_server import (
    INVALID_PARAMS,
    INVALID_REQUEST,
    METHOD_NOT_FOUND,
    MCPServer,
    TOOLS,
    serve_stdio,
)
from wakeme.models import AppConfig, LLMConfig
from wakeme.storage import Storage
from wakeme.web import create_app
from wakeme.web.app import MAX_BODY_BYTES, WakeMeWebApp

URL = "https://acme.example/pricing"
PAGE_V1 = "Acme Pricing\nPro\n$99/mo\nLast updated: 2026-12-12 01:40:00"
PAGE_NOISE = "Acme   Pricing\nPro\n$99/mo\nLast updated: 2026-12-12 09:00:00"
PAGE_REAL = "Acme Pricing\nPrice drop: Pro is now 50% off\nPro\n$49/mo\nLast updated: 2026-12-12 10:00:00"


@pytest.fixture
def engine(config: AppConfig, storage: Storage, quiet_console: Console, fake_web: FakeWeb) -> WatchEngine:
    return WatchEngine(config, storage, console=quiet_console, fetch_func=fake_web)


@pytest.fixture
def web_app(engine: WatchEngine) -> WakeMeWebApp:
    return create_app(engine.config, engine=engine)


async def _client(app: Any) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


def call(app: Any, method: str, path: str, **kwargs: Any) -> httpx.Response:
    async def go() -> httpx.Response:
        async with await _client(app) as client:
            return await client.request(method, path, **kwargs)

    return run(go())


def create_watch(app: Any, **body: Any) -> dict[str, Any]:
    payload = {"prompt": f"Watch {URL} for price drops every 30m", "channels": ["markdown"], **body}
    resp = call(app, "POST", "/api/watches", json=payload)
    assert resp.status_code == 201, resp.text
    return resp.json()["watch"]


# ======================================================================= web: basics
def test_index_serves_dashboard(web_app: WakeMeWebApp) -> None:
    resp = call(web_app, "GET", "/")
    assert resp.status_code == 200
    assert resp.headers["content-type"] == "text/html; charset=utf-8"
    assert "Radar Command Center" in resp.text
    assert "default-src 'none'" in resp.headers["content-security-policy"]
    assert resp.headers["x-content-type-options"] == "nosniff"
    head = call(web_app, "HEAD", "/")
    assert head.status_code == 200 and head.content == b""


def test_index_html_is_offline_and_xss_safe() -> None:
    html = (Path(__file__).resolve().parents[1] / "src/wakeme/web/index.html").read_text(encoding="utf-8")
    # Zero external assets: no CDN scripts, stylesheets, fonts or images.
    assert "<script src" not in html and "<link rel=\"stylesheet\"" not in html
    assert "@import" not in html and "fonts.googleapis" not in html
    for attr in ('src="http', "src='http", 'href="http', "href='http"):
        assert attr not in html
    # Fetched content is rendered with textContent, never via HTML injection sinks.
    for sink in (".innerHTML", ".outerHTML", "insertAdjacentHTML", "document.write", "eval("):
        assert sink not in html
    for color in ("#070B14", "#0D1526", "#10B981", "#06B6D4", "#F59E0B", "#EF4444"):
        assert color in html
    for endpoint in ("/api/stats", "/api/watches", "/api/alerts", "/api/runs", "/run", "/toggle"):
        assert endpoint in html


# ======================================================================= web: bilingual UI
INDEX_HTML = Path(__file__).resolve().parents[1] / "src/wakeme/web/index.html"
PLACEHOLDER = re.compile(r"\{(\w+)\}")
CJK = re.compile(r"[一-鿿]")


def _index_html() -> str:
    return INDEX_HTML.read_text(encoding="utf-8")


def _i18n_dict(html: str) -> dict[str, dict[str, str]]:
    match = re.search(r'<script type="application/json" id="i18n-dict">(.*?)</script>', html, re.S)
    assert match, "translation dictionary block is missing"
    return json.loads(match.group(1))


def _main_script(html: str) -> str:
    scripts = re.findall(r"<script>(.*?)</script>", html, re.S)
    assert len(scripts) == 1, "expected exactly one executable inline script"
    return scripts[0]


def test_language_toggle_markup_and_detection() -> None:
    html = _index_html()
    toggle = re.search(r'<div class="lang" id="lang-toggle"[^>]*>(.*?)</div>', html, re.S)
    assert toggle, "EN | 中文 pill is missing from the header"
    header = html.split('<header class="top">', 1)[1].split("</header>", 1)[0]
    assert 'id="lang-toggle"' in header
    buttons = re.findall(r'<button type="button" data-lang="(\w+)"[^>]*aria-pressed="(\w+)"[^>]*>([^<]+)</button>', toggle.group(1))
    assert [(lang, label) for lang, _, label in buttons] == [("en", "EN"), ("zh", "中文")]
    assert 'class="sep"' in toggle.group(1)
    js = _main_script(html)
    # Persisted under the agreed key; English unless 中文 was chosen before, whatever the browser speaks.
    assert 'localStorage.getItem("wakeme_lang")' in js
    assert "localStorage.setItem(LANG_KEY" in js and 'const LANG_KEY = "wakeme_lang"' in js
    assert "navigator.language" not in js and 'return saved === "zh" ? "zh" : "en";' in js
    assert "let lang = initialLang();" in js and "document.documentElement.lang" in js
    assert '<html lang="en"' in html


@pytest.mark.parametrize(("storage", "expected"), [
    ("{ getItem: () => null }", "en"),
    ('{ getItem: () => "en" }', "en"),
    ('{ getItem: () => "fr" }', "en"),
    ('{ getItem: (key) => (key === "wakeme_lang" ? "zh" : null) }', "zh"),
    ('{ getItem: () => { throw new Error("blocked"); } }', "en"),
])
def test_initial_language_is_english_unless_chinese_was_saved(storage: str, expected: str) -> None:
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed")
    match = re.search(r"function initialLang\(\) \{.*?\n  \}", _main_script(_index_html()), re.S)
    assert match
    script = (f'const navigator = {{ language: "zh-CN", languages: ["zh-CN"] }}; const localStorage = {storage};\n'
              f"{match.group(0)}\nconsole.log(initialLang());")
    result = subprocess.run([node, "-e", f"{{{script}}}"], capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == expected


def test_translation_dictionary_is_complete_and_safe() -> None:
    html = _index_html()
    strings = _i18n_dict(html)
    assert set(strings) == {"en", "zh"}
    en, zh = strings["en"], strings["zh"]
    assert len(en) >= 100 and set(en) == set(zh), set(en) ^ set(zh)
    for key in en:
        for lang in ("en", "zh"):
            value = strings[lang][key]
            assert isinstance(value, str) and value.strip(), (lang, key)
            # Rendered via textContent anyway, but the dictionary itself carries no markup.
            assert "<" not in value and ">" not in value, (lang, key)
        assert set(PLACEHOLDER.findall(en[key])) == set(PLACEHOLDER.findall(zh[key])), key
    # Chinese strings are really translated (identical only for symbols / protocol hints).
    untranslated = {k for k in en if en[k] == zh[k]}
    assert untranslated <= {"composer.url_placeholder", "th.delta", "th.l2"}, untranslated
    for key in ("brand.subtitle", "composer.submit", "watch.sweep_now", "watch.pause", "watch.resume",
                "watch.delete", "watch.confirm_delete", "alert.summary", "alert.why", "alert.action",
                "alert.evidence", "fleet.empty_title", "feed.empty_title", "conn.online", "auto.label"):
        assert CJK.search(zh[key]), key
        assert not CJK.search(en[key]), key


def test_every_ui_string_key_resolves() -> None:
    html = _index_html()
    keys = set(_i18n_dict(html)["en"])
    markup = html.split("<body>", 1)[1].split('<script type="application/json"', 1)[0]
    static = set(re.findall(r'data-i18n(?:-placeholder|-title|-aria)?="([\w.]+)"', html))
    assert static - keys == set(), static - keys
    # Every required chrome area is wired for translation.
    for key in ("brand.subtitle", "conn.title", "auto.label", "kpi.active", "kpi.runs", "kpi.blocked",
                "kpi.saved", "kpi.alerts", "composer.title", "composer.prompt_placeholder",
                "composer.url_placeholder", "composer.interval_label", "interval.auto", "interval.1d",
                "composer.submit", "fleet.title", "fleet.sweep_all", "feed.title", "filter.all",
                "filter.critical", "filter.high", "filter.medium", "filter.low", "runs.title", "th.when",
                "th.tokens_saved", "th.error", "footer.tagline"):
        assert key in static, key
    # No untagged English left in headings / table headers / option labels.
    for tag in ("th", "option", "label"):
        for attrs, _ in re.findall(rf"<{tag}\b([^>]*)>([^<]*)</{tag}>", markup):
            assert "data-i18n" in attrs, (tag, attrs)

    js = _main_script(html)
    literal = set(re.findall(r'\bt\("([\w.]+)"', js))
    complete = {k for k in literal if not k.endswith(".")}
    assert complete - keys == set(), complete - keys
    # ...and no dead entries: every dictionary key is used statically, literally or via a dynamic prefix.
    prefixes = tuple(k for k in literal if k.endswith("."))
    unused = {k for k in keys if k not in static and k not in complete and not k.startswith(prefixes)}
    assert unused == set(), unused
    # Dynamic lookups: t("status." + s), t("sum." + k), t("conn." + ...), urgency labels.
    for prefix, members in {
        "status.": ("baseline", "no_change", "suppressed", "alerted", "error", "skipped"),
        "sum.": ("baseline", "no_change", "suppressed", "alerted", "error", "skipped"),
        "conn.": ("connecting", "online", "offline"),
        "urgency.": ("critical", "high", "medium", "low", "none"),
        "time.": ("never", "now", "s", "m", "h", "d"),
    }.items():
        for member in members:
            assert prefix + member in keys, prefix + member
    # Status keys line up with the status-chip CSS classes.
    css_statuses = set(re.findall(r"\.st\.(\w+) \{", html))
    assert {k.split(".", 1)[1] for k in keys if k.startswith("status.")} == css_statuses


def test_i18n_rendering_stays_xss_safe_and_offline() -> None:
    html = _index_html()
    js = _main_script(html)
    # Translations are applied as plain text / attributes only.
    assert "el.textContent = t(el.dataset.i18n)" in js
    assert "el.setAttribute(attr, t(el.dataset[prop]))" in js
    assert "JSON.parse(document.getElementById(\"i18n-dict\").textContent)" in js
    for sink in (".innerHTML", ".outerHTML", "insertAdjacentHTML", "document.write", "eval(", "new Function"):
        assert sink not in html
    assert "<script src" not in html
    # The dictionary block is inert JSON and cannot break out of its <script> element.
    block = html.split('<script type="application/json" id="i18n-dict">', 1)[1].split("</script>", 1)[0]
    assert "</" not in block and "<!--" not in block


def test_dashboard_script_passes_node_check(tmp_path: Path) -> None:
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed")
    script = tmp_path / "dashboard.js"
    script.write_text(_main_script(_index_html()), encoding="utf-8")
    result = subprocess.run([node, "--check", str(script)], capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stderr


def test_calm_light_dark_theme_toggle() -> None:
    html = _index_html()
    header = html.split('<header class="top">', 1)[1].split("</header>", 1)[0]
    assert 'id="theme-btn"' in header and 'data-i18n-aria="theme.to_dark"' in header
    # Light is the default; dark applies only when it was saved.
    assert '<html lang="en" data-theme="light">' in html
    assert '<meta name="color-scheme" content="light">' in html
    js = _main_script(html)
    assert 'let theme = "light"' in js and 'localStorage.getItem("wakeme_theme") === "dark"' in js
    assert "document.documentElement.dataset.theme = theme" in js
    # The theme is the only value written to storage outside localStorage.setItem (whose keys are
    # allowlisted in test_web_settings_and_cli_auth.py).
    assert re.findall(r"localStorage(?:\.(\w+)|\[[^\]]*\])\s*=(?!=)", js) == ["wakeme_theme"]
    # Both themes define every colour the light one does.
    css = html.split("<style>", 1)[1].split("</style>", 1)[0]
    light, dark = (set(re.findall(r"(--[\w-]+):", css.split(sel, 1)[1].split("}", 1)[0]))
                   for sel in (":root {", ':root[data-theme="dark"] {'))
    shared = {"--on-fill", "--dot-ok", "--dot-info", "--dot-warn", "--dot-bad", "--radius", "--mono", "--sans"}
    assert light - dark == shared and dark <= light


def test_dashboard_has_no_decorative_motion_or_effects() -> None:
    css = _index_html().split("<style>", 1)[1].split("</style>", 1)[0]
    assert re.findall(r"@keyframes (\w+)", css) == ["spin"]  # the in-flight request spinner only
    # Exactly three still gradients: the canvas mist (one per theme) and the shading of primary buttons.
    assert re.findall(r"([\w-]+): ([\w-]+)-gradient\(", css) == [
        ("--mist", "radial"), ("--mist", "radial"), ("background", "linear")]
    assert css.count("gradient(") == 3
    # No dot grid or other tiled pattern, and no glowing text or icons.
    for effect in ("drop-shadow(", "background-image", "background-size", "text-shadow"):
        assert effect not in css, effect


def test_served_dashboard_includes_bilingual_toggle(web_app: WakeMeWebApp) -> None:
    resp = call(web_app, "GET", "/")
    assert resp.status_code == 200
    assert 'id="lang-toggle"' in resp.text and ">中文</button>" in resp.text
    assert _i18n_dict(resp.text)["zh"]["brand.subtitle"] == "全网盯梢 · 有事叫醒我"
    assert _i18n_dict(resp.text)["en"]["brand.subtitle"].startswith("Web Intelligence Agent")
    assert "script-src 'self' 'unsafe-inline'" in resp.headers["content-security-policy"]


def test_health(web_app: WakeMeWebApp) -> None:
    resp = call(web_app, "GET", "/api/health")
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok", "version": __version__}
    assert resp.headers["content-type"].startswith("application/json")
    assert resp.headers["cache-control"] == "no-store"


def test_empty_state(web_app: WakeMeWebApp) -> None:
    assert call(web_app, "GET", "/api/watches").json() == {"count": 0, "watches": []}
    assert call(web_app, "GET", "/api/alerts").json() == {"count": 0, "alerts": []}
    assert call(web_app, "GET", "/api/runs").json() == {"count": 0, "runs": []}
    stats = call(web_app, "GET", "/api/stats").json()
    assert stats["active_watches"] == 0 and stats["total_runs"] == 0 and stats["noise_filtered_pct"] == 0.0


def test_unknown_routes_and_methods(web_app: WakeMeWebApp) -> None:
    resp = call(web_app, "GET", "/api/nope")
    assert resp.status_code == 404 and resp.json()["status"] == 404
    assert call(web_app, "GET", "/etc/passwd").status_code == 404
    resp = call(web_app, "PUT", "/api/health")
    assert resp.status_code == 405 and resp.headers["allow"] == "GET, HEAD"
    resp = call(web_app, "GET", "/api/watches/abc/run")
    assert resp.status_code == 405 and resp.headers["allow"] == "POST"
    assert call(web_app, "PATCH", "/api/watches").status_code == 405


# ======================================================================= web: watches
def test_create_watch(web_app: WakeMeWebApp, storage: Storage) -> None:
    resp = call(web_app, "POST", "/api/watches", json={
        "prompt": "Watch https://acme.example/pricing for price drops, ping me on Slack",
        "urls": ["acme.example/changelog"], "interval": "30m", "channels": ["console"], "offline": False,
    })
    assert resp.status_code == 201
    body = resp.json()
    watch = body["watch"]
    assert body["created"] is True
    assert watch["urls"] == ["https://acme.example/changelog", "https://acme.example/pricing"]
    assert watch["interval_seconds"] == 1800 and watch["interval"] == "30m"
    assert watch["channels"] == ["console"]
    assert watch["alert_count"] == 0 and watch["latest_run"] is None
    assert "headers" not in watch
    assert storage.get_watch(watch["id"]) is not None


def test_create_watch_with_baseline(web_app: WakeMeWebApp, fake_web: FakeWeb) -> None:
    fake_web.pages[URL] = PAGE_V1
    resp = call(web_app, "POST", "/api/watches", json={"prompt": f"Watch {URL}", "run_baseline": True})
    assert resp.status_code == 201
    assert [o["status"] for o in resp.json()["baseline"]] == ["baseline"]


@pytest.mark.parametrize(
    ("body", "fragment"),
    [
        ({}, "'prompt' is required"),
        ({"prompt": "   "}, "'prompt' is required"),
        ({"prompt": 42}, "'prompt' is required"),
        ({"prompt": "x" * 5000}, "too long"),
        ({"prompt": "tell me stuff"}, "No target found"),
        ({"prompt": f"Watch {URL}", "interval": "soonish"}, "Cannot parse interval"),
        ({"prompt": f"Watch {URL}", "interval": "5s"}, "at least 10 seconds"),
        ({"prompt": f"Watch {URL}", "interval": True}, "'interval' must be"),
        ({"prompt": f"Watch {URL}", "channels": ["pager"]}, "Unknown channel"),
        ({"prompt": f"Watch {URL}", "channels": [1, 2]}, "list of strings"),
        ({"prompt": f"Watch {URL}", "urls": {"a": 1}}, "list of strings"),
        ({"prompt": f"Watch {URL}", "offline": "maybe"}, "'offline' must be a boolean"),
        ({"prompt": f"Watch {URL}", "min_urgency": "whenever"}, "min_urgency"),
    ],
)
def test_create_watch_validation(web_app: WakeMeWebApp, body: dict, fragment: str) -> None:
    resp = call(web_app, "POST", "/api/watches", json=body)
    assert resp.status_code == 400, resp.text
    assert fragment in resp.json()["error"]


def test_malformed_and_oversized_bodies(web_app: WakeMeWebApp) -> None:
    headers = {"content-type": "application/json"}
    resp = call(web_app, "POST", "/api/watches", content=b"{not json", headers=headers)
    assert resp.status_code == 400 and "not valid JSON" in resp.json()["error"]
    resp = call(web_app, "POST", "/api/watches", content=b"[1, 2]", headers=headers)
    assert resp.status_code == 400 and "JSON object" in resp.json()["error"]
    big = json.dumps({"prompt": "x" * (MAX_BODY_BYTES + 10)}).encode()
    resp = call(web_app, "POST", "/api/watches", content=big, headers=headers)
    assert resp.status_code == 413


def test_streamed_oversized_body_is_rejected(web_app: WakeMeWebApp) -> None:
    async def body() -> AsyncIterator[bytes]:
        for _ in range(3):
            yield b"x" * (MAX_BODY_BYTES // 2 + 1)

    resp = call(web_app, "POST", "/api/watches", content=body(), headers={"content-type": "application/json"})
    assert resp.status_code == 413


def test_csrf_guard_blocks_cross_site_writes(web_app: WakeMeWebApp, storage: Storage) -> None:
    body = {"prompt": f"Watch {URL}"}
    assert call(web_app, "POST", "/api/watches", json=body, headers={"origin": "https://evil.example"}).status_code == 403
    assert call(web_app, "POST", "/api/watches", json=body, headers={"origin": "null"}).status_code == 403
    form = call(web_app, "POST", "/api/watches", content=json.dumps(body).encode(),
                headers={"content-type": "text/plain"})
    assert form.status_code == 415
    assert storage.list_watches() == []
    same_origin = call(web_app, "POST", "/api/watches", json=body, headers={"origin": "http://test"})
    assert same_origin.status_code == 201
    assert call(web_app, "DELETE", f"/api/watches/{same_origin.json()['watch']['id']}",
                headers={"origin": "https://evil.example"}).status_code == 403


def test_list_and_get_watches_hide_headers(web_app: WakeMeWebApp, storage: Storage) -> None:
    watch = create_watch(web_app)
    storage.update_watch(watch["id"], headers={"Authorization": "Bearer top-secret"})
    listing = call(web_app, "GET", "/api/watches")
    assert listing.status_code == 200 and listing.json()["count"] == 1
    assert "top-secret" not in listing.text
    item = listing.json()["watches"][0]
    assert item["has_custom_headers"] is True and "headers" not in item
    one = call(web_app, "GET", f"/api/watches/{watch['id'][:4]}")  # unique prefix works
    assert one.status_code == 200 and one.json()["watch"]["id"] == watch["id"]


def test_run_watch_full_funnel(web_app: WakeMeWebApp, fake_web: FakeWeb) -> None:
    watch = create_watch(web_app)
    wid = watch["id"]
    fake_web.pages[URL] = PAGE_V1
    r1 = call(web_app, "POST", f"/api/watches/{wid}/run", json={})
    assert r1.status_code == 200
    assert r1.json()["summary"] == {"baseline": 1}

    fake_web.pages[URL] = PAGE_NOISE
    r2 = call(web_app, "POST", f"/api/watches/{wid}/run").json()  # empty body is fine
    assert r2["summary"] == {"no_change": 1}
    assert r2["tokens_used"] == 0 and r2["tokens_saved"] > 0
    assert "report" not in r2["results"][0]

    fake_web.pages[URL] = PAGE_REAL
    r3 = call(web_app, "POST", f"/api/watches/{wid}/run", json={"offline": True}).json()
    assert r3["summary"] == {"alerted": 1} and r3["alerts"] == 1
    result = r3["results"][0]
    assert result["report"]["urgency"] in ("high", "critical")
    assert result["diff"]["changed"] is True
    assert "+$49/mo" in result["diff"]["unified_diff"]
    assert result["diff"]["signals"]["price_drop"] is True
    assert result["alert_id"]

    listing = call(web_app, "GET", "/api/watches").json()["watches"][0]
    assert listing["alert_count"] == 1
    assert listing["latest_run"]["status"] == "alerted"
    assert listing["latest_alert"]["id"] == result["alert_id"]

    stats = call(web_app, "GET", "/api/stats").json()
    assert stats["total_runs"] == 3 and stats["l1_noise_blocked"] == 1
    assert stats["alerts_count"] == 1 and stats["noise_filtered_pct"] == 50.0
    assert stats["estimated_tokens_saved"] > 0 and stats["judge_mode"] == "heuristic"
    assert stats["active_watches"] == 1


def test_run_watch_dry_run_and_errors(web_app: WakeMeWebApp, fake_web: FakeWeb, storage: Storage) -> None:
    wid = create_watch(web_app)["id"]
    fake_web.pages[URL] = PAGE_V1
    resp = call(web_app, "POST", f"/api/watches/{wid}/run", json={"dry_run": True}).json()
    assert resp["dry_run"] is True and resp["summary"] == {"baseline": 1}
    assert storage.list_runs(10) == []
    fake_web.fail[URL] = RuntimeError("socket on fire")
    resp = call(web_app, "POST", f"/api/watches/{wid}/run", json={})
    assert resp.status_code == 200 and resp.json()["summary"] == {"error": 1}
    assert "socket on fire" in resp.json()["results"][0]["error"]
    assert call(web_app, "POST", "/api/watches/missing/run", json={}).status_code == 404
    assert call(web_app, "POST", f"/api/watches/{wid}/run", json={"force": "nah"}).status_code == 400


def test_toggle_pause_resume(web_app: WakeMeWebApp, fake_web: FakeWeb) -> None:
    wid = create_watch(web_app)["id"]
    paused = call(web_app, "POST", f"/api/watches/{wid}/toggle")
    assert paused.status_code == 200 and paused.json()["watch"]["enabled"] is False
    assert call(web_app, "GET", "/api/stats").json()["active_watches"] == 0
    skipped = call(web_app, "POST", f"/api/watches/{wid}/run", json={}).json()
    assert skipped["summary"] == {"skipped": 1}
    fake_web.pages[URL] = PAGE_V1
    forced = call(web_app, "POST", f"/api/watches/{wid}/run", json={"force": True}).json()
    assert forced["summary"] == {"baseline": 1}
    resumed = call(web_app, "POST", f"/api/watches/{wid}/toggle", json={"enabled": True})
    assert resumed.json()["watch"]["enabled"] is True
    explicit = call(web_app, "POST", f"/api/watches/{wid}/toggle", json={"enabled": True})
    assert explicit.json()["watch"]["enabled"] is True  # explicit value, not a flip
    assert call(web_app, "POST", "/api/watches/missing/toggle").status_code == 404


def test_delete_watch(web_app: WakeMeWebApp, storage: Storage) -> None:
    wid = create_watch(web_app)["id"]
    resp = call(web_app, "DELETE", f"/api/watches/{wid}")
    assert resp.status_code == 200 and resp.json()["deleted"] is True and resp.json()["id"] == wid
    assert storage.get_watch(wid) is None
    assert call(web_app, "DELETE", f"/api/watches/{wid}").status_code == 404


def test_ambiguous_prefix_is_400(web_app: WakeMeWebApp, storage: Storage) -> None:
    from wakeme.models import WatchSpec

    storage.save_watch(WatchSpec(id="aa111111", name="one", urls=[URL]))
    storage.save_watch(WatchSpec(id="aa222222", name="two", urls=[URL]))
    assert call(web_app, "POST", "/api/watches/aa/toggle").status_code == 400


def test_alerts_filters(web_app: WakeMeWebApp, storage: Storage) -> None:
    from wakeme.models import AlertRecord, IntelReport, WatchSpec

    w1 = storage.save_watch(WatchSpec(name="one", urls=[URL]))
    w2 = storage.save_watch(WatchSpec(name="two", urls=[URL]))
    for watch, urgency in ((w1, "low"), (w1, "high"), (w2, "critical"), (w2, "medium")):
        report = IntelReport(should_alert=True, urgency=urgency, title=f"<img src=x onerror=alert(1)> {urgency}")
        storage.add_alert(AlertRecord.from_report(watch, report))

    def urgencies(query: str) -> list[str]:
        resp = call(web_app, "GET", f"/api/alerts{query}")
        assert resp.status_code == 200
        return [a["urgency"] for a in resp.json()["alerts"]]

    assert sorted(urgencies("")) == ["critical", "high", "low", "medium"]
    assert sorted(urgencies("?urgency=high")) == ["critical", "high"]
    assert urgencies("?urgency=critical") == ["critical"]
    assert sorted(urgencies("?urgency=all")) == ["critical", "high", "low", "medium"]
    assert sorted(urgencies(f"?watch_id={w1.id}")) == ["high", "low"]
    assert urgencies(f"?watch_id={w2.id}&urgency=high") == ["critical"]
    assert len(urgencies("?limit=1")) == 1
    # Raw (untrusted) content is returned as JSON data; the UI renders it with textContent.
    assert "<img src=x" in call(web_app, "GET", "/api/alerts").json()["alerts"][0]["title"]
    assert call(web_app, "GET", "/api/alerts?urgency=loud").status_code == 400
    assert call(web_app, "GET", "/api/alerts?limit=ten").status_code == 400
    assert call(web_app, "GET", "/api/alerts?watch_id=missing").status_code == 404


def test_runs_listing(web_app: WakeMeWebApp, fake_web: FakeWeb) -> None:
    wid = create_watch(web_app)["id"]
    other = create_watch(web_app, prompt="Watch https://other.example/x daily")["id"]
    fake_web.pages.update({URL: PAGE_V1, "https://other.example/x": "hello"})
    for target in (wid, wid, other):
        call(web_app, "POST", f"/api/watches/{target}/run", json={})
    runs = call(web_app, "GET", "/api/runs").json()
    assert runs["count"] == 3
    assert runs["runs"][0]["watch_name"]
    assert {r["status"] for r in runs["runs"]} == {"baseline", "no_change"}
    mine = call(web_app, "GET", f"/api/runs?watch_id={wid}&limit=1").json()
    assert mine["count"] == 1 and mine["runs"][0]["watch_id"] == wid
    assert call(web_app, "GET", "/api/runs?limit=x").status_code == 400


def test_internal_errors_do_not_leak(web_app: WakeMeWebApp, monkeypatch: pytest.MonkeyPatch) -> None:
    def boom() -> dict:
        raise RuntimeError("sqlite exploded at /secret/path with key sk-abc")

    monkeypatch.setattr(web_app.storage, "get_stats", boom)
    resp = call(web_app, "GET", "/api/stats")
    assert resp.status_code == 500
    assert resp.json() == {"error": "Internal server error", "status": 500}


def test_stats_never_expose_secrets(tmp_path: Path, quiet_console: Console) -> None:
    config = AppConfig(db_path=str(tmp_path / "s.db"),
                       llm=LLMConfig(api_key="sk-live-supersecret-123", model="gpt-x"),
                       channels={"slack_webhook_url": "https://hooks.slack.com/services/T/B/SECRET"})
    storage = Storage(config.db_path)
    try:
        app = create_app(config, engine=WatchEngine(config, storage, console=quiet_console))
        stats = call(app, "GET", "/api/stats")
        assert stats.json()["judge_mode"] == "llm" and stats.json()["llm_model"] == "gpt-x"
        for path in ("/api/stats", "/api/health", "/api/watches", "/api/alerts", "/api/runs", "/"):
            text = call(app, "GET", path).text
            assert "supersecret" not in text and "SECRET" not in text
    finally:
        storage.close()


def test_create_app_with_config_only_and_lifespan(config: AppConfig) -> None:
    app = create_app(config)
    assert isinstance(app, WakeMeWebApp)
    assert call(app, "GET", "/api/health").status_code == 200
    assert Path(config.db_path).exists()

    messages = [{"type": "lifespan.startup"}, {"type": "lifespan.shutdown"}]
    sent: list[dict] = []

    async def receive() -> dict:
        return messages.pop(0)

    async def send(message: dict) -> None:
        sent.append(message)

    run(app({"type": "lifespan"}, receive, send))
    assert [m["type"] for m in sent] == ["lifespan.startup.complete", "lifespan.shutdown.complete"]


def test_module_level_app_is_lazy(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    import wakeme.web
    import wakeme.web.app as web_module

    assert wakeme.web.create_app is web_module.create_app
    assert getattr(wakeme.web, "app") is web_module  # the CLI imports the submodule by this name
    monkeypatch.setenv("WAKEME_DB", str(tmp_path / "lazy.db"))
    lazy = web_module._LazyApp()
    assert lazy._app is None
    resp = call(lazy, "GET", "/api/health")
    assert resp.status_code == 200 and lazy._app is not None
    assert lazy._app.config.db_path == str(tmp_path / "lazy.db")
    lazy._app.close()


# ======================================================================= MCP
@pytest.fixture
def mcp(config: AppConfig, engine: WatchEngine) -> MCPServer:
    return MCPServer(config, engine.storage, engine, log_stream=io.StringIO())


def rpc(server: MCPServer, method: str, params: dict | None = None, msg_id: int = 1) -> dict:
    message: dict[str, Any] = {"jsonrpc": "2.0", "id": msg_id, "method": method}
    if params is not None:
        message["params"] = params
    return run(server.handle(message))


def tool(server: MCPServer, name: str, arguments: dict | None = None) -> dict:
    response = rpc(server, "tools/call", {"name": name, "arguments": arguments or {}})
    return response["result"]


def test_mcp_initialize_and_list(mcp: MCPServer) -> None:
    init = rpc(mcp, "initialize", {"protocolVersion": "2025-03-26", "clientInfo": {"name": "pytest"}})
    result = init["result"]
    assert init["id"] == 1 and result["protocolVersion"] == "2025-03-26"
    assert result["serverInfo"] == {"name": "wakeme", "title": "WakeMe", "version": __version__}
    assert result["capabilities"]["tools"] == {"listChanged": False}
    assert mcp.initialized and mcp.client_info == {"name": "pytest"}
    assert rpc(mcp, "initialize", {"protocolVersion": "1999-01-01"})["result"]["protocolVersion"] == "2025-06-18"
    assert run(mcp.handle({"jsonrpc": "2.0", "method": "notifications/initialized"})) is None
    assert rpc(mcp, "ping")["result"] == {}

    tools = rpc(mcp, "tools/list")["result"]["tools"]
    assert [t["name"] for t in tools] == ["add_watch", "list_watches", "run_check", "list_alerts", "get_status"]
    assert all(t["inputSchema"]["type"] == "object" for t in tools)
    assert tools == TOOLS
    resources = rpc(mcp, "resources/list")["result"]["resources"]
    assert [r["uri"] for r in resources] == [
        "wakeme://alerts/latest.md",
        "wakeme://alerts/latest.json",
        "wakeme://watches.json",
        "wakeme://status.json",
    ]


def test_mcp_tools_end_to_end(mcp: MCPServer, fake_web: FakeWeb) -> None:
    fake_web.pages[URL] = PAGE_V1
    added = tool(mcp, "add_watch", {"prompt": f"Watch {URL} for price drops every 2h",
                                    "channels": ["markdown"], "run_baseline": True})
    assert added["isError"] is False
    created = added["structuredContent"]
    wid = created["watch"]["id"]
    assert created["watch"]["interval"] == "2h"
    assert created["baseline"][0]["status"] == "baseline"
    assert json.loads(added["content"][0]["text"])["watch"]["id"] == wid

    listed = tool(mcp, "list_watches")["structuredContent"]
    assert listed["count"] == 1 and listed["watches"][0]["alert_count"] == 0

    fake_web.pages[URL] = PAGE_NOISE
    noise = tool(mcp, "run_check", {"watch_id": wid})["structuredContent"]
    assert noise["summary"] == {"no_change": 1} and noise["tokens_used"] == 0

    fake_web.pages[URL] = PAGE_REAL
    real = tool(mcp, "run_check", {"offline": True})["structuredContent"]  # all watches
    assert real["summary"] == {"alerted": 1}
    assert real["results"][0]["report"]["should_alert"] is True

    alerts = tool(mcp, "list_alerts", {"min_urgency": "medium", "watch_id": wid[:5]})["structuredContent"]
    assert alerts["count"] == 1

    status = tool(mcp, "get_status")["structuredContent"]
    assert status["version"] == __version__ and status["judge_mode"] == "heuristic"
    assert status["stats"]["l1_skips"] == 1 and status["stats"]["alerts_triggered"] == 1


def test_mcp_tool_errors_are_reported_in_band(mcp: MCPServer) -> None:
    for name, args, fragment in [
        ("add_watch", {}, "'prompt' is required"),
        ("add_watch", {"prompt": "tell me things"}, "No target found"),
        ("run_check", {"watch_id": "nope"}, "No watch matches"),
        ("list_alerts", {"limit": "many"}, "'limit' must be an integer"),
    ]:
        result = tool(mcp, name, args)
        assert result["isError"] is True, name
        assert fragment in result["content"][0]["text"]


def test_mcp_protocol_errors(mcp: MCPServer) -> None:
    assert rpc(mcp, "tools/call", {"name": "rm_rf"})["error"]["code"] == INVALID_PARAMS
    assert rpc(mcp, "tools/call", {"name": "list_watches", "arguments": [1]})["error"]["code"] == INVALID_PARAMS
    assert rpc(mcp, "does/not/exist")["error"]["code"] == METHOD_NOT_FOUND
    assert run(mcp.handle({"id": 3, "method": "ping"}))["error"]["code"] == INVALID_REQUEST
    assert run(mcp.handle({"jsonrpc": "2.0", "id": 4}))["error"]["code"] == INVALID_REQUEST
    assert run(mcp.handle({"jsonrpc": "2.0", "id": 5, "method": "ping", "params": [1]}))["error"]["code"] == INVALID_PARAMS
    assert run(mcp.handle([]))["error"]["code"] == INVALID_REQUEST
    batch = run(mcp.handle([
        {"jsonrpc": "2.0", "id": 10, "method": "ping"},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 11, "method": "nope"},
    ]))
    assert [r["id"] for r in batch] == [10, 11]
    assert "result" in batch[0] and batch[1]["error"]["code"] == METHOD_NOT_FOUND


def test_mcp_stdio_transport(mcp: MCPServer) -> None:
    lines = [
        json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}),
        "",
        "{broken json",
        json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}),
        json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "get_status"}}),
    ]
    stdin, stdout = io.StringIO("\n".join(lines) + "\n"), io.StringIO()
    run(serve_stdio(mcp, stdin=stdin, stdout=stdout))
    responses = [json.loads(line) for line in stdout.getvalue().splitlines()]
    assert [r.get("id") for r in responses] == [1, None, 2]
    assert responses[1]["error"]["code"] == -32700
    assert responses[2]["result"]["isError"] is False


def test_mcp_resources_read_and_errors(mcp: MCPServer, fake_web: FakeWeb) -> None:
    # Empty state still renders clean Markdown & JSON resources for mcpfs mounts
    empty_md = rpc(mcp, "resources/read", {"uri": "wakeme://alerts/latest.md"})["result"]["contents"][0]
    assert empty_md["mimeType"] == "text/markdown"
    assert "No intelligence alerts recorded yet" in empty_md["text"]

    # Seed one real alert and verify all 4 resources
    fake_web.pages[URL] = PAGE_V1
    added = tool(mcp, "add_watch", {"prompt": f"Watch {URL} for price drops every 1h", "run_baseline": True})
    wid = added["structuredContent"]["watch"]["id"]
    watch = mcp.storage.get_watch(wid)
    assert watch is not None
    watch.headers = {"Authorization": "Bearer super-secret-token"}
    mcp.storage.save_watch(watch)

    fake_web.pages[URL] = PAGE_REAL
    tool(mcp, "run_check", {"watch_id": wid, "offline": True})

    alerts_md = rpc(mcp, "resources/read", {"uri": "wakeme://alerts/latest.md"})["result"]["contents"][0]
    assert "[HIGH]" in alerts_md["text"] or "[CRITICAL]" in alerts_md["text"]
    assert "$49" in alerts_md["text"]

    alerts_json = rpc(mcp, "resources/read", {"uri": "wakeme://alerts/latest.json"})["result"]["contents"][0]
    assert json.loads(alerts_json["text"])["count"] == 1

    watches_json = rpc(mcp, "resources/read", {"uri": "wakeme://watches.json"})["result"]["contents"][0]
    assert "super-secret-token" not in watches_json["text"]
    assert json.loads(watches_json["text"])["count"] == 1

    status_json = rpc(mcp, "resources/read", {"uri": "wakeme://status.json"})["result"]["contents"][0]
    assert json.loads(status_json["text"])["stats"]["alerts_triggered"] == 1

    assert rpc(mcp, "resources/read", {"uri": "wakeme://missing"})["error"]["code"] == INVALID_PARAMS
    assert rpc(mcp, "resources/read", {})["error"]["code"] == INVALID_PARAMS
