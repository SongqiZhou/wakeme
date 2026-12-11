"""WakeMe command-line interface (Typer + Rich)."""

from __future__ import annotations

import asyncio
import functools
import json
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Annotated, Any, Callable, Optional, TypeVar

import typer
import yaml
from rich.columns import Columns
from rich.console import Console, Group
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from . import __version__
from .config import find_config_file, load_config, redact_config
from .engine import WatchEngine, run_demo
from .fetchers import FetchError, detect_source_type, normalize_target
from .judge import extract_intent_terms
from .models import AppConfig, CheckOutcome, SourceType, Urgency, WatchSpec
from .notifiers import CHANNEL_ALIASES, SUPPORTED_CHANNELS, render_intel_card, urgency_badge
from .planner import plan_watch
from .providers import brain_display_name, detect_available_providers, is_cli_provider, normalize_provider_name
from .storage import AmbiguousWatchIdError, Storage, WatchNotFoundError
from .templates import get_template, list_templates, plan_from_template, short_target, template_command
from .utils import format_interval, humanize_ago, parse_interval, truncate, utcnow

console = Console()
err_console = Console(stderr=True)

app = typer.Typer(
    name="wakeme",
    help=(
        "🔔 [bold]WakeMe[/bold] — tell it what to watch in plain English. It prowls the web 24/7 "
        "and only wakes you up when something actually matters.\n\n"
        "Two-stage funnel: [green]L1 structural diff gate[/green] (0 tokens) → "
        "[magenta]L2 intelligence judge[/magenta] (LLM or offline heuristic)."
    ),
    invoke_without_command=True,
    rich_markup_mode="rich",
    add_completion=False,
    context_settings={"help_option_names": ["-h", "--help"]},
)

F = TypeVar("F", bound=Callable[..., Any])

SOURCE_LABEL = {
    SourceType.WEB: "🌐 web",
    SourceType.RSS: "📰 rss",
    SourceType.GITHUB_RELEASES: "🐙 github",
    SourceType.HACKERNEWS: "🟧 hn",
    SourceType.REDDIT: "👽 reddit",
    SourceType.LOCAL: "📄 local",
    SourceType.X: "𝕏 x",
}

STATUS_STYLE = {
    "baseline": ("📸 baseline", "cyan"),
    "no_change": ("🛡  L1 blocked", "green"),
    "suppressed": ("🔇 judged noise", "yellow"),
    "alerted": ("🚨 ALERT", "bold red"),
    "error": ("✖ error", "red"),
    "skipped": ("⏸ skipped", "dim"),
}


# ----------------------------------------------------------------------- state
@dataclass
class State:
    config_path: Optional[Path] = None
    db: Optional[str] = None
    provider: Optional[str] = None
    _config: Optional[AppConfig] = None
    _storage: Optional[Storage] = None
    _closers: list[Callable[[], None]] = field(default_factory=list)

    @property
    def config(self) -> AppConfig:
        if self._config is None:
            overrides: dict[str, Any] = {}
            if self.db:
                overrides["db_path"] = self.db
            if self.provider:
                overrides["llm.provider"] = self.provider
            self._config = load_config(self.config_path, overrides=overrides or None)
        return self._config

    def use_provider(self, provider: Optional[str]) -> None:
        """Per-command ``--provider`` (wins over the global flag / config / env)."""
        if provider:
            self.provider = _provider_option(provider)
            self._config = None

    @property
    def storage(self) -> Storage:
        if self._storage is None:
            self._storage = Storage(self.config.db_path)
        return self._storage

    def engine(self, out: Console | None = None) -> WatchEngine:
        return WatchEngine(self.config, self.storage, console=out or console)

    def close(self) -> None:
        if self._storage is not None:
            self._storage.close()
            self._storage = None


def _state(ctx: typer.Context) -> State:
    if not isinstance(ctx.obj, State):
        ctx.obj = State()
        ctx.call_on_close(ctx.obj.close)
    return ctx.obj


def _fail(title: str, message: str, code: int = 1, *, tip: Optional[str] = None) -> None:
    body: Any = Text(message)
    if tip:
        body = Group(Text(message), Text(""), Text.assemble(("💡 Tip: ", "bold yellow"), (tip, "yellow")))
    err_console.print(Panel(body, title=f"[bold red]✖ {title}[/bold red]", border_style="red", expand=False))
    raise typer.Exit(code)


def friendly_errors(func: F) -> F:
    """Turn expected failures into a clean red panel + exit code 1 (no tracebacks)."""

    @functools.wraps(func)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        try:
            return func(*args, **kwargs)
        except (typer.Exit, typer.Abort, KeyboardInterrupt):
            raise
        except (WatchNotFoundError, AmbiguousWatchIdError) as exc:
            _fail("Watch not found", str(exc.args[0] if exc.args else exc),
                  tip="`wakeme list` shows every watch id (a unique prefix is enough).")
        except FileNotFoundError as exc:
            _fail("File not found", str(exc))
        except (ValueError, FetchError) as exc:
            _fail("Invalid input", str(exc))
        except yaml.YAMLError as exc:
            _fail("YAML error", str(exc))

    return wrapper  # type: ignore[return-value]


PROVIDER_HELP = (
    "LLM brain for this invocation: auto | none | openai | anthropic | deepseek | qwen | kimi | glm | minimax | "
    "doubao | siliconflow | grok | gemini | openrouter | groq | ollama | claude-cli | codex-cli | gemini-cli | "
    "qwen-cli | kimi-cli | iflow-cli | codebuddy-cli | opencode-cli | grok-cli | custom-cli. See `wakeme providers`."
)


def _provider_option(value: Optional[str]) -> Optional[str]:
    if value is None:
        return None
    try:
        return normalize_provider_name(value)
    except ValueError as exc:
        raise typer.BadParameter(str(exc), param_hint="--provider") from None


def _warn_brain(config: AppConfig) -> None:
    """Explain loudly when an explicitly requested brain can't be used."""
    if config.offline or config.llm.provider in ("auto", "none"):
        return
    report = detect_available_providers(config)
    if report.active.warning:
        err_console.print(f"[yellow]⚠ {report.active.warning}[/yellow]")


def _version_callback(value: bool) -> None:
    if value:
        console.print(f"wakeme {__version__}")
        raise typer.Exit()


