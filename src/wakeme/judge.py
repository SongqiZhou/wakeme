"""L2 Intelligence Judge — decides whether an L1-approved change is worth waking you up.

* :class:`LLMJudge` — OpenAI-compatible / Anthropic via raw ``httpx`` with strict JSON parsing.
* :class:`HeuristicJudge` — deterministic, bilingual (EN/中文) evaluator used offline or as fallback.
* :class:`IntelJudge` — facade that picks the right one and falls back gracefully.
"""

from __future__ import annotations

import difflib
import json
import logging
import re
from dataclasses import dataclass, field
from typing import Any

from .llm import LLMClient, LLMError
from .models import AppConfig, DiffResult, IntelReport, LLMConfig, Urgency, WatchSpec
from .utils import domain_of, truncate

__all__ = [
    "HeuristicJudge",
    "LLMJudge",
    "IntelJudge",
    "CONCEPTS",
    "extract_intent_terms",
    "detect_concepts",
    "is_trivial_change",
]

log = logging.getLogger(__name__)

# --------------------------------------------------------------------------- lexicon
#: Bilingual concept lexicon. Terms are matched case-insensitively; ASCII terms on word
#: boundaries, CJK terms as substrings.
CONCEPTS: dict[str, list[str]] = {
    "pricing": [
        "price", "prices", "pricing", "cost", "plan", "plans", "tier", "subscription", "per month",
        "/mo", "discount", "sale", "% off", "cheaper", "coupon", "promo", "deal", "price drop",
        "price cut", "降价", "价格", "涨价", "优惠", "折扣", "促销", "打折", "套餐", "费用", "便宜", "特价", "定价",
    ],
    "release": [
        "release", "released", "releases", "version", "changelog", "launch", "launched", "ships",
        "shipped", "new feature", "update", "upgrade", "beta", "generally available", "ga",
        "发布", "新版本", "版本", "更新", "上线", "升级", "发版", "新功能", "发新版",
    ],
    "security": [
        "cve", "vulnerability", "vulnerabilities", "security", "exploit", "exploited", "breach",
        "leak", "advisory", "rce", "zero-day", "0-day", "malware", "patch",
        "漏洞", "安全", "泄露", "攻击", "补丁",
    ],
    "outage": [
        "outage", "downtime", "incident", "degraded", "disruption", "unavailable", "status page",
        "service down", "is down", "failure", "故障", "宕机", "中断", "事故", "不可用", "挂了",
    ],
    "jobs": [
        "hiring", "job", "jobs", "career", "careers", "position", "positions", "opening", "openings",
        "role", "roles", "recruit", "recruiting", "vacancy", "intern", "internship", "apply",
        "招聘", "岗位", "职位", "实习", "内推", "校招", "社招", "工作机会",
    ],
    "funding": [
        "funding", "raised", "raises", "series a", "series b", "series c", "acquisition", "acquired",
        "acquires", "ipo", "valuation", "merger", "layoff", "layoffs",
        "融资", "收购", "上市", "裁员", "估值", "并购",
    ],
    "deprecation": [
        "deprecated", "deprecation", "sunset", "end of life", "eol", "discontinued",
        "breaking change", "breaking changes", "shutting down", "shut down", "removed",
        "下线", "弃用", "停服", "关停", "停止支持", "停更",
    ],
    "ai": [
        "ai", "llm", "llms", "gpt", "claude", "model", "models", "agent", "agents", "openai",
        "anthropic", "gemini", "llama", "inference", "rag", "大模型", "智能体", "人工智能",
    ],
}

CONCEPT_LABELS = {
    "pricing": "pricing move",
    "release": "new release",
    "security": "security issue",
    "outage": "outage / incident",
    "jobs": "job opening",
    "funding": "funding / M&A",
    "deprecation": "deprecation / breaking change",
    "ai": "AI ecosystem",
}

