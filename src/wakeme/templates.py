"""Curated starter templates: one command (or one click) to a useful watch.

Each template is a fully specified surveillance intent — prompt, target, interval, urgency
floor, tags and trigger keywords — in English and Chinese. Templates whose target is
personal (your competitor's pricing page, your dream company's careers page) ship with an
*example* URL and ``url_required=True``: the CLI asks for ``--url`` instead of silently
watching somebody else's page.

Used by ``wakeme templates``, ``wakeme add --template <slug>``, ``wakeme init`` and the
Web UI (``GET /api/templates``).
"""

from __future__ import annotations

import re
import shlex
from dataclasses import asdict, dataclass
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:  # pragma: no cover
    from .models import AppConfig, WatchSpec

__all__ = [
    "TEMPLATES",
    "StarterTemplate",
    "get_template",
    "list_templates",
    "plan_from_template",
    "short_target",
    "template_command",
]


@dataclass(frozen=True)
class StarterTemplate:
    slug: str
    emoji: str
    title_en: str
    title_zh: str
    description_en: str
    description_zh: str
    prompt_en: str
    prompt_zh: str
    url: str
    #: ``True`` → ``url`` is only an example; the user must point the template at their own target.
    url_required: bool
    interval: str
    min_urgency: str
    tags: tuple[str, ...] = ()
    keywords: tuple[str, ...] = ()

    def prompt(self, lang: str = "en") -> str:
        return self.prompt_zh if lang.lower().startswith("zh") else self.prompt_en

    def title(self, lang: str = "en") -> str:
        return self.title_zh if lang.lower().startswith("zh") else self.title_en

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["tags"] = list(self.tags)
        data["keywords"] = list(self.keywords)
        data["command"] = template_command(self)
        return data


_ALL: tuple[StarterTemplate, ...] = (
    StarterTemplate(
        slug="github-releases",
        emoji="🐙",
        title_en="GitHub release radar",
        title_zh="GitHub 发版雷达",
        description_en="Track major releases of a GitHub repo — breaking changes, security fixes, new majors.",
        description_zh="追踪 GitHub 仓库的重要发版：破坏性变更、安全修复、大版本更新。",
        prompt_en=(
            "Wake me up when this repo ships a new release — especially major/minor versions, breaking "
            "changes, deprecations or security fixes. Skip nightly and alpha noise."
        ),
        prompt_zh="这个仓库发新版本就叫醒我，重点关注大版本、破坏性变更、弃用和安全修复，忽略 nightly / alpha 噪音。",
        url="github://openai/codex",
        url_required=False,
        interval="30m",
        min_urgency="medium",
        tags=("github", "release"),
        keywords=("release", "major", "breaking change", "deprecated", "security", "cve"),
    ),
    StarterTemplate(
        slug="hn-ai",
        emoji="🟧",
        title_en="Hacker News · AI agent launches",
        title_zh="Hacker News · AI Agent 热帖",
        description_en="High-signal AI / agent launches on Hacker News with 100+ points.",
        description_zh="Hacker News 上 100+ 分的高价值 AI / Agent 发布与讨论。",
        prompt_en=(
            "Watch Hacker News for high-signal AI agent stories with 100+ points — new open-source agent "
            "frameworks, model launches, MCP servers, benchmark drama."
        ),
        prompt_zh="盯紧 Hacker News 上 100 分以上的 AI Agent 热帖：开源 Agent 框架、新模型发布、MCP 服务器、评测风波。",
        url="hn://search?q=ai+agent&points=100",
        url_required=False,
        interval="2h",
        min_urgency="low",
        tags=("hackernews", "ai"),
        keywords=("agent", "llm", "mcp", "open source", "launch", "model"),
    ),
    StarterTemplate(
        slug="price-drop",
        emoji="💲",
        title_en="Price-drop sentinel",
        title_zh="降价哨兵",
        description_en="Watch a product / SaaS pricing page for discounts, price changes or new tiers.",
        description_zh="盯住商品或 SaaS 定价页：降价、涨价、新增套餐或免费额度变化。",
        prompt_en=(
            "Alert me when this pricing page changes a price, launches a discount, or adds/removes a plan "
            "or free tier. Ignore copy edits, timestamps and footer changes."
        ),
        prompt_zh="定价页只要降价、涨价、打折，或新增/下架套餐与免费额度就叫醒我；文案润色、时间戳和页脚变化不要打扰我。",
        url="https://linear.app/pricing",
        url_required=True,
        interval="6h",
        min_urgency="medium",
        tags=("pricing", "competitor"),
        keywords=("price", "pricing", "discount", "plan", "free", "降价", "套餐"),
    ),
    StarterTemplate(
        slug="job-radar",
        emoji="💼",
        title_en="Job radar",
        title_zh="职位雷达",
        description_en="Watch a company careers page for new engineering roles that match you.",
        description_zh="盯住公司招聘页，出现匹配你的工程类新职位时提醒。",
        prompt_en=(
            "Alert me when new engineering roles appear on this careers page (infrastructure, backend, AI/ML, "
            "security; remote friendly). Ignore closed postings and generic culture copy."
        ),
        prompt_zh="招聘页出现新的工程类职位（基础设施、后端、AI/ML、安全，可远程优先）就提醒我；已关闭职位和企业文化文案忽略。",
        url="https://www.anthropic.com/jobs",
        url_required=True,
        interval="1d",
        min_urgency="low",
        tags=("jobs",),
        keywords=("engineer", "infrastructure", "backend", "machine learning", "security", "remote", "hiring"),
    ),
    StarterTemplate(
        slug="rss-digest",
        emoji="📰",
        title_en="RSS / Atom tech digest",
        title_zh="RSS / Atom 技术简报",
        description_en="Follow a tech blog feed and only surface substantial posts — minor updates are filtered out.",
        description_zh="订阅技术博客 RSS，只推送有分量的文章，小修小补自动过滤。",
        prompt_en=(
            "Follow this tech blog feed and only wake me for substantial posts — launches, deep dives, "
            "security advisories. Filter out minor updates and link roundups."
        ),
        prompt_zh="订阅这个技术博客，只在发布重磅文章（新产品、深度解析、安全公告）时叫醒我，小更新和链接合集过滤掉。",
        url="https://github.blog/feed/",
        url_required=False,
        interval="6h",
        min_urgency="low",
        tags=("rss", "blog"),
        keywords=("launch", "release", "security", "deep dive", "announcing"),
    ),
)

