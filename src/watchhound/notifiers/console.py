"""Rich terminal intel briefing card."""

from __future__ import annotations

from rich.console import Console, Group
from rich.panel import Panel
from rich.rule import Rule
from rich.table import Table
from rich.text import Text

from ..models import IntelReport, Urgency, WatchSpec
from ..utils import truncate

__all__ = ["ConsoleNotifier", "render_intel_card", "urgency_badge", "URGENCY_STYLES"]

#: urgency -> (badge style, border colour, emoji)
URGENCY_STYLES: dict[Urgency, tuple[str, str, str]] = {
    Urgency.CRITICAL: ("bold white on red", "red", "🚨"),
    Urgency.HIGH: ("bold white on dark_orange", "dark_orange", "🔥"),
    Urgency.MEDIUM: ("bold black on yellow", "yellow", "⚠️ "),
    Urgency.LOW: ("bold black on cyan", "cyan", "ℹ️ "),
    Urgency.NONE: ("bold white on grey37", "grey37", "·"),
}


def urgency_badge(urgency: Urgency) -> Text:
    style, _, _ = URGENCY_STYLES[urgency]
    return Text(f" {urgency.value.upper()} ", style=style)


def render_intel_card(report: IntelReport, watch: WatchSpec | None = None, *, alert_id: str | None = None) -> Panel:
    """Build the signature Watchhound intel briefing card."""
    _, border, emoji = URGENCY_STYLES[report.urgency]

    header = Text.assemble(urgency_badge(report.urgency), "  ", (report.title, "bold"))

    meta = Table.grid(padding=(0, 1))
    meta.add_column(style="dim", no_wrap=True)
    meta.add_column(overflow="fold")
    if watch is not None:
        meta.add_row("Watch", Text.assemble((watch.name, "bold"), (f"  #{watch.id}", "dim")))
    if report.source_url:
        meta.add_row("Source", Text(report.source_url, style="underline blue"))
    engine = "LLM judge" if report.mode == "llm" else "heuristic judge (0 tokens)"
    tokens = f" · {report.tokens_used:,} tokens" if report.mode == "llm" else ""
    meta.add_row("Judge", Text(f"{engine}{tokens}" + (f" · alert {alert_id}" if alert_id else "")))

    def section(label: str, body: str, style: str) -> Group:
        return Group(Text(label, style=f"bold {style}"), Text(body or "—"))

    parts: list = [header, Text(""), meta, Rule(style="grey30")]
    parts.append(section("📌 Summary", report.summary, "white"))
    parts.append(Text(""))
    parts.append(section("🎯 Why it matters", report.why_it_matters, border))
    parts.append(Text(""))
    parts.append(section("⚡ Recommended action", report.recommended_action, "green"))
    if report.evidence:
        parts.append(Text(""))
        parts.append(Text("🔎 Evidence", style="bold magenta"))
        for quote in report.evidence[:5]:
            q = truncate(quote, 220)
            style = "green" if q.startswith("+") else "red" if q.startswith(("−", "-")) else "italic"
            parts.append(Text.assemble(("  ▌ ", "magenta"), (q, style)))

    return Panel(
        Group(*parts),
        title=Text(f"{emoji} WATCHHOUND INTEL BRIEFING", style=f"bold {border}"),
        title_align="left",
        subtitle=Text("only wakes you up when it matters", style="dim"),
        subtitle_align="right",
        border_style=border,
        padding=(1, 2),
    )


class ConsoleNotifier:
    name = "console"

    def __init__(self, console: Console | None = None) -> None:
        self.console = console or Console()

    async def send(self, report: IntelReport, watch: WatchSpec | None = None, *, alert_id: str | None = None) -> str:
        self.console.print(render_intel_card(report, watch, alert_id=alert_id))
        return "ok"
