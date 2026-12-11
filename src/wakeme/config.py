"""Configuration loading: YAML file + environment variable overrides."""

from __future__ import annotations

import os
import re
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping
from urllib.parse import urlsplit

import yaml
from pydantic import BaseModel, ConfigDict, Field, StrictBool, ValidationError, field_validator

from .models import AppConfig, ChannelConfig, LLMConfig
from .providers import API_PRESETS, CLI_BACKENDS, normalize_provider_name, split_cli_command

__all__ = [
    "CONFIG_ENV_VAR",
    "ENV_OVERRIDES",
    "SECRET_KEYS",
    "SavedSettings",
    "SettingsError",
    "SettingsPatch",
    "TOGGLEABLE_CHANNELS",
    "active_env_overrides",
    "apply_settings_patch",
    "find_config_file",
    "load_config",
    "redact_config",
    "mask_secret",
    "public_url",
    "default_home",
    "save_settings_to_yaml",
    "settings_path",
]

CONFIG_ENV_VAR = "WAKEME_CONFIG"

#: env var -> dotted path into AppConfig
ENV_OVERRIDES: dict[str, str] = {
    "OPENAI_API_KEY": "llm.api_key",
    "OPENAI_BASE_URL": "llm.base_url",
    "OPENAI_MODEL": "llm.model",
    "ANTHROPIC_API_KEY": "llm.anthropic_api_key",
    "ANTHROPIC_BASE_URL": "llm.anthropic_base_url",
    "ANTHROPIC_MODEL": "llm.anthropic_model",
    # One-key provider presets (aliases first so the canonical name wins when both are set)
    "DEEPSEEK_API_KEY": "llm.deepseek_api_key",
    "DASHSCOPE_API_KEY": "llm.dashscope_api_key",
    "KIMI_API_KEY": "llm.moonshot_api_key",
    "MOONSHOT_API_KEY": "llm.moonshot_api_key",
    "ZHIPUAI_API_KEY": "llm.zhipu_api_key",
    "ZHIPU_API_KEY": "llm.zhipu_api_key",
    "MINIMAX_API_KEY": "llm.minimax_api_key",
    "ARK_API_KEY": "llm.ark_api_key",
    "SILICONFLOW_API_KEY": "llm.siliconflow_api_key",
    "GROK_API_KEY": "llm.xai_api_key",
    "XAI_API_KEY": "llm.xai_api_key",
    "GOOGLE_API_KEY": "llm.gemini_api_key",
    "GEMINI_API_KEY": "llm.gemini_api_key",
    "OPENROUTER_API_KEY": "llm.openrouter_api_key",
    "GROQ_API_KEY": "llm.groq_api_key",
    # Brain selection
    "WAKEME_LLM_PROVIDER": "llm.provider",
    "WAKEME_LLM_MODEL": "llm.provider_model",
    "WAKEME_LLM_BASE_URL": "llm.provider_base_url",
    "WAKEME_CLI_COMMAND": "llm.cli_command",
    "WAKEME_CLI_TIMEOUT": "llm.cli_timeout_seconds",
    "WAKEME_CLI_AUTO": "llm.allow_cli_auto",
    "WAKEME_DB": "db_path",
    "WAKEME_BRIEFINGS_DIR": "channels.markdown_dir",
    "FEISHU_WEBHOOK_URL": "channels.feishu_webhook_url",
    "FEISHU_SECRET": "channels.feishu_secret",
    "DINGTALK_WEBHOOK_URL": "channels.dingtalk_webhook_url",
    "DINGTALK_SECRET": "channels.dingtalk_secret",
    "TELEGRAM_BOT_TOKEN": "channels.telegram_bot_token",
    "TELEGRAM_CHAT_ID": "channels.telegram_chat_id",
    "SLACK_WEBHOOK_URL": "channels.slack_webhook_url",
    "DISCORD_WEBHOOK_URL": "channels.discord_webhook_url",
    "WAKEME_WEBHOOK_URL": "channels.generic_webhook_url",
    "WAKEME_DESKTOP": "channels.desktop_enabled",
    "NTFY_TOPIC": "channels.ntfy_topic",
    "NTFY_SERVER": "channels.ntfy_server",
    "NTFY_TOKEN": "channels.ntfy_token",
    "BARK_URL": "channels.bark_url",
    "SERVERCHAN_SENDKEY": "channels.serverchan_sendkey",
    # Sources
    "X_BEARER_TOKEN": "x.bearer_token",
    "WAKEME_X_RSS_BASE": "x.rss_base_url",
}

