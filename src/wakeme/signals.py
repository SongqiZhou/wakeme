"""Deterministic signal extractors shared by fetchers, the diff gate and the heuristic judge.

Prices (``$99``, ``¥1,299``, ``€9.50``, ``199元``), semantic versions (``v2.0.0``,
``Version 1.4``) and labelled counts (``12 open positions``).
"""

from __future__ import annotations

import re
from typing import Any

__all__ = [
    "extract_prices",
    "extract_versions",
    "extract_counts",
    "parse_version",
    "compare_versions",
    "version_bump_kind",
]

_CURRENCY_SYMBOLS = {"$": "USD", "¥": "CNY", "￥": "CNY", "€": "EUR", "£": "GBP"}
_CURRENCY_WORDS = {"usd": "USD", "eur": "EUR", "rmb": "CNY", "cny": "CNY", "元": "CNY", "gbp": "GBP"}

_AMOUNT = r"\d{1,3}(?:,\d{3})+(?:\.\d{1,2})?|\d+(?:\.\d{1,2})?"
_PRICE_PREFIX_RE = re.compile(
    rf"(?<![\w$¥￥€£])(?P<prefix>US\$|[$¥￥€£])\s?(?P<amount>{_AMOUNT})(?P<k>[kKmM](?![a-zA-Z]))?"
)
_PRICE_SUFFIX_RE = re.compile(
    rf"(?<![\w.,])(?P<amount>{_AMOUNT})\s?(?P<suffix>USD|EUR|RMB|CNY|GBP|元)(?![a-zA-Z])",
    re.IGNORECASE,
)

_VERSION_RE = re.compile(
    r"(?<![\w.$¥￥€£/-])(?P<v>[vV])?(?P<major>\d{1,4})\.(?P<minor>\d{1,4})"
    r"(?:\.(?P<patch>\d{1,5}))?(?:-(?P<pre>[0-9A-Za-z][0-9A-Za-z.]*))?(?![\w]|\.\d)"
)
_VERSION_CONTEXT_RE = re.compile(
    r"(version|release|released|changelog|v\b|ver\.|build|tag|update|版本|发布|更新|升级)",
    re.IGNORECASE,
)

_COUNT_RE = re.compile(
    r"(?<![\w.$¥€£])(?P<num>\d{1,3}(?:,\d{3})+|\d+)\s+(?P<label>(?:open\s+)?(?:positions?|roles?|jobs?|"
    r"openings?|vacanc(?:y|ies)|stars?|forks?|issues?|seats?|users?|customers?|members?|"
    r"downloads?|comments?|points?|left|remaining|in stock|sold))\b",
    re.IGNORECASE,
)
_CN_COUNT_RE = re.compile(r"(?P<num>\d+)\s*(?P<label>个职位|个岗位|个名额|人|件|个)")


def _to_float(amount: str) -> float:
    return float(amount.replace(",", ""))


def extract_prices(text: str, max_items: int = 50) -> list[dict[str, Any]]:
    """Return ``[{raw, currency, amount, context}]`` in order of appearance."""
    found: list[tuple[int, dict[str, Any]]] = []
    if not text:
        return []
    for line in text.splitlines():
        for match in _PRICE_PREFIX_RE.finditer(line):
            prefix = match.group("prefix")
            amount = _to_float(match.group("amount"))
            k = (match.group("k") or "").lower()
            if k == "k":
                amount *= 1_000
            elif k == "m":
                amount *= 1_000_000
            currency = "USD" if prefix == "US$" else _CURRENCY_SYMBOLS.get(prefix, prefix)
            found.append((len(found), {
                "raw": match.group(0).strip(),
                "currency": currency,
                "amount": round(amount, 2),
                "context": line.strip()[:160],
            }))
        for match in _PRICE_SUFFIX_RE.finditer(line):
            suffix = match.group("suffix").lower()
            found.append((len(found), {
                "raw": match.group(0).strip(),
                "currency": _CURRENCY_WORDS.get(suffix, suffix.upper()),
                "amount": round(_to_float(match.group("amount")), 2),
                "context": line.strip()[:160],
            }))
        if len(found) >= max_items:
            break
    return [item for _, item in found[:max_items]]


def parse_version(raw: str) -> tuple[int, int, int, str] | None:
    match = _VERSION_RE.search(raw.strip())
    if not match:
        return None
    return (
        int(match.group("major")),
        int(match.group("minor")),
        int(match.group("patch") or 0),
        match.group("pre") or "",
    )


def _version_sort_key(raw: str) -> tuple[int, int, int, int, str]:
    parsed = parse_version(raw) or (0, 0, 0, "")
    major, minor, patch, pre = parsed
    # A release (no pre-release tag) sorts *after* its pre-releases.
    return (major, minor, patch, 0 if pre else 1, pre)


def compare_versions(a: str, b: str) -> int:
    """-1 if a < b, 0 if equal, 1 if a > b."""
    ka, kb = _version_sort_key(a), _version_sort_key(b)
    return (ka > kb) - (ka < kb)


def version_bump_kind(old: str | None, new: str) -> str:
    """Classify ``old -> new`` as major/minor/patch/prerelease/new/downgrade/same."""
    pn = parse_version(new)
    if pn is None:
        return "unknown"
    if not old:
        return "new"
    po = parse_version(old)
    if po is None:
        return "new"
    cmp = compare_versions(old, new)
    if cmp == 0:
        return "same"
    if cmp > 0:
        return "downgrade"
    if pn[3]:
        return "prerelease"
    if pn[0] > po[0]:
        return "major"
    if pn[1] > po[1] or pn[0] > po[0]:
        return "minor"
    return "patch"


def extract_versions(text: str, max_items: int = 30) -> list[str]:
    """Extract version-looking tokens, normalized to ``vX.Y[.Z][-pre]``.

    To avoid matching decimals ("4.5 stars"), a match must have a ``v`` prefix, three
    components, or a release-ish word (version/release/版本/...) nearby.
    """
    out: list[str] = []
    if not text:
        return out
    for line in text.splitlines():
        for match in _VERSION_RE.finditer(line):
            has_v = bool(match.group("v"))
            has_patch = match.group("patch") is not None
            window = line[max(0, match.start() - 24): match.start()]
            if not (has_v or has_patch or _VERSION_CONTEXT_RE.search(window)):
                continue
            major, minor = match.group("major"), match.group("minor")
            # skip things that look like dates / IPs / times
            if len(major) == 4 and int(major) > 1900:
                continue
            norm = f"v{major}.{minor}"
            if has_patch:
                norm += f".{match.group('patch')}"
            if match.group("pre"):
                norm += f"-{match.group('pre')}"
            if norm not in out:
                out.append(norm)
            if len(out) >= max_items:
                return out
    return out


def extract_counts(text: str, max_items: int = 30) -> list[dict[str, Any]]:
    """Labelled integers such as ``12 open positions`` / ``3个职位``."""
    out: list[dict[str, Any]] = []
    if not text:
        return out
    for line in text.splitlines():
        for regex in (_COUNT_RE, _CN_COUNT_RE):
            for match in regex.finditer(line):
                out.append({
                    "label": re.sub(r"\s+", " ", match.group("label").lower()),
                    "value": int(match.group("num").replace(",", "")),
                    "context": line.strip()[:160],
                })
                if len(out) >= max_items:
                    return out
    return out
