"""Configuration loading: YAML file + environment variable overrides."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Mapping

import yaml

from .models import AppConfig

__all__ = [
    "CONFIG_ENV_VAR",
    "ENV_OVERRIDES",
    "SECRET_KEYS",
    "find_config_file",
    "load_config",
    "redact_config",
    "mask_secret",
    "default_home",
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
    "feishu_webhook_url",
    "feishu_secret",
    "dingtalk_webhook_url",
    "dingtalk_secret",
    "telegram_bot_token",
    "slack_webhook_url",
    "discord_webhook_url",
    "generic_webhook_url",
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
        scheme, _, rest = value.partition("://")
        host = rest.split("/", 1)[0]
        return f"{scheme}://{host}/••••••"
    if len(value) <= 8:
        return "••••••"
    return f"{value[:4]}••••••{value[-3:]}"


def redact_config(config: AppConfig | Mapping[str, Any]) -> dict[str, Any]:
    """Return a JSON-safe dict of the config with every secret masked."""
    data = config.model_dump(mode="json") if isinstance(config, AppConfig) else dict(config)

    def _walk(node: Any) -> Any:
        if isinstance(node, dict):
            return {
                key: (mask_secret(val) if key in SECRET_KEYS and isinstance(val, str) else _walk(val))
                for key, val in node.items()
            }
        if isinstance(node, list):
            return [_walk(item) for item in node]
        return node

    return _walk(data)
