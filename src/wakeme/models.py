"""Pydantic v2 domain models for WakeMe."""

from __future__ import annotations

import os
from datetime import datetime, timedelta
from enum import Enum
from pathlib import Path
from typing import Any, Literal

from pydantic import AliasChoices, BaseModel, ConfigDict, Field, field_validator

from .utils import new_id, utcnow

__all__ = [
    "SourceType",
    "Urgency",
    "WatchSpec",
    "Snapshot",
    "DiffResult",
    "IntelReport",
    "AlertRecord",
    "Preset",
    "ChatMessage",
    "RunStatus",
    "RunLog",
    "LLMConfig",
    "CHANNEL_ALIASES",
    "ChannelConfig",
    "XConfig",
    "AppConfig",
    "CheckOutcome",
]


class SourceType(str, Enum):
    """What kind of target a watch prowls."""

    WEB = "web"
    RSS = "rss"
    GITHUB_RELEASES = "github_releases"
    HACKERNEWS = "hackernews"
    REDDIT = "reddit"
    X = "x"
    LOCAL = "local"

    def __str__(self) -> str:  # stable across Python 3.10 - 3.14
        return self.value


_URGENCY_ORDER = ["none", "low", "medium", "high", "critical"]


class Urgency(str, Enum):
    """How loudly an intel report should wake you up."""

    NONE = "none"
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRITICAL = "critical"

    def __str__(self) -> str:
        return self.value

    @property
    def rank(self) -> int:
        return _URGENCY_ORDER.index(self.value)

    def __ge__(self, other: object) -> bool:  # type: ignore[override]
        if isinstance(other, Urgency):
            return self.rank >= other.rank
        return NotImplemented

    def __gt__(self, other: object) -> bool:  # type: ignore[override]
        if isinstance(other, Urgency):
            return self.rank > other.rank
        return NotImplemented

    def __le__(self, other: object) -> bool:  # type: ignore[override]
        if isinstance(other, Urgency):
            return self.rank <= other.rank
        return NotImplemented

    def __lt__(self, other: object) -> bool:  # type: ignore[override]
        if isinstance(other, Urgency):
            return self.rank < other.rank
        return NotImplemented

    @classmethod
    def parse(cls, value: Any, default: "Urgency | None" = None) -> "Urgency":
        """Tolerant parser (accepts 'HIGH', 'urgent', 'p1', '高', ...)."""
        if isinstance(value, Urgency):
            return value
        text = str(value or "").strip().lower()
        aliases = {
            "": "none", "no": "none", "ignore": "none", "无": "none",
            "info": "low", "minor": "low", "低": "low",
            "moderate": "medium", "med": "medium", "normal": "medium", "中": "medium",
            "important": "high", "urgent": "high", "major": "high", "高": "high",
            "p0": "critical", "p1": "high", "p2": "medium", "p3": "low",
            "severe": "critical", "emergency": "critical", "紧急": "critical", "严重": "critical",
        }
        text = aliases.get(text, text)
        try:
            return cls(text)
        except ValueError:
            if default is not None:
                return default
            raise


class _Model(BaseModel):
    model_config = ConfigDict(
        populate_by_name=True,
        use_enum_values=False,
        validate_assignment=True,
        extra="ignore",
    )


