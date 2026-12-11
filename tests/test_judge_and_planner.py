"""Natural-language planning (EN/中文) and the L2 judge (mocked LLMs + heuristic fallback)."""

from __future__ import annotations

import json
from typing import Any, Callable

import httpx
import pytest

from conftest import run
from watchhound.diff_engine import compute_diff
from watchhound.judge import HeuristicJudge, IntelJudge, LLMJudge, is_trivial_change
from watchhound.llm import LLMClient, LLMError, extract_json_object
from watchhound.models import AppConfig, DiffResult, LLMConfig, SourceType, Urgency, WatchSpec
from watchhound.planner import HeuristicPlanner, extract_channels, extract_interval, extract_urls, plan_watch
from watchhound.utils import parse_interval

OPENAI_CFG = dict(provider="openai", api_key="sk-test-openai-123456", base_url="https://llm.test/v1",
                  model="gpt-test", max_retries=0)
ANTHROPIC_CFG = dict(provider="anthropic", anthropic_api_key="sk-ant-test-123456",
                     anthropic_base_url="https://anthropic.test", anthropic_model="claude-test", max_retries=0)


def llm_client(cfg: dict[str, Any], handler: Callable[[httpx.Request], httpx.Response]) -> LLMClient:
    return LLMClient(LLMConfig(**cfg), client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))


def openai_reply(content: str, total_tokens: int = 321) -> httpx.Response:
    return httpx.Response(200, json={
        "choices": [{"message": {"role": "assistant", "content": content}}],
        "usage": {"prompt_tokens": 300, "completion_tokens": 21, "total_tokens": total_tokens},
    })


def anthropic_reply(text: str, stop_reason: str = "end_turn") -> httpx.Response:
    return httpx.Response(200, json={
        "content": [{"type": "text", "text": text}],
        "stop_reason": stop_reason,
        "usage": {"input_tokens": 400, "output_tokens": 50},
    })


@pytest.fixture
def pricing_watch() -> WatchSpec:
    return HeuristicPlanner().plan("Watch https://acme.example/pricing for price drops or major releases")


PRICE_CUT = compute_diff("Pro\n$99/mo\nStarter\n$19/mo", "Pro\n$49/mo\nStarter\n$19/mo")
MAJOR_RELEASE = compute_diff(
    "Changelog\n## v1.4.2 — Bug fixes",
    "Changelog\n## v2.0.0 — Major release: Acme 2.0\n## v1.4.2 — Bug fixes",
)
CRITICAL_CVE = compute_diff(
    "Security advisories\nNone",
    "Security advisories\nCVE-2026-12345: remote code execution in auth service, actively exploited",
)
TYPO_FIX = compute_diff("Our pricing is simple and transparant.", "Our pricing is simple and transparent.")


# ======================================================================= planner
def test_english_prompt_planning() -> None:
    w = HeuristicPlanner().plan("Watch https://linear.app/pricing for price drops every 6 hours, ping me on Slack")
    assert w.urls == ["https://linear.app/pricing"]
    assert w.source_type == SourceType.WEB
    assert w.interval_seconds == 6 * 3600
    assert w.channels == ["console", "markdown", "slack"]
    assert "pricing" in w.tags
    assert w.name == "linear.app pricing"
    assert w.min_urgency == Urgency.LOW


def test_chinese_prompt_planning() -> None:
    w = HeuristicPlanner().plan("盯紧 https://github.com/openai/codex 只要发新版本或降价就发飞书，每30分钟一次")
    assert w.urls == ["https://github.com/openai/codex"]
    assert w.source_type == SourceType.GITHUB_RELEASES
    assert w.interval_seconds == 1800
    assert "feishu" in w.channels
    assert w.name == "openai/codex releases"
    assert {"降价", "新版本"} <= set(w.keywords)


def test_chinese_reddit_and_dingtalk() -> None:
    w = HeuristicPlanner().plan("关注 r/LocalLLaMA 的新模型发布，每天一次，钉钉通知")
    assert w.urls == ["reddit://LocalLLaMA"]
    assert w.source_type == SourceType.REDDIT
    assert w.interval_seconds == 86400
    assert "dingtalk" in w.channels


def test_hacker_news_prompt_derives_search_target() -> None:
    w = HeuristicPlanner().plan("Watch Hacker News for AI agent stories with 100+ points every 2h")
    assert len(w.urls) == 1 and w.urls[0].startswith("hn://search?q=")
    assert w.urls[0].endswith("&points=100")
    assert w.source_type == SourceType.HACKERNEWS
    assert w.interval_seconds == 7200