SECRET_KEYS = {
    "api_key",
    "anthropic_api_key",
    "deepseek_api_key",
    "dashscope_api_key",
    "moonshot_api_key",
    "zhipu_api_key",
    "minimax_api_key",
    "ark_api_key",
    "siliconflow_api_key",
    "xai_api_key",
    "gemini_api_key",
    "openrouter_api_key",
    "groq_api_key",
    "feishu_webhook_url",
    "feishu_secret",
    "dingtalk_webhook_url",
    "dingtalk_secret",
    "telegram_bot_token",
    "slack_webhook_url",
    "discord_webhook_url",
    "generic_webhook_url",
    "ntfy_topic",
    "ntfy_token",
    "bark_url",
    "serverchan_sendkey",
    "bearer_token",
}


def default_home() -> Path:
    return Path(os.environ.get("WAKEME_HOME", "~/.wakeme")).expanduser()


def find_config_file(
    explicit: str | os.PathLike[str] | None = None,
    env: Mapping[str, str] | None = None,
) -> Path | None:
    """Resolve the config file: explicit > $WAKEME_CONFIG > ./wakeme.yaml > ~/.wakeme/config.yaml."""
    env = os.environ if env is None else env
    candidates: list[Path] = []
    if explicit:
        path = Path(explicit).expanduser()
        if not path.is_file():
            raise FileNotFoundError(f"Config file not found: {path}")
        return path
    env_path = env.get(CONFIG_ENV_VAR)
    if env_path:
        path = Path(env_path).expanduser()
        if not path.is_file():
            raise FileNotFoundError(f"{CONFIG_ENV_VAR} points to a missing file: {path}")
        return path
    candidates.append(Path.cwd() / "wakeme.yaml")
    candidates.append(Path.cwd() / "wakeme.yml")
    candidates.append(default_home() / "config.yaml")
    for path in candidates:
        if path.is_file():
            return path
    return None


def _set_dotted(data: dict[str, Any], dotted: str, value: Any) -> None:
    keys = dotted.split(".")
    node = data
    for key in keys[:-1]:
        child = node.get(key)
        if not isinstance(child, dict):
            child = {}
            node[key] = child
        node = child
    node[keys[-1]] = value


def _read_yaml(path: Path) -> dict[str, Any]:
    with path.open("r", encoding="utf-8") as fh:
        data = yaml.safe_load(fh) or {}
    if not isinstance(data, dict):
        raise ValueError(f"Config file {path} must contain a YAML mapping at the top level")
    # Friendly aliases: `notifiers:` / `notify:` for `channels:`, `database:` for `db_path:`
    for alias in ("notifiers", "notify"):
        if alias in data and "channels" not in data:
            data["channels"] = data.pop(alias)
    if "database" in data and "db_path" not in data:
        data["db_path"] = data.pop("database")
    return data


