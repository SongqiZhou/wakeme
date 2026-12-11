"""Natural-language intent -> :class:`WatchSpec`.

``HeuristicPlanner`` understands English and Chinese prompts with zero API keys, e.g.

    盯紧 https://github.com/openai/codex 只要发新版本或降价就发飞书，每30分钟一次
    Watch Hacker News for AI agent stories with 100+ points every 2h, ping me on Slack

``LLMPlanner`` refines the heuristic draft with an LLM (JSON mode) when configured.
"""

from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import Any
from urllib.parse import quote_plus, urlparse

from .fetchers import detect_source_type, normalize_target
from .judge import detect_concepts, extract_intent_terms
from .llm import LLMClient, LLMError
from .models import AppConfig, LLMConfig, SourceType, Urgency, WatchSpec
from .utils import domain_of, parse_interval, truncate

__all__ = [
    "HeuristicPlanner",
    "LLMPlanner",
    "plan_watch",
    "extract_urls",
    "extract_interval",
    "extract_channels",
    "parse_interval",
    "KNOWN_CHANNELS",
]

log = logging.getLogger(__name__)

KNOWN_CHANNELS = ("console", "markdown", "feishu", "dingtalk", "slack", "telegram", "discord", "webhook",
                  "desktop", "ntfy", "bark", "serverchan")

CHANNEL_HINTS: dict[str, list[str]] = {
    "feishu": ["飞书", "feishu", "lark"],
    "dingtalk": ["钉钉", "dingtalk", "ding talk"],
    "slack": ["slack"],
    "telegram": ["telegram", "电报", "tg群", "tg bot"],
    "discord": ["discord"],
    "markdown": ["markdown", "日报", "简报", "briefing", "digest", "journal"],
    "webhook": ["webhook", "回调"],
    "desktop": ["desktop notification", "desktop notifications", "桌面通知", "桌面弹窗", "桌面提醒"],
    "ntfy": ["ntfy"],
    "bark": ["via bark", "on bark", "to bark", "bark 推送", "bark推送", "发bark", "用bark", "发 bark", "用 bark"],
    "serverchan": ["serverchan", "server酱", "server 酱", "微信推送", "微信通知", "推送到微信", "发微信", "发到微信"],
}

_SCHEME_URL_RE = re.compile(
    r"(?:https?|github|hn|reddit|file)://[^\s，。；、！？）)\]】>\"'<]+"
    r"|(?<![A-Za-z0-9])x://@?[A-Za-z0-9_]+", re.IGNORECASE
)
_BARE_URL_RE = re.compile(
    r"(?<![@\w/.:-])(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+"
    r"(?:com|io|ai|dev|org|net|co|app|cn|so|xyz|tech|me|gg|sh|tv|info|news|cloud|site|jp|uk|de|fr)"
    r"(?::\d+)?(?:/[^\s，。；、！？）)\]】>\"'<]*)?(?![\w@])",
    re.IGNORECASE,
)
_SUBREDDIT_RE = re.compile(r"(?<![\w/])r/([A-Za-z0-9_]{2,32})\b")
_REPO_RE = re.compile(r"(?<![\w/.:-])([A-Za-z0-9][A-Za-z0-9-]{0,38})/([A-Za-z0-9._-]{1,100})(?![\w/])")
_TRAILING = ".,;:!?)]}'\"，。；：！？）】》"

_CN_DIGITS = {"零": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}
_EN_NUMBERS = {
    "a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "ten": 10,
    "twelve": 12, "fifteen": 15, "twenty": 20, "thirty": 30, "few": 3, "couple of": 2,
}


def _cn_number(token: str) -> float | None:
    """'30' / '三十' / '十五' / '两' / '半' -> number."""
    token = token.strip()
    if not token:
        return None
    if re.fullmatch(r"\d+(?:\.\d+)?", token):
        return float(token)
    if token == "半":
        return 0.5
    if token.endswith("半"):
        base = _cn_number(token[:-1])
        return (base or 0) + 0.5
    if "十" in token:
        left, _, right = token.partition("十")
        tens = _CN_DIGITS.get(left, 1) if left else 1
        ones = _CN_DIGITS.get(right, 0) if right else 0
        return float(tens * 10 + ones)
    if all(ch in _CN_DIGITS for ch in token):
        value = 0
        for ch in token:
            value = value * 10 + _CN_DIGITS[ch]
        return float(value)
    return None