CRITICAL_TRIGGERS = [
    r"cve-\d{4}-\d+", r"zero[- ]day", r"0[- ]day", r"actively exploited", r"data breach",
    r"critical (?:security )?vulnerabilit", r"remote code execution", r"\brce\b", r"major outage",
    r"full outage", r"all services (?:are )?down", r"严重漏洞", r"数据泄露", r"全面宕机", r"高危漏洞",
]
HIGH_TRIGGERS = [
    r"vulnerabilit", r"security advisory", r"\boutage\b", r"\bincident\b", r"breaking change",
    r"price (?:drop|cut|reduction)", r"\bdiscount", r"\d+\s?% off", r"\blaunch(?:ed|es)?\b",
    r"\breleased?\b", r"\bdeprecat", r"\bacqui(?:red|res|sition)\b", r"\blayoffs?\b",
    r"shutting down", r"\bsunset", r"now available", r"generally available",
    r"漏洞", r"故障", r"宕机", r"降价", r"发布", r"收购", r"停服", r"下线", r"裁员", r"限时",
]
MEDIUM_TRIGGERS = [
    r"\bhiring\b", r"now hiring", r"\bnew role", r"job opening", r"\bbeta\b", r"\bannounc",
    r"new feature", r"\bpricing\b", r"\broadmap\b", r"\bpreview\b", r"\bwaitlist\b", r"\bfunding\b",
    r"招聘", r"新功能", r"更新", r"公告", r"上线", r"内测", r"公测", r"融资",
]

CONCEPT_WHY = {
    "pricing": "Pricing moves change deal economics overnight — competitors and customers react fast.",
    "release": "New versions reset the capability baseline and often carry breaking changes or migration work.",
    "security": "Security issues have a shrinking exposure window — every hour unpatched is risk.",
    "outage": "Incidents hit users and SLAs immediately; early awareness lets you communicate and mitigate.",
    "jobs": "Fresh openings get filled quickly — being among the first applicants materially improves odds.",
    "funding": "Funding and M&A shift competitive dynamics, roadmaps and hiring across the market.",
    "deprecation": "Deprecations and breaking changes create hard deadlines for migration.",
    "ai": "The AI ecosystem moves weekly — early signal is a real edge.",
}
CONCEPT_ACTION = {
    "pricing": "Compare the new pricing against your own tiers and decide within 24h whether to respond (match, bundle, or message value).",
    "release": "Read the release notes, flag breaking changes, and schedule an upgrade / competitive-feature review.",
    "security": "Check whether you run an affected version and patch or mitigate immediately.",
    "outage": "Check your dependency on the affected service, enable fallbacks, and notify impacted users.",
    "jobs": "Review the posting today and apply (or route it to the right candidate) while it's fresh.",
    "funding": "Brief stakeholders and reassess the competitive landscape and partnership opportunities.",
    "deprecation": "Inventory affected usage and put the migration deadline on the roadmap.",
    "ai": "Skim the source and decide whether it changes your model/tooling choices.",
}

_STOPWORDS = {
    "the", "and", "for", "with", "that", "this", "from", "when", "what", "whenever", "only",
    "about", "into", "your", "you", "me", "my", "any", "anything", "something", "every", "each",
    "notify", "alert", "tell", "let", "know", "watch", "monitor", "track", "keep", "eye", "on",
    "send", "ping", "via", "page", "site", "website", "changes", "change", "changed", "new",
    "minutes", "minute", "hours", "hour", "daily", "weekly", "day", "days", "times", "time",
    "please", "also", "there", "they", "them", "their", "have", "has", "will", "would", "should",
    "feishu", "lark", "slack", "telegram", "discord", "dingtalk", "markdown", "console", "webhook",
    "ntfy", "serverchan", "twitter", "tweet", "tweets",
    "http", "https", "www", "com", "github", "competitor", "competitors", "important", "matters",
    "goes", "gets", "get", "post", "posts", "posted", "like", "just", "over", "under", "more", "less",
    "stories", "story", "points", "pts", "items", "item", "news", "hacker", "updates", "stuff",
}
_URL_RE = re.compile(r"(?:https?|github|hn|reddit|file|x)://\S+|\b\S+\.(?:com|io|ai|dev|org|net|app|co)\S*", re.I)
_WORD_RE = re.compile(r"[a-zA-Z][a-zA-Z0-9+#.\-]{2,}")
_DIGITS_RE = re.compile(r"\d+(?:[.,]\d+)*")
_PUNCT_RE = re.compile(r"[\W_]+", re.UNICODE)