def load_config(
    path: str | os.PathLike[str] | None = None,
    *,
    env: Mapping[str, str] | None = None,
    overrides: Mapping[str, Any] | None = None,
    use_file: bool = True,
) -> AppConfig:
    """Load :class:`AppConfig` from YAML (if any) and apply env-var overrides.

    ``overrides`` takes dotted keys (``{"db_path": "/tmp/x.db"}``) and wins over everything.
    ``use_file=False`` skips config files entirely (defaults + env only — used by ``wakeme init``).
    """
    env = os.environ if env is None else env
    config_file = find_config_file(path, env) if use_file else None
    data: dict[str, Any] = _read_yaml(config_file) if config_file else {}

    for env_name, dotted in ENV_OVERRIDES.items():
        value = env.get(env_name)
        if value not in (None, ""):
            _set_dotted(data, dotted, value.strip())

    if str(env.get("WAKEME_OFFLINE", "")).lower() in {"1", "true", "yes", "on"}:
        data["offline"] = True

    for dotted, value in (overrides or {}).items():
        if value is not None:
            _set_dotted(data, dotted, value)

    if config_file:
        data["config_path"] = str(config_file)
    config = AppConfig.model_validate(data)
    config.db_path = str(Path(config.db_path).expanduser()) if config.db_path != ":memory:" else ":memory:"
    return config


def mask_secret(value: str | None) -> str | None:
    """Mask a secret, keeping just enough to recognise it: ``sk-pr••••••3xQ``."""
    if value is None or value == "":
        return value
    value = str(value)
    if value.startswith(("http://", "https://")):
        # Host only: userinfo (``user:pass@``) and a query right after the host may be secrets too.
        scheme, _, rest = value.partition("://")
        host = re.split(r"[/?#]", rest, maxsplit=1)[0].rsplit("@", 1)[-1]
        return f"{scheme}://{host}/••••••"
    if len(value) < 16:  # too short to show both ends without giving most of it away
        return "••••••"
    return f"{value[:4]}••••••{value[-3:]}"


def public_url(value: str | None) -> str | None:
    """A non-secret URL setting for display; masked only if it carries ``user:pass@`` or ``?key=…``."""
    if value and ("@" in value or "?" in value):
        return mask_secret(value)
    return value


def redact_config(config: AppConfig | Mapping[str, Any]) -> dict[str, Any]:
    """Return a JSON-safe dict of the config with every secret masked."""
    data = config.model_dump(mode="json") if isinstance(config, AppConfig) else dict(config)

    def _walk(node: Any) -> Any:
        if isinstance(node, dict):
            return {
                key: (mask_secret(val) if key in SECRET_KEYS and isinstance(val, str)
                      else public_url(val) if key in ("rss_base_url", "ntfy_server") else _walk(val))
                for key, val in node.items()
            }
        if isinstance(node, list):
            return [_walk(item) for item in node]
        return node

    return _walk(data)


# --------------------------------------------------------------------------- settings editor
class SettingsError(ValueError):
    """A settings change was rejected. The message never contains a submitted value."""


_CHANNEL_SECRETS = tuple(name for name in ChannelConfig.model_fields
                         if name not in ("markdown_dir", "desktop_enabled", "disabled_channels"))
_LLM_SECRETS = tuple(p.config_field for p in API_PRESETS.values() if p.config_field)
#: Settings field -> config path, for the fields whose name differs from the one in ``config.yaml``.
_X_FIELDS = {"x_bearer_token": "x.bearer_token", "x_rss_base_url": "x.rss_base_url"}
#: Fields that ``clear_secrets`` may reset (a few, like ``telegram_chat_id``, are not secret but are cleared
#: the same way).
CLEARABLE_FIELDS = frozenset((*_LLM_SECRETS, *_CHANNEL_SECRETS, *_X_FIELDS))
_CHANNEL_OF_FIELD = {
    name: "webhook" if name.startswith("generic_") else name.split("_", 1)[0] for name in _CHANNEL_SECRETS
}
#: Channels with an on/off switch in the Settings Center (the terminal has none).
TOGGLEABLE_CHANNELS = ("desktop", "ntfy", "bark", "serverchan", "feishu", "dingtalk", "telegram", "slack", "discord",
                       "webhook", "markdown")
_MAX_VALUE_CHARS = 4096


def _dotted(name: str) -> str:
    if name in _X_FIELDS:
        return _X_FIELDS[name]
    return f"{'llm' if name in LLMConfig.model_fields else 'channels'}.{name}"


