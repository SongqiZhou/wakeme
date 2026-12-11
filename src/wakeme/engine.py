"""WatchEngine — orchestrates fetch → L1 diff gate → L2 judge → alert → notify."""

from __future__ import annotations

import asyncio
import io
import signal
import tempfile
import time
from pathlib import Path
from typing import Any, Awaitable, Callable

import httpx
from rich.console import Console, Group
from rich.panel import Panel
from rich.rule import Rule
from rich.syntax import Syntax
from rich.table import Table
from rich.text import Text

from .config import load_config
from .diff_engine import compute_diff, fingerprint, normalize_text
from .fetchers import FetchError, FetchResult, detect_source_type, fetch_url
from .judge import IntelJudge
from .models import (
    AlertRecord,
    AppConfig,
    CheckOutcome,
    RunLog,
    Snapshot,
    SourceType,
    Urgency,
    WatchSpec,
)
from .notifiers import NotifierDispatcher, render_intel_card
from .planner import HeuristicPlanner
from .storage import Storage
from .utils import estimate_judge_tokens, format_interval, truncate, utcnow

__all__ = ["WatchEngine", "FetchFunc", "run_demo"]

#: How much of the triggering diff is kept with an alert, for follow-up questions.
ALERT_DIFF_CHARS = 4000

FetchFunc = Callable[[str, SourceType, dict[str, str]], Awaitable[FetchResult]]