def test_bare_repo_and_urgency_hints() -> None:
    w = HeuristicPlanner().plan("Keep an eye on astral-sh/uv on github for new releases hourly")
    assert w.urls == ["github://astral-sh/uv"] and w.interval_seconds == 3600
    crit = HeuristicPlanner().plan("Monitor https://status.acme.io for outages, only if critical")
    assert crit.min_urgency == Urgency.CRITICAL


def test_explicit_arguments_override_prompt() -> None:
    w = HeuristicPlanner().plan(
        "Watch prices every 5 minutes", urls=["acme.example/pricing"], interval="2h",
        channels="console,lark", name="Custom", min_urgency="high", tags=["vip"],
    )
    assert w.urls == ["https://acme.example/pricing"]
    assert w.interval_seconds == 7200
    assert w.channels == ["console", "feishu"]
    assert (w.name, w.min_urgency) == ("Custom", Urgency.HIGH)
    assert w.tags[0] == "vip"


def test_planner_without_target_raises() -> None:
    with pytest.raises(ValueError, match="No target found"):
        HeuristicPlanner().plan("tell me when something interesting happens")


@pytest.mark.parametrize(
    ("text", "seconds"),
    [
        ("every 15 minutes", 900), ("every 2h", 7200), ("each day", 86400), ("every week", 604800),
        ("twice a day", 43200), ("hourly", 3600), ("daily digest", 86400),
        ("每30分钟一次", 1800), ("每两小时", 7200), ("半小时", 1800), ("每天", 86400), ("每周", 604800),
        ("every 5 seconds", 30),  # floor protects targets from hammering
        ("whenever", None),
    ],
)
def test_extract_interval(text: str, seconds: int | None) -> None:
    assert extract_interval(text) == seconds


def test_extract_urls_and_channels() -> None:
    urls = extract_urls("Watch https://a.example/x, github://o/r and example.org/pricing。also r/rust")
    assert urls == ["https://a.example/x", "github://o/r", "https://example.org/pricing", "reddit://rust"]
    assert extract_channels("发飞书和钉钉, also Slack + telegram, write a daily briefing") == [
        "feishu", "dingtalk", "slack", "telegram", "markdown",
    ]


@pytest.mark.parametrize(("value", "seconds"), [("30m", 1800), ("2h", 7200), ("1d", 86400), ("90", 90),
                                                 ("1h30m", 5400), ("hourly", 3600), (45, 45)])
def test_parse_interval(value: Any, seconds: int) -> None:
    assert parse_interval(value) == seconds


def test_parse_interval_rejects_garbage() -> None:
    with pytest.raises(ValueError):
        parse_interval("soon-ish")


def test_plan_watch_offline_uses_heuristics_only() -> None:
    def explode(request: httpx.Request) -> httpx.Response:  # pragma: no cover - must never be called
        raise AssertionError("LLM must not be called offline")

    client = llm_client(OPENAI_CFG, explode)
    w = run(plan_watch("Watch https://x.example/pricing daily", AppConfig(), offline=True, llm_client=client))
    assert w.urls == ["https://x.example/pricing"] and w.interval_seconds == 86400


def test_plan_watch_llm_refinement_and_flag_precedence() -> None:
    seen: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        return openai_reply(json.dumps({
            "name": "Acme pricing radar", "urls": ["https://x.example/pricing", "https://x.example/changelog"],
            "source_type": "web", "interval_seconds": 600, "channels": ["slack", "bogus"],
            "tags": ["Competitor", "pricing"], "keywords": ["price", "discount"], "min_urgency": "medium",
        }))

    client = llm_client(OPENAI_CFG, handler)
    w = run(plan_watch("Watch https://x.example/pricing for price cuts", AppConfig(), llm_client=client,
                       channels=["console"]))
    assert seen and seen[0]["response_format"] == {"type": "json_object"}
    assert w.name == "Acme pricing radar"
    assert w.urls == ["https://x.example/pricing", "https://x.example/changelog"]
    assert w.interval_seconds == 600  # no explicit interval in the prompt -> LLM suggestion accepted
    assert w.channels == ["console"]  # explicit flag beats the LLM
    assert w.tags == ["competitor", "pricing"]
    assert w.min_urgency == Urgency.MEDIUM


def test_plan_watch_falls_back_when_llm_fails() -> None:
    client = llm_client(OPENAI_CFG, lambda r: httpx.Response(401, json={"error": {"message": "bad key"}}))
    w = run(plan_watch("Watch https://x.example/pricing every 2h", AppConfig(), llm_client=client))
    assert w.name == "x.example watch" and w.interval_seconds == 7200


# ======================================================================= heuristic judge
def test_heuristic_rejects_cosmetic_noise(pricing_watch: WatchSpec) -> None:
    assert is_trivial_change(TYPO_FIX)
    report = HeuristicJudge().judge_sync(pricing_watch, TYPO_FIX)
    assert report.should_alert is False
    assert report.urgency == Urgency.NONE
    assert report.title.startswith("Cosmetic edit ignored")
    assert report.tokens_used == 0 and report.mode == "heuristic"