class SettingsPatch(BaseModel):
    """The editable subset of :class:`AppConfig`, as sent by the Web Settings Center.

    Omitted, ``null`` and blank values mean "keep what is there" — except ``model``,
    ``provider_base_url``, ``ntfy_server`` and ``x_rss_base_url``, where an explicit blank means "back
    to the default". Secrets are only ever removed through ``clear_secrets``; switching a channel off
    with ``channel_toggles`` never removes them.
    """

    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    provider: str | None = None
    #: Key / model / base URL for ``provider`` (or for the active one when ``provider`` is omitted).
    api_key: str | None = None
    model: str | None = None
    provider_base_url: str | None = None
    cli_command: str | list[str] | None = None
    allow_cli_auto: bool | None = None
    # Per-provider keys, for callers that prefer naming the field
    anthropic_api_key: str | None = None
    deepseek_api_key: str | None = None
    dashscope_api_key: str | None = None
    moonshot_api_key: str | None = None
    zhipu_api_key: str | None = None
    minimax_api_key: str | None = None
    ark_api_key: str | None = None
    siliconflow_api_key: str | None = None
    xai_api_key: str | None = None
    gemini_api_key: str | None = None
    openrouter_api_key: str | None = None
    groq_api_key: str | None = None
    # Channels
    feishu_webhook_url: str | None = None
    feishu_secret: str | None = None
    dingtalk_webhook_url: str | None = None
    dingtalk_secret: str | None = None
    telegram_bot_token: str | None = None
    telegram_chat_id: str | None = None
    slack_webhook_url: str | None = None
    discord_webhook_url: str | None = None
    generic_webhook_url: str | None = None
    ntfy_topic: str | None = None
    ntfy_server: str | None = None
    ntfy_token: str | None = None
    bark_url: str | None = None
    serverchan_sendkey: str | None = None
    markdown_dir: str | None = None
    channel_toggles: dict[str, StrictBool] = Field(default_factory=dict)
    # Sources
    x_bearer_token: str | None = None
    x_rss_base_url: str | None = None
    clear_secrets: list[str] = Field(default_factory=list)

    @field_validator("*", mode="after")
    @classmethod
    def _clean_text(cls, value: Any) -> Any:
        if isinstance(value, str):
            value = value.strip()
            if len(value) > _MAX_VALUE_CHARS:
                raise ValueError("value is too long")
            if any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
                raise ValueError("value must be a single line without control characters")
        return value

    @field_validator("provider")
    @classmethod
    def _known_provider(cls, value: str | None) -> str | None:
        if not value:
            return None
        try:
            return normalize_provider_name(value)
        except ValueError:
            raise ValueError("unknown provider — choose one of: auto, none, "
                             + ", ".join((*API_PRESETS, *CLI_BACKENDS))) from None

    @field_validator("provider_base_url", "feishu_webhook_url", "dingtalk_webhook_url", "slack_webhook_url",
                     "discord_webhook_url", "generic_webhook_url", "ntfy_server", "bark_url", "x_rss_base_url")
    @classmethod
    def _http_url(cls, value: str | None) -> str | None:
        if value:
            try:
                parts = urlsplit(value)
                ok = parts.scheme in ("http", "https") and bool(parts.hostname) and not re.search(r"\s", value)
                parts.port  # noqa: B018 — raises ValueError for an invalid port
            except ValueError:
                ok = False
            if not ok:
                raise ValueError("must be a full http:// or https:// URL")
            if "•" in value:
                raise ValueError("is the masked value — paste the full URL")
        return value

    @field_validator("api_key", "anthropic_api_key", "deepseek_api_key", "dashscope_api_key", "moonshot_api_key",
                     "zhipu_api_key", "minimax_api_key", "ark_api_key", "siliconflow_api_key", "xai_api_key",
                     "gemini_api_key", "openrouter_api_key", "groq_api_key", "telegram_bot_token",
                     "ntfy_token", "x_bearer_token")
    @classmethod
    def _header_safe(cls, value: str | None) -> str | None:
        if value and not re.fullmatch(r"[!-~]+", value):
            raise ValueError("must not contain spaces or non-ASCII characters (was something extra pasted?)")
        return value

    @field_validator("ntfy_topic")
    @classmethod
    def _topic(cls, value: str | None) -> str | None:
        if value and not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", value):
            raise ValueError("must be just the topic name — letters, digits, - and _ only, e.g. wakeme-mysecret99")
        return value

    @field_validator("serverchan_sendkey")
    @classmethod
    def _sendkey(cls, value: str | None) -> str | None:
        if value and not re.fullmatch(r"[A-Za-z0-9_-]+", value):
            raise ValueError("must be just the SendKey, e.g. SCT… or sctp…")
        return value

    @field_validator("bark_url")
    @classmethod
    def _bark_key(cls, value: str | None) -> str | None:
        if value and not urlsplit(value).path.strip("/"):
            raise ValueError("must include your device key, e.g. https://api.day.app/<device_key>")
        return value

    @field_validator("channel_toggles")
    @classmethod
    def _toggles(cls, value: dict[str, bool]) -> dict[str, bool]:
        if not set(value) <= set(TOGGLEABLE_CHANNELS):
            raise ValueError("may only contain: " + ", ".join(TOGGLEABLE_CHANNELS))
        return value

    @field_validator("cli_command")
    @classmethod
    def _runnable(cls, value: str | list[str] | None) -> str | list[str] | None:
        if not value:
            return None
        if isinstance(value, list) and any("\x00" in part for part in value):
            raise ValueError("must not contain NUL characters")
        try:
            argv = split_cli_command(value)
        except ValueError:
            raise ValueError("has unbalanced quotes") from None
        if not argv or not argv[0].strip() or "{prompt}" in argv[0]:
            raise ValueError("must start with a program name, e.g. my-cli -p {prompt}")
        return value

    @field_validator("clear_secrets")
    @classmethod
    def _clearable(cls, value: list[str]) -> list[str]:
        if not set(value) <= CLEARABLE_FIELDS:
            raise ValueError("may only contain: " + ", ".join(sorted(CLEARABLE_FIELDS)))
        return value


