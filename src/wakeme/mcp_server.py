"""Zero-dependency stdio MCP server (JSON-RPC 2.0, newline-delimited).

Plug WakeMe into Claude Code / Cursor / any MCP client::

    {"mcpServers": {"wakeme": {"command": "wakeme", "args": ["mcp"]}}}

Tools: ``add_watch``, ``list_watches``, ``run_check``, ``list_alerts``, ``get_status``.
stdout carries protocol messages only; all human output goes to stderr.
"""

from __future__ import annotations

import asyncio
import json
import sys
from typing import Any, Callable, TextIO

from rich.console import Console

from . import __version__
from .config import load_config, redact_config
from .engine import WatchEngine
from .models import AppConfig, CheckOutcome, Urgency
from .planner import plan_watch
from .storage import AmbiguousWatchIdError, Storage, WatchNotFoundError
from .utils import format_interval, to_iso, utcnow

__all__ = ["MCPServer", "serve_stdio", "TOOLS", "RESOURCES", "SUPPORTED_PROTOCOL_VERSIONS"]

SUPPORTED_PROTOCOL_VERSIONS = ("2025-06-18", "2025-03-26", "2024-11-05")
LATEST_PROTOCOL_VERSION = SUPPORTED_PROTOCOL_VERSIONS[0]

PARSE_ERROR = -32700
INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602
INTERNAL_ERROR = -32603

