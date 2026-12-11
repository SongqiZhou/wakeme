"""Web UI onboarding: one-click demo, starter templates, brain status — plus dashboard wiring."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import httpx
import pytest
from rich.console import Console

from conftest import FakeWeb, run
from wakeme.engine import DASHBOARD_DEMO_WATCH_ID, WatchEngine
from wakeme.models import AppConfig, ChannelConfig, LLMConfig
from wakeme.storage import Storage
from wakeme.templates import list_templates
from wakeme.web import create_app
from wakeme.web.app import WakeMeWebApp

INDEX_HTML = Path(__file__).resolve().parents[1] / "src/wakeme/web/index.html"


@pytest.fixture
def web_app(config: AppConfig, storage: Storage, quiet_console: Console, fake_web: FakeWeb) -> WakeMeWebApp:
    # The engine's fetcher is a fake "internet": the demo must not depend on it.
    return create_app(config, engine=WatchEngine(config, storage, console=quiet_console, fetch_func=fake_web))


def call(app: Any, method: str, path: str, **kwargs: Any) -> httpx.Response:
    async def go() -> httpx.Response:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            return await client.request(method, path, **kwargs)

    return run(go())


def html() -> str:
    return INDEX_HTML.read_text(encoding="utf-8")


def i18n() -> dict[str, dict[str, str]]:
    match = re.search(r'<script type="application/json" id="i18n-dict">(.*?)</script>', html(), re.S)
    assert match
    return json.loads(match.group(1))


def main_script() -> str:
    [script] = re.findall(r"<script>(.*?)</script>", html(), re.S)
    return script


# ======================================================================= POST /api/demo
def test_demo_lights_up_the_whole_dashboard(web_app: WakeMeWebApp, fake_web: FakeWeb, config: AppConfig) -> None:
    resp = call(web_app, "POST", "/api/demo")
    assert resp.status_code == 200, resp.text
    demo = resp.json()
    assert demo["steps"] == ["baseline", "no_change", "alerted"]
    assert demo["l1_blocked"] is True and demo["alerted"] is True and demo["urgency"] == "high"
    assert demo["watch_id"] == DASHBOARD_DEMO_WATCH_ID and demo["summary"] == {"baseline": 1, "no_change": 1, "alerted": 1}
    assert demo["tokens_used"] == 0 and demo["tokens_saved"] > 0  # offline heuristic judge
    noise, real = demo["results"][1], demo["results"][2]
    assert noise["tokens_used"] == 0 and noise["tokens_saved"] > 0
    prices = real["diff"]["signals"]["price_changes"]
    assert prices[0]["old_raw"] == "$99" and prices[0]["new_raw"] == "$49"
    assert real["diff"]["signals"]["latest_version_after"] == "v2.0.0"
    assert real["report"]["urgency"] == "high"
    assert fake_web.calls == []  # self-contained: never touches the engine's fetcher / network

    # KPIs, fleet and feed all reflect the demo right away.
    stats = call(web_app, "GET", "/api/stats").json()
    assert stats["total_runs"] == 3 and stats["l1_noise_blocked"] == 1 and stats["alerts_count"] == 1
    assert stats["alerts_by_urgency"] == {"high": 1}
    [watch] = call(web_app, "GET", "/api/watches").json()["watches"]
    assert watch["id"] == DASHBOARD_DEMO_WATCH_ID and watch["enabled"] is False and "demo" in watch["tags"]
    assert watch["alert_count"] == 1 and watch["latest_run"]["status"] == "alerted"
    [alert] = call(web_app, "GET", "/api/alerts").json()["alerts"]
    assert alert["urgency"] == "high" and "$49" in alert["title"] and "v2.0.0" in alert["title"]
    assert len(call(web_app, "GET", "/api/runs").json()["runs"]) == 3

    # The temporary page is gone, and nothing was delivered anywhere but a muted console.
    page = Path(watch["urls"][0].removeprefix("file://"))
    assert not page.exists() and not page.parent.exists()
    assert not Path(config.channels.markdown_dir).exists()


def test_demo_is_idempotent_and_leaves_real_watches_alone(web_app: WakeMeWebApp, storage: Storage) -> None:
    real = call(web_app, "POST", "/api/watches",
                json={"prompt": "Watch https://acme.example/pricing for price drops", "channels": ["markdown"]})
    assert real.status_code == 201
    for _ in range(3):
        assert call(web_app, "POST", "/api/demo").status_code == 200
    stats = call(web_app, "GET", "/api/stats").json()
    assert stats["total_watches"] == 2 and stats["alerts_count"] == 1 and stats["total_runs"] == 3
    assert storage.get_watch(real.json()["watch"]["id"]) is not None


def test_demo_is_same_origin_only_and_single_flight(web_app: WakeMeWebApp) -> None:
    assert call(web_app, "POST", "/api/demo", headers={"Origin": "https://evil.example"}).status_code == 403
    assert call(web_app, "GET", "/api/demo").status_code == 405
    run(web_app._demo_lock.acquire())
    try:
        busy = call(web_app, "POST", "/api/demo")
        assert busy.status_code == 409 and "already running" in busy.json()["error"]
    finally:
        web_app._demo_lock.release()
    assert call(web_app, "POST", "/api/demo", headers={"Origin": "http://test"}).status_code == 200


# ======================================================================= GET /api/templates
def test_templates_endpoint(web_app: WakeMeWebApp) -> None:
    data = call(web_app, "GET", "/api/templates").json()
    assert data["count"] == 5
    assert [t["slug"] for t in data["templates"]] == [t.slug for t in list_templates()]
    for tpl in data["templates"]:
        assert {"title_en", "title_zh", "prompt_en", "prompt_zh", "url", "url_required", "interval", "emoji",
                "command"} <= set(tpl)
    # A template's prompt + URL deploy straight through the normal composer endpoint.
    hn = next(t for t in data["templates"] if t["slug"] == "hn-ai")
    created = call(web_app, "POST", "/api/watches",
                   json={"prompt": hn["prompt_zh"], "urls": [hn["url"]], "interval": hn["interval"]})
    assert created.status_code == 201, created.text
    assert created.json()["watch"]["source_type"] == "hackernews"
    assert created.json()["watch"]["interval_seconds"] == 7200


# ======================================================================= GET /api/providers
SECRETS = ("sk-openai-TOPSECRET", "sk-ds-TOPSECRET", "ant-TOPSECRET", "tok=TOPSECRET", "--key=TOPSECRET",
           "https://hooks.slack.com/services/T/B/TOPSECRET")


@pytest.mark.parametrize("llm", [
    LLMConfig(api_key=SECRETS[0], base_url="https://proxy.example/v1?tok=TOPSECRET", deepseek_api_key=SECRETS[1],
              anthropic_api_key=SECRETS[2]),
    LLMConfig(provider="custom-cli", cli_command=["my-cli", "--key=TOPSECRET", "-p", "{prompt}"]),
    LLMConfig(provider="deepseek", deepseek_api_key=SECRETS[1], provider_base_url="https://x.example/?tok=TOPSECRET"),
])
def test_providers_endpoint_reports_availability_never_secrets(tmp_path: Path, quiet_console: Console,
                                                              llm: LLMConfig) -> None:
    config = AppConfig(db_path=str(tmp_path / "p.db"), llm=llm,
                       channels=ChannelConfig(slack_webhook_url=SECRETS[5], markdown_dir=str(tmp_path / "b")))
    storage = Storage(config.db_path)
    try:
        app = create_app(config, engine=WatchEngine(config, storage, console=quiet_console))
        resp = call(app, "GET", "/api/providers")
        assert resp.status_code == 200
        assert "TOPSECRET" not in resp.text and "proxy.example" not in resp.text
        data = resp.json()
        assert {"active", "cli", "api", "detected_cli", "ready_api"} <= set(data)
        assert set(data["active"]) == {"provider", "display", "mode", "requested", "model", "binary",
                                       "binary_found", "allow_cli_auto", "warning"}
        for row in data["api"]:
            assert set(row) == {"name", "display", "label", "region", "env_var", "default_model", "status",
                                "configured", "active", "switch", "key_hint"}
        for row in data["cli"]:
            assert "command" not in row and "path" not in row
    finally:
        storage.close()


def test_providers_endpoint_describes_the_active_brain(tmp_path: Path, quiet_console: Console) -> None:
    config = AppConfig(db_path=str(tmp_path / "a.db"), llm=LLMConfig(deepseek_api_key="sk-1"))
    storage = Storage(config.db_path)
    try:
        app = create_app(config, engine=WatchEngine(config, storage, console=quiet_console))
        data = call(app, "GET", "/api/providers").json()
        assert data["active"] == {
            "provider": "deepseek", "display": "DeepSeek", "mode": "api", "requested": "auto",
            "model": "deepseek-chat", "binary": None, "binary_found": None, "allow_cli_auto": False, "warning": None,
        }
        assert data["ready_api"] == 1
        deepseek = next(r for r in data["api"] if r["name"] == "deepseek")
        assert deepseek["status"] == "ready" and deepseek["active"] is True
        assert deepseek["switch"] == "wakeme --provider deepseek run"
        qwen = next(r for r in data["api"] if r["name"] == "qwen")
        assert qwen["status"] == "not_configured" and qwen["key_hint"] == "export DASHSCOPE_API_KEY=..."
        claude = next(r for r in data["cli"] if r["name"] == "claude-cli")
        assert claude["display"] == "Claude CLI" and claude["binary"] == "claude"
        assert claude["switch"] == "wakeme --provider claude-cli run"
        assert all(r["name"] != "custom-cli" for r in data["cli"])  # hidden unless it is the active brain
    finally:
        storage.close()


def test_providers_endpoint_heuristic_brain(web_app: WakeMeWebApp) -> None:
    active = call(web_app, "GET", "/api/providers").json()["active"]
    assert active["mode"] == "heuristic" and active["display"] == "Heuristic" and active["model"] is None


# ======================================================================= dashboard markup
def test_dashboard_has_rebranded_header_and_new_controls() -> None:
    page = html()
    header = page.split('<header class="top">', 1)[1].split("</header>", 1)[0]
    assert "<h1>WAKE<span>ME</span></h1>" in header
    assert 'class="bell"' in header and 'class="pulse"' in header  # radar pulse bell logo
    assert 'id="demo-btn"' in header and 'data-i18n="demo.button"' in header
    assert 'id="brain-pill"' in header and 'aria-haspopup="dialog"' in header
    assert 'id="lang-toggle"' in header
    assert re.search(r"hound|猎犬", page, re.I) is None
    assert '<dialog class="drawer" id="brain-dialog"' in page
    composer = page.split('id="composer"', 1)[1].split("</section>", 1)[0]
    assert 'id="tpl-chips"' in composer and 'data-i18n="templates.label"' in composer
    assert '<option value="2h"' in composer  # every template interval is selectable
    for endpoint in ('api("/api/demo"', 'api("/api/templates")', 'api("/api/providers")'):
        assert endpoint in page, endpoint


def test_new_ui_strings_are_bilingual() -> None:
    strings = i18n()
    en, zh = strings["en"], strings["zh"]
    assert en["demo.button"] == "▶ Try Live Demo" and zh["demo.button"] == "▶ 一键体验 Demo"
    assert zh["brand.subtitle"] == "全网盯梢 · 有事叫醒我" and en["brand.subtitle"].startswith("Web Intelligence Agent")
    for prefix in ("brain.", "demo.", "templates."):
        keys = [k for k in en if k.startswith(prefix)]
        assert len(keys) >= 3, prefix
        for key in keys:
            assert en[key] != zh[key] and re.search(r"[一-鿿]", zh[key]), key


def test_dashboard_js_stays_xss_safe_and_valid(tmp_path: Path) -> None:
    js = main_script()
    for sink in (".innerHTML", ".outerHTML", "insertAdjacentHTML", "document.write", "eval(", "new Function"):
        assert sink not in js
    # Template + provider data from the API is rendered as text nodes / attributes only.
    assert 'h("code", { text: cmd })' in js
    assert "${tpl.emoji} ${lang === \"zh\" ? tpl.title_zh : tpl.title_en}" in js
    assert 'localStorage.getItem("wakeme_lang")' in js
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed")
    script = tmp_path / "dashboard.js"
    script.write_text(js, encoding="utf-8")
    result = subprocess.run([node, "--check", str(script)], capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stderr