def test_heuristic_rejects_unrelated_change(pricing_watch: WatchSpec) -> None:
    diff = compute_diff("Team\nAlice\nBob", "Team\nAlice\nBob\nCarol joined as office manager")
    report = HeuristicJudge().judge_sync(pricing_watch, diff)
    assert report.should_alert is False and report.urgency == Urgency.NONE


def test_heuristic_flags_price_cut(pricing_watch: WatchSpec) -> None:
    report = HeuristicJudge().judge_sync(pricing_watch, PRICE_CUT, url="https://acme.example/pricing")
    assert report.should_alert is True
    assert report.urgency >= Urgency.HIGH
    assert "price cut $99 → $49" in report.title
    assert report.evidence[:2] == ["− $99/mo", "+ $49/mo"]
    assert "pricing" in report.why_it_matters.lower()
    assert report.source_url == "https://acme.example/pricing"


def test_heuristic_flags_major_release(pricing_watch: WatchSpec) -> None:
    report = HeuristicJudge().judge_sync(pricing_watch, MAJOR_RELEASE)
    assert report.should_alert is True
    assert report.urgency >= Urgency.HIGH
    assert "v2.0.0 major release" in report.title
    assert "major version" in report.why_it_matters.lower()


def test_heuristic_flags_critical_cve_even_off_intent(pricing_watch: WatchSpec) -> None:
    report = HeuristicJudge().judge_sync(pricing_watch, CRITICAL_CVE)
    assert report.should_alert is True
    assert report.urgency == Urgency.CRITICAL
    assert "CVE-2026-12345" in report.title
    assert "patch" in report.recommended_action.lower()


def test_heuristic_respects_min_urgency(pricing_watch: WatchSpec) -> None:
    strict = pricing_watch.model_copy(update={"min_urgency": Urgency.CRITICAL})
    report = HeuristicJudge().judge_sync(strict, PRICE_CUT)
    assert report.urgency == Urgency.HIGH and report.should_alert is False


def test_heuristic_no_change_report(pricing_watch: WatchSpec) -> None:
    report = HeuristicJudge().judge_sync(pricing_watch, DiffResult(changed=False))
    assert not report.should_alert and report.title.startswith("No change")


# ======================================================================= LLM judge
def test_openai_judge_parses_strict_json(pricing_watch: WatchSpec) -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return openai_reply(json.dumps({
            "should_alert": "true", "urgency": "HIGH", "title": "Acme cut Pro to $49",
            "summary": "Pro dropped 50%.", "why_it_matters": "Direct competitor.",
            "recommended_action": "Review pricing today.", "evidence": ["- $99/mo", "+ $49/mo"],
        }))

    judge = LLMJudge(llm_client(OPENAI_CFG, handler))
    report = run(judge.judge(pricing_watch, PRICE_CUT, url="https://acme.example/pricing", title="Pricing"))
    request = seen[0]
    assert str(request.url) == "https://llm.test/v1/chat/completions"
    assert request.headers["authorization"] == "Bearer sk-test-openai-123456"
    body = json.loads(request.content)
    assert body["model"] == "gpt-test"
    assert body["messages"][0]["role"] == "system"
    assert "detected_signals" in body["messages"][1]["content"]
    assert "$49/mo" in body["messages"][1]["content"]
    assert report.mode == "llm" and report.tokens_used == 321
    assert report.should_alert is True and report.urgency == Urgency.HIGH
    assert report.title == "Acme cut Pro to $49"
    assert report.evidence == ["- $99/mo", "+ $49/mo"]


def test_anthropic_judge_parses_fenced_json(pricing_watch: WatchSpec) -> None:
    seen: list[httpx.Request] = []
    payload = {"should_alert": True, "urgency": "critical", "title": "RCE disclosed",
               "summary": "s", "why_it_matters": "w", "recommended_action": "patch", "evidence": "+ CVE"}

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return anthropic_reply("Here is my verdict:\n```json\n" + json.dumps(payload) + "\n```")

    judge = LLMJudge(llm_client(ANTHROPIC_CFG, handler))
    report = run(judge.judge(pricing_watch, CRITICAL_CVE))
    request = seen[0]
    assert str(request.url) == "https://anthropic.test/v1/messages"
    assert request.headers["x-api-key"] == "sk-ant-test-123456"
    assert request.headers["anthropic-version"]
    body = json.loads(request.content)
    assert body["model"] == "claude-test" and isinstance(body["system"], str)
    assert body["messages"][0]["role"] == "user"
    assert report.urgency == Urgency.CRITICAL and report.tokens_used == 450
    assert report.evidence == ["+ CVE"]