def _contains(text_lower: str, term: str) -> bool:
    if not term:
        return False
    if term.isascii():
        if re.fullmatch(r"[\w\s-]+", term):
            return re.search(rf"(?<![\w]){re.escape(term)}(?![\w])", text_lower) is not None
        return term in text_lower
    return term in text_lower


def detect_concepts(text: str) -> dict[str, list[str]]:
    """``{"pricing": ["降价", "price"], ...}`` for every concept mentioned in ``text``."""
    lower = text.lower()
    found: dict[str, list[str]] = {}
    for concept, terms in CONCEPTS.items():
        hits = [t for t in terms if _contains(lower, t)]
        if hits:
            found[concept] = hits
    return found


def extract_intent_terms(intent: str, keywords: list[str] | None = None) -> list[str]:
    """Salient intent keywords (EN words + CJK lexicon hits + explicit keywords)."""
    terms: list[str] = [k.strip().lower() for k in (keywords or []) if k.strip()]
    cleaned = _URL_RE.sub(" ", intent or "")
    for word in _WORD_RE.findall(cleaned):
        w = word.lower().strip(".-")
        if len(w) >= 3 and w not in _STOPWORDS and not w.isdigit() and w not in terms:
            terms.append(w)
    for acronym in re.findall(r"(?<![A-Za-z])([A-Z]{2})(?![A-Za-z])", cleaned):
        if acronym.lower() not in terms and acronym not in {"OK", "PM", "AM", "HN"}:
            terms.append(acronym.lower())
    lower = cleaned.lower()
    for concept_terms in CONCEPTS.values():
        for term in concept_terms:
            if not term.isascii() and term in lower and term not in terms:
                terms.append(term)
    # Quoted phrases are strong signals: "Series B", 「降价」
    for phrase in re.findall(r"[\"“'「『]([^\"”'」』]{2,40})[\"”'」』]", intent or ""):
        p = phrase.strip().lower()
        if p and p not in terms:
            terms.insert(0, p)
    return terms[:30]


def _strip_marker(line: str) -> str:
    """Drop leading list/heading markers ("- ", "* ", "• ", "## ") for cleaner quotes."""
    return re.sub(r"^(?:[-*•]|#{1,6})\s+", "", line.strip())


def _display_intent(intent: str) -> str:
    """Intent text with long URLs collapsed to their host for readable briefings."""
    shown = re.sub(r"(?:https?|github|hn|reddit|file)://\S+", lambda m: domain_of(m.group(0)), intent or "")
    return re.sub(r"\s+", " ", shown).strip()


def _line_trivial(old: str, new: str) -> bool:
    """Is ``old -> new`` a cosmetic edit (punctuation/case/typo/copyright year)?"""
    a = _PUNCT_RE.sub("", old.lower())
    b = _PUNCT_RE.sub("", new.lower())
    if a == b:
        return True
    if _DIGITS_RE.findall(old) != _DIGITS_RE.findall(new):
        # Only digits that changed are year-like inside copyright lines
        if re.search(r"(©|copyright|\(c\)|版权)", old + new, re.I):
            a2 = re.sub(r"\d{4}", "", a)
            b2 = re.sub(r"\d{4}", "", b)
            return a2 == b2
        return False
    ratio = difflib.SequenceMatcher(None, a, b).ratio()
    edit_chars = abs(len(a) - len(b)) + sum(
        max(i2 - i1, j2 - j1)
        for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b).get_opcodes()
        if tag != "equal"
    )
    return ratio >= 0.9 and edit_chars <= 3


