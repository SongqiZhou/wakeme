"""L1 Structural Diff Gate — the zero-token first stage of the intelligence funnel.

1. Normalize away dynamic noise (timestamps, relative times, CSRF tokens, cache-busters,
   view counters, copyright years, whitespace).
2. Fingerprint with SHA-256. Identical fingerprint => ``DiffResult(changed=False)`` and the
   LLM is never called (100 % token savings for that check).
3. Otherwise compute a unified diff plus structured *signals*: price moves, version bumps,
   count changes and new feed items — fuel for the L2 judge.
"""

from __future__ import annotations

import difflib
import hashlib
import re
from typing import Any

from .models import DiffResult
from .signals import (
    compare_versions,
    extract_counts,
    extract_prices,
    extract_versions,
    version_bump_kind,
)

__all__ = ["normalize_text", "fingerprint", "compute_diff", "DiffEngine", "NOISE_PATTERNS"]

MAX_LINES = 6000
MAX_DIFF_LINES = 400
MAX_LINE_CHARS = 2000

_MONTHS = r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\.?"

#: Ordered (pattern, replacement) pairs. Order matters: full datetimes before bare times.
NOISE_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    # ISO-ish datetimes: 2026-12-12 01:40:00, 2026-12-12T01:40:00.123Z, 2026/12/12 01:40
    (re.compile(
        r"\b\d{4}[-/.]\d{1,2}[-/.]\d{1,2}[T ]\d{1,2}:\d{2}(?::\d{2}(?:\.\d+)?)?"
        r"\s?(?:Z|UTC|GMT|[+-]\d{2}:?\d{2})?", re.IGNORECASE), "<TS>"),
    # Chinese datetimes: 2026年12月12日 01:40
    (re.compile(r"\d{4}年\d{1,2}月\d{1,2}日\s*\d{1,2}[:：]\d{2}(?:[:：]\d{2})?"), "<TS>"),
    # RFC 2822: Sat, 12 Dec 2026 01:40:00 GMT (before the month-name rule, which
    # would otherwise eat the date and leave the weekday behind)
    (re.compile(
        rf"\b(?:mon|tue|wed|thu|fri|sat|sun)[a-z]*,?\s+\d{{1,2}}\s+{_MONTHS}\s+\d{{4}}\s+"
        r"\d{2}:\d{2}(?::\d{2})?(?:\s?(?:GMT|UTC|[+-]\d{4}))?", re.IGNORECASE), "<TS>"),
    # "Dec 12, 2026, 1:40 AM" / "12 Dec 2026 01:40"
    (re.compile(
        rf"\b(?:{_MONTHS}\s+\d{{1,2}},?\s+\d{{4}}|\d{{1,2}}\s+{_MONTHS}\s+\d{{4}}),?\s+(?:at\s+)?"
        r"\d{1,2}:\d{2}(?::\d{2})?\s?(?:am|pm)?(?:\s?(?:utc|gmt|[a-z]{2,4}t))?", re.IGNORECASE), "<TS>"),
    # Bare clock times: 01:40, 1:40:05 PM
    (re.compile(r"(?<![\d:])\d{1,2}:\d{2}(?::\d{2})?(?:\s?(?:am|pm))?(?![\d:])", re.IGNORECASE), "<TIME>"),
    # "Last updated: Dec 12, 2026" / "Updated 2026-12-12" / "更新于 2026-12-12"
    (re.compile(
        r"((?:last\s+)?(?:updated|modified|generated|refreshed|rendered|fetched|retrieved|as of)"
        r"(?:\s+(?:on|at))?\s*[:：]?\s*)"
        rf"(?:\d{{4}}[-/.]\d{{1,2}}[-/.]\d{{1,2}}|{_MONTHS}\s+\d{{1,2}},?\s+\d{{4}}|\d{{1,2}}\s+{_MONTHS}\s+\d{{4}}|<TS>)",
        re.IGNORECASE), r"\1<TS>"),
    (re.compile(r"((?:最后)?更新(?:于|时间)[:：]?\s*)\d{4}[-/.年]\d{1,2}[-/.月]\d{1,2}日?"), r"\1<TS>"),
    # Relative times: "5 minutes ago", "an hour ago", "3天前", "刚刚"
    (re.compile(
        r"\b(?:\d+|a|an|one|a few|few|several)\s+(?:sec(?:ond)?|min(?:ute)?|hour|hr|day|week|month|year)s?\s+ago\b",
        re.IGNORECASE), "<REL>"),
    (re.compile(r"\b(?:just now|moments? ago|yesterday|today|seconds ago)\b", re.IGNORECASE), "<REL>"),
    (re.compile(r"\d+\s*(?:秒|分钟|小时|天|周|个月|年)前|刚刚|昨天|今天"), "<REL>"),
    # Unix epochs (10 or 13 digits, 2017-2033)
    (re.compile(r"(?<!\d)1[5-9]\d{8}(?:\d{3})?(?!\d)"), "<EPOCH>"),
    # CSRF / nonce / session / cache-buster query params & attributes
    (re.compile(
        r"((?:csrf|xsrf)[-_]?(?:token)?|authenticity_token|nonce|request[-_]id|trace[-_]id)"
        r"(\s*[\"']?\s*[=:]\s*[\"']?)[A-Za-z0-9_\-+/.%]{6,}={0,2}",
        re.IGNORECASE), r"\1\2<TOKEN>"),
    (re.compile(
        r"(\b(?:_?token|session(?:id)?|sid|sig|signature|_t|ts|cb|cachebust(?:er)?|_v|v|rnd|"
        r"_|t|nocache)=)[A-Za-z0-9_\-+/.%]{4,}={0,2}",
        re.IGNORECASE), r"\1<TOKEN>"),
    # utm_* tracking params
    (re.compile(r"[?&](?:utm_[a-z]+|fbclid|gclid|mc_eid|ref_src)=[^&\s#]*", re.IGNORECASE), ""),
    # UUIDs, long hex / base64-ish blobs (commit SHAs, asset hashes, request ids)
    (re.compile(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b", re.IGNORECASE), "<UUID>"),
    (re.compile(r"\b[0-9a-f]{24,}\b", re.IGNORECASE), "<HASH>"),
    (re.compile(
        r"(?<![A-Za-z0-9/_.-])(?=[A-Za-z0-9+]*\d)(?=[A-Za-z0-9+]*[A-Z])(?=[A-Za-z0-9+]*[a-z])"
        r"[A-Za-z0-9+]{32,}={0,2}(?![A-Za-z0-9/_-])"), "<BLOB>"),
    # Copyright years: "© 2025 Acme", "Copyright 2019-2026"
    (re.compile(r"((?:©|\(c\)|copyright)\s*)(?:\d{4}\s*[-–]\s*)?\d{4}", re.IGNORECASE), r"\1<YEAR>"),
    # Live counters: "1,234 views", "52 online", "12 people are viewing", "阅读 1234"
    (re.compile(
        r"\b\d[\d,.]*\s?[km]?\s+(?:views?|visitors?|online|watching|readers?|reads|people (?:are )?(?:viewing|watching))\b",
        re.IGNORECASE), "<COUNT> views"),
    (re.compile(r"(阅读|浏览|观看|在线)\s*[:：]?\s*\d[\d,]*"), r"\1 <COUNT>"),
]

_WS_RE = re.compile(r"[ \t\r\f\v  -​　]+")


def normalize_text(text: str | None) -> str:
    """Strip dynamic noise so only *meaningful* edits change the fingerprint."""
    if not text:
        return ""
    out: list[str] = []
    for raw in text.splitlines()[:MAX_LINES]:
        line = raw[:MAX_LINE_CHARS]
        for pattern, repl in NOISE_PATTERNS:
            line = pattern.sub(repl, line)
        line = _WS_RE.sub(" ", line).strip()
        if not line or line in ("<TS>", "<TIME>", "<REL>", "<EPOCH>"):
            continue
        if out and out[-1] == line:
            continue
        out.append(line)
    return "\n".join(out)


def fingerprint(normalized: str) -> str:
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


# --------------------------------------------------------------------- signals
def _price_pairs(old_lines: list[str], new_lines: list[str]) -> list[dict[str, Any]]:
    """Pair prices across replaced lines, in order and per currency."""
    changes: list[dict[str, Any]] = []
    old_prices = [p for ln in old_lines for p in extract_prices(ln)]
    new_prices = [p for ln in new_lines for p in extract_prices(ln)]
    used: set[int] = set()
    for op in old_prices:
        for idx, np_ in enumerate(new_prices):
            if idx in used or np_["currency"] != op["currency"]:
                continue
            used.add(idx)
            if np_["amount"] != op["amount"]:
                delta = round(np_["amount"] - op["amount"], 2)
                pct = round(delta / op["amount"] * 100, 1) if op["amount"] else None
                changes.append({
                    "currency": op["currency"],
                    "old": op["amount"],
                    "new": np_["amount"],
                    "old_raw": op["raw"],
                    "new_raw": np_["raw"],
                    "delta": delta,
                    "pct": pct,
                    "direction": "down" if delta < 0 else "up",
                    "context": np_["context"],
                })
            break
    return changes


def _count_pairs(old_lines: list[str], new_lines: list[str]) -> list[dict[str, Any]]:
    changes: list[dict[str, Any]] = []
    old_counts = [c for ln in old_lines for c in extract_counts(ln)]
    new_counts = [c for ln in new_lines for c in extract_counts(ln)]
    used: set[int] = set()
    for oc in old_counts:
        for idx, nc in enumerate(new_counts):
            if idx in used or nc["label"] != oc["label"]:
                continue
            used.add(idx)
            if nc["value"] != oc["value"]:
                changes.append({
                    "label": oc["label"],
                    "old": oc["value"],
                    "new": nc["value"],
                    "delta": nc["value"] - oc["value"],
                    "context": nc["context"],
                })
            break
    return changes


def _nearby_label(lines: list[str], context: str, lookback: int = 3) -> str:
    """Name of the thing a price belongs to (e.g. the plan heading just above ``$49/mo``)."""
    try:
        idx = lines.index(context)
    except ValueError:
        return ""
    stripped = _PRICE_STRIP_RE.sub("", context).strip(" :-—|/")
    if len(stripped) >= 3 and not stripped.lower().startswith(("mo", "month", "year", "yr")):
        return stripped[:60]
    for back in range(1, lookback + 1):
        if idx - back < 0:
            break
        candidate = lines[idx - back]
        if extract_prices(candidate) or len(candidate) > 60 or candidate.startswith("<"):
            continue
        return candidate
    return ""


_PRICE_STRIP_RE = re.compile(r"(?:US\$|[$¥￥€£])\s?[\d,]+(?:\.\d+)?[kKmM]?|/\s?(?:mo|month|yr|year|user|seat)\b|per (?:month|year|user|seat)", re.I)


def _latest(versions: list[str]) -> str | None:
    best: str | None = None
    for v in versions:
        if best is None or compare_versions(v, best) > 0:
            best = v
    return best


def _detect_signals(
    old_norm: str,
    new_norm: str,
    opcodes: list[tuple[str, int, int, int, int]],
    old_lines: list[str],
    new_lines: list[str],
    added: list[str],
    removed: list[str],
) -> dict[str, Any]:
    signals: dict[str, Any] = {}

    price_changes: list[dict[str, Any]] = []
    count_changes: list[dict[str, Any]] = []
    for tag, i1, i2, j1, j2 in opcodes:
        if tag == "replace":
            price_changes.extend(_price_pairs(old_lines[i1:i2], new_lines[j1:j2]))
            count_changes.extend(_count_pairs(old_lines[i1:i2], new_lines[j1:j2]))
    if not price_changes and added and removed:
        # Prices that moved between non-adjacent blocks.
        price_changes = _price_pairs(removed, added)
    for change in price_changes:
        change["label"] = _nearby_label(new_lines, change["context"])
    if price_changes:
        signals["price_changes"] = price_changes[:20]
        drops = [p for p in price_changes if p["direction"] == "down"]
        rises = [p for p in price_changes if p["direction"] == "up"]
        if drops:
            signals["price_drop"] = True
            signals["max_drop_pct"] = min((p["pct"] or 0) for p in drops)
        if rises:
            signals["price_increase"] = True
            signals["max_rise_pct"] = max((p["pct"] or 0) for p in rises)
    paired_new = {p["new_raw"] for p in price_changes}
    paired_old = {p["old_raw"] for p in price_changes}
    prices_added = [p for ln in added for p in extract_prices(ln) if p["raw"] not in paired_new]
    prices_removed = [p for ln in removed for p in extract_prices(ln) if p["raw"] not in paired_old]
    if prices_added:
        signals["prices_added"] = prices_added[:10]
    if prices_removed:
        signals["prices_removed"] = prices_removed[:10]

    old_versions = extract_versions(old_norm)
    new_versions = extract_versions(new_norm)
    fresh = [v for v in new_versions if v not in old_versions]
    if fresh:
        before = _latest(old_versions)
        after_candidate = _latest(fresh)
        signals["versions_added"] = fresh[:10]
        signals["latest_version_before"] = before
        if after_candidate and (before is None or compare_versions(after_candidate, before) > 0):
            signals["latest_version_after"] = after_candidate
            signals["version_bump"] = version_bump_kind(before, after_candidate)
        else:
            signals["latest_version_after"] = before

    if count_changes:
        signals["count_changes"] = count_changes[:10]

    new_items = [ln for ln in added if ln.startswith(("• ", "## ", "- ", "* "))]
    if new_items:
        signals["new_items"] = [ln.lstrip("•#-* ").strip() for ln in new_items[:15]]
        signals["new_item_count"] = len(new_items)
    return signals


#: Replaced line pairs up to this many combined chars get a char-level similarity pass.
_CHAR_REFINE_MAX = 600


def _change_ratio(
    old_lines: list[str], new_lines: list[str], opcodes: list[tuple[str, int, int, int, int]],
) -> float:
    """Fraction of normalized characters that changed, in roughly linear time.

    Equal line blocks count fully as matched; replaced lines are paired one-to-one and,
    when short, credited with their char-level overlap (so ``$99`` -> ``$49`` on a short
    line is a small change, not a whole-line rewrite). A whole-document char-level
    ``SequenceMatcher`` is avoided on purpose: it is quadratic and stalls on large pages.
    """
    total = sum(len(ln) + 1 for ln in old_lines) + sum(len(ln) + 1 for ln in new_lines)
    if total == 0:
        return 0.0
    matched = 0
    for tag, i1, i2, j1, j2 in opcodes:
        if tag == "equal":
            matched += 2 * sum(len(ln) + 1 for ln in old_lines[i1:i2])
        elif tag == "replace":
            for a, b in zip(old_lines[i1:i2], new_lines[j1:j2]):
                if len(a) + len(b) <= _CHAR_REFINE_MAX:
                    blocks = difflib.SequenceMatcher(None, a, b, autojunk=False).get_matching_blocks()
                    matched += 2 * sum(block.size for block in blocks)
    return 1.0 - matched / total


def compute_diff(
    old_text: str | None,
    new_text: str,
    *,
    already_normalized: bool = False,
    context_lines: int = 1,
) -> DiffResult:
    """Run the L1 gate. ``old_text=None`` means "first sighting" (baseline)."""
    new_norm = new_text if already_normalized else normalize_text(new_text)
    new_hash = fingerprint(new_norm)
    if old_text is None:
        return DiffResult(changed=False, is_baseline=True, new_hash=new_hash, change_ratio=0.0)

    old_norm = old_text if already_normalized else normalize_text(old_text)
    old_hash = fingerprint(old_norm)
    if old_hash == new_hash:
        return DiffResult(changed=False, change_ratio=0.0, old_hash=old_hash, new_hash=new_hash)

    old_lines = old_norm.splitlines()
    new_lines = new_norm.splitlines()
    matcher = difflib.SequenceMatcher(None, old_lines, new_lines, autojunk=False)
    opcodes = matcher.get_opcodes()
    added: list[str] = []
    removed: list[str] = []
    for tag, i1, i2, j1, j2 in opcodes:
        if tag in ("replace", "delete"):
            removed.extend(old_lines[i1:i2])
        if tag in ("replace", "insert"):
            added.extend(new_lines[j1:j2])

    ratio = _change_ratio(old_lines, new_lines, opcodes)

    diff_lines = list(
        difflib.unified_diff(old_lines, new_lines, "before", "after", n=context_lines, lineterm="")
    )
    if len(diff_lines) > MAX_DIFF_LINES:
        omitted = len(diff_lines) - MAX_DIFF_LINES
        diff_lines = diff_lines[:MAX_DIFF_LINES] + [f"... ({omitted} more diff lines truncated)"]

    signals = _detect_signals(old_norm, new_norm, opcodes, old_lines, new_lines, added, removed)
    return DiffResult(
        changed=True,
        change_ratio=round(max(0.0, min(1.0, ratio)), 4),
        added_lines=added,
        removed_lines=removed,
        unified_diff="\n".join(diff_lines),
        detected_signals=signals,
        old_hash=old_hash,
        new_hash=new_hash,
    )


class DiffEngine:
    """Object-style facade (handy for dependency injection / custom noise patterns)."""

    def __init__(self, extra_noise_patterns: list[tuple[str, str]] | None = None) -> None:
        self.extra = [(re.compile(p, re.IGNORECASE), r) for p, r in (extra_noise_patterns or [])]

    def normalize(self, text: str | None) -> str:
        normalized = normalize_text(text)
        if not self.extra:
            return normalized
        lines = []
        for line in normalized.splitlines():
            for pattern, repl in self.extra:
                line = pattern.sub(repl, line)
            if line.strip():
                lines.append(line.strip())
        return "\n".join(lines)

    def fingerprint(self, text: str | None) -> str:
        return fingerprint(self.normalize(text))

    def diff(self, old_text: str | None, new_text: str) -> DiffResult:
        old_norm = None if old_text is None else self.normalize(old_text)
        return compute_diff(old_norm, self.normalize(new_text), already_normalized=True)