class WatchSpec(_Model):
    """A single surveillance mission: *what* to watch, *why*, and *how often*."""

    id: str = Field(default_factory=new_id)
    name: str = Field(min_length=1, max_length=200)
    prompt: str = Field(
        default="",
        validation_alias=AliasChoices("prompt", "intent"),
        description="The plain-language surveillance intent.",
    )
    urls: list[str] = Field(default_factory=list)
    source_type: SourceType = SourceType.WEB
    interval_seconds: int = Field(default=3600, ge=10)
    channels: list[str] = Field(default_factory=lambda: ["console", "markdown"])
    enabled: bool = True
    tags: list[str] = Field(default_factory=list)
    keywords: list[str] = Field(default_factory=list, description="Intent trigger keywords.")
    min_urgency: Urgency = Urgency.LOW
    headers: dict[str, str] = Field(default_factory=dict)
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)
    last_checked_at: datetime | None = None

    @property
    def intent(self) -> str:
        return self.prompt or self.name

    @field_validator("urls", "channels", "tags", "keywords", mode="before")
    @classmethod
    def _split_csv(cls, value: Any) -> Any:
        if value is None:
            return []
        if isinstance(value, str):
            return [part.strip() for part in value.split(",") if part.strip()]
        return value

    @field_validator("channels", "tags", mode="after")
    @classmethod
    def _dedupe_lower(cls, value: list[str]) -> list[str]:
        seen: list[str] = []
        for item in value:
            item = item.strip().lower()
            if item and item not in seen:
                seen.append(item)
        return seen

    @field_validator("urls", mode="after")
    @classmethod
    def _dedupe_urls(cls, value: list[str]) -> list[str]:
        out: list[str] = []
        for item in value:
            item = item.strip()
            if item and item not in out:
                out.append(item)
        return out

    @field_validator("min_urgency", mode="before")
    @classmethod
    def _parse_urgency(cls, value: Any) -> Any:
        return Urgency.parse(value, default=Urgency.LOW)

    def is_due(self, now: datetime | None = None) -> bool:
        if not self.enabled:
            return False
        if self.last_checked_at is None:
            return True
        now = now or utcnow()
        return now - self.last_checked_at >= timedelta(seconds=self.interval_seconds)

    def next_check_at(self) -> datetime | None:
        if self.last_checked_at is None:
            return None
        return self.last_checked_at + timedelta(seconds=self.interval_seconds)


class Snapshot(_Model):
    """A normalized capture of one URL at one point in time."""

    id: str = Field(default_factory=lambda: new_id(12))
    watch_id: str
    url: str
    content_hash: str
    raw_excerpt: str = ""
    normalized_text: str = ""
    metadata: dict[str, Any] = Field(default_factory=dict)
    fetched_at: datetime = Field(default_factory=utcnow)


class DiffResult(_Model):
    """Output of the L1 Structural Diff Gate."""

    changed: bool
    change_ratio: float = 0.0
    added_lines: list[str] = Field(default_factory=list)
    removed_lines: list[str] = Field(default_factory=list)
    unified_diff: str = ""
    detected_signals: dict[str, Any] = Field(default_factory=dict)
    old_hash: str | None = None
    new_hash: str | None = None
    is_baseline: bool = False

    @property
    def summary(self) -> str:
        if self.is_baseline:
            return "baseline captured"
        if not self.changed:
            return "no meaningful change"
        return (
            f"{self.change_ratio:.1%} changed · +{len(self.added_lines)}"
            f"/-{len(self.removed_lines)} lines"
        )


class IntelReport(_Model):
    """Structured verdict of the L2 Intelligence Judge."""

    should_alert: bool
    urgency: Urgency = Urgency.NONE
    title: str
    summary: str = ""
    why_it_matters: str = ""
    recommended_action: str = ""
    evidence: list[str] = Field(default_factory=list)
    source_url: str = ""
    mode: Literal["llm", "heuristic"] = "heuristic"
    tokens_used: int = 0

    @field_validator("urgency", mode="before")
    @classmethod
    def _parse_urgency(cls, value: Any) -> Any:
        return Urgency.parse(value, default=Urgency.NONE)

    @field_validator("evidence", mode="before")
    @classmethod
    def _coerce_evidence(cls, value: Any) -> Any:
        if value is None:
            return []
        if isinstance(value, str):
            return [value]
        return [str(v) for v in value if str(v).strip()]