def is_trivial_change(diff: DiffResult) -> bool:
    """True when every edited line is cosmetic and no structured signal fired."""
    if not diff.changed:
        return True
    sig = diff.detected_signals
    if any(sig.get(k) for k in ("price_changes", "version_bump", "versions_added", "count_changes", "new_items")):
        return False
    added = [ln for ln in diff.added_lines if _PUNCT_RE.sub("", ln)]
    removed = [ln for ln in diff.removed_lines if _PUNCT_RE.sub("", ln)]
    if not added and not removed:
        return True
    if len(added) != len(removed):
        return False
    return all(_line_trivial(o, n) for o, n in zip(removed, added))


# --------------------------------------------------------------------- heuristic
@dataclass
class _Assessment:
    score: float = 0.0
    critical: bool = False
    reasons: list[str] = field(default_factory=list)
    concepts: dict[str, list[str]] = field(default_factory=dict)
    trigger_hits: list[str] = field(default_factory=list)
    keyword_hits: list[str] = field(default_factory=list)
    intent_concepts: set[str] = field(default_factory=set)
    overlap: set[str] = field(default_factory=set)


def _score_to_urgency(score: float, critical: bool) -> Urgency:
    if critical and score >= 60:
        return Urgency.CRITICAL
    if score >= 60:
        return Urgency.HIGH
    if score >= 35:
        return Urgency.MEDIUM
    if score >= 18:
        return Urgency.LOW
    return Urgency.NONE


def _fmt_pct(pct: float | None) -> str:
    if pct is None:
        return ""
    return f"{pct:+.1f}%".replace("-", "−")


