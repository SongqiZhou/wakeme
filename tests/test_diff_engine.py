"""L1 Structural Diff Gate: normalization, fingerprints, signals, unified diffs."""

from __future__ import annotations

import pytest

from watchhound.diff_engine import DiffEngine, compute_diff, fingerprint, normalize_text
from watchhound.signals import (
    compare_versions,
    extract_counts,
    extract_prices,
    extract_versions,
    version_bump_kind,
)


# ------------------------------------------------------------------ normalization
@pytest.mark.parametrize(
    ("before", "after"),
    [
        ("Last updated: 2026-12-12 01:40:00 UTC", "Last updated: 2026-12-13 09:15:27 UTC"),
        ("Generated 2026-12-12T01:40:00.123Z by CI", "Generated 2026-12-14T22:01:09.999Z by CI"),
        ("Updated Dec 12, 2026, 1:40 AM", "Updated Jan 3, 2027, 11:05 PM"),
        ("Sat, 12 Dec 2026 01:40:00 GMT", "Sun, 13 Dec 2026 07:00:00 GMT"),
        ("更新于 2026年12月12日 01:40", "更新于 2026年12月13日 23:59"),
        ("Build finished at 01:40:05", "Build finished at 17:22:31"),
    ],
)
def test_timestamps_are_normalized_away(before: str, after: str) -> None:
    assert normalize_text(before) == normalize_text(after)
    assert not compute_diff(before, after).changed


@pytest.mark.parametrize(
    ("before", "after"),
    [
        ("Posted 5 minutes ago by alice", "Posted 3 hours ago by alice"),
        ("Rendered a few seconds ago", "Rendered 2 days ago"),
        ("发布于 3天前", "发布于 刚刚"),
        ("Edited yesterday", "Edited today"),
    ],
)
def test_relative_times_are_normalized_away(before: str, after: str) -> None:
    assert normalize_text(before) == normalize_text(after)


@pytest.mark.parametrize(
    ("before", "after"),
    [
        ('{"csrf_token": "a9F3kQ7zL2mX8pR4tV6w"}', '{"csrf_token": "Zx81PqL0vB7nM3kJ9hG5"}'),
        ("csrf_token=a9F3kQ7zL2mX8pR4", "csrf_token=Zx81PqL0vB7nM3kJ"),
        ('window.__CSRF__ = "x"; authenticity_token: "AbCdEf123456"', 'window.__CSRF__ = "x"; authenticity_token: "ZyXwVu987654"'),
        ("/static/app.js?v=8f3a2c1d", "/static/app.js?v=11bb22cc"),
        ("request_id=4f1c9e2a-0b7d-4e55-9a3c-1d2e3f4a5b6c", "request_id=00000000-1111-4222-8333-444455556666"),
        ("commit 3f9a1c2b4d5e6f708192a3b4c5d6e7f8091a2b3c", "commit 0a1b2c3d4e5f60718293a4b5c6d7e8f90a1b2c3d"),
    ],
)
def test_tokens_hashes_and_cache_busters_are_masked(before: str, after: str) -> None:
    assert normalize_text(before) == normalize_text(after)


def test_whitespace_counters_and_copyright_are_normalized() -> None:
    old = "Unlimited projects\n\n\n© 2025 Acme Inc.\n1,204 people are viewing this page\n阅读 1234"
    new = "  Unlimited    projects  \n© 2026 Acme Inc.\n3,871 people are viewing this page\n阅读 99999"
    assert normalize_text(old) == normalize_text(new)
    assert "Unlimited projects" in normalize_text(new)


def test_normalize_drops_blank_and_duplicate_lines() -> None:
    text = "alpha\n\n   \nalpha\nbeta\n2026-12-12 01:40:00\nbeta"
    assert normalize_text(text) == "alpha\nbeta"
    assert normalize_text("") == ""
    assert normalize_text(None) == ""


def test_meaningful_text_survives_normalization() -> None:
    norm = normalize_text("Pro plan $99/mo\nVersion v1.4.2 released")
    assert "$99/mo" in norm
    assert "v1.4.2" in norm


# ------------------------------------------------------------------ diff gate
def test_baseline_when_no_previous_text() -> None:
    result = compute_diff(None, "hello world")
    assert result.is_baseline is True
    assert result.changed is False
    assert result.new_hash == fingerprint(normalize_text("hello world"))
    assert result.summary == "baseline captured"


def test_unchanged_content_is_not_changed() -> None:
    page = "Acme Pricing\nPro $99/mo\nLast updated: 2026-12-12 01:40:00"
    noisy = "Acme   Pricing\nPro $99/mo\nLast updated: 2026-12-12 09:15:27"
    result = compute_diff(page, noisy)
    assert result.changed is False
    assert result.change_ratio == 0.0
    assert result.old_hash == result.new_hash
    assert result.added_lines == [] and result.removed_lines == []
    assert result.summary == "no meaningful change"


def test_fingerprint_is_stable_sha256() -> None:
    fp = fingerprint("abc")
    assert fp == fingerprint("abc")
    assert len(fp) == 64 and fp != fingerprint("abd")


def test_price_drop_signal_extraction() -> None:
    old = "Acme Pricing\nStarter\n$19/mo\nPro\n$99/mo\nEnterprise"
    new = "Acme Pricing\nStarter\n$19/mo\nPro\n$49/mo\nEnterprise"
    result = compute_diff(old, new)
    assert result.changed
    sig = result.detected_signals
    assert sig["price_drop"] is True
    change = sig["price_changes"][0]
    assert (change["old"], change["new"], change["direction"]) == (99.0, 49.0, "down")
    assert change["currency"] == "USD"
    assert change["pct"] == pytest.approx(-50.5, abs=0.1)
    assert sig["max_drop_pct"] == pytest.approx(-50.5, abs=0.1)
    assert change["label"] == "Pro"
    assert result.added_lines == ["$49/mo"] and result.removed_lines == ["$99/mo"]