class AlertRecord(_Model):
    """A persisted alert (an IntelReport that crossed the urgency bar)."""

    id: str = Field(default_factory=lambda: new_id(10))
    watch_id: str
    watch_name: str = ""
    source_url: str = ""
    urgency: Urgency = Urgency.LOW
    title: str
    summary: str = ""
    why_it_matters: str = ""
    recommended_action: str = ""
    evidence: list[str] = Field(default_factory=list)
    mode: Literal["llm", "heuristic"] = "heuristic"
    tokens_used: int = 0
    channels: dict[str, str] = Field(default_factory=dict, description="channel -> delivery status")
    created_at: datetime = Field(default_factory=utcnow)
    #: The change that triggered the alert, kept so it can be discussed after the page has moved on.
    #: Stored in SQLite but left out of JSON listings (it can be several kB per alert).
    diff_snippet: str = Field(default="", exclude=True, repr=False)

    @field_validator("urgency", mode="before")
    @classmethod
    def _parse_urgency(cls, value: Any) -> Any:
        return Urgency.parse(value, default=Urgency.LOW)

    @classmethod
    def from_report(cls, watch: WatchSpec, report: IntelReport, *, diff_snippet: str = "") -> "AlertRecord":
        return cls(
            watch_id=watch.id,
            watch_name=watch.name,
            source_url=report.source_url,
            urgency=report.urgency,
            title=report.title,
            summary=report.summary,
            why_it_matters=report.why_it_matters,
            recommended_action=report.recommended_action,
            evidence=list(report.evidence),
            mode=report.mode,
            tokens_used=report.tokens_used,
            diff_snippet=diff_snippet,
        )

    def to_report(self) -> IntelReport:
        return IntelReport(
            should_alert=True,
            urgency=self.urgency,
            title=self.title,
            summary=self.summary,
            why_it_matters=self.why_it_matters,
            recommended_action=self.recommended_action,
            evidence=list(self.evidence),
            source_url=self.source_url,
            mode=self.mode,
            tokens_used=self.tokens_used,
        )


class Preset(_Model):
    """A reusable Quick-Start card: everything needed to fill in the composer."""

    id: str = Field(default_factory=lambda: f"p-{new_id()}")
    title: str = Field(min_length=1, max_length=120)
    prompt: str = Field(min_length=1, max_length=4000)
    url: str = Field(default="", max_length=2000)
    interval_seconds: int = Field(default=3600, ge=10)
    tags: list[str] = Field(default_factory=list)
    is_builtin: bool = False
    sort_order: int = 0
    created_at: datetime = Field(default_factory=utcnow)


class ChatMessage(_Model):
    """One turn of a follow-up conversation. ``provider`` is ``None`` for offline answers."""

    id: str = Field(default_factory=lambda: new_id(10))
    scope_key: str
    role: Literal["user", "assistant"]
    content: str
    provider: str | None = None
    model: str | None = None
    created_at: datetime = Field(default_factory=utcnow)


RunStatus = Literal["baseline", "no_change", "suppressed", "alerted", "error", "skipped"]


class RunLog(_Model):
    """One check of one URL — the audit trail of the funnel."""

    id: str = Field(default_factory=lambda: new_id(12))
    watch_id: str
    url: str = ""
    status: RunStatus = "no_change"
    l1_changed: bool = False
    l2_invoked: bool = False
    change_ratio: float = 0.0
    tokens_used: int = 0
    tokens_saved: int = 0
    duration_ms: int = 0
    error: str | None = None
    alert_id: str | None = None
    started_at: datetime = Field(default_factory=utcnow)
    finished_at: datetime | None = None


class CheckOutcome(_Model):
    """In-memory result of checking one URL (returned by the engine)."""

    watch_id: str
    watch_name: str
    url: str
    status: RunStatus
    diff: DiffResult | None = None
    report: IntelReport | None = None
    alert_id: str | None = None
    deliveries: dict[str, str] = Field(default_factory=dict)
    tokens_used: int = 0
    tokens_saved: int = 0
    duration_ms: int = 0
    error: str | None = None


ProviderName = Literal[
    "auto", "none",
    "openai", "anthropic", "deepseek", "qwen", "kimi", "glm", "minimax", "doubao", "siliconflow", "ollama",
    "grok", "gemini", "openrouter", "groq",
    "claude-cli", "codex-cli", "gemini-cli", "qwen-cli", "kimi-cli", "iflow-cli", "codebuddy-cli",
    "opencode-cli", "grok-cli", "custom-cli",
]

_LOCAL_HOSTS = ("localhost", "127.0.0.1", "0.0.0.0", "[::1]", "::1")