def test_llm_judge_enforces_min_urgency_and_none(pricing_watch: WatchSpec) -> None:
    reply = json.dumps({"should_alert": True, "urgency": "none", "title": "meh"})
    judge = LLMJudge(llm_client(OPENAI_CFG, lambda r: openai_reply(reply)))
    assert run(judge.judge(pricing_watch, PRICE_CUT)).should_alert is False


def test_anthropic_refusal_is_an_error(pricing_watch: WatchSpec) -> None:
    judge = LLMJudge(llm_client(ANTHROPIC_CFG, lambda r: anthropic_reply("", stop_reason="refusal")))
    with pytest.raises(LLMError, match="refusal"):
        run(judge.judge(pricing_watch, PRICE_CUT))


def test_intel_judge_uses_llm_when_available(pricing_watch: WatchSpec) -> None:
    reply = json.dumps({"should_alert": True, "urgency": "high", "title": "LLM says hi"})
    intel = IntelJudge(LLMConfig(**OPENAI_CFG), llm_client=llm_client(OPENAI_CFG, lambda r: openai_reply(reply)))
    assert intel.mode == "llm"
    report = run(intel.judge(pricing_watch, PRICE_CUT))
    assert report.mode == "llm" and report.title == "LLM says hi"


@pytest.mark.parametrize(
    "failure",
    [
        lambda r: httpx.Response(401, json={"error": {"message": "invalid api key"}}),
        lambda r: httpx.Response(503, text="overloaded"),
        lambda r: openai_reply("I cannot answer in JSON, sorry."),
        lambda r: openai_reply(json.dumps({"urgency": "high"})),  # missing required keys
    ],
    ids=["http-401", "http-503", "not-json", "missing-keys"],
)
def test_intel_judge_falls_back_to_heuristic(pricing_watch: WatchSpec, failure: Callable) -> None:
    intel = IntelJudge(LLMConfig(**OPENAI_CFG), llm_client=llm_client(OPENAI_CFG, failure))
    report = run(intel.judge(pricing_watch, PRICE_CUT))
    assert report.mode == "heuristic"
    assert report.should_alert is True and report.urgency >= Urgency.HIGH
    assert intel.last_error and "LLMError" in intel.last_error


def test_intel_judge_skips_llm_offline_and_for_trivial_changes(pricing_watch: WatchSpec) -> None:
    def explode(request: httpx.Request) -> httpx.Response:  # pragma: no cover
        raise AssertionError("LLM must not be called")

    intel = IntelJudge(LLMConfig(**OPENAI_CFG), llm_client=llm_client(OPENAI_CFG, explode))
    assert run(intel.judge(pricing_watch, PRICE_CUT, offline=True)).mode == "heuristic"
    assert run(intel.judge(pricing_watch, TYPO_FIX)).should_alert is False
    assert IntelJudge(AppConfig(offline=True, llm=LLMConfig(**OPENAI_CFG))).mode == "heuristic"
    assert IntelJudge(LLMConfig(provider="none")).mode == "heuristic"


def test_llm_retries_transient_errors(pricing_watch: WatchSpec, monkeypatch: pytest.MonkeyPatch) -> None:
    import watchhound.llm as llm_module

    async def no_sleep(_: float) -> None:
        return None

    monkeypatch.setattr(llm_module.asyncio, "sleep", no_sleep)
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(429, headers={"retry-after": "1"}, json={"error": {"message": "slow down"}})
        return openai_reply(json.dumps({"should_alert": False, "urgency": "low", "title": "ok"}))

    judge = LLMJudge(llm_client({**OPENAI_CFG, "max_retries": 2}, handler))
    report = run(judge.judge(pricing_watch, PRICE_CUT))
    assert calls["n"] == 2 and report.title == "ok"


def test_extract_json_object_variants() -> None:
    assert extract_json_object('{"a": 1}') == {"a": 1}
    assert extract_json_object('```json\n{"a": 2}\n```') == {"a": 2}
    assert extract_json_object('Sure! {"a": {"b": "}"}} trailing') == {"a": {"b": "}"}}
    with pytest.raises(LLMError):
        extract_json_object("no json here")
    with pytest.raises(LLMError):
        extract_json_object("")


def test_llm_config_provider_resolution() -> None:
    assert LLMConfig().resolved_provider() == "none"
    assert LLMConfig(api_key="k").resolved_provider() == "openai"
    assert LLMConfig(anthropic_api_key="k").resolved_provider() == "anthropic"
    assert LLMConfig(provider="openai", base_url="http://localhost:11434/v1").resolved_provider() == "openai"
    assert LLMConfig(provider="anthropic").resolved_provider() == "none"
    assert LLMConfig(provider="none", api_key="k").enabled is False
