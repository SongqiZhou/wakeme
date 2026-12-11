"""``wakeme init`` — a 30-second, 3-step interactive setup wizard.

1. **Brain** — a detected zero-key local AI CLI, an API preset (key from env or pasted in),
   Ollama, or the offline heuristic judge.
2. **Wake-up channel** — terminal + Markdown digest, or add Feishu / DingTalk / Telegram /
   Slack / Discord.
3. **Starter watch** (optional) — seed one curated template.

Every prompt has a sane default, so pressing Enter all the way through works. The result is a
commented YAML file written with mode ``0600`` (it may hold secrets). ``--yes`` skips every
prompt and writes a clean default config (great for automation and CI).

The pure pieces (:func:`brain_choices`, :func:`render_config`, :func:`write_config`) are
separate from the prompting so they can be tested without a terminal.
"""

from __future__ import annotations

import json
import os
import re
import shutil
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Callable, Optional

import typer
from rich.console import Console
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from .config import default_home, load_config
from .providers import (
    API_PRESETS,
    CLI_BACKENDS,
    ProviderReport,
    brain_display_name,
    detect_available_providers,
    normalize_provider_name,
)
from .templates import TEMPLATES, StarterTemplate

__all__ = [
    "BrainChoice",
    "CHANNEL_CHOICES",
    "STARTER_CHOICES",
    "WizardAnswers",
    "WizardResult",
    "brain_choices",
    "default_config_path",
    "render_config",
    "run_wizard",
    "write_config",
]

#: Local AI CLIs offered by the wizard (custom-cli needs hand-written argv — see config.example.yaml).
WIZARD_CLIS: tuple[str, ...] = (
    "claude-cli", "codex-cli", "gemini-cli", "qwen-cli", "kimi-cli", "iflow-cli", "codebuddy-cli",
    "opencode-cli", "grok-cli",
)
#: Every keyed API preset, in menu order (Ollama, which needs no key, is listed after them).
WIZARD_APIS: tuple[str, ...] = (
    "deepseek", "qwen", "kimi", "glm", "openai", "anthropic",
    "grok", "gemini", "openrouter", "groq", "minimax", "doubao", "siliconflow",
)


@dataclass(frozen=True)
class BrainChoice:
    provider: str
    label: str
    note: str
    ready: bool
    #: ``LLMConfig`` field that stores a pasted key (``None`` = no key to ask for).
    key_field: Optional[str] = None
    env_var: Optional[str] = None


@dataclass(frozen=True)
class ChannelChoice:
    key: str
    label: str
    note: str


CHANNEL_CHOICES: tuple[ChannelChoice, ...] = (
    ChannelChoice("terminal", "Terminal + Markdown digest", "zero setup · alerts print here and land in daily .md files"),
    ChannelChoice("feishu", "Feishu / Lark 飞书", "custom-bot webhook URL"),
    ChannelChoice("dingtalk", "DingTalk 钉钉", "custom-bot webhook URL"),
    ChannelChoice("telegram", "Telegram", "bot token + chat id"),
    ChannelChoice("slack", "Slack", "incoming-webhook URL"),
    ChannelChoice("discord", "Discord", "channel webhook URL"),
)

STARTER_CHOICES: tuple[str, ...] = ("hn-ai", "github-releases")


@dataclass
class WizardAnswers:
    provider: str = "auto"
    api_key_field: Optional[str] = None
    api_key: Optional[str] = None
    channel: str = "terminal"
    #: channel config field -> value (webhook URLs, secrets, bot token, chat id)
    channel_values: dict[str, str] = field(default_factory=dict)
    starter: Optional[str] = None
    starter_url: Optional[str] = None


@dataclass
class WizardResult:
    path: Path
    answers: WizardAnswers
    backup: Optional[Path] = None


def default_config_path() -> Path:
    return default_home() / "config.yaml"


