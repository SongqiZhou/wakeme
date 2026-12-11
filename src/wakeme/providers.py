"""Provider registry: one-click HTTP API presets + zero-API-key local AI CLI backends.

Two kinds of "brains" can power the L2 judge / planner:

* :class:`APIPreset` — an HTTP endpoint (OpenAI-compatible ``/chat/completions`` or the
  Anthropic Messages API). Setting a *single* env var (e.g. ``DEEPSEEK_API_KEY``) is enough:
  base URL and default model come from the preset.
* :class:`CLIBackend` — a locally installed, already logged-in AI coding CLI (Claude Code,
  Codex, Gemini CLI, Qwen Code, …). WakeMe runs it as a subprocess via
  ``asyncio.create_subprocess_exec`` (argv list, never a shell), so a subscription you
  already pay for doubles as WakeMe's brain — no separate API key needed.

This module deliberately imports nothing from :mod:`wakeme.models` at runtime so that
``models`` can use the registry for provider resolution without an import cycle.
"""

from __future__ import annotations

import os
import shlex
import shutil
import sysconfig
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Literal, Mapping

if TYPE_CHECKING:  # pragma: no cover
    from .models import AppConfig, LLMConfig

__all__ = [
    "API_PRESETS",
    "APIPreset",
    "APIStatus",
    "ActiveBrain",
    "CLI_AUTO_ORDER",
    "CLI_BACKENDS",
    "CLIBackend",
    "CLIStatus",
    "PROMPT_PLACEHOLDER",
    "PROVIDER_ALIASES",
    "PROVIDER_NAMES",
    "ProviderReport",
    "USER_BIN_DIRS",
    "brain_display_name",
    "build_cli_argv",
    "cli_search_path",
    "detect_available_providers",
    "is_cli_provider",
    "normalize_provider_name",
    "split_cli_command",
]

PROMPT_PLACEHOLDER = "{prompt}"


# ------------------------------------------------------------------ dataclasses
@dataclass(frozen=True)
class APIPreset:
    """An HTTP LLM endpoint reachable with one API key."""

    name: str
    label: str
    region: Literal["Global", "China", "Local"]
    protocol: Literal["openai", "anthropic"]
    base_url: str
    default_model: str
    env_vars: tuple[str, ...] = ()
    #: ``LLMConfig`` attribute holding the key (``None`` = no key needed, e.g. Ollama).
    config_field: str | None = None
    docs_url: str = ""
    #: Short name for the UI when it is not simply the first word of ``label``.
    display: str = ""

    @property
    def requires_key(self) -> bool:
        return self.config_field is not None

    @property
    def primary_env(self) -> str | None:
        return self.env_vars[0] if self.env_vars else None


@dataclass(frozen=True)
class CLIBackend:
    """A local AI CLI invoked as ``[binary, *args]``.

    If any arg contains ``{prompt}`` the prompt is substituted there; otherwise it is piped
    through stdin.
    """

    name: str
    label: str
    vendor: str
    binary: str | None
    args: tuple[str, ...] = ()
    install_hint: str = ""

    @property
    def prompt_via_stdin(self) -> bool:
        return not any(PROMPT_PLACEHOLDER in arg for arg in self.args)

    def argv(self) -> list[str]:
        if not self.binary:
            raise ValueError(f"{self.name} has no fixed binary (configure llm.cli_command)")
        return [self.binary, *self.args]