class HeuristicJudge:
    """Deterministic, explainable evaluator. Zero tokens, zero network."""

    mode = "heuristic"

    def assess(self, watch: WatchSpec, diff: DiffResult) -> _Assessment:
        a = _Assessment()
        sig = diff.detected_signals
        added_text = "\n".join(diff.added_lines)
        added_lower = added_text.lower()

        # ---- structured signals
        if sig.get("price_drop"):
            pct = abs(float(sig.get("max_drop_pct") or 0))
            a.score += 30 + (15 if pct >= 20 else 0) + (10 if pct >= 40 else 0)
            a.concepts.setdefault("pricing", []).append("price drop")
            a.reasons.append(f"price drop {pct:.0f}%")
        if sig.get("price_increase"):
            a.score += 25
            a.concepts.setdefault("pricing", []).append("price increase")
            a.reasons.append("price increase")
        if (sig.get("prices_added") or sig.get("prices_removed")) and not sig.get("price_changes"):
            a.score += 12
            a.concepts.setdefault("pricing", []).append("plan change")
            a.reasons.append("pricing table changed")
        bump = sig.get("version_bump")
        if bump:
            a.score += {"major": 45, "minor": 30, "patch": 15, "prerelease": 12, "new": 25}.get(bump, 10)
            a.concepts.setdefault("release", []).append(f"{bump} version")
            a.reasons.append(f"{bump} version bump → {sig.get('latest_version_after')}")
        elif sig.get("versions_added"):
            a.score += 8
            a.concepts.setdefault("release", []).append("version mention")
        for change in (sig.get("count_changes") or [])[:2]:
            a.score += 12
            label = change["label"]
            if re.search(r"position|role|job|opening|vacanc|职位|岗位", label):
                a.concepts.setdefault("jobs", []).append(label)
            a.reasons.append(f"{label}: {change['old']} → {change['new']}")
        new_items = sig.get("new_items") or []
        if new_items:
            a.score += 10 + min(15, 3 * len(new_items))
            a.reasons.append(f"{len(new_items)} new item(s)")

        # ---- trigger words (only on *added* content — removals rarely need waking up)
        for pattern in CRITICAL_TRIGGERS:
            m = re.search(pattern, added_lower)
            if m:
                a.critical = True
                a.trigger_hits.append(m.group(0))
        if a.critical:
            a.score += 60
        high_hits = [m.group(0) for p in HIGH_TRIGGERS if (m := re.search(p, added_lower))]
        med_hits = [m.group(0) for p in MEDIUM_TRIGGERS if (m := re.search(p, added_lower))]
        a.score += min(45, 22 * len(high_hits)) + min(20, 8 * len(med_hits))
        a.trigger_hits.extend(high_hits + med_hits)

        for concept, hits in detect_concepts(added_text).items():
            a.concepts.setdefault(concept, []).extend(hits)

        # ---- intent alignment
        intent_text = " ".join([watch.intent, " ".join(watch.keywords), " ".join(watch.tags)])
        a.intent_concepts = set(detect_concepts(intent_text))
        a.overlap = a.intent_concepts & set(a.concepts)
        a.score += min(40, 20 * len(a.overlap))
        terms = extract_intent_terms(watch.intent, watch.keywords)
        a.keyword_hits = [t for t in terms if _contains(added_lower, t)][:8]
        a.score += min(24, 8 * len(a.keyword_hits))

        if a.intent_concepts and not a.overlap and not a.keyword_hits and not a.critical:
            a.score *= 0.45
            a.reasons.append("change is unrelated to the stated intent")

        # ---- magnitude
        if diff.change_ratio >= 0.3:
            a.score += 10
        elif diff.change_ratio < 0.02 and not sig and not a.trigger_hits:
            a.score -= 10
        a.score = max(0.0, a.score)
        return a

    async def judge(self, watch: WatchSpec, diff: DiffResult, *, url: str = "", title: str = "") -> IntelReport:
        return self.judge_sync(watch, diff, url=url, title=title)

    def judge_sync(self, watch: WatchSpec, diff: DiffResult, *, url: str = "", title: str = "") -> IntelReport:
        source = url or (watch.urls[0] if watch.urls else "")
        subject = truncate(title or watch.name or domain_of(source), 60)

        if not diff.changed:
            return IntelReport(
                should_alert=False, urgency=Urgency.NONE, title=f"No change on {subject}",
                summary="The L1 gate found no meaningful difference.", source_url=source,
                mode="heuristic",
            )
        if is_trivial_change(diff):
            sample = diff.added_lines[:1] or diff.removed_lines[:1]
            return IntelReport(
                should_alert=False,
                urgency=Urgency.NONE,
                title=f"Cosmetic edit ignored on {subject}",
                summary="Only cosmetic edits (whitespace, punctuation, typo fixes or copyright year) changed.",
                why_it_matters="Nothing here relates to what you asked to watch.",
                recommended_action="No action needed.",
                evidence=[f"~ {truncate(s, 160)}" for s in sample],
                source_url=source,
                mode="heuristic",
            )

        a = self.assess(watch, diff)
        urgency = _score_to_urgency(a.score, a.critical)
        floor = watch.min_urgency if watch.min_urgency > Urgency.NONE else Urgency.LOW
        should_alert = urgency >= floor

        sig = diff.detected_signals
        headline = self._headline(sig, a, diff)
        report_title = f"{subject}: {headline}" if headline else f"Change detected on {subject}"
        return IntelReport(
            should_alert=should_alert,
            urgency=urgency,
            title=truncate(report_title, 140),
            summary=self._summary(sig, a, diff),
            why_it_matters=self._why(watch, a, sig),
            recommended_action=self._action(a, should_alert),
            evidence=self._evidence(diff, a),
            source_url=source,
            mode="heuristic",
            tokens_used=0,
        )

    # ------------------------------------------------------------------ prose
    @staticmethod
    def _headline(sig: dict[str, Any], a: _Assessment, diff: DiffResult) -> str:
        parts: list[str] = []
        if a.critical and a.trigger_hits:
            parts.append(f"{a.trigger_hits[0].upper() if a.trigger_hits[0].startswith('cve') else a.trigger_hits[0]} signal")
        changes = sig.get("price_changes") or []
        if changes:
            biggest = sorted(changes, key=lambda c: abs(c.get("pct") or 0), reverse=True)[0]
            verb = "price cut" if biggest["direction"] == "down" else "price hike"
            label = truncate(biggest.get("label") or "", 30)
            parts.append(
                f"{label + ' ' if label else ''}{verb} {biggest['old_raw']} → {biggest['new_raw']} "
                f"({_fmt_pct(biggest.get('pct'))})"
            )
        if sig.get("version_bump") and sig.get("latest_version_after"):
            kind = sig["version_bump"]
            label = {"new": "release", "prerelease": "pre-release"}.get(kind, f"{kind} release")
            parts.append(f"{sig['latest_version_after']} {label}")
        if not parts and sig.get("count_changes"):
            c = sig["count_changes"][0]
            parts.append(f"{c['label']} {c['old']} → {c['new']}")
        if len(parts) < 2 and sig.get("new_items"):
            n = sig.get("new_item_count", len(sig["new_items"]))
            parts.append(f"{n} new item{'s' if n != 1 else ''} — “{truncate(sig['new_items'][0], 70)}”")
        if not parts and a.trigger_hits:
            parts.append(f"“{a.trigger_hits[0]}” mentioned")
        if not parts and a.overlap:
            parts.append(f"{CONCEPT_LABELS.get(sorted(a.overlap)[0], 'relevant')} update")
        return " · ".join(parts[:3])

    @staticmethod
    def _summary(sig: dict[str, Any], a: _Assessment, diff: DiffResult) -> str:
        sentences: list[str] = []
        for c in (sig.get("price_changes") or [])[:3]:
            subject = f"“{truncate(c['label'], 40)}” price" if c.get("label") else "Price"
            sentences.append(
                f"{subject} moved {c['old_raw']} → {c['new_raw']} ({_fmt_pct(c.get('pct'))})."
            )
        if sig.get("version_bump"):
            before = sig.get("latest_version_before") or "none"
            sentences.append(
                f"Version advanced {before} → {sig.get('latest_version_after')} ({sig['version_bump']} bump)."
            )
        for c in (sig.get("count_changes") or [])[:2]:
            sentences.append(f"“{c['label']}” went from {c['old']} to {c['new']}.")
        if sig.get("new_items"):
            items = sig["new_items"][:3]
            sentences.append("New entries: " + "; ".join(f"“{truncate(i, 70)}”" for i in items) + ".")
        hits = list(dict.fromkeys(a.trigger_hits))[:5]
        if hits:
            sentences.append("High-signal terms detected: " + ", ".join(hits) + ".")
        sentences.append(
            f"{diff.change_ratio:.1%} of the content changed (+{len(diff.added_lines)}/−{len(diff.removed_lines)} lines)."
        )
        return " ".join(sentences)

    @staticmethod
    def _why(watch: WatchSpec, a: _Assessment, sig: dict[str, Any]) -> str:
        intent = truncate(_display_intent(watch.intent), 110)
        if a.overlap or a.keyword_hits:
            matched = [CONCEPT_LABELS.get(c, c) for c in sorted(a.overlap)] + [f"“{k}”" for k in a.keyword_hits[:3]]
            head = f"Directly matches your intent “{intent}” ({', '.join(dict.fromkeys(matched))})."
        elif a.critical:
            head = f"Not explicitly in your intent “{intent}”, but critical-severity terms appeared."
        elif a.intent_concepts:
            head = f"Only loosely related to your intent “{intent}”."
        else:
            head = f"Relevant to your watch “{intent}”."
        focus = sorted(a.overlap) or sorted(a.concepts, key=lambda c: -len(a.concepts[c]))
        reasons = [CONCEPT_WHY[c] for c in focus if c in CONCEPT_WHY][:2]
        drop = sig.get("max_drop_pct")
        if drop is not None and abs(drop) >= 30:
            reasons.insert(0, f"A {abs(drop):.0f}% price cut is aggressive — it signals a land-grab, not a routine tweak.")
        if sig.get("version_bump") == "major":
            reasons.append("A major version usually means breaking changes and a new competitive baseline.")
        return " ".join([head, *list(dict.fromkeys(reasons))[:3]])

    @staticmethod
    def _action(a: _Assessment, should_alert: bool) -> str:
        if not should_alert:
            return "No action needed — logged for context."
        order = ["security", "outage", "pricing", "release", "deprecation", "jobs", "funding", "ai"]
        pool = set(a.overlap or a.concepts)
        if a.critical:
            pool |= {c for c in ("security", "outage") if c in a.concepts}
        relevant = [c for c in order if c in pool]
        actions = [CONCEPT_ACTION[c] for c in relevant[:2]]
        return " ".join(actions) or "Open the source and skim the highlighted changes."

    @staticmethod
    def _evidence(diff: DiffResult, a: _Assessment, limit: int = 5) -> list[str]:
        sig = diff.detected_signals
        scored: list[tuple[int, str]] = []
        trigger_res = [re.compile(re.escape(t), re.I) for t in a.trigger_hits[:6]]
        for idx, line in enumerate(diff.added_lines):
            score = 0
            if re.search(r"[$¥￥€£]\s?\d|\d\s?(?:元|USD|EUR)", line):
                score += 5
            if re.search(r"\bv?\d+\.\d+", line):
                score += 3
            if any(r.search(line) for r in trigger_res):
                score += 4
            if any(_contains(line.lower(), k) for k in a.keyword_hits):
                score += 2
            scored.append((score * 1000 - idx, line))
        picked = [ln for _, ln in sorted(scored, reverse=True)[:limit]]
        out: list[str] = []
        for change in (sig.get("price_changes") or [])[:1]:
            for removed in diff.removed_lines:
                if change["old_raw"] in removed:
                    out.append(f"− {truncate(_strip_marker(removed), 200)}")
                    break
        out.extend(f"+ {truncate(_strip_marker(ln), 200)}" for ln in picked)
        if not out and diff.removed_lines:
            out.extend(f"− {truncate(_strip_marker(ln), 200)}" for ln in diff.removed_lines[:limit])
        return out[:limit]