@dataclass
class SavedSettings:
    config: AppConfig
    path: Path
    backup: Path | None = None


def settings_path(config: AppConfig) -> Path:
    """Where the settings editor writes: the loaded file, else ``~/.wakeme/config.yaml``."""
    return Path(config.config_path).expanduser() if config.config_path else default_home() / "config.yaml"


def active_env_overrides(env: Mapping[str, str] | None = None) -> list[str]:
    """Env vars that are set and will win over saved settings after a restart."""
    env = os.environ if env is None else env
    return [name for name, dotted in ENV_OVERRIDES.items()
            if dotted.startswith(("llm.", "channels.", "x.")) and env.get(name)]


def _explain(exc: ValidationError) -> str:
    """Validation errors as text, without pydantic's ``input_value=…`` (it may be a secret)."""
    parts = []
    for err in exc.errors(include_input=False, include_url=False, include_context=False)[:5]:
        where = ".".join(str(p) for p in err["loc"] if not str(p).startswith(("list[", "str")))
        parts.append(f"{where or 'settings'}: {err['msg'].removeprefix('Value error, ')}")
    return "; ".join(parts)


def _resolve_patch(patch: Mapping[str, Any] | SettingsPatch, current: AppConfig) -> tuple[SettingsPatch, dict[str, Any]]:
    """Validate ``patch`` and translate it to ``{dotted_path: value}`` (``None`` = remove)."""
    if not isinstance(patch, SettingsPatch):
        try:
            patch = SettingsPatch.model_validate(dict(patch))
        except ValidationError as exc:
            raise SettingsError(_explain(exc)) from None
    changes: dict[str, Any] = {}
    for name in patch.clear_secrets:
        changes[_dotted(name)] = None

    target = patch.provider or current.llm.resolved_provider()
    if patch.provider:
        changes["llm.provider"] = patch.provider
    preset = API_PRESETS.get(target)
    for name in ("api_key", "model", "provider_base_url"):
        if getattr(patch, name) and preset is None:
            raise SettingsError(f"{name}: only applies to an API provider — send 'provider' as well")
    if patch.api_key:
        if preset is None or preset.config_field is None:
            raise SettingsError(f"api_key: {target} does not need an API key")
        changes[f"llm.{preset.config_field}"] = patch.api_key
    if patch.model is not None and preset is not None:
        changes["llm.anthropic_model" if target == "anthropic" else "llm.model"] = patch.model or None
        changes["llm.provider_model"] = None  # would silently win over the model just chosen
    if patch.provider_base_url is not None and preset is not None:
        field_name = {"openai": "base_url", "anthropic": "anthropic_base_url"}.get(target, "provider_base_url")
        changes[f"llm.{field_name}"] = patch.provider_base_url or None
    if patch.cli_command:
        changes["llm.cli_command"] = patch.cli_command
    if patch.allow_cli_auto is not None:
        changes["llm.allow_cli_auto"] = patch.allow_cli_auto
    for name in (*_LLM_SECRETS, *_CHANNEL_SECRETS, "markdown_dir", *_X_FIELDS):
        if name != "api_key" and getattr(patch, name):
            changes[_dotted(name)] = getattr(patch, name)
    for name in ("ntfy_server", "x_rss_base_url"):
        if getattr(patch, name) == "":
            changes[_dotted(name)] = None
    return patch, changes