# ------------------------------------------------------------------ registries
API_PRESETS: dict[str, APIPreset] = {
    p.name: p
    for p in (
        APIPreset("openai", "OpenAI", "Global", "openai", "https://api.openai.com/v1", "gpt-4o-mini",
                  ("OPENAI_API_KEY",), "api_key", "https://platform.openai.com/api-keys"),
        APIPreset("anthropic", "Anthropic Claude", "Global", "anthropic", "https://api.anthropic.com",
                  "claude-opus-5-5", ("ANTHROPIC_API_KEY",), "anthropic_api_key",
                  "https://console.anthropic.com/settings/keys"),
        APIPreset("grok", "xAI Grok", "Global", "openai", "https://api.x.ai/v1", "grok-4.3",
                  ("XAI_API_KEY", "GROK_API_KEY"), "xai_api_key", "https://console.x.ai/", "Grok"),
        APIPreset("gemini", "Google Gemini", "Global", "openai",
                  "https://generativelanguage.googleapis.com/v1beta/openai", "gemini-3.5-flash-lite",
                  ("GEMINI_API_KEY", "GOOGLE_API_KEY"), "gemini_api_key", "https://aistudio.google.com/apikey", "Gemini"),
        APIPreset("openrouter", "OpenRouter", "Global", "openai", "https://openrouter.ai/api/v1",
                  "anthropic/claude-sonnet-4.5", ("OPENROUTER_API_KEY",), "openrouter_api_key",
                  "https://openrouter.ai/settings/keys"),
        APIPreset("groq", "Groq", "Global", "openai", "https://api.groq.com/openai/v1", "openai/gpt-oss-120b",
                  ("GROQ_API_KEY",), "groq_api_key", "https://console.groq.com/keys"),
        APIPreset("deepseek", "DeepSeek 深度求索", "China", "openai", "https://api.deepseek.com/v1", "deepseek-chat",
                  ("DEEPSEEK_API_KEY",), "deepseek_api_key", "https://platform.deepseek.com/api_keys"),
        APIPreset("qwen", "Qwen 通义千问 (DashScope)", "China", "openai",
                  "https://dashscope.aliyuncs.com/compatible-mode/v1", "qwen-plus",
                  ("DASHSCOPE_API_KEY",), "dashscope_api_key", "https://bailian.console.aliyun.com/"),
        APIPreset("kimi", "Kimi 月之暗面 (Moonshot)", "China", "openai", "https://api.moonshot.cn/v1", "moonshot-v1-8k",
                  ("MOONSHOT_API_KEY", "KIMI_API_KEY"), "moonshot_api_key", "https://platform.moonshot.cn/console/api-keys"),
        APIPreset("glm", "GLM 智谱 (Zhipu)", "China", "openai", "https://open.bigmodel.cn/api/paas/v4", "glm-4-flash",
                  ("ZHIPU_API_KEY", "ZHIPUAI_API_KEY"), "zhipu_api_key", "https://open.bigmodel.cn/usercenter/apikeys"),
        APIPreset("minimax", "MiniMax 稀宇", "China", "openai", "https://api.minimax.chat/v1", "MiniMax-Text-01",
                  ("MINIMAX_API_KEY",), "minimax_api_key", "https://platform.minimaxi.com/"),
        APIPreset("doubao", "Doubao 豆包 (Volcengine Ark)", "China", "openai",
                  "https://ark.cn-beijing.volces.com/api/v3", "doubao-1-5-pro-32k",
                  ("ARK_API_KEY",), "ark_api_key", "https://console.volcengine.com/ark"),
        APIPreset("siliconflow", "SiliconFlow 硅基流动", "China", "openai", "https://api.siliconflow.cn/v1",
                  "Qwen/Qwen2.5-72B-Instruct", ("SILICONFLOW_API_KEY",), "siliconflow_api_key",
                  "https://cloud.siliconflow.cn/account/ak"),
        APIPreset("ollama", "Ollama (local)", "Local", "openai", "http://localhost:11434/v1", "qwen2.5:7b",
                  (), None, "https://ollama.com/download"),
    )
}

