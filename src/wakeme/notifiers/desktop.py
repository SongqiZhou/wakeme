"""Native desktop notifications — nothing to sign up for, nothing to configure.

macOS ``osascript`` · Linux ``notify-send`` · Windows PowerShell (WinRT toast).

Notification text comes from web pages, so it is untrusted: programs are always started with an
argument list (never a shell), and text that ends up inside a script is escaped or passed out of band.
"""

from __future__ import annotations

import asyncio
import html
import os
import re
import shutil
import sys

from ..models import IntelReport, Urgency, WatchSpec
from ..utils import truncate
from .webhook import URGENCY_EMOJI, NotifyError

__all__ = ["DesktopNotifier", "applescript_string", "build_desktop_command"]

TIMEOUT_SECONDS = 10.0
TITLE_CHARS = 120
BODY_CHARS = 240

# The text travels in environment variables and enters the toast as XML text nodes, so nothing in it
# can be read as PowerShell or as markup. `Show()` is a no-op when toasts are turned off in Windows.
_WINDOWS_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] | Out-Null
$xml = [Windows.UI.Notifications.ToastNotificationManager]::GetTemplateContent([Windows.UI.Notifications.ToastTemplateType]::ToastText02)
$texts = $xml.GetElementsByTagName('text')
$texts.Item(0).AppendChild($xml.CreateTextNode($env:WAKEME_TOAST_TITLE)) | Out-Null
$texts.Item(1).AppendChild($xml.CreateTextNode($env:WAKEME_TOAST_BODY)) | Out-Null
$app = '{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\WindowsPowerShell\v1.0\powershell.exe'
$toast = [Windows.UI.Notifications.ToastNotification]::new($xml)
[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($app).Show($toast)
"""


def _plain(text: str, limit: int) -> str:
    """One line without control characters."""
    return truncate(re.sub(r"[\s\x00-\x1f\x7f-\x9f]+", " ", text).strip(), limit)


def applescript_string(text: str) -> str:
    """``text`` as an AppleScript string literal. Only ``\\`` and ``"`` are special inside one."""
    return '"' + _plain(text, 1000).replace("\\", "\\\\").replace('"', '\\"') + '"'


def build_desktop_command(
    title: str, body: str, *, critical: bool = False, platform: str | None = None,
) -> tuple[list[str], dict[str, str]]:
    """``(argv, extra environment)`` for this OS. Raises :class:`NotifyError` if it has no notifier."""
    platform = platform or sys.platform
    title, body = _plain(title, TITLE_CHARS), _plain(body, BODY_CHARS)
    if platform == "darwin":
        binary = shutil.which("osascript")
        if binary is None:
            raise NotifyError("desktop: osascript was not found on this Mac")
        script = f"display notification {applescript_string(body)} with title {applescript_string(title)}"
        return [binary, "-e", script], {}
    if platform.startswith("win"):
        binary = shutil.which("powershell.exe") or shutil.which("powershell")  # WinRT needs Windows PowerShell 5
        if binary is None:
            raise NotifyError("desktop: Windows PowerShell was not found")
        return (
            [binary, "-NoProfile", "-NonInteractive", "-Command", _WINDOWS_SCRIPT],
            {"WAKEME_TOAST_TITLE": title, "WAKEME_TOAST_BODY": body},
        )
    binary = shutil.which("notify-send")
    if binary is None:
        raise NotifyError(
            "desktop: notify-send was not found. Install it (Debian/Ubuntu: `sudo apt install libnotify-bin`), "
            "or use ntfy / Bark if WakeMe runs on a server without a screen."
        )
    # notify-send expands backslash escapes in the body, and the desktop renders basic markup in it.
    safe_body = html.escape(body, quote=False).replace("\\", "\\\\")
    urgency = "critical" if critical else "normal"
    return [binary, "--app-name=WakeMe", f"--urgency={urgency}", "--", title, safe_body], {}


class DesktopNotifier:
    """Shows a notification on the computer WakeMe itself runs on."""

    def __init__(self, *, timeout: float = TIMEOUT_SECONDS) -> None:
        self.timeout = timeout

    async def send(self, report: IntelReport, watch: WatchSpec | None = None) -> str:
        title = f"{URGENCY_EMOJI[report.urgency]} {report.title}"
        body = report.summary or report.why_it_matters or (watch.name if watch else "WakeMe")
        argv, extra_env = build_desktop_command(title, body, critical=report.urgency == Urgency.CRITICAL)
        try:
            process = await asyncio.create_subprocess_exec(
                *argv,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.PIPE,
                env={**os.environ, **extra_env},
            )
        except OSError as exc:
            raise NotifyError(f"desktop: could not start the notifier ({type(exc).__name__})") from None
        try:
            _, stderr = await asyncio.wait_for(process.communicate(), timeout=self.timeout)
        except asyncio.TimeoutError:
            process.kill()
            await process.wait()
            raise NotifyError("desktop: no answer from the notification service — is a desktop session running?") from None
        except asyncio.CancelledError:
            process.kill()
            raise
        if process.returncode != 0:
            detail = _plain((stderr or b"").decode("utf-8", errors="replace"), 160)
            raise NotifyError(
                "desktop: this computer could not show a notification. On a server, or over SSH without a screen, "
                "use ntfy or Bark instead." + (f" ({detail})" if detail else "")
            )
        return "ok"
