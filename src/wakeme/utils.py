"""Small shared helpers: time, ids, intervals, token estimates, text utilities."""

from __future__ import annotations

import math
import re
import uuid
from datetime import datetime, timezone
from urllib.parse import urlparse

__all__ = [
    "utcnow",
    "new_id",
    "parse_interval",
    "format_interval",
    "estimate_tokens",
    "truncate",
    "domain_of",
    "to_iso",
    "from_iso",
    "humanize_ago",
]

#: Rough overhead (system prompt + JSON schema + intent) of one L2 judge call.
JUDGE_PROMPT_OVERHEAD_TOKENS = 450
#: Output tokens a typical IntelReport costs.
JUDGE_OUTPUT_TOKENS = 300


def utcnow() -> datetime:
    """Timezone-aware 'now' in UTC (never use naive datetimes)."""
    return datetime.now(timezone.utc)


def new_id(length: int = 8) -> str:
    """Short, URL-safe random identifier."""
    return uuid.uuid4().hex[:length]


def to_iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat()


def from_iso(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


_UNIT_SECONDS = {
    "s": 1, "sec": 1, "secs": 1, "second": 1, "seconds": 1,
    "m": 60, "min": 60, "mins": 60, "minute": 60, "minutes": 60,
    "h": 3600, "hr": 3600, "hrs": 3600, "hour": 3600, "hours": 3600,
    "d": 86400, "day": 86400, "days": 86400,
    "w": 604800, "wk": 604800, "week": 604800, "weeks": 604800,
}
_INTERVAL_RE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*([a-z]+)?\s*$", re.IGNORECASE)
_NAMED_INTERVALS = {
    "minutely": 60, "hourly": 3600, "daily": 86400, "weekly": 604800,
}


def parse_interval(value: str | int | float | None, default: int = 3600) -> int:
    """Parse ``"30m"``, ``"2h"``, ``"1d"``, ``"90"`` (seconds), ``"hourly"`` -> seconds.

    Compound forms such as ``"1h30m"`` are supported too.
    """
    if value is None or value == "":
        return default
    if isinstance(value, (int, float)):
        return max(1, int(value))
    text = str(value).strip().lower()
    if text in _NAMED_INTERVALS:
        return _NAMED_INTERVALS[text]
    match = _INTERVAL_RE.match(text)
    if match:
        amount = float(match.group(1))
        unit = (match.group(2) or "s").lower()
        if unit not in _UNIT_SECONDS:
            raise ValueError(f"Unknown interval unit {unit!r} in {value!r}")
        return max(1, int(amount * _UNIT_SECONDS[unit]))
    parts = re.findall(r"(\d+(?:\.\d+)?)\s*([a-z]+)", text)
    if parts and re.fullmatch(r"(?:\s*\d+(?:\.\d+)?\s*[a-z]+\s*)+", text):
        total = 0.0
        for amount, unit in parts:
            if unit not in _UNIT_SECONDS:
                raise ValueError(f"Unknown interval unit {unit!r} in {value!r}")
            total += float(amount) * _UNIT_SECONDS[unit]
        return max(1, int(total))
    raise ValueError(f"Cannot parse interval {value!r} (try 30m, 2h, 1d, 3600)")


def format_interval(seconds: int | None) -> str:
    """Human friendly interval: 1800 -> '30m', 5400 -> '1h30m'."""
    if not seconds:
        return "-"
    seconds = int(seconds)
    out = []
    for unit, size in (("d", 86400), ("h", 3600), ("m", 60), ("s", 1)):
        if seconds >= size:
            qty, seconds = divmod(seconds, size)
            out.append(f"{qty}{unit}")
    return "".join(out[:2]) or "0s"


def estimate_tokens(text: str | None) -> int:
    """Cheap, dependency-free token estimate.

    ~4 chars/token for Latin text, ~1 token per CJK character.
    """
    if not text:
        return 0
    cjk = sum(1 for ch in text if "　" <= ch <= "鿿" or "가" <= ch <= "힯")
    other = len(text) - cjk
    return int(math.ceil(other / 4.0)) + cjk


def estimate_judge_tokens(diff_or_page_text: str | None) -> int:
    """Tokens an L2 LLM call would have spent judging ``diff_or_page_text``."""
    return JUDGE_PROMPT_OVERHEAD_TOKENS + estimate_tokens(diff_or_page_text) + JUDGE_OUTPUT_TOKENS


def truncate(text: str | None, limit: int, ellipsis: str = "…") -> str:
    if not text:
        return ""
    text = str(text)
    if len(text) <= limit:
        return text
    return text[: max(0, limit - len(ellipsis))].rstrip() + ellipsis


def domain_of(url: str | None) -> str:
    """Best-effort short host label for a URL or shorthand (``github://a/b``)."""
    if not url:
        return ""
    parsed = urlparse(url if "://" in url else f"https://{url}")
    if parsed.scheme in {"github", "hn", "reddit"}:
        return f"{parsed.scheme}:{(parsed.netloc + parsed.path).strip('/')}"
    if parsed.scheme == "x":
        return "x:@" + (parsed.netloc + parsed.path).strip("/").lstrip("@")
    if parsed.scheme == "file":
        return "local:" + (parsed.path.rsplit("/", 1)[-1] or parsed.path)
    host = parsed.netloc or parsed.path.split("/")[0]
    return host.removeprefix("www.")


def humanize_ago(value: datetime | None, now: datetime | None = None) -> str:
    if value is None:
        return "never"
    now = now or utcnow()
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    delta = int((now - value).total_seconds())
    if delta < 0:
        return "just now"
    if delta < 60:
        return f"{delta}s ago"
    if delta < 3600:
        return f"{delta // 60}m ago"
    if delta < 86400:
        return f"{delta // 3600}h ago"
    return f"{delta // 86400}d ago"