_CN_UNITS = {
    "秒": 1, "秒钟": 1, "分": 60, "分钟": 60, "小时": 3600, "个小时": 3600, "钟头": 3600,
    "个钟头": 3600, "天": 86400, "日": 86400, "周": 604800, "星期": 604800, "礼拜": 604800, "个星期": 604800,
}
_EN_UNITS = {
    "s": 1, "sec": 1, "secs": 1, "second": 1, "seconds": 1,
    "m": 60, "min": 60, "mins": 60, "minute": 60, "minutes": 60,
    "h": 3600, "hr": 3600, "hrs": 3600, "hour": 3600, "hours": 3600,
    "d": 86400, "day": 86400, "days": 86400, "w": 604800, "week": 604800, "weeks": 604800,
}
_CN_INTERVAL_RE = re.compile(
    r"每(?:隔)?\s*(?P<num>[\d.]+|[零一二两三四五六七八九十半]+)?\s*"
    r"(?P<unit>个小时|个钟头|个星期|秒钟|分钟|小时|钟头|星期|礼拜|秒|分|天|日|周)"
)
_CN_INTERVAL_SUFFIX_RE = re.compile(
    r"(?P<num>[\d.]+|[零一二两三四五六七八九十半]+)\s*(?P<unit>个小时|秒钟|分钟|小时|天|周)(?:一次|刷新|检查|看一次|跑一次)"
)
_EN_INTERVAL_RE = re.compile(
    r"\b(?:every|each|once every|per)\s+(?P<num>\d+(?:\.\d+)?|a|an|one|two|three|four|five|six|ten|twelve|"
    r"fifteen|twenty|thirty|few|couple of)?\s*(?P<unit>seconds?|secs?|minutes?|mins?|hours?|hrs?|days?|weeks?|s|m|h|d|w)\b",
    re.IGNORECASE,
)
_EN_COMPACT_RE = re.compile(r"\b(?:every|each)\s+(?P<num>\d+(?:\.\d+)?)(?P<unit>s|m|h|d|w)\b", re.IGNORECASE)


def extract_interval(text: str) -> int | None:
    """Find a polling interval expression in free text. Returns seconds or None."""
    lower = text.lower()
    for regex in (_CN_INTERVAL_RE, _CN_INTERVAL_SUFFIX_RE):
        m = regex.search(text)
        if m:
            num = _cn_number(m.group("num") or "1") or 1.0
            unit = _CN_UNITS.get(m.group("unit"), 3600)
            return max(30, int(num * unit))
    for regex in (_EN_COMPACT_RE, _EN_INTERVAL_RE):
        m = regex.search(lower)
        if m:
            raw = (m.group("num") or "1").lower()
            num = float(raw) if re.fullmatch(r"\d+(?:\.\d+)?", raw) else float(_EN_NUMBERS.get(raw, 1))
            unit = _EN_UNITS.get(m.group("unit").lower(), 3600)
            return max(30, int(num * unit))
    named = [
        (r"\bhalf[- ]hourly\b|every half(?: an)? hour|半小时", 1800),
        (r"twice (?:a|per) day|一天两次|每天两次", 43200),
        (r"\b(?:real[- ]?time|asap|constantly|continuously)\b|实时", 300),
        (r"\bminutely\b", 60),
        (r"\bhourly\b|每小时|每个小时", 3600),
        (r"\b(?:daily|every day|once a day|each morning|every morning|nightly)\b|每天|每日|天天", 86400),
        (r"\b(?:weekly|every week|once a week)\b|每周|每星期", 604800),
    ]
    for pattern, seconds in named:
        if re.search(pattern, lower):
            return seconds
    return None


def extract_channels(text: str) -> list[str]:
    lower = text.lower()
    found: list[str] = []
    for channel, hints in CHANNEL_HINTS.items():
        if any((h in lower) if not h.isascii() else re.search(rf"\b{re.escape(h)}\b", lower) for h in hints):
            found.append(channel)
    return found


def _clean_url(url: str) -> str:
    return url.rstrip(_TRAILING)