def test_price_increase_signal() -> None:
    result = compute_diff("Team plan ¥1,299 per month", "Team plan ¥1,599 per month")
    sig = result.detected_signals
    assert sig["price_increase"] is True
    assert sig["price_changes"][0]["currency"] == "CNY"
    assert sig["max_rise_pct"] > 20


def test_version_bump_signal_extraction() -> None:
    old = "Changelog\n## v1.4.2 — Bug fixes\n## v1.4.1 — Minor"
    new = "Changelog\n## v2.0.0 — Major release\n## v1.4.2 — Bug fixes\n## v1.4.1 — Minor"
    sig = compute_diff(old, new).detected_signals
    assert sig["version_bump"] == "major"
    assert sig["latest_version_before"] == "v1.4.2"
    assert sig["latest_version_after"] == "v2.0.0"
    assert "v2.0.0" in sig["versions_added"]
    assert sig["new_items"] == ["v2.0.0 — Major release"]
    assert sig["new_item_count"] == 1


def test_count_change_signal() -> None:
    sig = compute_diff("Careers: 3 open positions", "Careers: 7 open positions").detected_signals
    assert sig["count_changes"][0]["old"] == 3
    assert sig["count_changes"][0]["new"] == 7
    assert sig["count_changes"][0]["delta"] == 4


def test_unified_diff_format_and_ratio() -> None:
    old = "line one\nline two\nline three"
    new = "line one\nline 2\nline three\nline four"
    result = compute_diff(old, new)
    assert result.changed
    diff = result.unified_diff.splitlines()
    assert diff[0] == "--- before" and diff[1] == "+++ after"
    assert any(line.startswith("@@") for line in diff)
    assert "-line two" in diff and "+line 2" in diff and "+line four" in diff
    assert 0 < result.change_ratio < 1
    assert result.summary.startswith(f"{result.change_ratio:.1%} changed")


def test_change_ratio_is_small_for_small_inline_edits() -> None:
    result = compute_diff("Pro $99/mo\nStarter $19/mo", "Pro $49/mo\nStarter $19/mo")
    assert 0 < result.change_ratio < 0.15


def test_large_rewrite_is_fast_and_fully_changed() -> None:
    import time

    old = "\n".join(f"old row {i} with some body text" for i in range(3000))
    new = "\n".join(f"new row {i} with some body text" for i in range(3000))
    started = time.perf_counter()
    result = compute_diff(old, new)
    assert time.perf_counter() - started < 5  # used to be quadratic in page size
    assert result.changed and len(result.added_lines) == 3000


def test_unified_diff_is_truncated_for_huge_changes() -> None:
    old = "\n".join(f"old row {i}" for i in range(1000))
    new = "\n".join(f"new row {i}" for i in range(1000))
    result = compute_diff(old, new)
    assert "more diff lines truncated" in result.unified_diff.splitlines()[-1]


def test_diff_engine_extra_noise_patterns() -> None:
    engine = DiffEngine(extra_noise_patterns=[(r"Build #\d+", "Build #<N>")])
    assert engine.fingerprint("Build #101 ok") == engine.fingerprint("Build #202 ok")
    assert not engine.diff("Build #101 ok", "Build #202 ok").changed
    assert engine.diff("Build #101 ok", "Build #202 FAILED").changed
    assert engine.diff(None, "x").is_baseline


# ------------------------------------------------------------------ signal helpers
def test_extract_prices_multiple_currencies() -> None:
    prices = extract_prices("Basic $9.99 · Pro €49 · 旗舰版 199元 · Enterprise US$1.2k · £5")
    by_currency = {(p["currency"], p["amount"]) for p in prices}
    assert ("USD", 9.99) in by_currency
    assert ("EUR", 49.0) in by_currency
    assert ("CNY", 199.0) in by_currency
    assert ("USD", 1200.0) in by_currency
    assert ("GBP", 5.0) in by_currency


def test_extract_versions_requires_version_context() -> None:
    assert extract_versions("Rated 4.5 stars by 2.3 million users") == []
    assert extract_versions("Released version 3.2 today") == ["v3.2"]
    assert extract_versions("tag v1.2.3-rc.1 and 2.0.1") == ["v1.2.3-rc.1", "v2.0.1"]


@pytest.mark.parametrize(
    ("old", "new", "kind"),
    [
        ("v1.4.2", "v2.0.0", "major"),
        ("v1.4.2", "v1.5.0", "minor"),
        ("v1.4.2", "v1.4.3", "patch"),
        ("v1.4.2", "v1.5.0-beta.1", "prerelease"),
        (None, "v1.0.0", "new"),
        ("v2.0.0", "v1.9.9", "downgrade"),
        ("v1.0.0", "v1.0.0", "same"),
    ],
)
def test_version_bump_kind(old: str | None, new: str, kind: str) -> None:
    assert version_bump_kind(old, new) == kind


def test_compare_versions_orders_prereleases_first() -> None:
    assert compare_versions("v2.0.0", "v2.0.0-rc.1") == 1
    assert compare_versions("v1.10.0", "v1.9.9") == 1
    assert compare_versions("1.0", "v1.0.0") == 0


def test_extract_counts_english_and_chinese() -> None:
    counts = extract_counts("12 open positions · 3个职位 · 1,024 stars")
    labels = {c["label"]: c["value"] for c in counts}
    assert labels["open positions"] == 12
    assert labels["个职位"] == 3
    assert labels["stars"] == 1024