def _apply_changes(data: dict[str, Any], changes: Mapping[str, Any]) -> None:
    """Apply resolved ``changes`` to a config mapping in place."""
    llm = data.get("llm") if isinstance(data.get("llm"), dict) else {}
    new_provider = changes.get("llm.provider")
    if new_provider in API_PRESETS:
        try:
            old_provider = normalize_provider_name(llm.get("provider"))
        except ValueError:
            old_provider = ""
        if old_provider != new_provider:
            # These fields are shared between presets: a DeepSeek model / proxy URL must not leak into Qwen.
            stale = ["provider_model", "provider_base_url"] + ([] if new_provider == "anthropic" else ["model"])
            for name in stale:
                if f"llm.{name}" not in changes:
                    llm.pop(name, None)
    for dotted, value in changes.items():
        if value is not None:
            _set_dotted(data, dotted, value)
        else:
            section, _, name = dotted.partition(".")
            if isinstance(data.get(section), dict):
                data[section].pop(name, None)


def _disabled_in(section: Mapping[str, Any]) -> list[str]:
    """``disabled_channels`` of a raw config mapping, normalized (hand-written YAML may hold a string)."""
    try:
        return ChannelConfig(disabled_channels=section.get("disabled_channels")).disabled_channels
    except ValidationError as exc:
        raise SettingsError(_explain(exc)) from None


def _apply_toggles(data: dict[str, Any], toggles: Mapping[str, bool]) -> None:
    """Flip channel switches in a config mapping in place, leaving every saved URL / key alone."""
    if not toggles:
        return
    if not isinstance(data.get("channels"), dict):
        data["channels"] = {}
    section = data["channels"]
    disabled = _disabled_in(section)
    for channel, on in toggles.items():
        if channel == "desktop":
            section["desktop_enabled"] = on
        if on or channel == "desktop":
            disabled = [c for c in disabled if c != channel]
        elif channel not in disabled:
            disabled.append(channel)
    section["disabled_channels"] = disabled


def _sync_default_channels(
    data: dict[str, Any], changes: Mapping[str, Any], toggles: Mapping[str, bool], channels: ChannelConfig,
) -> None:
    """New watches should use a channel the moment it is set up (and stop when it is removed).

    Switching a channel off leaves the defaults alone, so switching it back on restores everything.
    """
    touched = {_CHANNEL_OF_FIELD[n] for n in (d.partition(".")[2] for d in changes) if n in _CHANNEL_OF_FIELD}
    touched |= {name for name, on in toggles.items() if on}
    if not touched:
        return
    defaults = [str(c) for c in (data.get("default_channels") or ["console", "markdown"])]
    for channel in sorted(touched):
        if channels.is_configured(channel):
            if channel not in defaults:
                defaults.append(channel)
            continue
        if channel in defaults:
            defaults.remove(channel)
        section = data.get("channels")
        if isinstance(section, dict) and channel in (disabled := _disabled_in(section)):
            # Removed for good: if it is ever set up again it should start switched on.
            section["disabled_channels"] = [c for c in disabled if c != channel]
    data["default_channels"] = defaults