def extract_urls(text: str) -> list[str]:
    """Explicit URLs, shorthands (github:// hn:// reddit:// x:// file://), bare domains, r/sub."""
    urls: list[str] = []

    def add(u: str) -> None:
        u = _clean_url(u)
        if u and u not in urls:
            urls.append(u)

    remaining = text
    for m in _SCHEME_URL_RE.finditer(text):
        add(m.group(0))
    remaining = _SCHEME_URL_RE.sub(" ", remaining)
    for m in _BARE_URL_RE.finditer(remaining):
        add(normalize_target(m.group(0)))
    remaining = _BARE_URL_RE.sub(" ", remaining)
    for m in _SUBREDDIT_RE.finditer(remaining):
        add(f"reddit://{m.group(1)}")
    if re.search(r"github", text, re.I) and not any(
        u.startswith("github://") or "github.com" in u for u in urls
    ):
        for m in _REPO_RE.finditer(_SUBREDDIT_RE.sub(" ", remaining)):
            owner, repo = m.group(1), m.group(2).rstrip(".")
            if owner.lower() in {"and", "or", "and/or", "r"} or not repo:
                continue
            add(f"github://{owner}/{repo}")
    return urls


_HN_RE = re.compile(r"hacker\s*news|\bhn\b|黑客新闻|news\.ycombinator", re.I)
_HN_STOP = {"hacker", "news", "stories", "story", "posts", "post", "points", "front", "top", "trending",
            "trend", "radar", "hot", "threads", "thread", "anything", "mentions", "mention", "discussions",
            "pts", "upvotes", "votes", "page"}
_POINTS_RE = re.compile(r"(\d+)\s*\+?\s*(?:points|pts|upvotes|分|赞)", re.I)


def _derive_hn_target(prompt: str) -> str:
    terms = [t for t in extract_intent_terms(prompt) if t.isascii() and t not in _HN_STOP and " " not in t]
    points = _POINTS_RE.search(prompt)
    if not terms:
        return "hn://top" if not points else f"hn://top?points={points.group(1)}"
    url = f"hn://search?q={quote_plus(' '.join(terms[:3]))}"
    if points:
        url += f"&points={points.group(1)}"
    return url


_X_RE = re.compile(r"\btwitter\b|\btweets?\b|\bon x\b|推特|推文|(?<![A-Za-z0-9])x\s*(?:上|账号|平台)", re.I)
_HANDLE_RE = re.compile(r"(?<![\w@/.])@([A-Za-z0-9_]{1,15})(?![A-Za-z0-9_.@])")


_CONCEPT_NAME = {
    "pricing": "pricing", "release": "releases", "jobs": "jobs", "security": "security",
    "outage": "status", "funding": "funding news", "deprecation": "deprecations", "ai": "AI radar",
}
_CONCEPT_PRIORITY = ["pricing", "release", "jobs", "security", "outage", "funding", "deprecation", "ai"]
_FILLER_RE = re.compile(
    r"(盯紧|盯着|帮我|请|监控|关注|看看|一下|只要|就|发到?|通知我?|提醒我?|告诉我|一次|每隔?|"
    r"\b(?:please|watch|monitor|track|keep an eye on|notify me|alert me|ping me|tell me|let me know|"
    r"whenever|when|if|on|via|to|me|and|or|the|a|an|for|of|in|at|every|each)\b)",
    re.I,
)


def _pick_concepts(text: str) -> list[str]:
    found = detect_concepts(_SCHEME_URL_RE.sub(" ", _BARE_URL_RE.sub(" ", text)))
    return [c for c in _CONCEPT_PRIORITY if c in found]