class WatchEngine:
    """The heart of WakeMe.

    ``fetch_func`` can be injected for tests (``async (url, source_type, headers) -> FetchResult``).
    """

    def __init__(
        self,
        config: AppConfig | None = None,
        storage: Storage | None = None,
        *,
        console: Console | None = None,
        dispatcher: NotifierDispatcher | None = None,
        judge: IntelJudge | None = None,
        http_client: httpx.AsyncClient | None = None,
        fetch_func: FetchFunc | None = None,
    ) -> None:
        self.config = config or load_config()
        self.storage = storage or Storage(self.config.db_path)
        self.console = console or Console()
        self.http_client = http_client
        self.dispatcher = dispatcher or NotifierDispatcher(self.config, console=self.console, client=http_client)
        self.judge = judge or IntelJudge(self.config)
        self._fetch_func = fetch_func
        self._stop_event: asyncio.Event | None = None

    def reconfigured(self, config: AppConfig) -> "WatchEngine":
        """A new engine using ``config`` with this one's storage, console and HTTP plumbing.

        Used for hot-reload: sweeps already in flight finish on the old engine, undisturbed.
        """
        return WatchEngine(
            config, self.storage, console=self.console, http_client=self.http_client, fetch_func=self._fetch_func,
        )

    # ------------------------------------------------------------------ fetch
    @staticmethod
    def source_for(watch: WatchSpec, url: str) -> SourceType:
        detected = detect_source_type(url)
        if detected != SourceType.WEB:
            return detected
        return SourceType.RSS if watch.source_type == SourceType.RSS else SourceType.WEB

    async def _fetch(self, watch: WatchSpec, url: str) -> FetchResult:
        source_type = self.source_for(watch, url)
        if self._fetch_func is not None:
            return await self._fetch_func(url, source_type, dict(watch.headers))
        return await fetch_url(
            url,
            source_type,
            timeout=self.config.request_timeout,
            max_bytes=self.config.max_response_bytes,
            user_agent=self.config.user_agent,
            headers=watch.headers,
            client=self.http_client,
            x_config=self.config.x,
        )

    # ------------------------------------------------------------------ check
    async def check_url(
        self, watch: WatchSpec, url: str, *, dry_run: bool = False, offline: bool = False,
    ) -> CheckOutcome:
        """Run the full funnel for one URL of one watch."""
        started = utcnow()
        t0 = time.perf_counter()
        run = RunLog(watch_id=watch.id, url=url, started_at=started)
        outcome = CheckOutcome(watch_id=watch.id, watch_name=watch.name, url=url, status="no_change")
        try:
            result = await self._fetch(watch, url)
            normalized = normalize_text(result.raw_text)
            new_hash = fingerprint(normalized)
            previous = self.storage.get_latest_snapshot(watch.id, url)
            snapshot = Snapshot(
                watch_id=watch.id,
                url=url,
                content_hash=new_hash,
                raw_excerpt=truncate(result.raw_text, 4000),
                normalized_text=normalized,
                metadata={
                    "title": result.title,
                    "status_code": result.status_code,
                    "source_type": result.source_type.value,
                    **{k: v for k, v in result.metadata.items() if k in (
                        "prices", "versions", "latest_version", "latest_tag", "item_count", "bytes",
                        "content_type", "final_url", "repo", "feed_format", "mode", "query",
                    )},
                },
                fetched_at=result.fetched_at,
            )

            if previous is None:
                outcome.status = run.status = "baseline"
                outcome.diff = compute_diff(None, normalized, already_normalized=True)
                if not dry_run:
                    self.storage.save_snapshot(snapshot)
                return outcome

            diff = compute_diff(previous.normalized_text, normalized, already_normalized=True)
            outcome.diff = diff
            if not diff.changed:
                # ---- L1 gate: nothing meaningful changed => 0 LLM tokens.
                saved = estimate_judge_tokens(normalized[: self.config.llm.max_diff_chars])
                outcome.status = run.status = "no_change"
                outcome.tokens_saved = run.tokens_saved = saved
                return outcome

            # ---- L1 passed => L2 judge
            run.l1_changed = True
            run.change_ratio = diff.change_ratio
            report = await self.judge.judge(watch, diff, url=url, title=result.title, offline=offline)
            run.l2_invoked = True
            outcome.report = report
            outcome.tokens_used = run.tokens_used = report.tokens_used
            if not dry_run:
                self.storage.save_snapshot(snapshot)
                self.storage.prune_snapshots(watch.id, url, keep=self.config.snapshot_retention)

            if report.should_alert and report.urgency >= max(watch.min_urgency, Urgency.LOW):
                outcome.status = run.status = "alerted"
                if dry_run:
                    outcome.deliveries = await self.dispatcher.dispatch(report, watch, ["console"])
                else:
                    alert = AlertRecord.from_report(
                        watch, report, diff_snippet=truncate(diff.unified_diff, ALERT_DIFF_CHARS))
                    self.storage.add_alert(alert)
                    outcome.alert_id = run.alert_id = alert.id
                    outcome.deliveries = await self.dispatcher.dispatch(report, watch, alert_id=alert.id)
                    alert.channels = outcome.deliveries
                    self.storage.update_alert_channels(alert.id, outcome.deliveries)
            else:
                outcome.status = run.status = "suppressed"
            return outcome
        except FetchError as exc:
            outcome.status = run.status = "error"
            outcome.error = run.error = str(exc)
            return outcome
        except Exception as exc:  # noqa: BLE001 — record, never crash the sweep
            outcome.status = run.status = "error"
            outcome.error = run.error = f"{type(exc).__name__}: {exc}"
            return outcome
        finally:
            elapsed = int((time.perf_counter() - t0) * 1000)
            outcome.duration_ms = run.duration_ms = elapsed
            run.finished_at = utcnow()
            if not dry_run:
                try:
                    self.storage.add_run(run)
                except Exception:  # noqa: BLE001
                    pass

    # -------------------------------------------------------------- runners
    async def run_watch(
        self,
        watch_id: str,
        force: bool = False,
        dry_run: bool = False,
        offline: bool = False,
    ) -> list[CheckOutcome]:
        """Check every URL of one watch. ``force`` also runs disabled watches."""
        watch = self.storage.resolve_watch(watch_id)
        if not watch.enabled and not force:
            return [CheckOutcome(watch_id=watch.id, watch_name=watch.name, url=u, status="skipped",
                                 error="watch is paused (use --force)") for u in watch.urls]
        outcomes: list[CheckOutcome] = []
        for url in watch.urls:
            outcomes.append(await self.check_url(watch, url, dry_run=dry_run, offline=offline))
        if not dry_run:
            self.storage.touch_watch(watch.id)
        return outcomes

    async def run_all(
        self,
        due_only: bool = False,
        force: bool = False,
        dry_run: bool = False,
        offline: bool = False,
    ) -> list[CheckOutcome]:
        """Sweep all enabled watches concurrently (bounded by ``max_concurrency``, default 5)."""
        watches = self.storage.list_watches(enabled_only=not force)
        if due_only and not force:
            now = utcnow()
            watches = [w for w in watches if w.is_due(now)]
        semaphore = asyncio.Semaphore(self.config.max_concurrency)

        async def _one(w: WatchSpec) -> list[CheckOutcome]:
            async with semaphore:
                return await self.run_watch(w.id, force=True, dry_run=dry_run, offline=offline)

        results = await asyncio.gather(*(_one(w) for w in watches))
        return [o for group in results for o in group]

    def stop(self) -> None:
        if self._stop_event is not None:
            self._stop_event.set()

    async def run_daemon(
        self,
        tick_seconds: float = 15,
        *,
        offline: bool = False,
        max_ticks: int | None = None,
        quiet: bool = False,
    ) -> int:
        """24/7 scheduler loop. Graceful shutdown on SIGINT/SIGTERM. Returns ticks executed."""
        self._stop_event = stop = asyncio.Event()
        loop = asyncio.get_running_loop()
        installed: list[signal.Signals] = []
        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                loop.add_signal_handler(sig, stop.set)
                installed.append(sig)
            except (NotImplementedError, RuntimeError, ValueError):
                pass  # Windows / non-main thread: rely on KeyboardInterrupt
        ticks = 0
        if not quiet:
            watches = self.storage.list_watches(enabled_only=True)
            self.console.print(Panel(
                Text.assemble(
                    ("🔔 WakeMe daemon online\n", "bold green"),
                    (f"{len(watches)} active watch(es) · tick every {tick_seconds:g}s · "
                     f"judge: {self.judge.mode if not offline else 'heuristic'} · Ctrl+C to stop", "dim"),
                ),
                border_style="green",
            ))
        try:
            while not stop.is_set():
                tick_started = time.perf_counter()
                outcomes = await self.run_all(due_only=True, offline=offline)
                ticks += 1
                if not quiet and outcomes:
                    self.console.print(self._tick_line(outcomes, time.perf_counter() - tick_started))
                if max_ticks is not None and ticks >= max_ticks:
                    break
                try:
                    await asyncio.wait_for(stop.wait(), timeout=tick_seconds)
                except asyncio.TimeoutError:
                    pass
        finally:
            for sig in installed:
                loop.remove_signal_handler(sig)
            self._stop_event = None
            if not quiet:
                self.console.print("[dim]🔔 WakeMe daemon stopped cleanly.[/dim]")
        return ticks

    @staticmethod
    def _tick_line(outcomes: list[CheckOutcome], seconds: float) -> Text:
        counts: dict[str, int] = {}
        for o in outcomes:
            counts[o.status] = counts.get(o.status, 0) + 1
        saved = sum(o.tokens_saved for o in outcomes)
        used = sum(o.tokens_used for o in outcomes)
        return Text.assemble(
            (f"[{utcnow():%H:%M:%S}] ", "dim"),
            (f"checked {len(outcomes)} target(s) in {seconds:.1f}s · ", ""),
            (f"{counts.get('no_change', 0)} L1-blocked ", "green"),
            (f"{counts.get('suppressed', 0)} judged-noise ", "yellow"),
            (f"{counts.get('alerted', 0)} alerts ", "bold red" if counts.get("alerted") else "dim"),
            (f"{counts.get('baseline', 0)} baselines ", "cyan"),
            (f"{counts.get('error', 0)} errors ", "red" if counts.get("error") else "dim"),
            (f"· tokens used {used:,} · saved ~{saved:,}", "dim"),
        )

    # ------------------------------------------------------------------- demo
    async def run_demo(self, *, pace: float = 0.8, offline: bool = True) -> dict[str, Any]:
        """Self-contained 3-step simulation in a throwaway sandbox (never touches your DB)."""
        return await run_demo(self.console, self.config, pace=pace, offline=offline)