# --------------------------------------------------------------------------- LLM
JUDGE_SYSTEM_PROMPT = """You are WakeMe's L2 Intelligence Judge — a sharp, skeptical intelligence analyst.
A cheap structural diff gate already confirmed that the monitored source changed. Decide whether this
change matters *for the user's stated surveillance intent* and write a crisp intel briefing.

Rules:
- Ignore noise: timestamps, counters, cosmetic/typo edits, marketing fluff, rotating banners, copyright years.
- Alert only when the change is relevant to the intent OR is objectively high-impact (security, outage,
  big price move, major release). Otherwise set should_alert=false and urgency="none" or "low".
- urgency rubric: critical = act within the hour (security exploit, outage, severe breaking change);
  high = act today (major release, large price cut, key competitor move that matches intent);
  medium = worth reading this week; low = FYI; none = not worth attention.
- Be concrete: quote numbers, versions, names. No hedging, no filler. Same language as the intent.
- evidence: 1-5 short verbatim quotes from the diff (prefix added lines with "+ ", removed with "− ").

Reply with ONE JSON object only, exactly these keys:
{"should_alert": bool, "urgency": "none|low|medium|high|critical", "title": str (<=100 chars),
 "summary": str (1-3 sentences: what changed), "why_it_matters": str (tie to the intent),
 "recommended_action": str (one concrete next step), "evidence": [str]}"""