# --------------------------------------------------------------------------- choices
def brain_choices(report: ProviderReport) -> list[BrainChoice]:
    """Menu order: ready-to-use brains first (keys found, CLIs detected), then offline, then the rest."""
    api_rows = {row.name: row for row in report.api}
    cli_rows = {row.name: row for row in report.cli}
    ready: list[BrainChoice] = []
    later: list[BrainChoice] = []

    for name, row in api_rows.items():
        preset = API_PRESETS[name]
        if preset.requires_key and row.status == "ready":
            where = f"${row.key_source.split(':', 1)[1]}" if row.key_source and ":" in row.key_source else "config"
            ready.append(BrainChoice(name, preset.label, f"✔ key found in {where}", True))
    for name in WIZARD_CLIS:
        row = cli_rows.get(name)
        if row is not None and row.detected:
            backend = CLI_BACKENDS[name]
            display = brain_display_name(name)
            ready.append(BrainChoice(
                name, backend.label if display in backend.label else f"{backend.label} ({display})",
                f"✔ `{backend.binary}` detected · zero API key · uses your logged-in subscription", True,
            ))
    offline = BrainChoice("none", "Offline heuristic", "no AI · 0 tokens · rule-based price / release / CVE alerts", True)
    for name in WIZARD_APIS:
        if any(c.provider == name for c in ready):
            continue
        preset = API_PRESETS[name]
        later.append(BrainChoice(
            name, preset.label, f"paste a key or export {preset.primary_env} · default model {preset.default_model}",
            False, key_field=preset.config_field, env_var=preset.primary_env,
        ))
    later.append(BrainChoice("ollama", API_PRESETS["ollama"].label,
                             f"fully local, no key · needs `ollama serve` · model {API_PRESETS['ollama'].default_model}",
                             True))
    return [*ready, offline, *later]


# --------------------------------------------------------------------------- rendering
def _q(value: str) -> str:
    """A YAML double-quoted scalar (JSON string syntax is a subset of it)."""
    return json.dumps(str(value))


def _tilde(path: Path) -> str:
    try:
        return "~/" + path.expanduser().relative_to(Path.home()).as_posix()
    except ValueError:
        return path.as_posix()


_CHANNEL_FIELDS: dict[str, tuple[str, ...]] = {
    "feishu": ("feishu_webhook_url", "feishu_secret"),
    "dingtalk": ("dingtalk_webhook_url", "dingtalk_secret"),
    "telegram": ("telegram_bot_token", "telegram_chat_id"),
    "slack": ("slack_webhook_url",),
    "discord": ("discord_webhook_url",),
}
_CHANNEL_ENV: dict[str, str] = {
    "feishu": "FEISHU_WEBHOOK_URL", "dingtalk": "DINGTALK_WEBHOOK_URL", "telegram": "TELEGRAM_BOT_TOKEN",
    "slack": "SLACK_WEBHOOK_URL", "discord": "DISCORD_WEBHOOK_URL",
}


def render_config(answers: WizardAnswers, *, home: Optional[Path] = None, today: Optional[date] = None) -> str:
    """Render a clean, commented YAML config for ``answers``."""
    home = home or default_home()
    today = today or date.today()
    provider = answers.provider
    lines = [
        "# ──────────────────────────────────────────────────────────────────────────",
        f"#  🔔 WakeMe config — generated by `wakeme init` on {today.isoformat()}",
        "#  Re-run `wakeme init` any time · every option: examples/config.example.yaml",
        "#  Precedence: CLI flags > environment variables > this file > defaults.",
        "#  May contain secrets → saved with file mode 600. Never commit it.",
        "# ──────────────────────────────────────────────────────────────────────────",
        "",
        f"db_path: {_q(_tilde(home / 'wakeme.db'))}",
        "default_interval_seconds: 3600",
    ]
    default_channels = ["console", "markdown"]
    if answers.channel != "terminal":
        default_channels.append(answers.channel)
    lines.append(f"default_channels: [{', '.join(default_channels)}]")
    lines += [
        "",
        f"# 🧠 Step 1 · Brain: {brain_display_name(provider) if provider != 'auto' else 'auto (first API key found, else offline heuristic)'}",
        "#   Switch any time: `wakeme --provider deepseek run` · compare all: `wakeme providers`",
        "llm:",
        f"  provider: {provider}",
    ]
    preset = API_PRESETS.get(provider)
    if answers.api_key and answers.api_key_field:
        lines.append(f"  {answers.api_key_field}: {_q(answers.api_key)}")
    elif preset is not None and preset.requires_key:
        lines.append(f"  # {preset.config_field}: \"...\"        # or: export {preset.primary_env}=...")
    elif provider == "auto":
        lines.append("  # Set ONE key and it is picked up automatically, e.g. export DEEPSEEK_API_KEY=sk-...")
    if provider in CLI_BACKENDS:
        lines.append("  cli_timeout_seconds: 90           # local CLI runs via subprocess (never a shell)")
    lines.append("  allow_cli_auto: false             # true = provider auto may fall back to a detected local CLI")

    lines += [
        "",
        f"# 📣 Step 2 · Wake-up channels: {', '.join(default_channels)}",
        "channels:",
        f"  markdown_dir: {_q(_tilde(home / 'briefings'))}",
    ]
    for key in _CHANNEL_FIELDS.get(answers.channel, ()):
        value = answers.channel_values.get(key)
        if value:
            lines.append(f"  {key}: {_q(value)}")
        else:
            lines.append(f"  # {key}: \"...\"")
    if answers.channel in _CHANNEL_ENV and not answers.channel_values:
        lines.append(f"  # (or export {_CHANNEL_ENV[answers.channel]}=... — env vars work too)")
    return "\n".join(lines) + "\n"