@app.callback()
def main_callback(
    ctx: typer.Context,
    config: Annotated[
        Optional[Path],
        typer.Option("--config", "-C", help="Config YAML (default: $WAKEME_CONFIG, ./wakeme.yaml, ~/.wakeme/config.yaml)."),
    ] = None,
    db: Annotated[Optional[str], typer.Option("--db", help="SQLite database path (overrides config / $WAKEME_DB).")] = None,
    provider: Annotated[
        Optional[str], typer.Option("--provider", "-P", help=PROVIDER_HELP, callback=_provider_option),
    ] = None,
    version: Annotated[
        bool, typer.Option("--version", "-V", callback=_version_callback, is_eager=True, help="Show version and exit.")
    ] = False,
) -> None:
    state = _state(ctx)
    state.config_path = config
    state.db = db
    state.provider = provider
    if ctx.invoked_subcommand is None:
        _welcome(state)
        raise typer.Exit()


QUICKSTART: tuple[tuple[str, str], ...] = (
    ("wakeme init", "30-second setup wizard: brain, wake-up channel, starter watch"),
    ("wakeme demo", "3-step offline demo — no API key needed"),
    ("wakeme ui", "Radar web dashboard with a one-click demo"),
    ('wakeme add "盯紧 github://openai/codex 发新版本叫醒我"', "deploy a watch in plain English / 中文"),
)


def _welcome(state: State) -> None:
    """Friendly landing card for a bare `wakeme` — never a usage error, never a side effect."""
    info = Table.grid(padding=(0, 2))
    info.add_column(style="dim", no_wrap=True)
    info.add_column(overflow="fold")
    cfg: Optional[AppConfig] = None
    try:
        cfg = state.config
    except (FileNotFoundError, ValueError, yaml.YAMLError) as exc:
        info.add_row("⚠ Config", Text(f"{truncate(str(exc), 160)} — fix it or re-run `wakeme init`", style="yellow"))
    if cfg is not None:
        active = detect_available_providers(cfg).active
        if active.mode == "heuristic":
            brain = Text.assemble(("Heuristic", "bold yellow"), (" · offline, 0 tokens — `wakeme init` to pick an AI brain", "dim"))
        elif active.mode == "cli":
            brain = Text.assemble((brain_display_name(active.provider), "bold magenta"), (" · zero API key", "dim"))
            if not active.binary_found:
                brain.append(f" · `{active.binary}` not found in PATH", style="yellow")
        else:
            brain = Text.assemble((brain_display_name(active.provider), "bold magenta"), (f" · {active.model}", "dim"))
        info.add_row("🧠 Brain", brain)
        watches = alerts = "0"
        if cfg.db_path == ":memory:" or Path(cfg.db_path).is_file():  # never create a DB just to say hello
            stats = state.storage.get_stats()
            watches = f"{stats['active_watches']} active / {stats['total_watches']} total"
            alerts = f"{stats['alerts_triggered']:,}"
        info.add_row("👀 Watches", Text(watches, style="bold cyan"))
        info.add_row("🚨 Alerts", Text(alerts, style="bold red" if alerts not in ("0",) else "bold"))
        info.add_row("⚙  Config", Text(cfg.config_path, style="green") if cfg.config_path
                     else Text("not set up yet → run `wakeme init`", style="yellow"))

    steps = Table.grid(padding=(0, 1))
    steps.add_column(justify="right", style="bold bright_blue", no_wrap=True)
    steps.add_column(overflow="fold")
    for idx, (command, what) in enumerate(QUICKSTART, start=1):
        steps.add_row(f" {idx}.", Text.assemble((command, "bold cyan"), ("\n" + what, "dim")))

    console.print(Panel(
        Group(
            Text.assemble(("🔔 WakeMe", "bold bright_white"), (" · Only wakes you up when it matters", "bold"),
                          (f"   v{__version__}", "dim")),
            Text("Tell it what to watch in plain English (or 中文). It prowls the web 24/7 and stays quiet "
                 "until something actually matters.", style="dim"),
            Text(""),
            info,
            Text(""),
            Text("Quickstart — copy & paste:", style="bold"),
            steps,
            Text(""),
            Text.assemble(("More: ", "dim"), ("wakeme templates", "cyan"), (" · ", "dim"), ("wakeme providers", "cyan"),
                          (" · ", "dim"), ("wakeme status", "cyan"), (" · ", "dim"), ("wakeme --help", "cyan")),
        ),
        border_style="bright_blue", padding=(1, 2), expand=False,
    ))


# ---------------------------------------------------------------------- helpers
def _split_csv(values: Optional[list[str]] | Optional[str]) -> list[str]:
    if not values:
        return []
    items = [values] if isinstance(values, str) else values
    out: list[str] = []
    for item in items:
        out.extend(part.strip() for part in item.split(",") if part.strip())
    return out


def _validate_channels(channels: list[str]) -> list[str]:
    normalized = [CHANNEL_ALIASES.get(c.lower(), c.lower()) for c in channels]
    unknown = [c for c in normalized if c not in SUPPORTED_CHANNELS]
    if unknown:
        raise ValueError(f"Unknown channel(s): {', '.join(unknown)}. Supported: {', '.join(SUPPORTED_CHANNELS)}")
    return normalized


def _watch_panel(watch: WatchSpec, title: str = "✅ Watch created") -> Panel:
    grid = Table.grid(padding=(0, 2))
    grid.add_column(style="dim", no_wrap=True)
    grid.add_column(overflow="fold")
    grid.add_row("ID", Text(watch.id, style="bold cyan"))
    grid.add_row("Name", Text(watch.name, style="bold"))
    grid.add_row("Intent", Text(watch.prompt or "—", style="italic"))
    grid.add_row("Targets", Text("\n".join(watch.urls)))
    grid.add_row("Source", watch.source_type.value)
    grid.add_row("Interval", f"every {format_interval(watch.interval_seconds)}")
    grid.add_row("Channels", ", ".join(watch.channels))
    grid.add_row("Min urgency", urgency_badge(watch.min_urgency))
    if watch.tags:
        grid.add_row("Tags", " ".join(f"#{t}" for t in watch.tags))
    if watch.keywords:
        grid.add_row("Keywords", ", ".join(watch.keywords[:10]))
    return Panel(grid, title=title, title_align="left", border_style="green", expand=False)


CHANNEL_ENV_HINT = {
    "feishu": "FEISHU_WEBHOOK_URL",
    "dingtalk": "DINGTALK_WEBHOOK_URL",
    "slack": "SLACK_WEBHOOK_URL",
    "discord": "DISCORD_WEBHOOK_URL",
    "telegram": "TELEGRAM_BOT_TOKEN + TELEGRAM_CHAT_ID",
    "webhook": "WAKEME_WEBHOOK_URL",
    "ntfy": "NTFY_TOPIC",
    "bark": "BARK_URL",
    "serverchan": "SERVERCHAN_SENDKEY",
}