class LLMJudge:
    """LLM-backed judge with strict JSON validation."""

    mode = "llm"

    def __init__(self, llm: LLMClient | LLMConfig) -> None:
        self.client = llm if isinstance(llm, LLMClient) else LLMClient(llm)

    @property
    def available(self) -> bool:
        return self.client.available

    def build_prompt(
        self, watch: WatchSpec, diff: DiffResult, *, url: str, title: str,
        prior: IntelReport | None = None,
    ) -> str:
        max_chars = self.client.config.max_diff_chars
        diff_text = diff.unified_diff
        if len(diff_text) > max_chars:
            diff_text = diff_text[:max_chars] + f"\n... [diff truncated, {len(diff.unified_diff) - max_chars} more chars]"
        payload: dict[str, Any] = {
            "intent": watch.intent,
            "watch_name": watch.name,
            "keywords": watch.keywords,
            "source_url": url,
            "page_title": title,
            "change_stats": {
                "change_ratio": diff.change_ratio,
                "lines_added": len(diff.added_lines),
                "lines_removed": len(diff.removed_lines),
            },
            "detected_signals": diff.detected_signals,
        }
        if prior is not None:
            payload["heuristic_prior"] = {"urgency": prior.urgency.value, "title": prior.title}
        return (
            "SURVEILLANCE CONTEXT (JSON):\n"
            + json.dumps(payload, ensure_ascii=False, indent=1, default=str)
            + "\n\nUNIFIED DIFF (normalized; <TS>/<TOKEN>/<REL> are masked noise):\n"
            + diff_text
        )

    async def judge(
        self, watch: WatchSpec, diff: DiffResult, *, url: str = "", title: str = "",
        prior: IntelReport | None = None,
    ) -> IntelReport:
        source = url or (watch.urls[0] if watch.urls else "")
        prompt = self.build_prompt(watch, diff, url=source, title=title, prior=prior)
        response = await self.client.complete_json(JUDGE_SYSTEM_PROMPT, prompt)
        data = response.data
        if "should_alert" not in data or "title" not in data:
            raise LLMError(f"LLM JSON missing required keys: {sorted(data)}")
        evidence = data.get("evidence") or []
        if isinstance(evidence, str):  # models sometimes return a single quote as a bare string
            evidence = [evidence]
        elif not isinstance(evidence, list):
            evidence = [evidence]
        should_alert = data.get("should_alert")
        if isinstance(should_alert, str):
            should_alert = should_alert.strip().lower() in ("true", "yes", "1")
        report = IntelReport(
            should_alert=bool(should_alert),
            urgency=Urgency.parse(data.get("urgency"), default=Urgency.LOW),
            title=truncate(str(data.get("title") or "Change detected"), 140),
            summary=str(data.get("summary") or ""),
            why_it_matters=str(data.get("why_it_matters") or ""),
            recommended_action=str(data.get("recommended_action") or ""),
            evidence=[truncate(str(e), 240) for e in evidence if str(e).strip()][:5],
            source_url=source,
            mode="llm",
            tokens_used=response.tokens_used,
        )
        if report.should_alert and report.urgency < watch.min_urgency:
            report.should_alert = False
        if report.urgency == Urgency.NONE:
            report.should_alert = False
        return report


