"""Radar Command Center — a tiny, dependency-free pure-ASGI web app.

Serves the single-file dashboard (``index.html``) plus a small JSON REST API on top of
:class:`~wakeme.storage.Storage` and :class:`~wakeme.engine.WatchEngine`::

    GET    /                              dashboard (text/html)
    GET    /api/health                    {"status": "ok", "version": ...}
    GET    /api/stats                     funnel KPIs
    GET    /api/watches                   watches + latest run / alert info
    POST   /api/watches                   plan + persist a watch from natural language (201)
    POST   /api/watches/{id}/run          sweep one watch now
    POST   /api/watches/{id}/toggle       pause / resume
    DELETE /api/watches/{id}              remove a watch
    GET    /api/alerts                    ?urgency=<min>&limit=&watch_id=
    GET    /api/runs                      ?limit=&watch_id=
    GET    /api/templates                 curated starter templates (EN + 中文)
    GET    /api/providers                 active brain + local CLIs / API presets (availability only)
    POST   /api/demo                      one-click offline 3-step demo, persisted into this dashboard

Run it with ``wakeme ui`` (uvicorn) or any ASGI server: ``uvicorn wakeme.web.app:app``.

Safety: request bodies are capped, mutating requests must be same-origin JSON (blocks
drive-by CSRF from other sites against the localhost server), watch ``headers`` (which may
hold auth tokens) and config secrets are never serialized, and unexpected errors return a
generic 500 without tracebacks. ``/api/providers`` reports availability booleans only — no
keys, no base URLs, no CLI argv — so nothing secret can leak from it.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Awaitable, Callable, Mapping
from urllib.parse import parse_qs, urlsplit

from rich.console import Console

from .. import __version__
from ..config import load_config
from ..engine import DASHBOARD_DEMO_WATCH_ID, WatchEngine, run_dashboard_demo
from ..models import AppConfig, CheckOutcome, RunLog, Urgency, WatchSpec
from ..notifiers import SUPPORTED_CHANNELS
from ..planner import plan_watch
from ..providers import API_PRESETS, brain_display_name, detect_available_providers
from ..storage import AmbiguousWatchIdError, Storage, WatchNotFoundError
from ..templates import list_templates
from ..utils import format_interval, parse_interval, to_iso, truncate

__all__ = ["WakeMeWebApp", "create_app", "app", "MAX_BODY_BYTES", "INDEX_PATH"]

log = logging.getLogger(__name__)

Scope = Mapping[str, Any]
Receive = Callable[[], Awaitable[dict[str, Any]]]
Send = Callable[[dict[str, Any]], Awaitable[None]]

INDEX_PATH = Path(__file__).with_name("index.html")
MAX_BODY_BYTES = 64 * 1024
MAX_PROMPT_CHARS = 4000
MAX_URLS = 20
MAX_DIFF_CHARS = 8000

_SECURITY_HEADERS: list[tuple[bytes, bytes]] = [
    (b"x-content-type-options", b"nosniff"),
    (b"referrer-policy", b"no-referrer"),
    (b"x-frame-options", b"DENY"),
]
_INDEX_CSP = (
    "default-src 'none'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data:; connect-src 'self'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'"
)
_CHANNEL_ALIASES = {"lark": "feishu", "md": "markdown", "tg": "telegram", "terminal": "console"}


# ----------------------------------------------------------------------------- plumbing
class HTTPError(Exception):
    """Raised by handlers to produce a JSON error response."""

    def __init__(self, status: int, message: str, *, headers: list[tuple[bytes, bytes]] | None = None) -> None:
        super().__init__(message)
        self.status = status
        self.message = message
        self.headers = headers or []


@dataclass
class Request:
    method: str
    path: str
    query: dict[str, list[str]]
    headers: dict[str, str]
    body: bytes
    params: dict[str, str]

    def arg(self, name: str) -> str | None:
        values = self.query.get(name)
        return values[0].strip() if values and values[0].strip() else None

    def json(self) -> dict[str, Any]:
        """Parse the body as a JSON object (empty body -> ``{}``)."""
        if not self.body.strip():
            return {}
        try:
            data = json.loads(self.body.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            raise HTTPError(400, f"Request body is not valid JSON: {exc}") from None
        if not isinstance(data, dict):
            raise HTTPError(400, "Request body must be a JSON object")
        return data


@dataclass
class Response:
    status: int = 200
    body: bytes = b""
    content_type: str = "application/json; charset=utf-8"
    headers: list[tuple[bytes, bytes]] | None = None


def json_response(data: Any, status: int = 200) -> Response:
    body = json.dumps(data, ensure_ascii=False, default=str, separators=(",", ":")).encode("utf-8")
    return Response(status=status, body=body)


def _error_response(status: int, message: str, headers: list[tuple[bytes, bytes]] | None = None) -> Response:
    resp = json_response({"error": message, "status": status}, status)
    resp.headers = headers
    return resp


Handler = Callable[[Request], Awaitable[Response]]


def _parse_bool(value: Any, field: str, default: bool = False) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)) and value in (0, 1):
        return bool(value)
    if isinstance(value, str) and value.strip().lower() in {"true", "1", "yes", "on", "false", "0", "no", "off"}:
        return value.strip().lower() in {"true", "1", "yes", "on"}
    raise HTTPError(400, f"'{field}' must be a boolean")


def _parse_limit(raw: str | None, default: int, maximum: int = 200) -> int:
    if raw is None:
        return default
    try:
        value = int(raw)
    except ValueError:
        raise HTTPError(400, "'limit' must be an integer") from None
    return max(1, min(maximum, value))


def _str_list(value: Any, field: str) -> list[str]:
    if value is None or value == "":
        return []
    if isinstance(value, str):
        value = [part for part in value.split(",")]
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise HTTPError(400, f"'{field}' must be a list of strings")
    return [v.strip() for v in value if v.strip()]


# --------------------------------------------------------------------------- serializers
def _watch_json(watch: WatchSpec) -> dict[str, Any]:
    # ``headers`` may carry auth tokens / cookies — never expose them.
    data = watch.model_dump(mode="json", exclude={"headers"})
    data["interval"] = format_interval(watch.interval_seconds)
    data["next_check_at"] = to_iso(watch.next_check_at())
    data["has_custom_headers"] = bool(watch.headers)
    return data


def _run_json(run: RunLog, names: Mapping[str, str] | None = None) -> dict[str, Any]:
    data = run.model_dump(mode="json")
    if names is not None:
        data["watch_name"] = names.get(run.watch_id, "")
    return data


def _outcome_json(o: CheckOutcome) -> dict[str, Any]:
    data: dict[str, Any] = {
        "watch_id": o.watch_id,
        "watch_name": o.watch_name,
        "url": o.url,
        "status": o.status,
        "tokens_used": o.tokens_used,
        "tokens_saved": o.tokens_saved,
        "duration_ms": o.duration_ms,
        "alert_id": o.alert_id,
        "error": o.error,
    }
    if o.diff is not None:
        data["diff"] = {
            "changed": o.diff.changed,
            "is_baseline": o.diff.is_baseline,
            "change_ratio": o.diff.change_ratio,
            "lines_added": len(o.diff.added_lines),
            "lines_removed": len(o.diff.removed_lines),
            "signals": o.diff.detected_signals,
            "unified_diff": truncate(o.diff.unified_diff, MAX_DIFF_CHARS),
        }
    if o.report is not None:
        data["report"] = o.report.model_dump(mode="json")
    if o.deliveries:
        data["deliveries"] = o.deliveries
    return data


def providers_json(config: AppConfig) -> dict[str, Any]:
    """Brain availability for the UI — an explicit allow-list of fields, so no secret can slip in.

    Never included: API keys (only *whether* one is set), base URLs (may embed tokens), the
    custom CLI argv (may embed flags/tokens) and absolute binary paths.
    """
    report = detect_available_providers(config)
    active = report.active
    cli = [
        {
            "name": row.name,
            "display": brain_display_name(row.name),
            "label": row.label,
            "vendor": row.vendor,
            "binary": row.binary if row.name != "custom-cli" else None,
            "detected": row.detected,
            "active": row.active,
            "switch": f"wakeme --provider {row.name} run",
            "env_switch": f"export WAKEME_LLM_PROVIDER={row.name}",
            "install_hint": row.install_hint if row.name != "custom-cli" else "",
        }
        for row in report.cli
        if row.name != "custom-cli" or row.active
    ]
    api = [
        {
            "name": row.name,
            "display": brain_display_name(row.name),
            "label": row.label,
            "region": row.region,
            "env_var": API_PRESETS[row.name].primary_env,
            "default_model": row.default_model,
            "status": row.status,
            "configured": row.configured,
            "active": row.active,
            "switch": f"wakeme --provider {row.name} run",
            "key_hint": (f"export {API_PRESETS[row.name].primary_env}=..." if API_PRESETS[row.name].primary_env
                         else "ollama serve"),
        }
        for row in report.api
    ]
    return {
        "active": {
            "provider": active.provider,
            "display": brain_display_name(active.provider),
            "mode": active.mode,
            "requested": active.requested,
            "model": active.model if active.mode == "api" else None,
            "binary": active.binary if active.mode == "cli" and active.provider != "custom-cli" else None,
            "binary_found": active.binary_found,
            "allow_cli_auto": active.allow_cli_auto,
            "warning": active.warning,
        },
        "detected_cli": sum(1 for row in cli if row["detected"]),
        "ready_api": sum(1 for row in api if row["status"] == "ready" and API_PRESETS[row["name"]].requires_key),
        "cli": cli,
        "api": api,
    }


# ----------------------------------------------------------------------------- the app
class WakeMeWebApp:
    """The ASGI callable. Build it with :func:`create_app`."""

    def __init__(
        self,
        config: AppConfig,
        storage: Storage | None = None,
        engine: WatchEngine | None = None,
        *,
        max_body_bytes: int = MAX_BODY_BYTES,
    ) -> None:
        self.config = config
        self._owns_storage = storage is None and engine is None
        self.storage = storage or (engine.storage if engine else Storage(config.db_path))
        self.engine = engine or WatchEngine(config, self.storage, console=Console(stderr=True))
        self.max_body_bytes = max_body_bytes
        self._index_cache: bytes | None = None
        self._demo_lock = asyncio.Lock()
        self.routes: list[tuple[str, re.Pattern[str], Handler]] = []
        for method, pattern, handler in (
            ("GET", r"/", self.index),
            ("GET", r"/index\.html", self.index),
            ("GET", r"/api/health", self.health),
            ("GET", r"/api/stats", self.stats),
            ("GET", r"/api/watches", self.list_watches),
            ("POST", r"/api/watches", self.create_watch),
            ("POST", r"/api/watches/(?P<watch_id>[^/]+)/run", self.run_watch),
            ("POST", r"/api/watches/(?P<watch_id>[^/]+)/toggle", self.toggle_watch),
            ("DELETE", r"/api/watches/(?P<watch_id>[^/]+)", self.delete_watch),
            ("GET", r"/api/watches/(?P<watch_id>[^/]+)", self.get_watch),
            ("GET", r"/api/alerts", self.list_alerts),
            ("GET", r"/api/runs", self.list_runs),
            ("GET", r"/api/templates", self.templates),
            ("GET", r"/api/providers", self.providers),
            ("POST", r"/api/demo", self.demo),
        ):
            self.routes.append((method, re.compile(f"^{pattern}/?$" if pattern != "/" else "^/$"), handler))

    # ------------------------------------------------------------------ ASGI entry
    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        kind = scope.get("type")
        if kind == "lifespan":
            await self._lifespan(receive, send)
            return
        if kind != "http":  # websockets etc. are not supported
            return
        method = str(scope.get("method", "GET")).upper()
        head = method == "HEAD"
        try:
            request = await self._build_request(scope, receive)
            response = await self._dispatch(request)
        except HTTPError as exc:
            response = _error_response(exc.status, exc.message, exc.headers)
        except Exception:  # noqa: BLE001 — never leak tracebacks or secrets to the client
            log.exception("Unhandled error serving %s %s", method, scope.get("path"))
            response = _error_response(500, "Internal server error")
        await self._send(send, response, head=head)

    async def _lifespan(self, receive: Receive, send: Send) -> None:
        while True:
            message = await receive()
            if message["type"] == "lifespan.startup":
                await send({"type": "lifespan.startup.complete"})
            elif message["type"] == "lifespan.shutdown":
                self.close()
                await send({"type": "lifespan.shutdown.complete"})
                return

    def close(self) -> None:
        if self._owns_storage:
            try:
                self.storage.close()
            except Exception:  # noqa: BLE001
                pass

    async def _build_request(self, scope: Scope, receive: Receive) -> Request:
        headers = {
            k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope.get("headers") or []
        }
        declared = headers.get("content-length", "")
        if declared.isdigit() and int(declared) > self.max_body_bytes:
            raise HTTPError(413, f"Request body exceeds {self.max_body_bytes:,} bytes")
        body = bytearray()
        more = True
        while more:
            message = await receive()
            if message.get("type") == "http.disconnect":
                break
            body.extend(message.get("body", b""))
            if len(body) > self.max_body_bytes:
                raise HTTPError(413, f"Request body exceeds {self.max_body_bytes:,} bytes")
            more = bool(message.get("more_body", False))
        query_string = scope.get("query_string", b"")
        if isinstance(query_string, bytes):
            query_string = query_string.decode("latin-1")
        return Request(
            method=str(scope.get("method", "GET")).upper(),
            path=str(scope.get("path", "/")) or "/",
            query=parse_qs(query_string, keep_blank_values=False),
            headers=headers,
            body=bytes(body),
            params={},
        )

    async def _dispatch(self, request: Request) -> Response:
        method = "GET" if request.method == "HEAD" else request.method
        allowed: list[str] = []
        for route_method, pattern, handler in self.routes:
            match = pattern.match(request.path)
            if not match:
                continue
            if route_method != method:
                allowed.append(route_method)
                continue
            if method in ("POST", "PUT", "PATCH", "DELETE"):
                self._check_same_origin(request)
            request.params = {k: v for k, v in match.groupdict().items() if v is not None}
            return await handler(request)
        if allowed:
            allow = ", ".join(sorted(set(allowed) | ({"HEAD"} if "GET" in allowed else set())))
            raise HTTPError(405, f"Method {request.method} not allowed", headers=[(b"allow", allow.encode())])
        raise HTTPError(404, f"Not found: {request.path}")

    @staticmethod
    def _check_same_origin(request: Request) -> None:
        """Block cross-site requests against the (usually localhost) server.

        Browsers always send ``Origin`` on cross-origin POST/DELETE; it must match ``Host``.
        Bodies must be JSON so that cross-site forms can't submit without a CORS preflight.
        """
        origin = request.headers.get("origin")
        host = request.headers.get("host", "")
        if origin and origin != "null":
            if urlsplit(origin).netloc.lower() != host.lower():
                raise HTTPError(403, "Cross-origin requests are not allowed")
        elif origin == "null":
            raise HTTPError(403, "Cross-origin requests are not allowed")
        if request.body.strip():
            ctype = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
            if ctype != "application/json":
                raise HTTPError(415, "Content-Type must be application/json")

    @staticmethod
    async def _send(send: Send, response: Response, *, head: bool = False) -> None:
        headers: list[tuple[bytes, bytes]] = [
            (b"content-type", response.content_type.encode("latin-1")),
            (b"content-length", str(len(response.body)).encode("latin-1")),
            (b"cache-control", b"no-store"),
            *_SECURITY_HEADERS,
            *(response.headers or []),
        ]
        await send({"type": "http.response.start", "status": response.status, "headers": headers})
        await send({"type": "http.response.body", "body": b"" if head else response.body})

    # ------------------------------------------------------------------ helpers
    def _resolve(self, watch_id: str) -> WatchSpec:
        try:
            return self.storage.resolve_watch(watch_id)
        except WatchNotFoundError:
            raise HTTPError(404, f"No watch matches '{truncate(watch_id, 80)}'") from None
        except AmbiguousWatchIdError as exc:
            raise HTTPError(400, str(exc.args[0] if exc.args else exc)) from None

    def _watch_summary(self, watch: WatchSpec, alert_counts: Mapping[str, int]) -> dict[str, Any]:
        data = _watch_json(watch)
        runs = self.storage.list_runs(1, watch_id=watch.id)
        alerts = self.storage.list_alerts(1, watch_id=watch.id)
        data["alert_count"] = int(alert_counts.get(watch.id, 0))
        data["latest_run"] = _run_json(runs[0]) if runs else None
        data["latest_alert"] = alerts[0].model_dump(mode="json") if alerts else None
        return data

    # ------------------------------------------------------------------ handlers
    async def index(self, request: Request) -> Response:
        if self._index_cache is None:
            try:
                self._index_cache = INDEX_PATH.read_bytes()
            except OSError:
                raise HTTPError(500, "Dashboard asset index.html is missing from this install") from None
        return Response(
            body=self._index_cache,
            content_type="text/html; charset=utf-8",
            headers=[(b"content-security-policy", _INDEX_CSP.encode())],
        )

    async def health(self, request: Request) -> Response:
        return json_response({"status": "ok", "version": __version__})

    async def stats(self, request: Request) -> Response:
        stats = self.storage.get_stats()
        rate = float(stats.get("noise_filter_rate") or 0.0)
        stats.update({
            "total_runs": stats["total_checks"],
            "l1_noise_blocked": stats["l1_skips"],
            "alerts_count": stats["alerts_triggered"],
            "noise_filtered_pct": round(rate * 100, 1),
            "judge_mode": self.engine.judge.mode,
            "llm_provider": self.config.llm.resolved_provider(),
            "llm_model": self.config.llm.active_model,
            "version": __version__,
        })
        return json_response(stats)

    async def list_watches(self, request: Request) -> Response:
        counts = self.storage.alert_counts()
        watches = [self._watch_summary(w, counts) for w in self.storage.list_watches()]
        return json_response({"count": len(watches), "watches": watches})

    async def get_watch(self, request: Request) -> Response:
        watch = self._resolve(request.params["watch_id"])
        return json_response({"watch": self._watch_summary(watch, self.storage.alert_counts())})

    async def create_watch(self, request: Request) -> Response:
        body = request.json()
        prompt = body.get("prompt")
        if not isinstance(prompt, str) or not prompt.strip():
            raise HTTPError(400, "'prompt' is required (plain-language description of what to watch)")
        if len(prompt) > MAX_PROMPT_CHARS:
            raise HTTPError(400, f"'prompt' is too long (max {MAX_PROMPT_CHARS} characters)")
        urls = _str_list(body.get("urls", body.get("url")), "urls")
        if len(urls) > MAX_URLS:
            raise HTTPError(400, f"Too many urls (max {MAX_URLS})")

        interval = body.get("interval")
        if interval in ("", "auto"):
            interval = None
        if interval is not None:
            if isinstance(interval, bool) or not isinstance(interval, (str, int)):
                raise HTTPError(400, "'interval' must be a string like '30m' or a number of seconds")
            try:
                if parse_interval(interval) < 10:
                    raise HTTPError(400, "'interval' must be at least 10 seconds")
            except ValueError as exc:
                raise HTTPError(400, str(exc)) from None

        channels: list[str] | None = None
        if body.get("channels") not in (None, "", []):
            channels = [_CHANNEL_ALIASES.get(c.lower(), c.lower()) for c in _str_list(body["channels"], "channels")]
            unknown = [c for c in channels if c not in SUPPORTED_CHANNELS]
            if unknown:
                raise HTTPError(
                    400, f"Unknown channel(s): {', '.join(unknown)}. Supported: {', '.join(SUPPORTED_CHANNELS)}"
                )

        name = body.get("name")
        if name is not None and (not isinstance(name, str) or len(name) > 200):
            raise HTTPError(400, "'name' must be a string of at most 200 characters")
        min_urgency = body.get("min_urgency")
        if min_urgency not in (None, ""):
            try:
                min_urgency = Urgency.parse(min_urgency).value
            except ValueError:
                raise HTTPError(400, "'min_urgency' must be one of low, medium, high, critical") from None
        else:
            min_urgency = None
        offline = _parse_bool(body.get("offline"), "offline")
        baseline = _parse_bool(body.get("run_baseline"), "run_baseline")

        try:
            watch = await plan_watch(
                prompt, self.config, urls=urls, interval=interval, channels=channels,
                name=(name or None), min_urgency=min_urgency, offline=offline,
            )
        except ValueError as exc:
            raise HTTPError(400, str(exc)) from None
        self.storage.save_watch(watch)
        result: dict[str, Any] = {"created": True, "watch": self._watch_summary(watch, {})}
        if baseline:
            outcomes = await self.engine.run_watch(watch.id, force=True, offline=offline or self.config.offline)
            result["baseline"] = [_outcome_json(o) for o in outcomes]
        return json_response(result, 201)

    async def run_watch(self, request: Request) -> Response:
        watch = self._resolve(request.params["watch_id"])
        body = request.json()
        force = _parse_bool(body.get("force"), "force")
        dry_run = _parse_bool(body.get("dry_run"), "dry_run")
        offline = _parse_bool(body.get("offline"), "offline", default=self.config.offline)
        outcomes = await self.engine.run_watch(watch.id, force=force, dry_run=dry_run, offline=offline)
        summary: dict[str, int] = {}
        for o in outcomes:
            summary[o.status] = summary.get(o.status, 0) + 1
        return json_response({
            "watch_id": watch.id,
            "watch_name": watch.name,
            "checked": len(outcomes),
            "summary": summary,
            "alerts": sum(1 for o in outcomes if o.status == "alerted"),
            "tokens_used": sum(o.tokens_used for o in outcomes),
            "tokens_saved": sum(o.tokens_saved for o in outcomes),
            "dry_run": dry_run,
            "results": [_outcome_json(o) for o in outcomes],
        })

    async def toggle_watch(self, request: Request) -> Response:
        watch = self._resolve(request.params["watch_id"])
        body = request.json()
        enabled = _parse_bool(body.get("enabled"), "enabled", default=not watch.enabled)
        updated = self.storage.update_watch(watch.id, enabled=enabled)
        return json_response({"watch": self._watch_summary(updated, self.storage.alert_counts())})

    async def delete_watch(self, request: Request) -> Response:
        watch = self._resolve(request.params["watch_id"])
        deleted = self.storage.delete_watch(watch.id)
        return json_response({"deleted": deleted, "id": watch.id, "name": watch.name})

    async def list_alerts(self, request: Request) -> Response:
        limit = _parse_limit(request.arg("limit"), default=50)
        raw_urgency = request.arg("urgency") or request.arg("min_urgency")
        min_urgency: Urgency | None = None
        if raw_urgency and raw_urgency.lower() not in ("all", "any"):
            try:
                min_urgency = Urgency.parse(raw_urgency)
            except ValueError:
                raise HTTPError(400, "'urgency' must be one of none, low, medium, high, critical") from None
        watch_id = request.arg("watch_id")
        if watch_id:
            watch_id = self._resolve(watch_id).id
        alerts = self.storage.list_alerts(limit, watch_id=watch_id, min_urgency=min_urgency)
        return json_response({"count": len(alerts), "alerts": [a.model_dump(mode="json") for a in alerts]})

    async def list_runs(self, request: Request) -> Response:
        limit = _parse_limit(request.arg("limit"), default=50, maximum=500)
        watch_id = request.arg("watch_id")
        if watch_id:
            watch_id = self._resolve(watch_id).id
        names = {w.id: w.name for w in self.storage.list_watches()}
        runs = self.storage.list_runs(limit, watch_id=watch_id)
        return json_response({"count": len(runs), "runs": [_run_json(r, names) for r in runs]})


    async def templates(self, request: Request) -> Response:
        items = [tpl.to_dict() for tpl in list_templates()]
        return json_response({"count": len(items), "templates": items})

    async def providers(self, request: Request) -> Response:
        return json_response(providers_json(self.config))

    async def demo(self, request: Request) -> Response:
        """Instant offline demo: baseline → noise blocked at L1 (0 tokens) → $99→$49 + v2.0.0 = HIGH alert."""
        if self._demo_lock.locked():
            raise HTTPError(409, "The demo is already running — give it a second.")
        async with self._demo_lock:
            result = await run_dashboard_demo(self.config, self.storage)
        outcomes: list[CheckOutcome] = result["outcomes"]
        summary: dict[str, int] = {}
        for o in outcomes:
            summary[o.status] = summary.get(o.status, 0) + 1
        watch: WatchSpec = result["watch"]
        return json_response({
            "watch_id": DASHBOARD_DEMO_WATCH_ID,
            "watch_name": watch.name,
            "steps": result["steps"],
            "l1_blocked": result["l1_blocked"],
            "alerted": result["alerted"],
            "urgency": result["urgency"],
            "alert_id": result["alert_id"],
            "checked": len(outcomes),
            "summary": summary,
            "alerts": sum(1 for o in outcomes if o.status == "alerted"),
            "tokens_used": sum(o.tokens_used for o in outcomes),
            "tokens_saved": sum(o.tokens_saved for o in outcomes),
            "results": [_outcome_json(o) for o in outcomes],
            "watch": self._watch_summary(watch, self.storage.alert_counts()),
        })


# ----------------------------------------------------------------------------- factory
def create_app(
    config: AppConfig | None = None,
    *,
    storage: Storage | None = None,
    engine: WatchEngine | None = None,
    max_body_bytes: int = MAX_BODY_BYTES,
) -> WakeMeWebApp:
    """Build the Radar Command Center ASGI app (config defaults to :func:`load_config`)."""
    if config is None:
        config = engine.config if engine is not None else load_config()
    return WakeMeWebApp(config, storage=storage, engine=engine, max_body_bytes=max_body_bytes)


class _LazyApp:
    """Module-level ``app`` for ``uvicorn wakeme.web.app:app`` — builds on first use,
    so importing this module never touches the config or the database."""

    def __init__(self) -> None:
        self._app: WakeMeWebApp | None = None

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if self._app is None:
            self._app = create_app()
        await self._app(scope, receive, send)


app = _LazyApp()
