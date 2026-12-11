"""Notifier registry & dispatcher."""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path

import httpx
from rich.console import Console

from ..models import CHANNEL_ALIASES, AppConfig, IntelReport, WatchSpec
from .console import ConsoleNotifier, render_intel_card, urgency_badge
from .desktop import DesktopNotifier
from .markdown import MarkdownNotifier, format_markdown_section
from .webhook import WEBHOOK_CHANNELS, NotifyError, WebhookNotifier

__all__ = [
    "NotifierDispatcher",
    "ConsoleNotifier",
    "DesktopNotifier",
    "MarkdownNotifier",
    "WebhookNotifier",
    "NotifyError",
    "render_intel_card",
    "urgency_badge",
    "format_markdown_section",
    "CHANNEL_ALIASES",
    "SUPPORTED_CHANNELS",
]

log = logging.getLogger(__name__)

SUPPORTED_CHANNELS = ("console", "markdown", "desktop", *WEBHOOK_CHANNELS)


class NotifierDispatcher:
    """Fan a report out to every channel of a watch; never raises, returns per-channel status.

    Channels switched off in the settings are skipped with the status ``"disabled"``.
    """

    def __init__(
        self,
        config: AppConfig,
        *,
        console: Console | None = None,
        markdown_dir: str | Path | None = None,
        client: httpx.AsyncClient | None = None,
        external: bool = True,
    ) -> None:
        self.config = config
        self.console_notifier = ConsoleNotifier(console)
        self.markdown_notifier = MarkdownNotifier(markdown_dir or config.channels.markdown_dir)
        self.webhooks = WebhookNotifier(config.channels, client=client, timeout=config.request_timeout)
        self.desktop_notifier = DesktopNotifier()
        self.external = external

    @staticmethod
    def normalize_channels(channels: list[str]) -> list[str]:
        out: list[str] = []
        for ch in channels:
            ch = CHANNEL_ALIASES.get(ch.strip().lower(), ch.strip().lower())
            if ch and ch not in out:
                out.append(ch)
        return out

    async def _send_one(self, channel: str, report: IntelReport, watch: WatchSpec | None, alert_id: str | None,
                        force: bool = False) -> str:
        try:
            if channel in SUPPORTED_CHANNELS and not force and self.config.channels.is_switched_off(channel):
                return "disabled"
            if channel == "console":
                return await self.console_notifier.send(report, watch, alert_id=alert_id)
            if channel == "markdown":
                if not self.external:
                    return "skipped: dry-run"
                return await self.markdown_notifier.send(report, watch, alert_id=alert_id)
            if channel == "desktop":
                if not self.external:
                    return "skipped: dry-run"
                return await self.desktop_notifier.send(report, watch)
            if channel in WEBHOOK_CHANNELS:
                if not self.external:
                    return "skipped: dry-run"
                return await self.webhooks.send(channel, report, watch)
            return f"skipped: unknown channel '{channel}'"
        except NotifyError as exc:
            log.warning("notify failed: %s", exc)
            return f"error: {exc}"
        except Exception as exc:  # noqa: BLE001 — one broken channel must not block the others
            log.exception("notify crashed on %s", channel)
            return f"error: {type(exc).__name__}: {exc}"

    async def dispatch(
        self,
        report: IntelReport,
        watch: WatchSpec | None,
        channels: list[str] | None = None,
        *,
        alert_id: str | None = None,
        force: bool = False,
    ) -> dict[str, str]:
        """Deliver ``report``. ``force`` also uses channels that are switched off (for Send Test)."""
        chans = self.normalize_channels(channels or (watch.channels if watch else ["console"]))
        # Console first (synchronous rendering order), external channels concurrently.
        results: dict[str, str] = {}
        if "console" in chans:
            results["console"] = await self._send_one("console", report, watch, alert_id, force)
        others = [c for c in chans if c != "console"]
        statuses = await asyncio.gather(*(self._send_one(c, report, watch, alert_id, force) for c in others))
        results.update(dict(zip(others, statuses)))
        return results