CLI_BACKENDS: dict[str, CLIBackend] = {
    b.name: b
    for b in (
        CLIBackend("claude-cli", "Claude Code", "Anthropic", "claude", ("-p", "--output-format", "text"),
                   "npm i -g @anthropic-ai/claude-code && claude"),
        CLIBackend("codex-cli", "Codex CLI", "OpenAI", "codex", ("exec", "--skip-git-repo-check", "-"),
                   "npm i -g @openai/codex && codex login"),
        CLIBackend("gemini-cli", "Gemini CLI", "Google", "gemini", ("-p", PROMPT_PLACEHOLDER),
                   "npm i -g @google/gemini-cli && gemini"),
        CLIBackend("qwen-cli", "Qwen Code 通义千问", "Alibaba", "qwen", ("-p", PROMPT_PLACEHOLDER),
                   "npm i -g @qwen-code/qwen-code && qwen"),
        CLIBackend("kimi-cli", "Kimi CLI 月之暗面", "Moonshot AI", "kimi", ("--print", "-p", PROMPT_PLACEHOLDER),
                   "uv tool install kimi-cli && kimi"),
        CLIBackend("iflow-cli", "iFlow CLI 心流", "iFlow", "iflow", ("-p", PROMPT_PLACEHOLDER),
                   "npm i -g @iflow-ai/iflow-cli && iflow"),
        CLIBackend("codebuddy-cli", "CodeBuddy CLI 腾讯", "Tencent", "codebuddy", ("-p", PROMPT_PLACEHOLDER),
                   "npm i -g @tencent-ai/codebuddy-code && codebuddy"),
        CLIBackend("opencode-cli", "OpenCode", "open-source", "opencode", ("run", PROMPT_PLACEHOLDER),
                   "npm install -g @opencode/cli && opencode"),
        CLIBackend("grok-cli", "Grok CLI", "xAI", "grok", ("-p", PROMPT_PLACEHOLDER),
                   "npm install -g @xai-official/grok && grok"),
        CLIBackend("custom-cli", "Custom CLI", "you", None, (),
                   'llm.cli_command: ["my-cli", "-p", "{prompt}"]  (or $WAKEME_CLI_COMMAND)'),
    )
}

#: Order in which ``provider: auto`` tries keyed API presets (Ollama needs an explicit opt-in).
API_AUTO_ORDER: tuple[str, ...] = (
    "openai", "anthropic", "deepseek", "qwen", "kimi", "glm", "minimax", "doubao", "siliconflow",
    "grok", "gemini", "openrouter", "groq",
)
#: Order in which ``provider: auto`` falls back to local CLIs (only with ``allow_cli_auto``).
CLI_AUTO_ORDER: tuple[str, ...] = (
    "custom-cli", "claude-cli", "codex-cli", "gemini-cli", "qwen-cli", "kimi-cli", "iflow-cli", "codebuddy-cli",
    "opencode-cli", "grok-cli",
)

PROVIDER_NAMES: tuple[str, ...] = ("auto", "none", *API_PRESETS, *CLI_BACKENDS)

PROVIDER_ALIASES: dict[str, str] = {
    "off": "none", "disabled": "none", "heuristic": "none", "offline": "none",
    "openai-compatible": "openai",
    "dashscope": "qwen", "tongyi": "qwen", "bailian": "qwen",
    "moonshot": "kimi",
    "zhipu": "glm", "bigmodel": "glm", "chatglm": "glm",
    "volcengine": "doubao", "ark": "doubao",
    "xai": "grok", "google": "gemini",
    "claude-code": "claude-cli", "codex": "codex-cli", "openai-codex": "codex-cli",
    "opencode": "opencode-cli", "grok-code": "grok-cli", "qwen-code": "qwen-cli", "iflow": "iflow-cli",
    "codebuddy": "codebuddy-cli", "cli": "custom-cli",
}


def normalize_provider_name(value: Any) -> str:
    """Canonicalise a provider name (case, ``_`` → ``-``, friendly aliases). Raises ``ValueError``."""
    if value is None:
        return "auto"
    name = str(value).strip().lower().replace("_", "-")
    if not name:
        return "auto"
    name = PROVIDER_ALIASES.get(name, name)
    if name not in PROVIDER_NAMES:
        raise ValueError(f"Unknown LLM provider {value!r}. Choose one of: {', '.join(PROVIDER_NAMES)}")
    return name