def write_config(path: Path, text: str) -> Optional[Path]:
    """Write ``text`` to ``path`` with mode 0600 (POSIX). Returns the ``.bak`` path if a file was replaced."""
    path = path.expanduser()
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    backup: Optional[Path] = None
    if path.exists():
        backup = path.with_name(path.name + ".bak")
        shutil.copy2(path, backup)
        if os.name == "posix":
            os.chmod(backup, 0o600)
    # Create with 0600 from the start so secrets are never briefly world-readable.
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(text)
    if os.name == "posix":
        os.chmod(path, 0o600)
    return backup


# --------------------------------------------------------------------------- prompting
Prompt = Callable[..., str]


def _menu(console: Console, title: str, rows: list[tuple[str, str]], default: int = 1) -> None:
    table = Table(show_header=False, box=None, padding=(0, 2), pad_edge=False)
    table.add_column(justify="right", style="bold cyan", no_wrap=True)
    table.add_column(style="bold", no_wrap=True)
    table.add_column(style="dim", overflow="fold")
    for idx, (label, note) in enumerate(rows, start=1 if default >= 1 else 0):
        marker = " ◀ default" if idx == default else ""
        table.add_row(f"{idx})", label, note + marker)
    console.print(Text(title, style="bold"))
    console.print(table)


def _pick(prompt: Prompt, console: Console, question: str, count: int, default: int, *,
          names: Optional[list[str]] = None, start: int = 1) -> int:
    """Ask for a menu number (or a provider name from ``names``) until the answer is valid."""
    while True:
        raw = str(prompt(question, default=str(default))).strip()
        if raw.isdigit() and start <= int(raw) < start + count:
            return int(raw)
        if names:
            try:
                wanted = normalize_provider_name(raw)
            except ValueError:
                wanted = ""
            if wanted in names:
                return names.index(wanted) + start
        console.print(f"[yellow]Please type a number between {start} and {start + count - 1}.[/yellow]")


def _ask_url(prompt: Prompt, console: Console, label: str) -> str:
    while True:
        value = str(prompt(f"{label} (Enter to skip)", default="", show_default=False)).strip()
        if not value or re.match(r"^https?://\S+$", value):
            return value
        console.print("[yellow]That doesn't look like an http(s):// URL — try again or press Enter to skip.[/yellow]")


def _step_brain(console: Console, prompt: Prompt, report: ProviderReport, answers: WizardAnswers) -> None:
    choices = brain_choices(report)
    console.print()
    _menu(console, "Step 1/3 · 🧠 Choose the brain that judges what matters",
          [(c.label, c.note) for c in choices])
    idx = _pick(prompt, console, "Brain", len(choices), 1, names=[c.provider for c in choices])
    choice = choices[idx - 1]
    answers.provider = choice.provider
    if not choice.ready and choice.key_field:
        key = str(prompt(
            f"Paste your {choice.env_var} (input hidden · Enter to skip and export it later)",
            default="", show_default=False, hide_input=True,
        )).strip()
        if key:
            answers.api_key_field, answers.api_key = choice.key_field, key
        else:
            console.print(f"[yellow]No key yet — until you `export {choice.env_var}=...`, WakeMe uses the "
                          "offline heuristic judge.[/yellow]")
    console.print(Text.assemble(("  ✔ Brain: ", "green"), (brain_display_name(choice.provider), "bold magenta")))