def _warn_unconfigured(config: AppConfig, channels: list[str]) -> None:
    ready = set(config.channels.configured_channels())
    for ch in channels:
        if ch == "desktop" and not config.channels.desktop_enabled:
            err_console.print("[yellow]⚠ desktop notifications are switched off — set WAKEME_DESKTOP=1 or flip the "
                              "switch in `wakeme ui` → Settings.[/yellow]")
        elif ch not in ready and config.channels.is_configured(ch):
            err_console.print(f"[yellow]⚠ channel '{ch}' is switched off — turn it back on in `wakeme ui` → "
                              "Settings (alerts to it are skipped until then).[/yellow]")
        elif ch not in ready and ch in CHANNEL_ENV_HINT:
            err_console.print(
                f"[yellow]⚠ channel '{ch}' is not configured yet — set {CHANNEL_ENV_HINT[ch]} "
                "(alerts to it are skipped until then).[/yellow]"
            )


def _outcomes_table(outcomes: list[CheckOutcome]) -> Table:
    table = Table(title="Sweep results", title_style="bold", header_style="bold", expand=True, pad_edge=False)
    table.add_column("Watch", overflow="fold", ratio=2, min_width=10)
    table.add_column("Target", overflow="ellipsis", no_wrap=True, ratio=2, min_width=10)
    table.add_column("Status", no_wrap=True)
    table.add_column("Δ", justify="right", no_wrap=True)
    table.add_column("Urgency", no_wrap=True)
    table.add_column("Tokens", justify="right", no_wrap=True)
    table.add_column("Note", overflow="fold", ratio=3, min_width=12)
    for o in outcomes:
        label, style = STATUS_STYLE.get(o.status, (o.status, ""))
        delta = f"{o.diff.change_ratio:.1%}" if o.diff and o.diff.changed else "—"
        urgency = urgency_badge(o.report.urgency) if o.report else Text("—", style="dim")
        if o.tokens_used:
            tokens = Text(f"{o.tokens_used:,}", style="magenta")
        elif o.tokens_saved:
            tokens = Text(f"0 · ~{o.tokens_saved:,} saved", style="green")
        else:
            tokens = Text("0", style="dim")
        note = o.error or (o.report.title if o.report else "")
        table.add_row(
            o.watch_name, o.url, Text(label, style=style), delta, urgency, tokens,
            Text(truncate(note, 120), style="red" if o.error else ""),
        )
    return table


def _run_async(coro: Any) -> Any:
    try:
        return asyncio.run(coro)
    except KeyboardInterrupt:
        err_console.print("[dim]Interrupted.[/dim]")
        raise typer.Exit(130) from None


# ---------------------------------------------------------------------- commands
ADD_HELP_TIP = (
    'Describe it in one sentence: wakeme add "Watch https://linear.app/pricing for price drops", '
    "or start from a ready-made template: wakeme templates"
)


@app.command()
@friendly_errors
def add(
    ctx: typer.Context,
    prompt: Annotated[
        Optional[str],
        typer.Argument(help="What to watch, in plain English or Chinese (URLs inline are fine). Optional with --template."),
    ] = None,
    template: Annotated[
        Optional[str],
        typer.Option("--template", "-T", help="Start from a starter template (see `wakeme templates`), e.g. hn-ai."),
    ] = None,
    url: Annotated[Optional[list[str]], typer.Option("--url", "-u", help="Target URL (repeatable).")] = None,
    interval: Annotated[Optional[str], typer.Option("--interval", "-i", help="Polling interval, e.g. 30m, 2h, 1d.")] = None,
    channel: Annotated[Optional[list[str]], typer.Option("--channel", "-c", help="Channels, e.g. console,markdown,feishu.")] = None,
    name: Annotated[Optional[str], typer.Option("--name", "-n", help="Override the generated name.")] = None,
    tag: Annotated[Optional[list[str]], typer.Option("--tag", "-t", help="Extra tag (repeatable).")] = None,
    min_urgency: Annotated[Optional[str], typer.Option("--min-urgency", help="low | medium | high | critical")] = None,
    source_type: Annotated[Optional[SourceType], typer.Option("--source-type", "-s", help="Force a source type.")] = None,
    offline: Annotated[bool, typer.Option("--offline", help="Plan with the heuristic planner only (no LLM).")] = False,
    baseline: Annotated[bool, typer.Option("--baseline", help="Capture a baseline snapshot right away.")] = False,
    as_json: Annotated[bool, typer.Option("--json", help="Print the created watch as JSON.")] = False,
    provider: Annotated[Optional[str], typer.Option("--provider", "-P", help=PROVIDER_HELP)] = None,
) -> None:
    """Create a watch from a plain-language prompt — or from a starter template (--template)."""
    state = _state(ctx)
    state.use_provider(provider)
    prompt = (prompt or "").strip() or None
    if not prompt and not template:
        _fail("Nothing to watch yet", "`wakeme add` needs a description of what to watch, or --template.",
              tip=ADD_HELP_TIP)
    channels = _validate_channels(_split_csv(channel)) if channel else None
    if interval:
        parse_interval(interval)  # validate early with a friendly message
    urls = _split_csv(url)
    if template:
        tpl = get_template(template)
        if len(urls) > 1:
            raise ValueError("--template takes a single --url (create one watch per target).")
        try:
            watch = _run_async(plan_from_template(
                tpl, state.config, url=urls[0] if urls else None, prompt=prompt, interval=interval,
                channels=channels, name=name, min_urgency=min_urgency, tags=_split_csv(tag),
            ))
        except ValueError as exc:
            _fail("Template needs a target", str(exc), tip="`wakeme templates` shows every template with a ready-to-copy command.")
    else:
        if not offline:
            _warn_brain(state.config)
        try:
            watch = _run_async(plan_watch(
                prompt or "", state.config, urls=urls, interval=interval, channels=channels,
                name=name, min_urgency=min_urgency, tags=_split_csv(tag), offline=offline,
            ))
        except ValueError as exc:
            if "No target found" not in str(exc):
                raise
            _fail("Where should WakeMe look?", "Your description has no URL to watch.",
                  tip="add --url https://… (or github://owner/repo, hn://search?q=…, reddit://sub), "
                      "or pick a ready-made template: wakeme templates")
    if source_type is not None:
        watch.source_type = source_type
    state.storage.save_watch(watch)
    if as_json:
        console.print_json(watch.model_dump_json())
    else:
        console.print(_watch_panel(watch))
        _warn_unconfigured(state.config, watch.channels)
    if baseline:
        outcomes = _run_async(state.engine().run_watch(watch.id, force=True))
        console.print(_outcomes_table(outcomes))
    elif not as_json:
        console.print(Text.assemble(
            ("Next: ", "dim"), (f"wakeme run {watch.id}", "cyan"), (" to capture a baseline, or ", "dim"),
            ("wakeme daemon", "cyan"), (" to start prowling.", "dim"),
        ))