# ============================================================================ demo
_DEMO_CSS = "body{font-family:system-ui}.plan{display:inline-block;padding:1rem}"


def _demo_page(
    *,
    updated: str,
    viewers: str,
    rendered_ago: str,
    csrf: str,
    banner: str,
    year: str,
    pro_price: str,
    pro_features: str,
    changelog: list[tuple[str, str]],
    hero_note: str = "",
) -> str:
    entries = "\n".join(
        f'      <article><h3>{title}</h3><p>{body}</p></article>' for title, body in changelog
    )
    note = f'\n    <p class="announcement"><strong>{hero_note}</strong></p>' if hero_note else ""
    return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <title>Acme Cloud — Pricing &amp; Changelog</title>
  <meta name="description" content="Acme Cloud plans and product updates">
  <style>{_DEMO_CSS}</style>
  <script>window.__CSRF__ = "{csrf}"; window.__BUILD__ = "{csrf[::-1]}";</script>
</head>
<body>
  <nav><a href="/">Home</a> <a href="/pricing">Pricing</a> <a href="/blog">Blog</a></nav>
  <div class="promo-banner">{banner}</div>
  <main>
    <h1>Acme Cloud Pricing</h1>{note}
    <p class="updated">Last updated: {updated} UTC</p>
    <section id="plans">
      <div class="plan"><h2>Starter</h2><p class="price">$19/mo</p>
        <ul><li>3 projects</li><li>Community support</li></ul></div>
      <div class="plan"><h2>Pro</h2><p class="price">{pro_price}/mo</p>
        <ul><li>{pro_features}</li><li>Priority support</li></ul></div>
      <div class="plan"><h2>Enterprise</h2><p class="price">Contact sales</p></div>
    </section>
    <section id="changelog">
      <h2>Changelog</h2>
{entries}
    </section>
    <p class="meta">{viewers} people are viewing this page · rendered {rendered_ago} ago</p>
    <form><input type="hidden" name="csrf_token" value="{csrf}"></form>
  </main>
  <footer>© {year} Acme Cloud Inc. All rights reserved. <a href="/privacy">Privacy</a></footer>