class IntelJudge:
    """Facade: LLM when configured (and not offline), heuristic otherwise or on failure."""

    def __init__(self, config: AppConfig | LLMConfig | None = None, *, offline: bool = False, llm_client: LLMClient | None = None) -> None:
        llm_config = config.llm if isinstance(config, AppConfig) else (config or LLMConfig())
        self.offline = offline or (isinstance(config, AppConfig) and config.offline)
        self.heuristic = HeuristicJudge()
        self.llm = LLMJudge(llm_client or LLMClient(llm_config))
        self.last_error: str | None = None

    @property
    def mode(self) -> str:
        return "llm" if (self.llm.available and not self.offline) else "heuristic"

    async def judge(
        self, watch: WatchSpec, diff: DiffResult, *, url: str = "", title: str = "",
        offline: bool | None = None,
    ) -> IntelReport:
        self.last_error = None
        prior = self.heuristic.judge_sync(watch, diff, url=url, title=title)
        use_offline = self.offline if offline is None else (offline or self.offline)
        if use_offline or not self.llm.available or is_trivial_change(diff):
            return prior
        try:
            return await self.llm.judge(watch, diff, url=url, title=title, prior=prior)
        except Exception as exc:  # noqa: BLE001 — never lose an alert because the LLM hiccuped
            self.last_error = f"{type(exc).__name__}: {exc}"
            log.warning("LLM judge failed, falling back to heuristic: %s", self.last_error)
            return prior