@app.command()
@friendly_errors
def templates(
    lang: Annotated[str, typer.Option("--lang", "-l", help="Description language: en | zh.")] = "en",
    as_json: Annotated[bool, typer.Option("--json", help="Output JSON.")] = False,
) -> None:
    """Browse curated starter templates — each one is a single copy-paste command."""
    items = list_templates()
    if as_json:
        console.print_json(json.dumps([t.to_dict() for t in items], ensure_ascii=False))
        return
    zh = lang.lower().startswith("zh")
    table = Table(title="🌱 Starter templates" + (" · 入门模板" if zh else ""), title_style="bold",
                  header_style="bold", title_justify="left", expand=True, pad_edge=False)
    table.add_column("Template", no_wrap=True)
    table.add_column("What it watches", overflow="fold", ratio=3, min_width=24)
    table.add_column("Target", overflow="fold", ratio=2, min_width=16)
    table.add_column("Every", justify="right", no_wrap=True)
    for tpl in items:
        what = Text.assemble((tpl.title(lang), "bold"), "\n", ((tpl.description_zh if zh else tpl.description_en), "dim"))
        target = Text(tpl.url) if not tpl.url_required else Text.assemble(
            ("your URL", "yellow"), ("\ne.g. " + short_target(tpl.url), "dim"))
        table.add_row(Text(f"{tpl.emoji} {tpl.slug}", style="bold"), what, target, tpl.interval)
    console.print(table)
    commands = Table.grid(padding=(0, 2))
    commands.add_column(style="dim", no_wrap=True)
    commands.add_column(style="bold cyan", no_wrap=True)  # never wrapped, so copy-paste stays intact
    for tpl in items:
        commands.add_row(tpl.slug, template_command(tpl))
    console.print(Text("Copy & run:", style="bold"))
    console.print(commands)
    console.print(Text.assemble(
        ("Tweak any of them: ", "dim"), ("--url", "cyan"), (" your target · ", "dim"), ("--interval 30m", "cyan"),
        (" · ", "dim"), ("--channel feishu", "cyan"), (" · or pass your own prompt as the first argument.", "dim"),
    ))


@app.command()
@friendly_errors
def init(
    ctx: typer.Context,
    config: Annotated[
        Optional[Path], typer.Option("--config", help="Where to write the config (default: ~/.wakeme/config.yaml).")
    ] = None,
    yes: Annotated[bool, typer.Option("--yes", "-y", help="No questions: write a clean default config right away.")] = False,
) -> None:
    """30-second setup wizard: pick a brain, a wake-up channel and (optionally) a starter watch."""
    from .wizard import default_config_path, run_wizard

    state = _state(ctx)
    path = (config or state.config_path or default_config_path()).expanduser()
    result = run_wizard(console, path, assume_yes=yes)
    if result is None:
        return
    answers = result.answers
    seeded: Optional[WatchSpec] = None
    if answers.starter:
        cfg = load_config(result.path, overrides={"db_path": state.db} if state.db else None)
        storage = Storage(cfg.db_path)
        try:
            seeded = _run_async(plan_from_template(get_template(answers.starter), cfg, url=answers.starter_url))
            storage.save_watch(seeded)
        finally:
            storage.close()

    grid = Table.grid(padding=(0, 2))
    grid.add_column(style="dim", no_wrap=True)
    grid.add_column(overflow="fold")
    grid.add_row("Config", Text.assemble((str(result.path), "green"), ("  (mode 600 — safe for secrets)", "dim")))
    if result.backup:
        grid.add_row("Backup", Text(str(result.backup), style="dim"))
    brain = "auto (first API key found, else offline heuristic)" if answers.provider == "auto" \
        else brain_display_name(answers.provider)
    grid.add_row("Brain", Text(brain, style="bold magenta"))
    channels = ["console", "markdown"] + ([answers.channel] if answers.channel != "terminal" else [])
    grid.add_row("Channels", ", ".join(channels))
    if seeded is not None:
        grid.add_row("Starter", Text.assemble((seeded.name, "bold"), (f"  #{seeded.id}", "cyan")))
    nxt = Table.grid(padding=(0, 2))
    nxt.add_column(style="bold cyan", no_wrap=True)
    nxt.add_column(style="dim")
    nxt.add_row("wakeme demo", "watch the noise filter work in 3 seconds")
    nxt.add_row("wakeme run" if seeded else "wakeme templates", "capture your first baseline" if seeded else "pick a ready-made watch")
    nxt.add_row("wakeme daemon", "prowl 24/7 — WakeMe stays quiet until something matters")
    nxt.add_row("wakeme ui", "open the radar dashboard")
    try:
        discovered = find_config_file()
    except FileNotFoundError:
        discovered = None
    parts: list[Any] = [grid, Text(""), Text("Next:", style="bold"), nxt]
    if discovered is None or discovered.resolve() != result.path.resolve():
        parts += [Text(""), Text.assemble(
            ("Heads-up: WakeMe won't find this file on its own — use ", "yellow"),
            (f"wakeme --config {result.path} …", "cyan"), (" or ", "yellow"),
            (f"export WAKEME_CONFIG={result.path}", "cyan"),
        )]
    console.print(Panel(Group(*parts), title="✅ You're ready!", title_align="left", border_style="green", expand=False))