</body>
</html>
"""


_BASE_CHANGELOG = [
    ("v1.4.2 — Bug fixes", "Fixed dashboard latency spikes on large workspaces."),
    ("v1.4.1 — Minor improvements", "Faster CSV export and a refreshed settings page."),
]

#: The three page states of the demo: baseline → 7 pure-noise mutations → a real competitor move.
_DEMO_PAGES: tuple[dict[str, Any], ...] = (
    dict(
        updated="2026-12-12 01:40:00", viewers="1,204", rendered_ago="3 minutes",
        csrf="a9F3kQ7zL2mX8pR4tV6wY1bN5cD0eH3j", banner="🎉 Spring promo ends soon!",
        year="2025", pro_price="$99", pro_features="Unlimited projects", changelog=_BASE_CHANGELOG,
    ),
    dict(
        updated="2026-12-12 09:15:27", viewers="3,871", rendered_ago="12 seconds",
        csrf="Zx81PqL0vB7nM3kJ9hG5fD2sA6wE4rT1", banner="  🎉   Spring  promo ends   soon!  ",
        year="2026", pro_price="$99", pro_features="Unlimited    projects", changelog=_BASE_CHANGELOG,
    ),
    dict(
        updated="2026-12-12 14:02:11", viewers="9,442", rendered_ago="1 minute",
        csrf="Qm5Tz8Lk2Vn7Bc4Xr1Wy9Pd6Hs3Jf0Ga", banner="🚀 Acme Cloud 2.0 is here!",
        year="2026", pro_price="$49",
        pro_features="Unlimited projects + serverless branching",
        hero_note="Price drop: Pro is now $49/mo — 50% off for every team.",
        changelog=[
            ("v2.0.0 — Major release: Acme Cloud 2.0",
             "Launched serverless branching, 3x faster queries and a new usage-based billing engine. "
             "Breaking change: legacy v1 REST endpoints are deprecated."),
            *_BASE_CHANGELOG,
        ],
    ),
)


def _demo_prompt(page: Path) -> str:
    return (
        f"Watch competitor Acme Cloud at {page.as_uri()} — alert me on price drops or "
        "major new releases, every 30 minutes, and keep a markdown briefing"
    )


def _signals_text(sig: dict[str, Any]) -> Text:
    parts: list[tuple[str, str]] = []
    for c in (sig.get("price_changes") or [])[:3]:
        parts.append((f"💲 price {c['old_raw']} → {c['new_raw']} ({c['pct']:+.1f}%)  ", "bold magenta"))
    if sig.get("version_bump"):
        parts.append((
            f"🏷  version {sig.get('latest_version_before')} → {sig.get('latest_version_after')} "
            f"({sig['version_bump']})  ", "bold cyan",
        ))
    if sig.get("new_items"):
        parts.append((f"🆕 {len(sig['new_items'])} new item(s)  ", "bold green"))
    return Text.assemble(*parts) if parts else Text("no structured signals", style="dim")


async def run_demo(
    console: Console | None = None,
    base_config: AppConfig | None = None,
    *,
    pace: float = 0.8,
    offline: bool = True,
) -> dict[str, Any]:
    """Run the 3-step funnel demo in a temporary sandbox (own DB, own briefings dir)."""
    console = console or Console()
    base_config = base_config or AppConfig()
    async def beat(mult: float = 1.0) -> None:
        if pace > 0:
            await asyncio.sleep(pace * mult)

    with tempfile.TemporaryDirectory(prefix="wakeme-demo-") as tmp:
        sandbox = Path(tmp)
        page = sandbox / "acme-pricing.html"
        briefings = sandbox / "briefings"
        config = base_config.model_copy(deep=True)
        config.db_path = str(sandbox / "demo.db")
        config.channels.markdown_dir = str(briefings)
        config.channels.disabled_channels = []  # the sandbox always shows its own briefing
        config.offline = offline
        storage = Storage(config.db_path)
        try:
            engine = WatchEngine(config, storage, console=console)
            judge_mode = engine.judge.mode

            console.print()
            console.print(Panel(
                Group(
                    Text("🔔 WAKEME · live demo of the two-stage intelligence funnel", style="bold"),
                    Text(""),
                    Text.assemble(("L1 Structural Diff Gate", "bold green"),
                                  "  normalizes noise + fingerprints content → identical? stop. ",
                                  ("0 tokens.", "bold green")),
                    Text.assemble(("L2 Intelligence Judge ", "bold magenta"),
                                  "  only sees real changes → scores them against your intent → intel card."),
                    Text(""),
                    Text(f"Sandbox: {sandbox}   ·   judge: {judge_mode}", style="dim"),
                ),
                border_style="bright_blue",
                padding=(1, 2),
            ))
            await beat()

            # ---- plan the watch from natural language
            prompt = _demo_prompt(page)
            watch = HeuristicPlanner().plan(prompt, name="Acme Cloud · competitor pricing radar")
            watch.channels = ["markdown"]  # the demo renders the console card itself, in order
            storage.save_watch(watch)
            spec = Table.grid(padding=(0, 2))
            spec.add_column(style="dim")
            spec.add_column()
            spec.add_row("Prompt", Text(f"“{truncate(prompt, 140)}”", style="italic"))
            spec.add_row("Planned", Text.assemble(
                (watch.name, "bold"), f"  · {watch.source_type.value} · every {format_interval(watch.interval_seconds)}"
                f" · tags {', '.join(watch.tags)} · keywords {', '.join(watch.keywords[:5])}"))
            console.print(Panel(spec, title="🧭 Planner (natural language → WatchSpec, zero API keys)",
                                title_align="left", border_style="grey50"))
            await beat()

            # ---- STEP 1: baseline
            console.print(Rule("[bold]STEP 1 · Baseline capture[/bold]", style="bright_blue"))
            page.write_text(_demo_page(**_DEMO_PAGES[0]), encoding="utf-8")
            o1 = (await engine.run_watch(watch.id, offline=offline))[0]
            snap = storage.get_latest_snapshot(watch.id, watch.urls[0])
            meta = snap.metadata if snap else {}
            prices = ", ".join(p["raw"] for p in meta.get("prices", [])) or "—"
            versions = ", ".join(meta.get("versions", [])) or "—"
            console.print(Panel(
                Text.assemble(
                    ("📸 Baseline stored  ", "bold cyan"),
                    (f"fingerprint sha256:{(snap.content_hash if snap else '')[:16]}…\n", "dim"),
                    f"Page “{meta.get('title', '')}” · {len((snap.normalized_text if snap else '').splitlines())} "
                    f"normalized lines · prices [{prices}] · versions [{versions}]\n",
                    ("Status: ", "dim"), (o1.status.upper(), "bold cyan"),
                    ("  — nothing to compare yet, nothing to judge.", "dim"),
                ),
                border_style="cyan",
            ))
            await beat(1.2)

            # ---- STEP 2: pure noise
            console.print(Rule("[bold]STEP 2 · Trivial noise update[/bold]", style="bright_blue"))
            noise = Table(show_header=True, header_style="bold", box=None, padding=(0, 2))
            noise.add_column("Noise injected by the site")
            noise.add_column("Before → After", style="dim")
            noise.add_row("“Last updated” timestamp", "2026-12-12 01:40:00 → 2026-12-12 09:15:27")
            noise.add_row("Live viewer counter", "1,204 → 3,871 people viewing")
            noise.add_row("Relative render time", "3 minutes ago → 12 seconds ago")
            noise.add_row("Rotated CSRF token / build hash", "a9F3kQ7z… → Zx81PqL0…")
            noise.add_row("Promo banner whitespace", "'🎉 Spring promo…' → '  🎉   Spring  promo…  '")
            noise.add_row("Footer copyright year", "© 2025 → © 2026")
            noise.add_row("Body whitespace re-flow", "'Unlimited projects' → 'Unlimited    projects'")
            console.print(noise)
            page.write_text(_demo_page(**_DEMO_PAGES[1]), encoding="utf-8")
            await beat(0.5)
            o2 = (await engine.run_watch(watch.id, offline=offline))[0]
            blocked = o2.status == "no_change"
            console.print(Panel(
                Text.assemble(
                    ("🛡  L1 GATE: BLOCKED  " if blocked else "L1 GATE: passed (unexpected)  ",
                     "bold white on green" if blocked else "bold white on red"),
                    "\n\n",
                    "Raw HTML changed in 7 places, but the ", ("normalized fingerprint is identical", "bold"),
                    f" (sha256:{(o2.diff.new_hash or '')[:16] if o2.diff else ''}…).\n",
                    "The LLM judge was ", ("never called", "bold green"), ": ",
                    ("0 tokens spent", "bold green"), f" · ~{o2.tokens_saved:,} tokens saved vs. a naive "
                    "“send every page to the LLM” pipeline.",
                ),
                border_style="green",
            ))
            await beat(1.2)

            # ---- STEP 3: real competitive move
            console.print(Rule("[bold]STEP 3 · Real competitor move[/bold]", style="bright_blue"))
            console.print(Text.assemble(
                ("Competitor ships: ", "dim"), ("Pro plan $99 → $49", "bold magenta"), ("  +  ", "dim"),
                ("v2.0.0 major release", "bold cyan"), (" (plus more timestamp noise)", "dim"),
            ))
            page.write_text(_demo_page(**_DEMO_PAGES[2]), encoding="utf-8")
            await beat(0.5)
            o3 = (await engine.run_watch(watch.id, offline=offline))[0]
            d3 = o3.diff
            if d3 is not None and d3.changed:
                console.print(Panel(
                    Group(
                        Text.assemble(
                            ("✅ L1 GATE: PASSED  ", "bold white on blue"),
                            f"  {d3.change_ratio:.1%} of normalized content changed · "
                            f"+{len(d3.added_lines)}/−{len(d3.removed_lines)} lines",
                        ),
                        Text(""),
                        _signals_text(d3.detected_signals),
                        Text(""),
                        Syntax(truncate(d3.unified_diff, 1800), "diff", theme="ansi_dark", word_wrap=True,
                               background_color="default"),
                    ),
                    title="Structural diff → forwarded to L2 judge",
                    title_align="left",
                    border_style="blue",
                ))
            await beat(0.8)
            if o3.report is not None:
                console.print(render_intel_card(o3.report, watch, alert_id=o3.alert_id))
            elif o3.error:
                console.print(Panel(o3.error, title="error", border_style="red"))
            await beat(0.5)

            # ---- recap
            stats = storage.get_stats()
            briefing_files = sorted(briefings.glob("*.md"))
            recap = Table(title="Funnel recap", title_style="bold", show_header=True, header_style="bold")
            recap.add_column("Step")
            recap.add_column("L1 gate")
            recap.add_column("L2 judge")
            recap.add_column("Outcome")
            recap.add_column("LLM tokens", justify="right")
            recap.add_row("1 · baseline", "—", "—", "[cyan]baseline stored[/cyan]", "0")
            recap.add_row("2 · noise", "[green]BLOCKED[/green]", "[dim]skipped[/dim]", "[green]silence ✔[/green]", "0")
            outcome_label = (
                f"[bold red]{o3.report.urgency.value.upper()} alert[/bold red]" if o3.status == "alerted"
                else o3.status
            ) if o3.report else o3.status
            recap.add_row(
                "3 · real change", "[blue]PASSED[/blue]",
                f"[magenta]{o3.report.mode if o3.report else '-'}[/magenta]", outcome_label,
                f"{o3.tokens_used:,}",
            )
            console.print(recap)
            console.print(Text.assemble(
                ("Checks ", "dim"), (str(stats["total_checks"]), "bold"),
                ("  ·  L1 noise-blocked ", "dim"), (str(stats["l1_skips"]), "bold green"),
                ("  ·  L2 invocations ", "dim"), (str(stats["l2_invocations"]), "bold magenta"),
                ("  ·  alerts ", "dim"), (str(stats["alerts_triggered"]), "bold red"),
                ("  ·  est. tokens saved ", "dim"), (f"~{stats['estimated_tokens_saved']:,}", "bold green"),
            ))
            if briefing_files:
                console.print(Text(
                    f"📝 Markdown briefing written to {briefing_files[0]} (sandbox, auto-deleted)", style="dim"
                ))
            console.print(Text.assemble(
                ("\nNext: ", "bold"),
                ("wakeme add \"盯紧 https://github.com/openai/codex 发新版本就通知我，每30分钟一次\"", "cyan"),
                ("  →  ", "dim"), ("wakeme daemon", "cyan"),
            ))
            return {
                "steps": [o1.status, o2.status, o3.status],
                "l1_blocked": blocked,
                "urgency": o3.report.urgency.value if o3.report else None,
                "report": o3.report.model_dump(mode="json") if o3.report else None,
                "stats": stats,
            }
        finally:
            storage.close()


DASHBOARD_DEMO_WATCH_ID = "demo-acme"


async def run_dashboard_demo(config: AppConfig, storage: Storage) -> dict[str, Any]:
    """Run the 3-step demo *inside* ``storage`` so a dashboard lights up instantly.

    Unlike :func:`run_demo` (a throwaway sandbox for the terminal), this persists a real watch,
    its three runs and the resulting alert into the caller's database. It stays self-contained:
    offline heuristic judge (0 tokens, no network), a temporary local page deleted right after,
    console-only delivery to a muted console (no webhooks fire, no briefing files are written),
    and a fixed watch id — re-running replaces the previous demo (alerts included) instead of
    piling up duplicates. The watch is paused afterwards because its page no longer exists.

    Returns ``{"watch": WatchSpec, "outcomes": [CheckOutcome x3], "l1_blocked": bool, ...}``.
    """
    for alert in storage.list_alerts(500, watch_id=DASHBOARD_DEMO_WATCH_ID):
        storage.delete_alert(alert.id)
    storage.delete_watch(DASHBOARD_DEMO_WATCH_ID)

    demo_config = config.model_copy(deep=True)
    demo_config.offline = True
    engine = WatchEngine(demo_config, storage, console=Console(file=io.StringIO(), width=100))
    outcomes: list[CheckOutcome] = []
    with tempfile.TemporaryDirectory(prefix="wakeme-demo-") as tmp:
        page = Path(tmp) / "acme-pricing.html"
        page.write_text(_demo_page(**_DEMO_PAGES[0]), encoding="utf-8")
        watch = HeuristicPlanner().plan(
            _demo_prompt(page), name="Demo · Acme Cloud competitor radar", tags=["demo"],
        )
        watch.id = DASHBOARD_DEMO_WATCH_ID
        watch.channels = ["console"]
        storage.save_watch(watch)
        for idx, state in enumerate(_DEMO_PAGES):
            if idx:
                page.write_text(_demo_page(**state), encoding="utf-8")
            outcomes.extend(await engine.run_watch(watch.id, force=True, offline=True))
    watch = storage.update_watch(watch.id, enabled=False)
    last = outcomes[-1] if outcomes else None
    return {
        "watch": watch,
        "outcomes": outcomes,
        "steps": [o.status for o in outcomes],
        "l1_blocked": len(outcomes) > 1 and outcomes[1].status == "no_change",
        "alerted": last is not None and last.status == "alerted",
        "urgency": last.report.urgency.value if last and last.report else None,
        "alert_id": last.alert_id if last else None,
    }