class LLMConfig(_Model):
    """LLM "brain" settings: HTTP API presets, local AI CLIs, or nothing (offline heuristic).

    ``provider='auto'`` picks the first configured API key (OpenAI → Anthropic → DeepSeek → Qwen →
    Kimi → GLM → MiniMax → Doubao → SiliconFlow → Grok → Gemini → OpenRouter → Groq), then a custom
    *local* OpenAI-compatible ``base_url``. Local CLIs are only auto-selected with ``allow_cli_auto`` (or
    ``$WAKEME_CLI_AUTO=1``) — naming one explicitly (``provider: claude-cli``) always works.

    Secrets never cross providers: ``api_key``/``base_url`` belong to OpenAI (or a custom
    OpenAI-compatible endpoint); each preset has its own ``*_api_key`` field, and
    ``provider_base_url`` overrides the URL of an explicitly selected preset (proxy / region).

    Model precedence: ``provider_model`` (``$WAKEME_LLM_MODEL``, any provider) → the
    provider's own field (``model`` for OpenAI and explicitly selected presets,
    ``anthropic_model`` for Anthropic) → the preset default.
    """

    provider: ProviderName = "auto"
    # OpenAI / custom OpenAI-compatible endpoint
    api_key: str | None = Field(default=None, repr=False)
    base_url: str | None = None
    #: OpenAI model; also used by an explicitly selected preset (default: the preset's model).
    model: str | None = None
    # Anthropic Messages API
    anthropic_api_key: str | None = Field(default=None, repr=False)
    anthropic_base_url: str = "https://api.anthropic.com"
    anthropic_model: str | None = None
    anthropic_version: str = "2026-10-21"
    anthropic_effort: Literal["low", "medium", "high", "xhigh", "max"] | None = None
    # One-key presets (OpenAI-compatible)
    deepseek_api_key: str | None = Field(default=None, repr=False)
    dashscope_api_key: str | None = Field(default=None, repr=False)
    moonshot_api_key: str | None = Field(default=None, repr=False)
    zhipu_api_key: str | None = Field(default=None, repr=False)
    minimax_api_key: str | None = Field(default=None, repr=False)
    ark_api_key: str | None = Field(default=None, repr=False)
    siliconflow_api_key: str | None = Field(default=None, repr=False)
    xai_api_key: str | None = Field(default=None, repr=False)
    gemini_api_key: str | None = Field(default=None, repr=False)
    openrouter_api_key: str | None = Field(default=None, repr=False)
    groq_api_key: str | None = Field(default=None, repr=False)
    #: Base-URL override for an explicitly selected preset (deepseek/qwen/kimi/…/ollama).
    provider_base_url: str | None = None
    #: Model override for whichever provider is active (``$WAKEME_LLM_MODEL``).
    provider_model: str | None = None
    # Local AI CLI backends
    cli_command: str | list[str] | None = None
    cli_timeout_seconds: float = Field(default=90.0, gt=0)
    allow_cli_auto: bool = False
    # Shared tuning
    temperature: float = 0.1
    max_tokens: int = 16000
    timeout_seconds: float = 60.0
    max_retries: int = Field(default=2, ge=0, le=6)
    max_diff_chars: int = Field(default=12000, ge=1000)

    @field_validator("provider", mode="before")
    @classmethod
    def _normalize_provider(cls, value: Any) -> str:
        from .providers import normalize_provider_name

        return normalize_provider_name(value)

    @field_validator("cli_command", mode="before")
    @classmethod
    def _normalize_cli_command(cls, value: Any) -> Any:
        if isinstance(value, str) and not value.strip():
            return None
        if isinstance(value, (list, tuple)):
            return [str(v) for v in value] or None
        return value

    # ---------------------------------------------------------------- helpers
    @staticmethod
    def _is_local(url: str | None) -> bool:
        base = (url or "").lower()
        return any(h in base for h in _LOCAL_HOSTS)

    @property
    def _openai_is_local(self) -> bool:
        return self._is_local(self.base_url)

    def api_key_for(self, provider: str) -> str | None:
        """The key configured for ``provider`` (``None`` for keyless/CLI providers)."""
        from .providers import API_PRESETS

        preset = API_PRESETS.get(provider)
        if preset is None or preset.config_field is None:
            return None
        return getattr(self, preset.config_field) or None

    def _cli_ready(self, provider: str) -> bool:
        return provider != "custom-cli" or bool(self.cli_command)

    def resolved_provider(self) -> str:
        """The concrete brain in use: a preset name, a ``*-cli`` backend, or ``"none"``."""
        from .providers import API_AUTO_ORDER, API_PRESETS, CLI_AUTO_ORDER, CLI_BACKENDS

        name = self.provider
        if name == "none":
            return "none"
        if name == "openai":
            return "openai" if (self.api_key or self._openai_is_local) else "none"
        if name == "ollama":
            return "ollama"
        if name in API_PRESETS:
            return name if self.api_key_for(name) else "none"
        if name in CLI_BACKENDS:  # explicit opt-in: a missing binary surfaces as an LLMError at call time
            return name if self._cli_ready(name) else "none"
        # ---- auto: API keys first, never surprise-spawn a subprocess
        for candidate in API_AUTO_ORDER:
            if self.api_key_for(candidate):
                return candidate
        if self.base_url and self._openai_is_local:
            return "openai"  # custom local OpenAI-compatible server (vLLM, LM Studio, Ollama, …)
        if self.allow_cli_auto:
            import shutil

            from .providers import cli_search_path, split_cli_command

            path = cli_search_path()
            for candidate in CLI_AUTO_ORDER:
                if candidate == "custom-cli":
                    argv = split_cli_command(self.cli_command)
                    if argv and shutil.which(argv[0], path=path):
                        return candidate
                elif shutil.which(CLI_BACKENDS[candidate].binary or "", path=path):
                    return candidate
        return "none"

    @property
    def enabled(self) -> bool:
        return self.resolved_provider() != "none"

    @property
    def is_cli(self) -> bool:
        from .providers import is_cli_provider

        return is_cli_provider(self.resolved_provider())

    def resolved_base_url(self, provider: str | None = None) -> str | None:
        from .providers import API_PRESETS

        provider = provider or self.resolved_provider()
        if provider == "openai":
            return self.base_url or API_PRESETS["openai"].base_url
        if provider == "anthropic":
            return self.anthropic_base_url or API_PRESETS["anthropic"].base_url
        preset = API_PRESETS.get(provider)
        if preset is None:
            return None
        if self.provider_base_url and self.provider == provider:
            return self.provider_base_url
        return preset.base_url

    def resolved_api_key(self, provider: str | None = None) -> str | None:
        return self.api_key_for(provider or self.resolved_provider())

    def model_for(self, provider: str) -> str | None:
        from .providers import API_PRESETS, CLI_BACKENDS

        if provider in API_PRESETS:
            if provider == "anthropic":
                own = self.anthropic_model
            elif provider == "openai" or self.provider == provider:
                own = self.model
            else:  # auto-resolved preset: never inherit an OpenAI model name
                own = None
            return self.provider_model or own or API_PRESETS[provider].default_model
        if provider in CLI_BACKENDS:
            return provider
        return None

    @property
    def active_model(self) -> str | None:
        return self.model_for(self.resolved_provider())