@app.command("list")
@friendly_errors
def list_cmd(
    ctx: typer.Context,
    enabled_only: Annotated[bool, typer.Option("--enabled", help="Only show active watches.")] = False,
    as_json: Annotated[bool, typer.Option("--json", help="Output JSON.")] = False,
) -> None:
    """Show all watches."""
    state = _state(ctx)
    watches = state.storage.list_watches(enabled_only=enabled_only)
    counts = state.storage.alert_counts()
    if as_json:
        console.print_json(json.dumps([w.model_dump(mode="json") for w in watches], ensure_ascii=False))
        return
    if not watches:
        console.print(Panel(
            Text.assemble(
                "No watches yet. Try:\n\n",
                ("  wakeme add --template hn-ai", "cyan"), ("   (one-command starter · see `wakeme templates`)\n", "dim"),
                ("  wakeme add \"Watch https://github.com/astral-sh/uv releases daily\"\n", "cyan"),
                ("  wakeme init", "cyan"), ("   (30-second setup wizard)\n", "dim"),
                ("  wakeme demo", "cyan"), ("   (3-second offline tour)", "dim"),
            ),
            title="🔔 WakeMe", border_style="grey50", expand=False,
        ))
        return
    wide = console.width >= 130
    table = Table(title=f"🔔 {len(watches)} watch(es)", title_style="bold", header_style="bold",
                  expand=True, pad_edge=False)
    table.add_column("ID", style="cyan", no_wrap=True, min_width=8)
    table.add_column("Name", style="bold", overflow="fold", ratio=3, min_width=12)
    table.add_column("Source", no_wrap=True)
    table.add_column("Target", overflow="ellipsis", no_wrap=True, ratio=4, min_width=12)
    table.add_column("Every", justify="right", no_wrap=True)
    if wide:
        table.add_column("Channels", overflow="fold", ratio=2)
    table.add_column("State", no_wrap=True)
    table.add_column("Checked", no_wrap=True)
    table.add_column("🚨", justify="right", no_wrap=True)
    for w in watches:
        status = Text("●", style="green") if w.enabled else Text("⏸", style="yellow")
        targets = w.urls[0] + (f" (+{len(w.urls) - 1})" if len(w.urls) > 1 else "")
        n_alerts = counts.get(w.id, 0)
        row: list[Any] = [
            w.id, w.name, SOURCE_LABEL.get(w.source_type, w.source_type.value), targets,
            format_interval(w.interval_seconds),
        ]
        if wide:
            row.append(", ".join(w.channels))
        row += [status, humanize_ago(w.last_checked_at), Text(str(n_alerts), style="bold red" if n_alerts else "dim")]
        table.add_row(*row)
    console.print(table)


@app.command()
@friendly_errors
def run(
    ctx: typer.Context,
    watch_id: Annotated[Optional[str], typer.Argument(help="Watch id (or unique prefix). Omit to sweep all.")] = None,
    force: Annotated[bool, typer.Option("--force", "-f", help="Include paused watches / ignore schedule.")] = False,
    dry_run: Annotated[bool, typer.Option("--dry-run", help="Don't persist anything or send external notifications.")] = False,
    offline: Annotated[bool, typer.Option("--offline", help="Use the heuristic judge (no LLM calls).")] = False,
    due: Annotated[bool, typer.Option("--due", help="Only run watches whose interval has elapsed.")] = False,
    as_json: Annotated[bool, typer.Option("--json", help="Output JSON results.")] = False,
    provider: Annotated[Optional[str], typer.Option("--provider", "-P", help=PROVIDER_HELP)] = None,
) -> None:
    """Run one sweep across one or all watches."""
    state = _state(ctx)
    state.use_provider(provider)
    if not offline:
        _warn_brain(state.config)
    out = Console(stderr=True) if as_json else console
    engine = state.engine(out)
    if watch_id:
        outcomes = _run_async(engine.run_watch(watch_id, force=force, dry_run=dry_run, offline=offline))
    else:
        if not state.storage.list_watches():
            _fail("Nothing to run", "No watches yet.",
                  tip='wakeme templates (one-command starters) · wakeme add "…" · or wakeme demo for a tour')
        outcomes = _run_async(engine.run_all(due_only=due, force=force, dry_run=dry_run, offline=offline))
    if as_json:
        console.print_json(json.dumps([o.model_dump(mode="json") for o in outcomes], ensure_ascii=False))
        return
    if not outcomes:
        console.print("[dim]Nothing was due. Use --force to run everything now.[/dim]")
        return
    console.print(_outcomes_table(outcomes))
    saved = sum(o.tokens_saved for o in outcomes)
    used = sum(o.tokens_used for o in outcomes)
    alerts = sum(1 for o in outcomes if o.status == "alerted")
    console.print(Text.assemble(
        (f"{len(outcomes)} check(s) · ", "dim"), (f"{alerts} alert(s)", "bold red" if alerts else "dim"),
        (f" · tokens used {used:,} · L1 gate saved ~{saved:,}", "dim"),
        (" · dry-run: nothing persisted" if dry_run else "", "yellow"),
    ))
    if any(o.status == "error" for o in outcomes):
        raise typer.Exit(2)


@app.command()
@friendly_errors
def daemon(
    ctx: typer.Context,
    tick: Annotated[float, typer.Option("--tick", min=1.0, help="Seconds between scheduler ticks.")] = 15.0,
    offline: Annotated[bool, typer.Option("--offline", help="Use the heuristic judge only.")] = False,
    provider: Annotated[Optional[str], typer.Option("--provider", "-P", help=PROVIDER_HELP)] = None,
) -> None:
    """Run the 24/7 scheduler loop (Ctrl+C / SIGTERM to stop gracefully)."""
    state = _state(ctx)
    state.use_provider(provider)
    if not offline:
        _warn_brain(state.config)
    _run_async(state.engine().run_daemon(tick_seconds=tick, offline=offline))


@app.command()
@friendly_errors
def alerts(
    ctx: typer.Context,
    limit: Annotated[int, typer.Option("--limit", "-l", min=1, max=500, help="How many alerts.")] = 20,
    urgency: Annotated[Optional[str], typer.Option("--urgency", "-u", help="Minimum urgency: low|medium|high|critical.")] = None,
    watch: Annotated[Optional[str], typer.Option("--watch", "-w", help="Filter by watch id.")] = None,
    full: Annotated[bool, typer.Option("--full", help="Render full intel cards.")] = False,
    as_json: Annotated[bool, typer.Option("--json", help="Output JSON.")] = False,
) -> None:
    """Inspect recent intel briefings."""
    state = _state(ctx)
    min_urgency = Urgency.parse(urgency) if urgency else None
    watch_id = state.storage.resolve_watch(watch).id if watch else None
    records = state.storage.list_alerts(limit, watch_id=watch_id, min_urgency=min_urgency)
    if as_json:
        console.print_json(json.dumps([a.model_dump(mode="json") for a in records], ensure_ascii=False))
        return
    if not records:
        console.print("[dim]No alerts yet — silence means the L1 gate and judge are doing their job.[/dim]")
        return
    if full:
        watches = {w.id: w for w in state.storage.list_watches()}
        for record in reversed(records):
            console.print(render_intel_card(record.to_report(), watches.get(record.watch_id), alert_id=record.id))
        return
    table = Table(title=f"🚨 {len(records)} recent alert(s)", title_style="bold", header_style="bold")
    table.add_column("When", no_wrap=True, style="dim")
    table.add_column("Urgency", no_wrap=True)
    table.add_column("Title", overflow="fold", max_width=60)
    table.add_column("Watch", overflow="fold", max_width=26)
    table.add_column("Judge", no_wrap=True)
    table.add_column("ID", style="cyan", no_wrap=True)
    for record in records:
        table.add_row(
            humanize_ago(record.created_at), urgency_badge(record.urgency), record.title,
            record.watch_name, record.mode, record.id,
        )
    console.print(table)
    console.print("[dim]Tip: --full renders the complete intel cards.[/dim]")