def _step_channel(console: Console, prompt: Prompt, answers: WizardAnswers) -> None:
    console.print()
    _menu(console, "Step 2/3 · 📣 How should WakeMe wake you up?",
          [(c.label, c.note) for c in CHANNEL_CHOICES])
    idx = _pick(prompt, console, "Channel", len(CHANNEL_CHOICES), 1)
    choice = CHANNEL_CHOICES[idx - 1]
    answers.channel = choice.key
    values: dict[str, str] = {}
    if choice.key in ("feishu", "dingtalk", "slack", "discord"):
        url = _ask_url(prompt, console, f"{choice.label} webhook URL")
        if url:
            values[f"{choice.key}_webhook_url"] = url
            if choice.key in ("feishu", "dingtalk"):
                secret = str(prompt("Signing secret 加签密钥 (optional · input hidden · Enter to skip)",
                                    default="", show_default=False, hide_input=True)).strip()
                if secret:
                    values[f"{choice.key}_secret"] = secret
    elif choice.key == "telegram":
        token = str(prompt("Telegram bot token (input hidden · Enter to skip)", default="",
                           show_default=False, hide_input=True)).strip()
        chat = str(prompt("Telegram chat id (Enter to skip)", default="", show_default=False)).strip()
        if token:
            values["telegram_bot_token"] = token
        if chat:
            values["telegram_chat_id"] = chat
    answers.channel_values = values
    if choice.key != "terminal" and not values:
        console.print(f"[yellow]Skipped — set {_CHANNEL_ENV[choice.key]} later; terminal + Markdown keep "
                      "working meanwhile.[/yellow]")
    console.print(Text.assemble(("  ✔ Channel: ", "green"), (choice.label, "bold")))


def _step_starter(console: Console, prompt: Prompt, answers: WizardAnswers) -> None:
    console.print()
    starters: list[StarterTemplate] = [TEMPLATES[slug] for slug in STARTER_CHOICES]
    table = Table(show_header=False, box=None, padding=(0, 2), pad_edge=False)
    table.add_column(justify="right", style="bold cyan", no_wrap=True)
    table.add_column(style="bold", no_wrap=True)
    table.add_column(style="dim", overflow="fold")
    table.add_row("0)", "Skip", "add watches later with `wakeme add` or `wakeme templates` ◀ default")
    for idx, tpl in enumerate(starters, start=1):
        table.add_row(f"{idx})", f"{tpl.emoji} {tpl.slug}", tpl.description_en)
    console.print(Text("Step 3/3 · 🌱 Seed a starter watch? (optional)", style="bold"))
    console.print(table)
    idx = _pick(prompt, console, "Starter", len(starters) + 1, 0, start=0)
    if idx == 0:
        console.print("  [dim]✔ No starter watch — you can browse `wakeme templates` any time.[/dim]")
        return
    tpl = starters[idx - 1]
    answers.starter = tpl.slug
    if tpl.slug == "github-releases":
        repo = str(prompt("Repo to watch (owner/repo or github://owner/repo)", default=tpl.url)).strip()
        answers.starter_url = repo or tpl.url
    console.print(Text.assemble(("  ✔ Starter: ", "green"), (tpl.slug, "bold")))


def run_wizard(
    console: Console,
    path: Optional[Path] = None,
    *,
    assume_yes: bool = False,
    report: Optional[ProviderReport] = None,
    prompt: Optional[Prompt] = None,
    confirm: Optional[Callable[..., bool]] = None,
) -> Optional[WizardResult]:
    """Run the wizard and write the config. Returns ``None`` if the user declined to overwrite."""
    path = (path or default_config_path()).expanduser()
    prompt = prompt or typer.prompt
    confirm = confirm or typer.confirm
    answers = WizardAnswers()

    if not assume_yes:
        console.print(Panel(
            Text.assemble(
                ("Three quick questions and you're watching the web.\n", "bold"),
                ("Press Enter to accept the default at every step · Ctrl+C to quit.", "dim"),
            ),
            title="🔔 WakeMe setup", title_align="left", border_style="bright_blue", expand=False,
        ))
        if path.exists() and not confirm(f"{path} already exists. Replace it? (a .bak copy is kept)", default=False):
            console.print("[dim]Kept your existing config — nothing changed.[/dim]")
            return None
        if report is None:
            # Env only: never trust keys from the file we are about to replace.
            report = detect_available_providers(load_config(use_file=False))
        _step_brain(console, prompt, report, answers)
        _step_channel(console, prompt, answers)
        _step_starter(console, prompt, answers)

    backup = write_config(path, render_config(answers))
    return WizardResult(path=path, answers=answers, backup=backup)