class HeuristicPlanner:
    """Rule-based planner that always works — no network, no keys."""

    def __init__(self, default_interval: int = 3600, default_channels: list[str] | None = None) -> None:
        self.default_interval = default_interval
        self.default_channels = default_channels or ["console", "markdown"]

    def plan(
        self,
        prompt: str,
        *,
        urls: list[str] | None = None,
        interval: str | int | None = None,
        channels: list[str] | str | None = None,
        name: str | None = None,
        min_urgency: str | None = None,
        tags: list[str] | None = None,
    ) -> WatchSpec:
        prompt = (prompt or "").strip()
        found_urls = extract_urls(prompt)
        target_urls = [normalize_target(u) for u in (urls or [])] + [u for u in found_urls]
        if not target_urls and _HN_RE.search(prompt):
            target_urls.append(_derive_hn_target(prompt))
        if not target_urls and _X_RE.search(prompt):  # "tell me when @OpenAI tweets about …"
            target_urls += [f"x://@{name}" for name in _HANDLE_RE.findall(prompt)]
        target_urls = list(dict.fromkeys(target_urls))
        if not target_urls:
            raise ValueError(
                "No target found. Include a URL (https://..., github://owner/repo, hn://search?q=..., "
                "reddit://sub, x://@user, file://path) or pass --url."
            )

        source_type = detect_source_type(target_urls[0])

        # interval
        if interval not in (None, ""):
            interval_seconds = parse_interval(interval)
        else:
            interval_seconds = extract_interval(_SCHEME_URL_RE.sub(" ", prompt)) or self.default_interval

        # channels
        if channels:
            chosen = channels.split(",") if isinstance(channels, str) else list(channels)
            chan = [c.strip().lower() for c in chosen if c.strip()]
        else:
            hinted = extract_channels(prompt)
            chan = list(dict.fromkeys([*self.default_channels, *hinted]))
        chan = [("feishu" if c == "lark" else c) for c in chan]

        concepts = _pick_concepts(prompt)
        keywords = [
            k for k in extract_intent_terms(prompt)
            if k not in {"github", "hacker", "news", "reddit"} and not k.startswith(("http", "www"))
        ][:10]

        tags_out: list[str] = [*(tags or [])]
        tags_out.append({
            SourceType.GITHUB_RELEASES: "github",
            SourceType.HACKERNEWS: "hackernews",
            SourceType.REDDIT: "reddit",
            SourceType.RSS: "rss",
            SourceType.LOCAL: "local",
            SourceType.X: "x",
            SourceType.WEB: "web",
        }[source_type])
        tags_out.extend(_CONCEPT_NAME[c].split()[0].lower() for c in concepts[:3])
        if re.search(r"competitor|rival|竞品|竞争对手|对手", prompt, re.I):
            tags_out.append("competitor")

        urgency = Urgency.LOW
        if min_urgency:
            urgency = Urgency.parse(min_urgency, default=Urgency.LOW)
        elif re.search(r"only (?:if |when )?(?:it'?s )?critical|仅紧急|只要紧急|严重的才", prompt, re.I):
            urgency = Urgency.CRITICAL
        elif re.search(r"only (?:if |when )?(?:it'?s )?(?:urgent|important|major|big)|重要的才|大事", prompt, re.I):
            urgency = Urgency.HIGH

        return WatchSpec(
            name=name or self._name(prompt, target_urls[0], source_type, concepts),
            prompt=prompt,
            urls=target_urls,
            source_type=source_type,
            interval_seconds=interval_seconds,
            channels=chan,
            tags=list(dict.fromkeys(tags_out))[:6],
            keywords=keywords,
            min_urgency=urgency,
        )

    @staticmethod
    def _name(prompt: str, url: str, source_type: SourceType, concepts: list[str]) -> str:
        parsed = urlparse(url)
        if source_type == SourceType.GITHUB_RELEASES:
            from .fetchers import parse_github_repo

            try:
                owner, repo = parse_github_repo(url)
                return f"{owner}/{repo} releases"
            except Exception:  # noqa: BLE001
                pass
        if source_type == SourceType.HACKERNEWS:
            q = re.search(r"[?&]q=([^&]+)", url)
            if q:
                from urllib.parse import unquote_plus

                return f"HN radar: {truncate(unquote_plus(q.group(1)), 40)}"
            return "HN front page radar"
        if source_type == SourceType.REDDIT:
            sub = (parsed.netloc + parsed.path).strip("/").split("/")
            sub = [s for s in sub if s and s.lower() != "r"]
            return f"r/{sub[0]} watch" if sub else "Reddit watch"
        if source_type == SourceType.X:
            from .fetchers import parse_x_username

            try:
                return f"@{parse_x_username(url)} on X"
            except Exception:  # noqa: BLE001
                pass
        host = domain_of(url)
        if source_type == SourceType.LOCAL:
            host = Path(parsed.path or url).name or host
        focus = next((_CONCEPT_NAME[c] for c in concepts if c != "ai"), None)
        if host:
            return f"{host} {focus or 'watch'}"
        stripped = _FILLER_RE.sub(" ", _SCHEME_URL_RE.sub(" ", prompt))
        stripped = re.sub(r"\s+", " ", stripped).strip(" ,，。")
        return truncate(stripped, 40) or "Untitled watch"


