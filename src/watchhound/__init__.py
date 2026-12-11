"""Watchhound — tell it what to watch in plain English; it only wakes you up when something matters.

Two-stage intelligence funnel:

* **L1 Structural Diff Gate** — normalize, fingerprint, diff. Unchanged => 0 LLM tokens.
* **L2 Intelligence Judge** — LLM (OpenAI-compatible / Anthropic) or deterministic heuristic.
"""

from __future__ import annotations

__version__ = "0.1.0"

from .config import load_config, redact_config
from .diff_engine import compute_diff, normalize_text
from .engine import WatchEngine
from .fetchers import FetchResult, detect_source_type, fetch_url
from .judge import HeuristicJudge, IntelJudge, LLMJudge
from .models import (
    AlertRecord,
    AppConfig,
    ChannelConfig,
    DiffResult,
    IntelReport,
    LLMConfig,
    RunLog,
    Snapshot,
    SourceType,
    Urgency,
    WatchSpec,
)
from .planner import HeuristicPlanner, LLMPlanner, plan_watch
from .storage import Storage

__all__ = [
    "__version__",
    "AlertRecord",
    "AppConfig",
    "ChannelConfig",
    "DiffResult",
    "FetchResult",
    "HeuristicJudge",
    "HeuristicPlanner",
    "IntelJudge",
    "IntelReport",
    "LLMConfig",
    "LLMJudge",
    "LLMPlanner",
    "RunLog",
    "Snapshot",
    "SourceType",
    "Storage",
    "Urgency",
    "WatchEngine",
    "WatchSpec",
    "compute_diff",
    "detect_source_type",
    "fetch_url",
    "load_config",
    "normalize_text",
    "plan_watch",
    "redact_config",
]