TEMPLATES: dict[str, StarterTemplate] = {tpl.slug: tpl for tpl in _ALL}


def list_templates() -> list[StarterTemplate]:
    return list(TEMPLATES.values())


def get_template(slug: str) -> StarterTemplate:
    """Look up a template by slug (case-insensitive, ``_`` == ``-``). Raises ``ValueError``."""
    key = str(slug or "").strip().lower().replace("_", "-")
    if key in TEMPLATES:
        return TEMPLATES[key]
    raise ValueError(
        f"Unknown template {slug!r}. Available: {', '.join(TEMPLATES)} (run `wakeme templates` to see them)."
    )


def template_command(tpl: StarterTemplate) -> str:
    """The copy-paste CLI command that deploys ``tpl``."""
    cmd = f"wakeme add --template {tpl.slug}"
    if tpl.url_required:
        cmd += f" --url {shlex.quote(tpl.url)}"
    return cmd


def short_target(url: str, limit: int = 60) -> str:
    """``https://linear.app/pricing/`` → ``linear.app/pricing``; ``github://openai/codex`` → ``openai/codex``."""
    text = re.sub(r"^[a-z][a-z0-9+.-]*://", "", url.strip(), flags=re.I).rstrip("/")
    text = re.sub(r"^www\.", "", text)
    return text if len(text) <= limit else text[: limit - 1] + "…"


async def plan_from_template(
    tpl: StarterTemplate,
    config: "AppConfig",
    *,
    url: str | None = None,
    prompt: str | None = None,
    interval: str | None = None,
    channels: list[str] | None = None,
    name: str | None = None,
    min_urgency: str | None = None,
    tags: list[str] | None = None,
    lang: str = "en",
) -> "WatchSpec":
    """Build a ready-to-save watch from a template (heuristic planner: instant, deterministic, 0 tokens)."""
    from .planner import plan_watch

    target = (url or "").strip()
    if not target:
        if tpl.url_required:
            raise ValueError(
                f"Template '{tpl.slug}' needs your own target. Example:\n"
                f"  wakeme add --template {tpl.slug} --url {shlex.quote(tpl.url)}"
            )
        target = tpl.url
    if re.fullmatch(r"[\w.-]+/[\w.-]+", target) and tpl.slug == "github-releases":
        target = f"github://{target}"  # `--url owner/repo` shorthand
    is_query = target.lower().startswith("hn://")
    default_name = tpl.title(lang) if is_query else f"{tpl.title(lang)} · {short_target(target)}"
    watch = await plan_watch(
        prompt or tpl.prompt(lang), config, urls=[target], interval=interval or tpl.interval,
        channels=channels, name=name or default_name, min_urgency=min_urgency or tpl.min_urgency,
        tags=[*tpl.tags, *(tags or []), "template"], offline=True,
    )
    if not prompt:
        watch.keywords = list(dict.fromkeys([*tpl.keywords, *watch.keywords]))[:12]
    return watch