CHANNEL_ALIASES = {
    "lark": "feishu", "md": "markdown", "terminal": "console", "tg": "telegram", "ding": "dingtalk",
    "notification": "desktop", "wechat": "serverchan", "weixin": "serverchan", "微信": "serverchan",
}


class ChannelConfig(_Model):
    """Notification channel credentials (all optional) and per-channel on/off switches."""

    feishu_webhook_url: str | None = Field(default=None, repr=False)
    feishu_secret: str | None = Field(default=None, repr=False)
    dingtalk_webhook_url: str | None = Field(default=None, repr=False)
    dingtalk_secret: str | None = Field(default=None, repr=False)
    telegram_bot_token: str | None = Field(default=None, repr=False)
    telegram_chat_id: str | None = None
    slack_webhook_url: str | None = Field(default=None, repr=False)
    discord_webhook_url: str | None = Field(default=None, repr=False)
    generic_webhook_url: str | None = Field(default=None, repr=False)
    #: ntfy.sh topics are public to anyone who knows the name, so the topic is treated as a secret.
    ntfy_topic: str | None = Field(default=None, repr=False)
    ntfy_server: str = "https://ntfy.sh"
    ntfy_token: str | None = Field(default=None, repr=False)
    bark_url: str | None = Field(default=None, repr=False)
    serverchan_sendkey: str | None = Field(default=None, repr=False)
    markdown_dir: str = "briefings"
    #: Native OS notifications need no credentials, only this switch.
    desktop_enabled: bool = False
    #: Channels switched off. Their URLs / keys stay saved; nothing is delivered to them.
    disabled_channels: list[str] = Field(default_factory=list)

    @field_validator("disabled_channels", mode="before")
    @classmethod
    def _normalize_disabled(cls, value: Any) -> Any:
        if value is None:
            return []
        if isinstance(value, str):
            value = value.replace(",", " ").split()
        if not isinstance(value, (list, tuple, set)):
            return value
        names = (str(v).strip().lower() for v in value)
        return list(dict.fromkeys(CHANNEL_ALIASES.get(n, n) for n in names if n))

    def is_configured(self, channel: str) -> bool:
        """Has everything it needs to deliver, whether or not it is switched on."""
        return {
            "console": True,
            "markdown": True,
            "feishu": bool(self.feishu_webhook_url),
            "dingtalk": bool(self.dingtalk_webhook_url),
            "telegram": bool(self.telegram_bot_token and self.telegram_chat_id),
            "slack": bool(self.slack_webhook_url),
            "discord": bool(self.discord_webhook_url),
            "webhook": bool(self.generic_webhook_url),
            "desktop": True,
            "ntfy": bool(self.ntfy_topic),
            "bark": bool(self.bark_url),
            "serverchan": bool(self.serverchan_sendkey),
        }.get(channel, False)

    def is_switched_off(self, channel: str) -> bool:
        return channel in self.disabled_channels or (channel == "desktop" and not self.desktop_enabled)

    def is_enabled(self, channel: str) -> bool:
        """Will actually deliver: configured *and* switched on."""
        return self.is_configured(channel) and not self.is_switched_off(channel)

    def configured_channels(self) -> list[str]:
        """Every channel that will deliver (configured and not switched off)."""
        return [name for name in (
            "console", "markdown", "feishu", "dingtalk", "telegram", "slack", "discord", "webhook",
            "desktop", "ntfy", "bark", "serverchan",
        ) if self.is_enabled(name)]