def brain_display_name(name: str | None) -> str:
    """Short human label for a resolved provider: ``Heuristic``, ``DeepSeek``, ``Claude CLI``, …"""
    if not name or name in ("none", "auto"):
        return "Heuristic"
    if name in API_PRESETS:
        return API_PRESETS[name].display or API_PRESETS[name].label.split()[0]
    if name in CLI_BACKENDS:
        return f"{CLI_BACKENDS[name].label.split()[0]} CLI"
    return name


#: Where installers put CLIs for the current user. Often missing from ``PATH`` when WakeMe was started
#: by a double-click, or when the CLI was installed after WakeMe started.
USER_BIN_DIRS: tuple[str, ...] = (
    "~/.local/bin", "~/.npm-global/bin", "/opt/homebrew/bin", "~/.opencode/bin",
    *(("~/AppData/Roaming/npm",) if os.name == "nt" else ()),
    *((sysconfig.get_path("scripts", f"{os.name}_user"),) if f"{os.name}_user" in sysconfig.get_scheme_names() else ()),
)


def cli_search_path(env: Mapping[str, str] | None = None) -> str:
    """``PATH`` followed by the existing :data:`USER_BIN_DIRS`: where WakeMe looks for (and runs) CLIs."""
    path = (os.environ if env is None else env).get("PATH")
    if path is None:
        path = os.environ.get("PATH", os.defpath)
    known = path.split(os.pathsep)
    extra = [d for d in (str(Path(p).expanduser()) for p in USER_BIN_DIRS) if d not in known and os.path.isdir(d)]
    return os.pathsep.join([*([path] if path else []), *dict.fromkeys(extra)])


def is_cli_provider(name: str | None) -> bool:
    return bool(name) and name in CLI_BACKENDS


def split_cli_command(command: str | list[str] | tuple[str, ...] | None) -> list[str]:
    """``"my-cli -p {prompt}"`` → ``["my-cli", "-p", "{prompt}"]`` (shlex, no shell involved)."""
    if command is None:
        return []
    if isinstance(command, str):
        return shlex.split(command, posix=os.name != "nt")
    return [str(part) for part in command if str(part) != ""]


def build_cli_argv(template: list[str], prompt: str) -> tuple[list[str], bytes | None]:
    """Fill ``{prompt}`` placeholders; if there are none, the prompt goes to stdin.

    Returns ``(argv, stdin_bytes)``. Each argv element stays a single argument — the prompt is
    never interpreted by a shell, so it cannot inject commands.
    """
    if not template:
        raise ValueError("Empty CLI command")
    if any(PROMPT_PLACEHOLDER in part for part in template):
        return [part.replace(PROMPT_PLACEHOLDER, prompt) for part in template], None
    return list(template), prompt.encode("utf-8")


# ------------------------------------------------------------------ detection
@dataclass
class APIStatus:
    name: str
    label: str
    region: str
    protocol: str
    env_vars: list[str]
    base_url: str
    default_model: str
    requires_key: bool
    configured: bool
    key_source: str | None = None
    status: Literal["ready", "not_configured", "no_key_needed"] = "not_configured"
    active: bool = False


@dataclass
class CLIStatus:
    name: str
    label: str
    vendor: str
    binary: str | None
    command: list[str]
    prompt_mode: Literal["stdin", "arg"]
    detected: bool
    path: str | None
    active: bool = False
    hint: str = ""
    install_hint: str = ""


@dataclass
class ActiveBrain:
    provider: str
    mode: Literal["api", "cli", "heuristic"]
    requested: str
    model: str | None = None
    base_url: str | None = None
    binary: str | None = None
    binary_found: bool | None = None
    command: list[str] = field(default_factory=list)
    allow_cli_auto: bool = False
    warning: str | None = None