def _kpi(label: str, value: str, style: str, hint: str = "") -> Panel:
    body = Group(Text(value, style=f"bold {style}"), Text(hint, style="dim")) if hint else Text(value, style=f"bold {style}")
    return Panel(body, title=label, title_align="left", border_style=style, width=26, padding=(0, 1))


@app.command()
@friendly_errors
def status(
    ctx: typer.Context,
    as_json: Annotated[bool, typer.Option("--json", help="Output JSON.")] = False,
) -> None:
    """Overview KPIs: watches, checks, L1 noise-blocked skips, alerts, tokens saved."""
    state = _state(ctx)
    cfg = state.config
    stats = state.storage.get_stats()
    provider = cfg.llm.resolved_provider()
    if as_json:
        console.print_json(json.dumps({"stats": stats, "config": redact_config(cfg)}, ensure_ascii=False, default=str))
        return
    kpis = [
        _kpi("Active watches", f"{stats['active_watches']}", "cyan", f"of {stats['total_watches']} total"),
        _kpi("Checks run", f"{stats['total_checks']:,}", "blue", f"{stats['errors']} errors"),
        _kpi("L1 noise blocked", f"{stats['l1_skips']:,}", "green", f"{stats['noise_filter_rate']:.0%} of comparisons · 0 tokens"),
        _kpi("L2 judgements", f"{stats['l2_invocations']:,}", "magenta", f"{stats['l2_suppressed']} judged noise"),
        _kpi("Alerts triggered", f"{stats['alerts_triggered']:,}", "red",
             " ".join(f"{k}:{v}" for k, v in sorted(stats["alerts_by_urgency"].items())) or "—"),
        _kpi("Tokens saved (est.)", f"~{stats['estimated_tokens_saved']:,}", "green", f"{stats['tokens_used']:,} tokens used"),
    ]
    console.print(Panel(Columns(kpis, equal=True, expand=False), title="🔔 WakeMe status", title_align="left",
                        border_style="bright_blue"))
    info = Table.grid(padding=(0, 2))
    info.add_column(style="dim")
    info.add_column()
    if provider == "none":
        judge = Text("heuristic (offline) — set an API key or pick a local CLI; see `wakeme providers`",
                     style="yellow")
    elif is_cli_provider(provider):
        judge = Text(f"local CLI · {provider} · 0 API keys", style="magenta")
    else:
        judge = Text(f"LLM · {provider} · {cfg.llm.active_model}", style="magenta")
    info.add_row("Judge", judge)
    info.add_row("Database", cfg.db_path)
    info.add_row("Config file", cfg.config_path or "— (defaults + env)")
    info.add_row("Channels ready", ", ".join(cfg.channels.configured_channels()))
    info.add_row("Briefings dir", cfg.channels.markdown_dir)
    info.add_row("Last run", humanize_ago(_parse_dt(stats.get("last_run_at"))))
    console.print(info)


def _parse_dt(value: Optional[str]) -> Any:
    from .utils import from_iso

    return from_iso(value)


@app.command()
@friendly_errors
def demo(
    ctx: typer.Context,
    fast: Annotated[bool, typer.Option("--fast", help="No dramatic pauses.")] = False,
    llm: Annotated[bool, typer.Option("--llm", help="Use your configured LLM for the L2 judge (default: offline heuristic).")] = False,
) -> None:
    """Self-contained 3-step live demo: baseline → noise (L1 blocks it) → real price drop + release (L2 alert)."""
    state = _state(ctx)
    config = state.config
    if llm and not config.llm.enabled:
        err_console.print("[yellow]No LLM configured — running the demo with the heuristic judge.[/yellow]")
    # The demo builds its own sandboxed engine + database; your real watchlist is never touched.
    result = _run_async(run_demo(console, config, pace=0 if fast else 0.6, offline=not llm))
    if not result.get("l1_blocked") or result.get("steps", [None])[-1] != "alerted":
        raise typer.Exit(1)


def _running_wakeme(url: str) -> bool:
    """Is a WakeMe dashboard already answering at ``url``? (Never goes through a proxy.)"""
    import urllib.request

    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(f"{url}/api/health", timeout=1.0) as resp:
            data = json.load(resp)
        return isinstance(data, dict) and data.get("status") == "ok" and "version" in data
    except (OSError, ValueError):
        return False


def _open_when_ready(url: str, timeout: float = 20.0) -> None:
    """Open the default browser as soon as the server answers (runs in a daemon thread)."""
    import time
    import webbrowser

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if _running_wakeme(url):
            webbrowser.open(url)
            return
        time.sleep(0.25)


@app.command()
@friendly_errors
def ui(
    ctx: typer.Context,
    host: Annotated[str, typer.Option("--host", help="Bind address.")] = "127.0.0.1",
    port: Annotated[int, typer.Option("--port", "-p", help="Port.")] = 8765,
    open_browser: Annotated[bool, typer.Option("--open", help="Open the dashboard in your browser.")] = False,
) -> None:
    """Launch the Radar Command Center web UI (⚙ Settings inside: brain, CLI logins, channels)."""
    state = _state(ctx)
    browse_host = {"0.0.0.0": "127.0.0.1", "::": "[::1]"}.get(host, f"[{host}]" if ":" in host else host)
    browse_url = f"http://{browse_host}:{port}"
    if open_browser and _running_wakeme(browse_url):
        import webbrowser

        console.print(f"🔔 WakeMe is already running → {browse_url}")
        webbrowser.open(browse_url)
        return
    try:
        import uvicorn

        from .web import app as web_app_module  # lazy: Phase 2 plugs in here
    except ImportError as exc:
        _fail(
            "Web UI unavailable",
            "The Radar Command Center (wakeme.web.app) is not installed in this build yet.\n"
            f"Details: {exc}",
        )
        return
    factory = getattr(web_app_module, "create_app", None)
    asgi = factory(state.config) if callable(factory) else getattr(web_app_module, "app", None)
    if asgi is None:
        _fail("Web UI unavailable", "wakeme.web.app exposes neither create_app() nor app.")
    console.print(Text.assemble(("🔔 Radar Command Center → ", "bold"), (f"http://{host}:{port}", "underline cyan"),
                                ("   (new here? click ▶ Try Live Demo)", "dim")))
    if open_browser:
        import threading

        threading.Thread(target=_open_when_ready, args=(browse_url,), daemon=True).start()
    uvicorn.run(asgi, host=host, port=port, log_level="info")