TOOLS: list[dict[str, Any]] = [
    {
        "name": "add_watch",
        "title": "Add a watch",
        "description": (
            "Create a surveillance watch from a plain-language intent (English or Chinese). "
            "Supports web pages, RSS/Atom, GitHub releases (github://owner/repo), Hacker News "
            "(hn://top, hn://search?q=...), Reddit (reddit://sub), X accounts (x://@user) and local files. Example: "
            "'Watch https://linear.app/pricing for price drops every 6h, notify Slack'."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "prompt": {"type": "string", "description": "What to watch and why, in plain language."},
                "urls": {"type": "array", "items": {"type": "string"}, "description": "Extra target URLs."},
                "interval": {"type": "string", "description": "Polling interval, e.g. 30m, 2h, 1d."},
                "channels": {"type": "array", "items": {"type": "string"},
                             "description": "console, markdown, desktop, ntfy, bark, serverchan, feishu, dingtalk, slack, "
                                            "telegram, discord, webhook"},
                "name": {"type": "string"},
                "min_urgency": {"type": "string", "enum": ["low", "medium", "high", "critical"]},
                "run_baseline": {"type": "boolean", "description": "Capture a baseline snapshot immediately.", "default": False},
            },
            "required": ["prompt"],
            "additionalProperties": False,
        },
    },
    {
        "name": "list_watches",
        "title": "List watches",
        "description": "List all watches with targets, interval, status and alert counts.",
        "inputSchema": {
            "type": "object",
            "properties": {"enabled_only": {"type": "boolean", "default": False}},
            "additionalProperties": False,
        },
    },
    {
        "name": "run_check",
        "title": "Run a check",
        "description": (
            "Run the L1 diff gate + L2 judge now for one watch (watch_id) or all watches. "
            "Returns per-target status (baseline / no_change / suppressed / alerted / error) and intel reports."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "watch_id": {"type": "string", "description": "Watch id (or unique prefix). Omit for all."},
                "dry_run": {"type": "boolean", "default": False, "description": "Do not persist or notify."},
                "offline": {"type": "boolean", "default": False, "description": "Force the heuristic judge."},
                "force": {"type": "boolean", "default": False, "description": "Include paused watches."},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "list_alerts",
        "title": "List alerts",
        "description": "Recent intel briefings (newest first), optionally filtered by urgency or watch.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "limit": {"type": "integer", "minimum": 1, "maximum": 200, "default": 10},
                "min_urgency": {"type": "string", "enum": ["low", "medium", "high", "critical"]},
                "watch_id": {"type": "string"},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "get_status",
        "title": "Get status",
        "description": "Funnel KPIs: active watches, checks, L1 noise-blocked skips, alerts, tokens saved.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
]

RESOURCES: list[dict[str, Any]] = [
    {
        "uri": "wakeme://alerts/latest.md",
        "name": "latest-alerts-markdown",
        "title": "Latest Intel Briefings (Markdown)",
        "description": "Human- and agent-readable Markdown digest of the 20 most recent WakeMe intelligence alerts.",
        "mimeType": "text/markdown",
    },
    {
        "uri": "wakeme://alerts/latest.json",
        "name": "latest-alerts-json",
        "title": "Latest Intel Briefings (JSON)",
        "description": "Structured JSON feed of the 20 most recent WakeMe intelligence alerts.",
        "mimeType": "application/json",
    },
    {
        "uri": "wakeme://watches.json",
        "name": "watches-json",
        "title": "Active Watch Fleet (JSON)",
        "description": "All configured watches, targets, intervals and alert counts (custom request headers redacted).",
        "mimeType": "application/json",
    },
    {
        "uri": "wakeme://status.json",
        "name": "status-json",
        "title": "Funnel Telemetry & Status (JSON)",
        "description": "Two-stage funnel KPIs, L1 noise-filter rate, estimated tokens saved and active judge metadata.",
        "mimeType": "application/json",
    },
]


class ToolError(Exception):
    """A tool-level failure reported back as ``isError: true`` (not a protocol error)."""


class RPCError(Exception):
    def __init__(self, code: int, message: str, data: Any = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.data = data


def _outcome_json(o: CheckOutcome) -> dict[str, Any]:
    data: dict[str, Any] = {
        "watch_id": o.watch_id,
        "watch_name": o.watch_name,
        "url": o.url,
        "status": o.status,
        "tokens_used": o.tokens_used,
        "tokens_saved": o.tokens_saved,
        "duration_ms": o.duration_ms,
    }
    if o.diff is not None and o.diff.changed:
        data["change_ratio"] = o.diff.change_ratio
        data["signals"] = o.diff.detected_signals
    if o.report is not None:
        data["report"] = o.report.model_dump(mode="json")
    if o.alert_id:
        data["alert_id"] = o.alert_id
    if o.deliveries:
        data["deliveries"] = o.deliveries
    if o.error:
        data["error"] = o.error
    return data


class MCPServer:
    """Transport-agnostic MCP request handler (see :func:`serve_stdio`)."""

    def __init__(
        self,
        config: AppConfig | None = None,
        storage: Storage | None = None,
        engine: WatchEngine | None = None,
        *,
        log_stream: TextIO | None = None,
    ) -> None:
        self.config = config or load_config()
        self.storage = storage or (engine.storage if engine else Storage(self.config.db_path))
        # Engine/notifier console output must never pollute stdout (the protocol channel).
        err_console = Console(file=log_stream or sys.stderr)
        self.engine = engine or WatchEngine(self.config, self.storage, console=err_console)
        self.initialized = False
        self.client_info: dict[str, Any] = {}
        self._handlers: dict[str, Callable[[dict[str, Any]], Any]] = {
            "add_watch": self._tool_add_watch,
            "list_watches": self._tool_list_watches,
            "run_check": self._tool_run_check,
            "list_alerts": self._tool_list_alerts,
            "get_status": self._tool_get_status,
        }

    # ------------------------------------------------------------- dispatch
    async def handle(self, message: Any) -> dict[str, Any] | list[dict[str, Any]] | None:
        """Handle one decoded JSON-RPC message (or batch). Returns the response or None."""
        if isinstance(message, list):
            if not message:
                return self._error(None, INVALID_REQUEST, "Empty batch")
            responses = [r for r in [await self._handle_one(m) for m in message] if r is not None]
            return responses or None
        return await self._handle_one(message)

    async def _handle_one(self, message: Any) -> dict[str, Any] | None:
        if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
            return self._error(message.get("id") if isinstance(message, dict) else None,
                               INVALID_REQUEST, "Invalid JSON-RPC 2.0 request")
        method = message.get("method")
        msg_id = message.get("id")
        is_notification = "id" not in message
        if not isinstance(method, str):
            if is_notification:
                return None  # a response from the client — nothing to do
            return self._error(msg_id, INVALID_REQUEST, "Missing method")
        params = message.get("params") or {}
        if not isinstance(params, dict):
            return None if is_notification else self._error(msg_id, INVALID_PARAMS, "params must be an object")
        try:
            result = await self._route(method, params)
        except RPCError as exc:
            return None if is_notification else self._error(msg_id, exc.code, exc.message, exc.data)
        except Exception as exc:  # noqa: BLE001
            return None if is_notification else self._error(msg_id, INTERNAL_ERROR, f"{type(exc).__name__}: {exc}")
        if is_notification:
            return None
        return {"jsonrpc": "2.0", "id": msg_id, "result": result}

    async def _route(self, method: str, params: dict[str, Any]) -> Any:
        if method == "initialize":
            requested = str(params.get("protocolVersion") or LATEST_PROTOCOL_VERSION)
            version = requested if requested in SUPPORTED_PROTOCOL_VERSIONS else LATEST_PROTOCOL_VERSION
            self.client_info = params.get("clientInfo") or {}
            self.initialized = True
            return {
                "protocolVersion": version,
                "capabilities": {
                    "tools": {"listChanged": False},
                    "resources": {"subscribe": False, "listChanged": False},
                },
                "serverInfo": {"name": "wakeme", "title": "WakeMe", "version": __version__},
                "instructions": (
                    "WakeMe monitors web pages, feeds, GitHub releases, Hacker News and Reddit. "
                    "Use add_watch with a plain-language intent, run_check to sweep now, "
                    "list_alerts to read intel briefings, get_status for funnel KPIs, "
                    "or read wakeme://alerts/latest.md and wakeme://watches.json as MCP resources "
                    "(compatible with openai/mcpfs filesystem mounts)."
                ),
            }
        if method in ("notifications/initialized", "initialized", "notifications/cancelled"):
            return None
        if method == "ping":
            return {}
        if method == "tools/list":
            return {"tools": TOOLS}
        if method == "tools/call":
            name = params.get("name")
            args = params.get("arguments") or {}
            if name not in self._handlers:
                raise RPCError(INVALID_PARAMS, f"Unknown tool: {name}")
            if not isinstance(args, dict):
                raise RPCError(INVALID_PARAMS, "arguments must be an object")
            return await self._call_tool(name, args)
        if method == "resources/list":
            return {"resources": RESOURCES}
        if method == "resources/read":
            uri = params.get("uri")
            if not isinstance(uri, str) or not uri.strip():
                raise RPCError(INVALID_PARAMS, "'uri' is required")
            return await self._read_resource(uri.strip())
        if method == "prompts/list":
            return {"prompts": []}
        raise RPCError(METHOD_NOT_FOUND, f"Method not found: {method}")

    async def _call_tool(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        try:
            payload = await self._handlers[name](args)
        except (ToolError, WatchNotFoundError, AmbiguousWatchIdError, ValueError) as exc:
            message = str(exc.args[0]) if exc.args else str(exc)
            return {"content": [{"type": "text", "text": f"Error: {message}"}], "isError": True}
        text = json.dumps(payload, ensure_ascii=False, indent=2, default=str)
        result: dict[str, Any] = {"content": [{"type": "text", "text": text}], "isError": False}
        if isinstance(payload, dict):
            result["structuredContent"] = payload
        return result

    @staticmethod
    def _error(msg_id: Any, code: int, message: str, data: Any = None) -> dict[str, Any]:
        err: dict[str, Any] = {"code": code, "message": message}
        if data is not None:
            err["data"] = data
        return {"jsonrpc": "2.0", "id": msg_id, "error": err}

    # ---------------------------------------------------------------- tools
    async def _tool_add_watch(self, args: dict[str, Any]) -> dict[str, Any]:
        prompt = str(args.get("prompt") or "").strip()
        if not prompt:
            raise ToolError("'prompt' is required")
        urls = args.get("urls") or []
        if isinstance(urls, str):
            urls = [urls]
        watch = await plan_watch(
            prompt,
            self.config,
            urls=[str(u) for u in urls],
            interval=args.get("interval"),
            channels=args.get("channels"),
            name=args.get("name"),
            min_urgency=args.get("min_urgency"),
        )
        self.storage.save_watch(watch)
        result: dict[str, Any] = {"created": True, "watch": self._watch_json(watch)}
        if args.get("run_baseline"):
            outcomes = await self.engine.run_watch(watch.id, force=True)
            result["baseline"] = [_outcome_json(o) for o in outcomes]
        return result

    def _watch_json(self, watch: Any, alert_counts: dict[str, int] | None = None) -> dict[str, Any]:
        data = watch.model_dump(mode="json", exclude={"headers"})
        data["interval"] = format_interval(watch.interval_seconds)
        if alert_counts is not None:
            data["alert_count"] = alert_counts.get(watch.id, 0)
        return data

    async def _tool_list_watches(self, args: dict[str, Any]) -> dict[str, Any]:
        counts = self.storage.alert_counts()
        watches = self.storage.list_watches(enabled_only=bool(args.get("enabled_only")))
        return {"count": len(watches), "watches": [self._watch_json(w, counts) for w in watches]}

    async def _tool_run_check(self, args: dict[str, Any]) -> dict[str, Any]:
        kwargs = {
            "force": bool(args.get("force")),
            "dry_run": bool(args.get("dry_run")),
            "offline": bool(args.get("offline")),
        }
        watch_id = args.get("watch_id")
        if watch_id:
            outcomes = await self.engine.run_watch(str(watch_id), **kwargs)
        else:
            outcomes = await self.engine.run_all(**kwargs)
        summary: dict[str, int] = {}
        for o in outcomes:
            summary[o.status] = summary.get(o.status, 0) + 1
        return {
            "checked": len(outcomes),
            "summary": summary,
            "tokens_used": sum(o.tokens_used for o in outcomes),
            "tokens_saved": sum(o.tokens_saved for o in outcomes),
            "results": [_outcome_json(o) for o in outcomes],
        }

    async def _tool_list_alerts(self, args: dict[str, Any]) -> dict[str, Any]:
        try:
            limit = max(1, min(200, int(args.get("limit") or 10)))
        except (TypeError, ValueError) as exc:
            raise ToolError("'limit' must be an integer") from exc
        min_urgency = args.get("min_urgency")
        if min_urgency:
            min_urgency = Urgency.parse(min_urgency)
        watch_id = args.get("watch_id")
        if watch_id:
            watch_id = self.storage.resolve_watch(str(watch_id)).id
        alerts = self.storage.list_alerts(limit, watch_id=watch_id, min_urgency=min_urgency)
        return {"count": len(alerts), "alerts": [a.model_dump(mode="json") for a in alerts]}

    async def _tool_get_status(self, args: dict[str, Any]) -> dict[str, Any]:
        stats = self.storage.get_stats()
        cfg = redact_config(self.config)
        return {
            "version": __version__,
            "judge_mode": self.engine.judge.mode,
            "llm_provider": self.config.llm.resolved_provider(),
            "llm_model": self.config.llm.active_model,
            "db_path": cfg["db_path"],
            "configured_channels": self.config.channels.configured_channels(),
            "stats": stats,
            "generated_at": to_iso(utcnow()),
        }

    # ------------------------------------------------------------ resources
    async def _read_resource(self, uri: str) -> dict[str, Any]:
        if uri == "wakeme://alerts/latest.md":
            alerts = self.storage.list_alerts(20)
            lines = ["# WakeMe — Latest Intel Briefings", ""]
            if not alerts:
                lines.append("_No intelligence alerts recorded yet._")
            for alert in alerts:
                lines.append(f"## [{alert.urgency.value.upper()}] {alert.title}")
                lines.append(f"- **Watch**: {alert.watch_name} (`{alert.watch_id}`)")
                lines.append(f"- **Source**: {alert.source_url}")
                lines.append(f"- **Detected**: {to_iso(alert.created_at)}")
                lines.append(f"- **Summary**: {alert.summary}")
                if alert.why_it_matters:
                    lines.append(f"- **Why it matters**: {alert.why_it_matters}")
                if alert.recommended_action:
                    lines.append(f"- **Recommended action**: {alert.recommended_action}")
                if alert.evidence:
                    lines.append("- **Evidence**:")
                    for quote in alert.evidence[:5]:
                        lines.append(f"  - `{quote}`")
                lines.append("")
            return {
                "contents": [
                    {"uri": uri, "mimeType": "text/markdown", "text": "\n".join(lines).rstrip() + "\n"}
                ]
            }
        if uri == "wakeme://alerts/latest.json":
            payload = await self._tool_list_alerts({"limit": 20})
            return {
                "contents": [
                    {
                        "uri": uri,
                        "mimeType": "application/json",
                        "text": json.dumps(payload, ensure_ascii=False, indent=2, default=str),
                    }
                ]
            }
        if uri == "wakeme://watches.json":
            payload = await self._tool_list_watches({})
            return {
                "contents": [
                    {
                        "uri": uri,
                        "mimeType": "application/json",
                        "text": json.dumps(payload, ensure_ascii=False, indent=2, default=str),
                    }
                ]
            }
        if uri == "wakeme://status.json":
            payload = await self._tool_get_status({})
            return {
                "contents": [
                    {
                        "uri": uri,
                        "mimeType": "application/json",
                        "text": json.dumps(payload, ensure_ascii=False, indent=2, default=str),
                    }
                ]
            }
        raise RPCError(INVALID_PARAMS, f"Unknown resource URI: {uri}")


async def serve_stdio(
    server: MCPServer | None = None,
    *,
    stdin: TextIO | None = None,
    stdout: TextIO | None = None,
) -> None:
    """Serve newline-delimited JSON-RPC over stdio until EOF."""
    server = server or MCPServer()
    reader = stdin or sys.stdin
    writer = stdout or sys.stdout

    def write(obj: Any) -> None:
        writer.write(json.dumps(obj, ensure_ascii=False, separators=(",", ":")) + "\n")
        writer.flush()

    while True:
        line = await asyncio.to_thread(reader.readline)
        if not line:
            break
        line = line.strip()
        if not line:
            continue
        try:
            message = json.loads(line)
        except ValueError as exc:
            write({"jsonrpc": "2.0", "id": None, "error": {"code": PARSE_ERROR, "message": f"Parse error: {exc}"}})
            continue
        response = await server.handle(message)
        if response is not None:
            write(response)