@dataclass
class ProviderReport:
    active: ActiveBrain
    api: list[APIStatus]
    cli: list[CLIStatus]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _llm_of(config: "AppConfig | LLMConfig") -> "LLMConfig":
    return getattr(config, "llm", config)  # type: ignore[return-value]


def detect_available_providers(
    config: "AppConfig | LLMConfig",
    env: Mapping[str, str] | None = None,
    *,
    which: Callable[..., str | None] | None = None,
) -> ProviderReport:
    """Availability of every API preset and local CLI. Never makes network calls, never runs a CLI.

    Keys are reported as booleans/sources only — secret values never leave this function.
    """
    env = os.environ if env is None else env
    which = which or shutil.which
    path_env = cli_search_path(env)
    llm = _llm_of(config)
    resolved = llm.resolved_provider()

    def _which(binary: str | None) -> str | None:
        if not binary:
            return None
        try:
            return which(binary, path=path_env)
        except TypeError:  # simple test doubles that only take the binary
            return which(binary)

    api: list[APIStatus] = []
    for preset in API_PRESETS.values():
        key = getattr(llm, preset.config_field) if preset.config_field else None
        env_hit = next((name for name in preset.env_vars if env.get(name)), None)
        if not preset.requires_key:
            status: Literal["ready", "not_configured", "no_key_needed"] = (
                "ready" if resolved == preset.name else "no_key_needed"
            )
            source = None
        elif key:
            status, source = "ready", (f"env:{env_hit}" if env_hit else "config")
        else:
            status, source = "not_configured", None
        api.append(APIStatus(
            name=preset.name, label=preset.label, region=preset.region, protocol=preset.protocol,
            env_vars=list(preset.env_vars), base_url=preset.base_url, default_model=preset.default_model,
            requires_key=preset.requires_key, configured=bool(key) or not preset.requires_key,
            key_source=source, status=status, active=resolved == preset.name,
        ))

    cli: list[CLIStatus] = []
    for backend in CLI_BACKENDS.values():
        command = split_cli_command(llm.cli_command) if backend.name == "custom-cli" else backend.argv()
        binary = command[0] if command else backend.binary
        found = _which(binary)
        prompt_mode: Literal["stdin", "arg"] = (
            "arg" if any(PROMPT_PLACEHOLDER in part for part in command) else "stdin"
        )
        cli.append(CLIStatus(
            name=backend.name, label=backend.label, vendor=backend.vendor, binary=binary, command=command,
            prompt_mode=prompt_mode, detected=bool(found), path=found, active=resolved == backend.name,
            hint=f"WAKEME_LLM_PROVIDER={backend.name} wakeme run", install_hint=backend.install_hint,
        ))

    active = ActiveBrain(
        provider=resolved, requested=llm.provider, allow_cli_auto=bool(llm.allow_cli_auto),
        mode="cli" if is_cli_provider(resolved) else ("heuristic" if resolved == "none" else "api"),
    )
    if active.mode == "api":
        active.model = llm.active_model
        active.base_url = llm.resolved_base_url()
    elif active.mode == "cli":
        status_row = next(c for c in cli if c.name == resolved)
        active.binary, active.command = status_row.binary, status_row.command
        active.binary_found = status_row.detected
        active.model = llm.active_model
        if not status_row.detected:
            active.warning = (
                f"'{status_row.binary}' was not found in PATH — install & log in to {status_row.label} "
                "(WakeMe will fall back to the offline heuristic judge until then)."
            )
    elif llm.provider not in ("auto", "none"):
        preset = API_PRESETS.get(llm.provider)
        if preset and preset.primary_env:
            active.warning = f"provider '{llm.provider}' selected but {preset.primary_env} is not set."
        elif llm.provider == "custom-cli":
            active.warning = "provider 'custom-cli' selected but llm.cli_command / $WAKEME_CLI_COMMAND is empty."
    return ProviderReport(active=active, api=api, cli=cli)