_REGION_STYLE = {"Global": "blue", "China": "red", "Local": "green"}
_API_STATUS = {
    "ready": ("✔ Ready", "bold green"),
    "not_configured": ("✖ Not configured", "dim"),
    "no_key_needed": ("◌ No key", "cyan"),
}


@app.command()
@friendly_errors
def providers(
    ctx: typer.Context,
    as_json: Annotated[bool, typer.Option("--json", help="Output JSON (no secret values, just availability).")] = False,
) -> None:
    """Diagnose LLM brains: the active one, every API preset, and every local AI CLI on your PATH."""
    state = _state(ctx)
    report = detect_available_providers(state.config)
    if as_json:
        console.print_json(json.dumps(report.to_dict(), ensure_ascii=False))
        return
    active = report.active

    brain = Table.grid(padding=(0, 2))
    brain.add_column(style="dim", no_wrap=True)
    brain.add_column(overflow="fold")
    if active.mode == "heuristic":
        brain.add_row("Provider", Text("none → offline heuristic judge", style="bold yellow"))
    else:
        brain.add_row("Provider", Text(active.provider, style="bold magenta"))
    mode_label = {
        "api": "HTTP API",
        "cli": "Local AI CLI (zero API key · uses your logged-in subscription)",
        "heuristic": "Heuristic (offline, 0 tokens)",
    }[active.mode]
    brain.add_row("Mode", mode_label)
    brain.add_row("Requested", f"{active.requested} (via --provider / WAKEME_LLM_PROVIDER / llm.provider)")
    if active.mode == "api":
        brain.add_row("Model", Text(active.model or "—", style="cyan"))
        brain.add_row("Base URL", active.base_url or "—")
    elif active.mode == "cli":
        found = Text("found in PATH", style="green") if active.binary_found else Text("NOT in PATH", style="bold red")
        brain.add_row("Binary", Text.assemble((active.binary or "—", "cyan"), " · ", found))
        brain.add_row("Command", " ".join(active.command))
        brain.add_row("Timeout", f"{state.config.llm.cli_timeout_seconds:g}s")
    brain.add_row("CLI auto-fallback", "on" if active.allow_cli_auto else "off (set WAKEME_CLI_AUTO=1 to opt in)")
    if active.warning:
        brain.add_row("Warning", Text(active.warning, style="yellow"))
    console.print(Panel(brain, title="🧠 Active brain", title_align="left",
                        border_style="yellow" if active.warning or active.mode == "heuristic" else "magenta",
                        expand=False))

    api = Table(title="🌐 HTTP API presets (one env var each)", title_style="bold", header_style="bold",
                title_justify="left")
    api.add_column("Name", style="bold", no_wrap=True)
    api.add_column("Region / Brand", overflow="fold")
    api.add_column("Env var", overflow="fold")
    api.add_column("Default model", overflow="fold")
    api.add_column("Status", overflow="fold")
    for row in report.api:
        label, style = _API_STATUS[row.status]
        name = Text(row.name + (" ◀" if row.active else ""), style="bold magenta" if row.active else "bold")
        region = Text.assemble((row.region, _REGION_STYLE.get(row.region, "")), " · ", row.label)
        env_var = Text("\n".join(row.env_vars)) if row.env_vars else Text("— (no key)", style="dim")
        api.add_row(name, region, env_var, Text(row.default_model, style="cyan"), Text(label, style=style))
    console.print(api)

    cli_table = Table(title="💻 Local AI CLIs (zero API key — reuse your logged-in subscription)", title_style="bold",
                      header_style="bold", title_justify="left")
    cli_table.add_column("Name", style="bold", no_wrap=True)
    cli_table.add_column("Tool", overflow="fold")
    cli_table.add_column("Binary", no_wrap=True)
    cli_table.add_column("In PATH", no_wrap=True)
    cli_table.add_column("Try it", overflow="fold")
    for row in report.cli:
        name = Text(row.name + (" ◀" if row.active else ""), style="bold magenta" if row.active else "bold")
        tool = Text.assemble(row.label, (f" · {row.vendor}", "dim"))
        detected = Text("✔ Yes", style="bold green") if row.detected else Text("✖ No", style="dim")
        if row.detected:
            hint = Text(row.hint, style="cyan")
        elif row.name == "custom-cli" and not row.command:
            hint = Text(row.install_hint, style="dim")
        else:
            hint = Text(f"install: {row.install_hint}", style="dim")
        cli_table.add_row(name, tool, Text(row.binary or "—", style="cyan"), detected, hint)
    console.print(cli_table)
    console.print(Text.assemble(
        ("Switch brains in one flag: ", "dim"), ("wakeme --provider deepseek run", "cyan"), ("  ·  ", "dim"),
        ("wakeme --provider claude-cli run", "cyan"), ("  ·  ", "dim"),
        ("WAKEME_LLM_PROVIDER=qwen-cli wakeme run", "cyan"),
    ))


@app.command()
def mcp(ctx: typer.Context) -> None:
    """Start the stdio MCP server (for Claude Code, Cursor, and other MCP clients)."""
    from .mcp_server import MCPServer, serve_stdio

    state = _state(ctx)
    server = MCPServer(state.config, state.storage)
    try:
        asyncio.run(serve_stdio(server))
    except KeyboardInterrupt:
        pass


