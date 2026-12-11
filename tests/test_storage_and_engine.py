"""SQLite storage, the two-stage funnel, notifiers (markdown + webhooks) and config redaction."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import sqlite3
import urllib.parse
from datetime import timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from rich.console import Console

from conftest import FakeWeb, run
from watchhound.config import load_config, mask_secret, redact_config
from watchhound.engine import WatchEngine, run_demo
from watchhound.fetchers import FetchError
from watchhound.judge import IntelJudge
from watchhound.models import (
    AlertRecord,
    AppConfig,
    ChannelConfig,
    IntelReport,
    RunLog,
    Snapshot,
    Urgency,
    WatchSpec,
)
from watchhound.notifiers import MarkdownNotifier, NotifierDispatcher, format_markdown_section
from watchhound.notifiers.webhook import (
    NotifyError,
    WebhookNotifier,
    build_dingtalk_markdown,
    build_discord_embed,
    build_feishu_card,
    build_generic_payload,
    build_slack_blocks,
    build_telegram_message,
)
from watchhound.planner import HeuristicPlanner
from watchhound.storage import MIGRATIONS, AmbiguousWatchIdError, Storage, WatchNotFoundError
from watchhound.utils import utcnow

URL = "https://acme.example/pricing"


def make_watch(**kw: Any) -> WatchSpec:
    data: dict[str, Any] = {"name": "Acme pricing", "prompt": "Watch Acme for price drops or major releases",
                            "urls": [URL], "channels": ["markdown"], "keywords": ["price", "release"]}
    data.update(kw)
    return WatchSpec(**data)


def make_report(**kw: Any) -> IntelReport:
    data: dict[str, Any] = {
        "should_alert": True, "urgency": Urgency.HIGH, "title": "Acme cut Pro to $49 <b>now</b>",
        "summary": "Pro moved $99 → $49 (−50.5%).", "why_it_matters": "Competitor land-grab.",
        "recommended_action": "Review pricing today.", "evidence": ["− $99/mo", "+ $49/mo"],
        "source_url": URL, "mode": "heuristic",
    }
    data.update(kw)
    return IntelReport(**data)


# ======================================================================= storage
def test_schema_is_created_and_versioned(storage: Storage, config: AppConfig) -> None:
    assert storage.schema_version == len(MIGRATIONS) >= 1
    conn = sqlite3.connect(config.db_path)
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    conn.close()
    assert {"watches", "snapshots", "alerts", "runs"} <= tables
    # Re-opening is idempotent (no duplicate migrations).
    with Storage(config.db_path) as again:
        assert again.schema_version == len(MIGRATIONS)


def test_watch_crud_roundtrip(storage: Storage) -> None:
    watch = make_watch(headers={"Authorization": "Bearer x"}, tags=["Comp", "comp"], min_urgency="p1")
    storage.save_watch(watch)
    loaded = storage.get_watch(watch.id)
    assert loaded is not None
    assert loaded.model_dump(exclude={"created_at", "updated_at"}) == watch.model_dump(exclude={"created_at", "updated_at"})
    assert loaded.tags == ["comp"] and loaded.min_urgency == Urgency.HIGH

    updated = storage.update_watch(watch.id, enabled=False, interval_seconds=120)
    assert updated.enabled is False and updated.interval_seconds == 120
    assert storage.list_watches(enabled_only=True) == []
    assert [w.id for w in storage.list_watches()] == [watch.id]

    storage.touch_watch(watch.id)
    assert storage.get_watch(watch.id).last_checked_at is not None

    assert storage.delete_watch(watch.id) is True
    assert storage.delete_watch(watch.id) is False
    assert storage.get_watch(watch.id) is None
    with pytest.raises(WatchNotFoundError):
        storage.update_watch(watch.id, enabled=True)


def test_resolve_watch_by_prefix_and_name(storage: Storage) -> None:
    a = storage.save_watch(make_watch(id="abc12345", name="Alpha"))
    storage.save_watch(make_watch(id="abd99999", name="Beta"))
    assert storage.resolve_watch("abc12345").id == a.id
    assert storage.resolve_watch("abc").id == a.id
    assert storage.resolve_watch("alpha").id == a.id
    with pytest.raises(AmbiguousWatchIdError):
        storage.resolve_watch("ab")
    with pytest.raises(WatchNotFoundError):
        storage.resolve_watch("zzz")
    with pytest.raises(WatchNotFoundError):
        storage.resolve_watch("%")  # LIKE wildcards are escaped


def test_snapshots_latest_and_prune(storage: Storage) -> None:
    watch = storage.save_watch(make_watch())
    base = utcnow()
    for i in range(5):
        storage.save_snapshot(Snapshot(watch_id=watch.id, url=URL, content_hash=f"h{i}",
                                       normalized_text=f"v{i}", fetched_at=base + timedelta(seconds=i)))
    assert storage.get_latest_snapshot(watch.id, URL).content_hash == "h4"
    assert storage.prune_snapshots(watch.id, URL, keep=2) == 3
    assert [s.content_hash for s in storage.list_snapshots(watch.id, URL)] == ["h4", "h3"]
    assert storage.get_latest_snapshot(watch.id, "https://other") is None


def test_alerts_and_runs(storage: Storage) -> None:
    watch = storage.save_watch(make_watch())
    for urgency in ("low", "medium", "critical"):
        storage.add_alert(AlertRecord.from_report(watch, make_report(urgency=urgency, title=f"{urgency} alert")))
    assert [a.urgency.value for a in storage.list_alerts(10)] == ["critical", "medium", "low"]
    assert [a.urgency.value for a in storage.list_alerts(10, min_urgency="medium")] == ["critical", "medium"]
    assert len(storage.list_alerts(1)) == 1
    assert storage.alert_counts() == {watch.id: 3}
    first = storage.list_alerts(1)[0]
    storage.update_alert_channels(first.id, {"markdown": "ok"})
    assert storage.get_alert(first.id).channels == {"markdown": "ok"}
    assert storage.delete_alert(first.id) is True

    storage.add_run(RunLog(watch_id=watch.id, url=URL, status="baseline"))
    storage.add_run(RunLog(watch_id=watch.id, url=URL, status="no_change", tokens_saved=900))
    assert [r.status for r in storage.list_runs(10)] == ["no_change", "baseline"]
    assert storage.list_runs(10, watch_id="nope") == []


def test_stats_telemetry(storage: Storage) -> None:
    watch = storage.save_watch(make_watch())
    storage.save_watch(make_watch(name="paused", enabled=False))
    for status, kw in [("baseline", {}), ("no_change", {"tokens_saved": 1000}), ("no_change", {"tokens_saved": 500}),
                       ("suppressed", {"l1_changed": True, "l2_invoked": True}),
                       ("alerted", {"l1_changed": True, "l2_invoked": True, "tokens_used": 700}),
                       ("error", {"error": "boom"})]:
        storage.add_run(RunLog(watch_id=watch.id, url=URL, status=status, **kw))
    storage.add_alert(AlertRecord.from_report(watch, make_report(urgency="critical")))
    stats = storage.get_stats()
    assert stats["total_watches"] == 2 and stats["active_watches"] == 1
    assert stats["total_checks"] == 6
    assert stats["l1_skips"] == 2 and stats["l1_passes"] == 2
    assert stats["l2_invocations"] == 2 and stats["l2_suppressed"] == 1
    assert stats["errors"] == 1 and stats["alerts_triggered"] == 1
    assert stats["alerts_by_urgency"] == {"critical": 1}
    assert stats["tokens_used"] == 700 and stats["estimated_tokens_saved"] == 1500
    assert stats["noise_filter_rate"] == pytest.approx(2 / 4)  # excludes baselines + errors
    assert stats["last_run_at"]


# ======================================================================= engine funnel
class CountingJudge(IntelJudge):
    def __init__(self, config: AppConfig) -> None:
        super().__init__(config)
        self.calls = 0

    async def judge(self, *args: Any, **kwargs: Any) -> IntelReport:
        self.calls += 1
        return await super().judge(*args, **kwargs)


PAGE_V1 = """Acme Cloud Pricing
Last updated: 2026-12-12 01:40:00 UTC
Pro
$99/mo
Changelog
## v1.4.2 — Bug fixes
1,204 people are viewing this page
© 2025 Acme"""
PAGE_NOISE = """Acme   Cloud Pricing
Last updated: 2026-12-12 09:15:27 UTC
Pro
$99/mo
Changelog
## v1.4.2 — Bug fixes
3,871 people are viewing this page
© 2026 Acme"""
PAGE_REAL = """Acme Cloud Pricing
Last updated: 2026-12-12 14:02:11 UTC
Price drop: Pro is now $49/mo — 50% off
Pro
$49/mo
Changelog
## v2.0.0 — Major release: Acme Cloud 2.0
## v1.4.2 — Bug fixes
9,442 people are viewing this page
© 2026 Acme"""


@pytest.fixture
def engine_parts(config: AppConfig, storage: Storage, quiet_console: Console, fake_web: FakeWeb):
    judge = CountingJudge(config)
    engine = WatchEngine(config, storage, console=quiet_console, judge=judge, fetch_func=fake_web)
    return engine, judge, fake_web


def test_full_two_stage_funnel(engine_parts, storage: Storage, config: AppConfig) -> None:
    engine, judge, web = engine_parts
    watch = storage.save_watch(make_watch())

    # 1) baseline
    web.pages[URL] = PAGE_V1
    [o1] = run(engine.run_watch(watch.id))
    assert o1.status == "baseline" and o1.diff.is_baseline
    assert judge.calls == 0
    assert storage.get_latest_snapshot(watch.id, URL) is not None

    # 2) pure noise -> blocked at L1, judge never called, 0 tokens
    web.pages[URL] = PAGE_NOISE
    [o2] = run(engine.run_watch(watch.id))
    assert o2.status == "no_change"
    assert judge.calls == 0
    assert o2.tokens_used == 0 and o2.tokens_saved > 450
    assert o2.report is None

    # 3) real delta -> L2 judge -> alert persisted + markdown briefing
    web.pages[URL] = PAGE_REAL
    [o3] = run(engine.run_watch(watch.id))
    assert judge.calls == 1
    assert o3.status == "alerted"
    assert o3.report.urgency >= Urgency.HIGH
    assert o3.diff.detected_signals["price_drop"] and o3.diff.detected_signals["version_bump"] == "major"
    alert = storage.get_alert(o3.alert_id)
    assert alert is not None and alert.watch_name == "Acme pricing"
    assert alert.channels["markdown"].startswith("ok: ")
    briefings = list(Path(config.channels.markdown_dir).glob("*.md"))
    assert len(briefings) == 1 and "Acme pricing" in briefings[0].read_text(encoding="utf-8")

    runs = storage.list_runs(10, watch_id=watch.id)
    assert [r.status for r in runs] == ["alerted", "no_change", "baseline"]
    assert runs[0].l1_changed and runs[0].l2_invoked and runs[0].alert_id == o3.alert_id
    assert not runs[1].l2_invoked
    stats = storage.get_stats()
    assert stats["l1_skips"] == 1 and stats["alerts_triggered"] == 1 and stats["tokens_used"] == 0
    assert storage.get_watch(watch.id).last_checked_at is not None


def test_suppressed_change_is_logged_without_alert(engine_parts, storage: Storage) -> None:
    engine, judge, web = engine_parts
    watch = storage.save_watch(make_watch())
    web.pages[URL] = "Team\nAlice\nBob"
    run(engine.run_watch(watch.id))
    web.pages[URL] = "Team\nAlice\nBob\nCarol joined as office manager"
    [o] = run(engine.run_watch(watch.id))
    assert o.status == "suppressed" and judge.calls == 1
    assert storage.list_alerts(10) == []


def test_dry_run_persists_nothing(engine_parts, storage: Storage, config: AppConfig) -> None:
    engine, _, web = engine_parts
    watch = storage.save_watch(make_watch())
    web.pages[URL] = PAGE_V1
    run(engine.run_watch(watch.id))
    web.pages[URL] = PAGE_REAL
    [o] = run(engine.run_watch(watch.id, dry_run=True))
    assert o.status == "alerted" and o.alert_id is None
    assert storage.list_alerts(10) == []
    assert len(storage.list_runs(10)) == 1  # only the baseline
    assert not Path(config.channels.markdown_dir).exists()


def test_paused_watch_is_skipped_unless_forced(engine_parts, storage: Storage) -> None:
    engine, _, web = engine_parts
    watch = storage.save_watch(make_watch(enabled=False))
    web.pages[URL] = PAGE_V1
    [skipped] = run(engine.run_watch(watch.id))
    assert skipped.status == "skipped" and web.calls == []
    [forced] = run(engine.run_watch(watch.id, force=True))
    assert forced.status == "baseline"


def test_fetch_errors_are_recorded_not_raised(engine_parts, storage: Storage) -> None:
    engine, _, web = engine_parts
    watch = storage.save_watch(make_watch())
    web.fail[URL] = FetchError("HTTP 503 Service Unavailable", url=URL, status_code=503)
    [o] = run(engine.run_watch(watch.id))
    assert o.status == "error" and "503" in o.error
    assert storage.list_runs(1)[0].error == o.error
    web.fail[URL] = KeyError("boom")
    [o] = run(engine.run_watch(watch.id))
    assert o.status == "error" and o.error.startswith("KeyError")


def test_run_all_due_only(engine_parts, storage: Storage) -> None:
    engine, _, web = engine_parts
    a = storage.save_watch(make_watch(name="a", urls=["https://a.example"]))
    b = storage.save_watch(make_watch(name="b", urls=["https://b.example"]))
    storage.save_watch(make_watch(name="c", urls=["https://c.example"], enabled=False))
    web.pages.update({"https://a.example": "A", "https://b.example": "B", "https://c.example": "C"})
    assert len(run(engine.run_all())) == 2
    storage.update_watch(b.id, last_checked_at=utcnow() - timedelta(days=2))
    due = run(engine.run_all(due_only=True))
    assert [o.watch_id for o in due] == [b.id]
    assert a.id not in [o.watch_id for o in due]
    assert len(run(engine.run_all(force=True))) == 3


def test_engine_with_real_local_fetcher(tmp_path: Path, config: AppConfig, storage: Storage, quiet_console) -> None:
    page = tmp_path / "pricing.html"
    page.write_text("<html><body><main><h2>Pro</h2><p>$99/mo</p></main></body></html>", encoding="utf-8")
    watch = HeuristicPlanner().plan(f"Watch {page.as_uri()} for price drops")
    watch.channels = ["markdown"]
    storage.save_watch(watch)
    engine = WatchEngine(config, storage, console=quiet_console)
    assert run(engine.run_watch(watch.id))[0].status == "baseline"
    page.write_text("<html><body><main><h2>Pro</h2><p>$59/mo</p></main></body></html>", encoding="utf-8")
    [o] = run(engine.run_watch(watch.id))
    assert o.status == "alerted"
    assert o.diff.detected_signals["price_changes"][0]["new"] == 59.0


def test_demo_runs_in_a_sandbox(config: AppConfig, quiet_console: Console) -> None:
    result = run(run_demo(quiet_console, config, pace=0))
    assert result["steps"] == ["baseline", "no_change", "alerted"]
    assert result["l1_blocked"] is True
    assert result["urgency"] in ("high", "critical")
    assert result["stats"]["l1_skips"] == 1
    assert not Path(config.db_path).exists()  # never touches the real DB
    assert "L1 GATE: BLOCKED" in quiet_console.file.getvalue()


# ======================================================================= markdown
def test_markdown_briefing_archiver(tmp_path: Path) -> None:
    notifier = MarkdownNotifier(tmp_path / "briefings")
    watch = make_watch()
    path = notifier.write(make_report(), watch, alert_id="al1")
    notifier.write(make_report(urgency="critical", title="Second"), watch)
    text = path.read_text(encoding="utf-8")
    assert path.name.endswith(".md") and path.parent == tmp_path / "briefings"
    assert text.startswith("# 🐺 Watchhound Intel Briefing")
    assert text.count("# 🐺 Watchhound Intel Briefing") == 1  # header written once per day
    assert "## 🟠 [HIGH] Acme cut Pro to $49" in text and "## 🔴 [CRITICAL] Second" in text
    assert f"- **Watch**: Acme pricing (`{watch.id}`)" in text
    assert "> + $49/mo" in text and "**Alert**: `al1`" in text
    section = format_markdown_section(make_report(evidence=[]), None)
    assert "Evidence" not in section and section.rstrip().endswith("---")


# ======================================================================= webhooks
def test_webhook_payload_builders() -> None:
    report, watch = make_report(), make_watch()
    feishu = build_feishu_card(report, watch)
    assert feishu["msg_type"] == "interactive"
    assert feishu["card"]["header"]["template"] == "orange"
    assert feishu["card"]["header"]["title"]["content"].startswith("🔥 [HIGH]")
    assert any(el.get("tag") == "action" for el in feishu["card"]["elements"])

    ding = build_dingtalk_markdown(report, watch)
    assert ding["msgtype"] == "markdown" and "[Open source ↗](https://acme.example/pricing)" in ding["markdown"]["text"]

    slack = build_slack_blocks(report, watch)
    assert slack["blocks"][0]["type"] == "header"
    assert "&lt;b&gt;" not in slack["blocks"][0]["text"]["text"]  # plain_text header, no escaping needed
    summary_texts = " ".join(b.get("text", {}).get("text", "") for b in slack["blocks"] if b["type"] == "section")
    assert "<b>" not in summary_texts

    discord = build_discord_embed(report, watch)
    assert discord["embeds"][0]["color"] == 0xFB8C00 and discord["embeds"][0]["url"] == URL

    tg = build_telegram_message(report, watch, "42")
    assert tg["parse_mode"] == "HTML" and tg["chat_id"] == "42"
    assert "&lt;b&gt;now&lt;/b&gt;" in tg["text"]  # user content is HTML-escaped

    generic = build_generic_payload(report, watch)
    assert generic["event"] == "watchhound.alert" and generic["report"]["urgency"] == "high"
    assert generic["watch"]["id"] == watch.id


def test_non_http_source_urls_get_no_buttons() -> None:
    report = make_report(source_url="file:///etc/passwd")
    assert not any(el.get("tag") == "action" for el in build_feishu_card(report)["card"]["elements"])
    assert "url" not in build_discord_embed(report)["embeds"][0]


def test_feishu_signing(monkeypatch: pytest.MonkeyPatch) -> None:
    import watchhound.notifiers.webhook as webhook

    monkeypatch.setattr(webhook.time, "time", lambda: 1765500000.123)
    notifier = WebhookNotifier(ChannelConfig(feishu_webhook_url="https://open.feishu.cn/hook/abc", feishu_secret="s3cret"))
    url, payload = notifier.build_request("feishu", make_report(), make_watch())
    expected = base64.b64encode(hmac.new(b"1765500000\ns3cret", b"", hashlib.sha256).digest()).decode()
    assert url == "https://open.feishu.cn/hook/abc"
    assert payload["timestamp"] == "1765500000" and payload["sign"] == expected
    assert payload["msg_type"] == "interactive"


def test_dingtalk_signing(monkeypatch: pytest.MonkeyPatch) -> None:
    import watchhound.notifiers.webhook as webhook

    monkeypatch.setattr(webhook.time, "time", lambda: 1765500000.123)
    notifier = WebhookNotifier(ChannelConfig(dingtalk_webhook_url="https://oapi.dingtalk.com/robot/send?access_token=t",
                                             dingtalk_secret="SECabc"))
    url, _ = notifier.build_request("dingtalk", make_report(), None)
    ts = "1765500000123"
    digest = hmac.new(b"SECabc", f"{ts}\nSECabc".encode(), hashlib.sha256).digest()
    expected = urllib.parse.quote_plus(base64.b64encode(digest))
    assert url == f"https://oapi.dingtalk.com/robot/send?access_token=t&timestamp={ts}&sign={expected}"


def test_webhook_delivery_and_error_handling() -> None:
    posted: list[tuple[str, dict]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        posted.append((str(request.url), json.loads(request.content)))
        if "feishu" in request.url.host:
            return httpx.Response(200, json={"code": 19021, "msg": "sign match fail"})
        if "telegram" in request.url.host:
            return httpx.Response(200, json={"ok": True})
        return httpx.Response(500, text="nope")

    channels = ChannelConfig(
        feishu_webhook_url="https://open.feishu.cn/hook/abc",
        telegram_bot_token="123:SECRET", telegram_chat_id="42",
        slack_webhook_url="https://hooks.slack.com/services/T/B/XYZ",
    )

    async def go() -> list[Any]:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            notifier = WebhookNotifier(channels, client=client)
            out: list[Any] = [await notifier.send("telegram", make_report(), None),
                              await notifier.send("discord", make_report(), None)]
            for ch in ("feishu", "slack"):
                try:
                    await notifier.send(ch, make_report(), None)
                except NotifyError as exc:
                    out.append(str(exc))
            return out

    tg, discord, feishu_err, slack_err = run(go())
    assert tg == "ok" and discord == "skipped: not configured"
    assert feishu_err == "feishu: code 19021 sign match fail"
    assert slack_err.startswith("slack: HTTP 500")
    assert posted[0][0] == "https://api.telegram.org/bot123:SECRET/sendMessage"


def test_transport_errors_never_leak_webhook_secrets() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"cannot reach {request.url}", request=request)

    async def go() -> str:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            notifier = WebhookNotifier(ChannelConfig(telegram_bot_token="123:SUPERSECRET", telegram_chat_id="1"),
                                       client=client)
            with pytest.raises(NotifyError) as info:
                await notifier.send("telegram", make_report(), None)
            return str(info.value)

    message = run(go())
    assert "SUPERSECRET" not in message and message == "telegram: ConnectError"


def test_dispatcher_isolates_failing_channels(tmp_path: Path, quiet_console: Console) -> None:
    config = AppConfig(channels=ChannelConfig(markdown_dir=str(tmp_path / "md"),
                                              generic_webhook_url="https://hooks.example/x"))

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(502, text="bad gateway")

    async def go() -> dict[str, str]:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            dispatcher = NotifierDispatcher(config, console=quiet_console, client=client)
            return await dispatcher.dispatch(make_report(), make_watch(),
                                             ["console", "md", "webhook", "lark", "carrier-pigeon"])

    result = run(go())
    assert result["console"] == "ok"
    assert result["markdown"].startswith("ok: ")
    assert result["webhook"].startswith("error: webhook: HTTP 502")
    assert result["feishu"] == "skipped: not configured"
    assert result["carrier-pigeon"].startswith("skipped: unknown channel")
    assert "WATCHHOUND INTEL BRIEFING" in quiet_console.file.getvalue()


# ======================================================================= config
def test_load_config_from_yaml_and_env(tmp_path: Path) -> None:
    cfg_file = tmp_path / "wh.yaml"
    cfg_file.write_text(
        "database: ~/wh-test.db\nnotifiers:\n  slack_webhook_url: https://hooks.slack.com/services/T/B/C\n"
        "llm:\n  model: gpt-from-yaml\nmax_concurrency: 3\n",
        encoding="utf-8",
    )
    env = {"OPENAI_API_KEY": "sk-proj-abcdefghijklmnop", "WATCHHOUND_OFFLINE": "yes", "OPENAI_MODEL": "gpt-env"}
    cfg = load_config(cfg_file, env=env, overrides={"max_concurrency": 7})
    assert cfg.db_path == str(Path("~/wh-test.db").expanduser())
    assert cfg.channels.slack_webhook_url.startswith("https://hooks.slack.com")
    assert cfg.llm.api_key == "sk-proj-abcdefghijklmnop" and cfg.llm.model == "gpt-env"
    assert cfg.offline is True and cfg.max_concurrency == 7
    assert cfg.config_path == str(cfg_file)
    assert "slack" in cfg.channels.configured_channels()


def test_load_config_missing_explicit_file_raises(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        load_config(tmp_path / "nope.yaml", env={})


def test_config_secret_redaction() -> None:
    cfg = AppConfig(
        llm={"api_key": "sk-proj-abcdefghijklmnop", "anthropic_api_key": "sk-ant-zyxwvutsrqponm"},
        channels={"feishu_webhook_url": "https://open.feishu.cn/open-apis/bot/v2/hook/SECRET-UUID",
                  "feishu_secret": "short", "telegram_bot_token": "123456:ABCDEFSECRET", "telegram_chat_id": "42"},
    )
    red = redact_config(cfg)
    dumped = json.dumps(red)
    for secret in ("abcdefghijklmnop", "zyxwvutsrqponm", "SECRET-UUID", "ABCDEFSECRET", '"short"'):
        assert secret not in dumped
    assert red["llm"]["api_key"] == "sk-p••••••nop"
    assert red["channels"]["feishu_webhook_url"] == "https://open.feishu.cn/••••••"
    assert red["channels"]["feishu_secret"] == "••••••"
    assert red["channels"]["telegram_chat_id"] == "42"  # not a secret
    assert red["llm"]["model"] == cfg.llm.model
    assert "sk-proj" not in repr(cfg.llm)  # repr=False on secret fields
    assert mask_secret(None) is None and mask_secret("") == ""