def _validated(data: Mapping[str, Any]) -> AppConfig:
    try:
        return AppConfig.model_validate(data)
    except ValidationError as exc:
        raise SettingsError(_explain(exc)) from None


def _patched(current: AppConfig, patch: SettingsPatch, changes: Mapping[str, Any]) -> AppConfig:
    data = current.model_dump()
    _apply_changes(data, changes)
    _apply_toggles(data, patch.channel_toggles)
    config = _validated(data)
    _sync_default_channels(data, changes, patch.channel_toggles, config.channels)
    config = _validated(data)
    chosen = patch.provider
    if chosen and chosen not in ("auto", "none") and config.llm.resolved_provider() == "none":
        if chosen == "custom-cli":
            raise SettingsError("cli_command: enter the command to run, e.g. my-cli -p {prompt}")
        raise SettingsError(f"api_key: {API_PRESETS[chosen].label} needs an API key")
    return config


def apply_settings_patch(current: AppConfig, patch: Mapping[str, Any] | SettingsPatch) -> AppConfig:
    """``current`` with ``patch`` applied, in memory only. Raises :class:`SettingsError`."""
    return _patched(current, *_resolve_patch(patch, current))


_SAVED_HEADER = """\
# 🔔 WakeMe config — last saved by the Web Settings Center (`wakeme ui` → ⚙ Settings).
# Every option: examples/config.example.yaml · the previous version is next to this file as *.bak
# Precedence: CLI flags > environment variables > this file > defaults.
# May contain secrets → saved with file mode 600. Never commit it.

"""


def _write_private(path: Path, text: str) -> None:
    """Atomic replace; the file is 0600 from its first byte (``mkstemp`` guarantees it)."""
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        if os.name == "posix":
            os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def save_settings_to_yaml(
    config_path: str | os.PathLike[str],
    patch: Mapping[str, Any] | SettingsPatch,
    current_config: AppConfig,
) -> SavedSettings:
    """Apply ``patch`` to the YAML file *and* to ``current_config``; return the new runtime config.

    The two are patched separately on purpose: ``current_config`` also holds values that came from
    environment variables or CLI flags, and those (secrets included) must not be copied to disk.

    Nothing is written unless both results validate. The write is atomic with mode ``0600``; an
    existing file is kept as ``<name>.bak`` (also ``0600``). Comments in a hand-written file do not
    survive a save — they remain in the backup.
    """
    path = Path(config_path).expanduser().resolve()  # through symlinks: replace the target, not the link
    parsed, changes = _resolve_patch(patch, current_config)
    config = _patched(current_config, parsed, changes)

    data: dict[str, Any] = {}
    exists = path.is_file()
    if exists:
        try:
            data = _read_yaml(path)
        except (yaml.YAMLError, ValueError):  # the parser quotes file content, so don't relay it
            raise SettingsError(f"{path} is not a valid YAML config — fix or remove it first") from None
    _apply_changes(data, changes)
    _apply_toggles(data, parsed.channel_toggles)
    _sync_default_channels(data, changes, parsed.channel_toggles, config.channels)
    _validated(data)

    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    backup: Path | None = None
    if exists:
        backup = path.with_name(path.name + ".bak")
        _write_private(backup, path.read_text(encoding="utf-8"))
    _write_private(path, _SAVED_HEADER + yaml.safe_dump(data, allow_unicode=True, sort_keys=False))
    config.config_path = str(path)
    return SavedSettings(config=config, path=path, backup=backup)