PLANNER_SYSTEM_PROMPT = """You convert a user's plain-language web-monitoring request into a watch spec.
Return ONE JSON object with keys:
{"name": short title (<= 48 chars, same language as the request),
 "urls": [targets], "source_type": "web|rss|github_releases|hackernews|reddit|local|x",
 "interval_seconds": int (>= 60), "channels": subset of
 ["console","markdown","feishu","dingtalk","slack","telegram","discord","webhook","desktop","ntfy","bark",
 "serverchan"],
 "tags": [<= 5 short lowercase tags], "keywords": [<= 10 trigger keywords that indicate relevance],
 "min_urgency": "low|medium|high|critical"}
Targets may use shorthands: github://owner/repo (releases), hn://top, hn://new,
hn://search?q=<terms>&points=<min>, reddit://<subreddit>, x://@<username> (posts of an X / Twitter account), file:///path.
Keep every URL the user gave. Never invent private URLs. Reply with JSON only."""


class LLMPlanner:
    """LLM refinement on top of the heuristic draft (falls back silently)."""

    def __init__(self, llm: LLMClient | LLMConfig) -> None:
        self.client = llm if isinstance(llm, LLMClient) else LLMClient(llm)

    async def refine(self, prompt: str, draft: WatchSpec) -> tuple[WatchSpec, int]:
        user = (
            f"REQUEST:\n{prompt}\n\nHEURISTIC DRAFT (improve it, keep its URLs):\n"
            + draft.model_dump_json(include={"name", "urls", "source_type", "interval_seconds",
                                              "channels", "tags", "keywords", "min_urgency"})
        )
        resp = await self.client.complete_json(PLANNER_SYSTEM_PROMPT, user)
        data: dict[str, Any] = resp.data
        merged = draft.model_dump()
        if isinstance(data.get("name"), str) and data["name"].strip():
            merged["name"] = truncate(data["name"].strip(), 80)
        if isinstance(data.get("urls"), list):
            extra = [normalize_target(str(u)) for u in data["urls"] if str(u).strip()]
            merged["urls"] = list(dict.fromkeys([*draft.urls, *extra]))
        try:
            merged["source_type"] = SourceType(str(data.get("source_type")))
        except ValueError:
            pass
        try:
            iv = int(data.get("interval_seconds") or 0)
            # Explicit interval in the prompt beats the LLM's guess.
            if iv >= 60 and not extract_interval(prompt):
                merged["interval_seconds"] = iv
        except (TypeError, ValueError):
            pass
        if isinstance(data.get("channels"), list):
            chans = [str(c).lower() for c in data["channels"] if str(c).lower() in KNOWN_CHANNELS]
            if chans:
                merged["channels"] = list(dict.fromkeys(["console", *chans]))
        for key, limit in (("tags", 6), ("keywords", 12)):
            if isinstance(data.get(key), list):
                vals = [str(v).strip().lower() for v in data[key] if str(v).strip()]
                if vals:
                    merged[key] = list(dict.fromkeys(vals))[:limit]
        if data.get("min_urgency"):
            merged["min_urgency"] = Urgency.parse(data["min_urgency"], default=draft.min_urgency)
        return WatchSpec.model_validate(merged), resp.tokens_used


async def plan_watch(
    prompt: str,
    config: AppConfig | LLMConfig | None = None,
    *,
    urls: list[str] | None = None,
    interval: str | int | None = None,
    channels: list[str] | str | None = None,
    name: str | None = None,
    min_urgency: str | None = None,
    tags: list[str] | None = None,
    offline: bool = False,
    llm_client: LLMClient | None = None,
) -> WatchSpec:
    """Plan a watch from natural language. LLM-refined when available, heuristic otherwise."""
    app = config if isinstance(config, AppConfig) else None
    llm_config = app.llm if app else (config if isinstance(config, LLMConfig) else LLMConfig())
    planner = HeuristicPlanner(
        default_interval=app.default_interval_seconds if app else 3600,
        default_channels=app.default_channels if app else None,
    )
    draft = planner.plan(
        prompt, urls=urls, interval=interval, channels=channels, name=name,
        min_urgency=min_urgency, tags=tags,
    )
    client = llm_client or LLMClient(llm_config)
    if offline or (app and app.offline) or not client.available:
        return draft
    try:
        refined, _tokens = await LLMPlanner(client).refine(prompt, draft)
    except (LLMError, ValueError) as exc:
        log.warning("LLM planner failed, using heuristic plan: %s", exc)
        return draft
    # Explicit CLI flags always win.
    overrides: dict[str, Any] = {}
    if name:
        overrides["name"] = name
    if interval not in (None, ""):
        overrides["interval_seconds"] = draft.interval_seconds
    if channels:
        overrides["channels"] = draft.channels
    if min_urgency:
        overrides["min_urgency"] = draft.min_urgency
    return refined.model_copy(update=overrides) if overrides else refined