def _entry_to_watch(entry: dict[str, Any], config: AppConfig, offline: bool) -> WatchSpec:
    data = dict(entry)
    if "interval" in data and "interval_seconds" not in data:
        data["interval_seconds"] = parse_interval(data.pop("interval"))
    else:
        data.pop("interval", None)
    if "intent" in data and "prompt" not in data:
        data["prompt"] = data.pop("intent")
    for key in ("url", "target"):
        if key in data and "urls" not in data:
            data["urls"] = [data.pop(key)]
    if not data.get("urls") or not data.get("name"):
        if not data.get("prompt"):
            raise ValueError(f"Watch entry needs 'urls' + 'name' or a 'prompt': {entry}")
        planned = asyncio.run(plan_watch(
            data["prompt"], config, urls=data.get("urls"), name=data.get("name"), offline=offline,
            interval=data.get("interval_seconds"), channels=data.get("channels"),
            min_urgency=data.get("min_urgency"), tags=data.get("tags"),
        ))
        merged = planned.model_dump()
        merged.update({k: v for k, v in data.items() if v not in (None, [], {})})
        data = merged
    data["urls"] = [normalize_target(u) for u in data.get("urls", [])]
    if not data.get("keywords") and data.get("prompt"):
        data["keywords"] = extract_intent_terms(data["prompt"])[:10]
    if "source_type" not in data and data["urls"]:
        data["source_type"] = detect_source_type(data["urls"][0])
    data.setdefault("channels", list(config.default_channels))
    data.setdefault("interval_seconds", config.default_interval_seconds)
    return WatchSpec.model_validate(data)


@app.command("import")
@friendly_errors
def import_cmd(
    ctx: typer.Context,
    file: Annotated[Path, typer.Argument(help="YAML watchlist (see examples/watches.example.yaml).", exists=True, dir_okay=False)],
    offline: Annotated[bool, typer.Option("--offline", help="Heuristic planning only for prompt-only entries.")] = False,
    dry_run: Annotated[bool, typer.Option("--dry-run", help="Validate and show, but don't save.")] = False,
) -> None:
    """Import a shareable YAML watchlist (idempotent: same id/name updates in place)."""
    state = _state(ctx)
    raw = yaml.safe_load(file.read_text(encoding="utf-8")) or {}
    entries = raw.get("watches", []) if isinstance(raw, dict) else raw
    if not isinstance(entries, list) or not entries:
        raise ValueError(f"{file} contains no `watches:` list")
    existing_by_name = {w.name.lower(): w for w in state.storage.list_watches()}
    table = Table(title=f"Import from {file.name}", header_style="bold")
    table.add_column("Action")
    table.add_column("ID", style="cyan")
    table.add_column("Name", style="bold")
    table.add_column("Source")
    table.add_column("Every", justify="right")
    table.add_column("Targets", overflow="fold", max_width=50)
    created = updated = 0
    for idx, entry in enumerate(entries, start=1):
        if not isinstance(entry, dict):
            raise ValueError(f"Entry #{idx} must be a mapping")
        watch = _entry_to_watch(entry, state.config, offline)
        prior = state.storage.get_watch(watch.id) if "id" in entry else existing_by_name.get(watch.name.lower())
        action = "created"
        if prior is not None:
            watch = watch.model_copy(update={
                "id": prior.id, "created_at": prior.created_at,
                "last_checked_at": prior.last_checked_at, "updated_at": utcnow(),
            })
            action = "updated"
        if not dry_run:
            state.storage.save_watch(watch)
        created += action == "created"
        updated += action == "updated"
        table.add_row(
            Text(action, style="green" if action == "created" else "yellow"), watch.id, watch.name,
            watch.source_type.value, format_interval(watch.interval_seconds), "\n".join(watch.urls),
        )
    console.print(table)
    suffix = " (dry-run, nothing saved)" if dry_run else ""
    console.print(f"[bold]{created}[/bold] created · [bold]{updated}[/bold] updated{suffix}")


@app.command()
@friendly_errors
def export(
    ctx: typer.Context,
    file: Annotated[str, typer.Argument(help="Output YAML path, or '-' for stdout.")] = "-",
) -> None:
    """Export all watches as a shareable YAML watchlist."""
    state = _state(ctx)
    watches = []
    for w in state.storage.list_watches():
        data = w.model_dump(mode="json", exclude={"created_at", "updated_at", "last_checked_at", "interval_seconds"})
        ordered = {
            "id": data.pop("id"),
            "name": data.pop("name"),
            "prompt": data.pop("prompt"),
            "urls": data.pop("urls"),
            "source_type": data.pop("source_type"),
            "interval": format_interval(w.interval_seconds),
            **data,
        }
        if not ordered.get("headers"):
            ordered.pop("headers", None)
        watches.append(ordered)
    doc = {"version": 1, "exported_at": utcnow().isoformat(timespec="seconds"), "watches": watches}
    text = yaml.safe_dump(doc, sort_keys=False, allow_unicode=True, width=100)
    if file == "-":
        sys.stdout.write(text)
        return
    path = Path(file).expanduser()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    console.print(f"📦 Exported [bold]{len(watches)}[/bold] watch(es) → [cyan]{path}[/cyan]")


@app.command()
@friendly_errors
def remove(
    ctx: typer.Context,
    watch_id: Annotated[str, typer.Argument(help="Watch id (or unique prefix).")],
    yes: Annotated[bool, typer.Option("--yes", "-y", help="Skip confirmation.")] = False,
) -> None:
    """Delete a watch (and its snapshots / run history; alerts are kept)."""
    state = _state(ctx)
    watch = state.storage.resolve_watch(watch_id)
    if not yes and not typer.confirm(f"Delete watch '{watch.name}' ({watch.id})?", default=False):
        raise typer.Abort()
    state.storage.delete_watch(watch.id)
    console.print(f"🗑  Removed [bold]{watch.name}[/bold] ([cyan]{watch.id}[/cyan])")


@app.command()
@friendly_errors
def pause(ctx: typer.Context, watch_id: Annotated[str, typer.Argument(help="Watch id (or unique prefix).")]) -> None:
    """Pause a watch (the daemon skips it)."""
    state = _state(ctx)
    watch = state.storage.update_watch(state.storage.resolve_watch(watch_id).id, enabled=False)
    console.print(f"⏸  Paused [bold]{watch.name}[/bold] ([cyan]{watch.id}[/cyan])")


@app.command()
@friendly_errors
def resume(ctx: typer.Context, watch_id: Annotated[str, typer.Argument(help="Watch id (or unique prefix).")]) -> None:
    """Resume a paused watch."""
    state = _state(ctx)
    watch = state.storage.update_watch(state.storage.resolve_watch(watch_id).id, enabled=True)
    console.print(f"▶  Resumed [bold]{watch.name}[/bold] ([cyan]{watch.id}[/cyan])")


def main() -> None:
    app()


if __name__ == "__main__":
    main()