class XConfig(_Model):
    """How to read X (Twitter) accounts: the official API, or an RSS bridge you run or trust."""

    bearer_token: str | None = Field(default=None, repr=False)
    #: RSSHub (``https://rsshub.example.com``) or Nitter (``https://nitter.example.com/{username}/rss``).
    rss_base_url: str | None = Field(default=None, repr=False)

    def backend(self) -> Literal["api", "rss"] | None:
        return "api" if self.bearer_token else "rss" if self.rss_base_url else None


def default_db_path() -> str:
    """``$WAKEME_HOME/wakeme.db`` (default ``~/.wakeme/wakeme.db``) — the DB lives next to the config."""
    return str(Path(os.environ.get("WAKEME_HOME") or "~/.wakeme") / "wakeme.db")


class AppConfig(_Model):
    """Top-level runtime configuration."""

    db_path: str = Field(default_factory=default_db_path)
    llm: LLMConfig = Field(default_factory=LLMConfig)
    channels: ChannelConfig = Field(default_factory=ChannelConfig)
    x: XConfig = Field(default_factory=XConfig)
    user_agent: str = (
        "WakeMe/0.1 (+https://github.com/SongqiZhou/wakeme; local-first web intelligence agent)"
    )
    request_timeout: float = Field(default=15.0, gt=0, le=120)
    max_response_bytes: int = Field(default=2 * 1024 * 1024, gt=1024)
    max_concurrency: int = Field(default=5, ge=1, le=64)
    default_interval_seconds: int = Field(default=3600, ge=10)
    default_channels: list[str] = Field(default_factory=lambda: ["console", "markdown"])
    snapshot_retention: int = Field(default=30, ge=2)
    offline: bool = False
    config_path: str | None = None
