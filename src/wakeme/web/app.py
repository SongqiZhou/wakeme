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
    GET    /api/presets                   quick-start cards: built-in and the user's own
    POST   /api/presets                   add one: title + prompt, or from_watch_id (201)
    DELETE /api/presets/{id}              remove one (built-in ones too)
    POST   /api/presets/reset             bring the built-in ones back, keep the rest
    GET    /api/chat                      ?scope=global|alert:<id>|watch:<id> → conversation so far
    POST   /api/chat                      ask a follow-up question, answered from stored intel
    DELETE /api/chat                      ?scope=… forget a conversation
    GET    /api/providers                 active brain + local CLIs / API presets (availability only)
    POST   /api/demo                      one-click offline 3-step demo, persisted into this dashboard
    GET    /api/settings                  brain / CLI / channel / source settings, secrets masked (?live=1 asks the CLIs)
    PUT    /api/settings                  save to config.yaml (0600) and hot-reload
    POST   /api/settings/test-brain       one tiny live request to a brain
    POST   /api/settings/test-channel     one test wake-up notification
    POST   /api/cli/{provider}/login      start a whitelisted CLI login (or return guided steps)
    GET    /api/cli/login/{id}            poll it: auth_url, device_code, status
    POST   /api/cli/login/{id}/code       hand the CLI the code its sign-in page displayed
    POST   /api/cli/login/{id}/cancel     stop it
    POST   /api/cli/{provider}/install    start a whitelisted CLI install (npm / uv)
    GET    /api/cli/install/{id}          poll it: output_lines, status, installed_now
    POST   /api/cli/install/{id}/cancel   stop it

Run it with ``wakeme ui`` (uvicorn) or any ASGI server: ``uvicorn wakeme.web.app:app``.

Safety: request bodies are capped, mutating requests must be same-origin JSON (blocks
drive-by CSRF from other sites against the localhost server), watch ``headers`` (which may
hold auth tokens) and config secrets are never serialized, and unexpected errors return a
generic 500 without tracebacks. ``/api/providers`` reports availability booleans only — no
keys, no base URLs, no CLI argv — so nothing secret can leak from it.

The settings, CLI-login and CLI-install routes can change which local program WakeMe runs, and chats
spend the user's AI budget, so these (and preset changes) are guarded more tightly (:meth:`WakeMeWebApp._check_local_admin`): the client must be on this
machine, and the ``Host`` must not be a public DNS name, which defeats DNS rebinding (a rebound
page *is* same-origin, so the ``Origin`` check alone cannot stop it). Set
``WAKEME_UI_TRUST_REMOTE=1`` to lift both when the UI sits behind your own authenticated proxy.
"""

from __future__ import annotations

import asyncio
import ipaddress
import json
import logging
import os
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Awaitable, Callable, Mapping
from urllib.parse import parse_qs, urlsplit

from rich.console import Console

from .. import __version__
from ..chat import ChatContext, InvalidScopeError, ScopeNotFoundError, answer, build_context, parse_scope
from ..cli_auth import (
    CLI_AUTH_SPECS,
    AuthStatus,
    CLIInstallManager,
    CLILoginManager,
    CLINotInstalledError,
    InstallInProgressError,
    InstallNotSupportedError,
    LoginNotSupportedError,
    MissingRuntimeError,
    inspect_cli_auth,
    missing_install_runtime,
    redact_tokens,
)
from ..config import (
    SECRET_KEYS,
    TOGGLEABLE_CHANNELS,
    SettingsError,
    active_env_overrides,
    apply_settings_patch,
    load_config,
    mask_secret,
    public_url,
    save_settings_to_yaml,
    settings_path,
)
from ..engine import DASHBOARD_DEMO_WATCH_ID, WatchEngine, run_dashboard_demo
from ..llm import LLMClient, LLMError
from ..models import AppConfig, ChatMessage, CheckOutcome, IntelReport, Preset, RunLog, Urgency, WatchSpec
from ..notifiers import CHANNEL_ALIASES, SUPPORTED_CHANNELS
from ..notifiers.webhook import bark_endpoint
from ..planner import extract_interval, plan_watch
from ..providers import (
    API_PRESETS,
    CLI_BACKENDS,
    brain_display_name,
    detect_available_providers,
    normalize_provider_name,
    split_cli_command,
)
from ..storage import AmbiguousWatchIdError, Storage, WatchNotFoundError
from ..templates import TEMPLATES, list_templates
from ..utils import format_interval, parse_interval, to_iso, truncate, utcnow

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
MAX_PRESETS = 100
MAX_CHAT_CHARS = 4000

_SECURITY_HEADERS: list[tuple[bytes, bytes]] = [
    (b"x-content-type-options", b"nosniff"),
    (b"referrer-policy", b"no-referrer"),
    (b"x-frame-options", b"DENY"),
]
_INDEX_CSP = (
    "default-src 'none'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data:; connect-src 'self'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'"
)
#: How long a CLI's own answer to "am I logged in?" outranks the credential-file check.
LIVE_AUTH_TTL_SECONDS = 120.0
TEST_BRAIN_TIMEOUT_SECONDS = 45.0
#: Channels the settings page can configure, switch and test, in display order.
SETTINGS_CHANNELS = TOGGLEABLE_CHANNELS


# ----------------------------------------------------------------------------- plumbing
class HTTPError(Exception):
    """Raised by handlers to produce a JSON error response."""

    def __init__(self, status: int, message: str, *, headers: list[tuple[bytes, bytes]] | None = None,
                 extra: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.extra = extra or {}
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
    client_host: str | None = None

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


def _error_response(status: int, message: str, headers: list[tuple[bytes, bytes]] | None = None,
                    extra: dict[str, Any] | None = None) -> Response:
    resp = json_response({**(extra or {}), "error": message, "status": status}, status)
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


def _host_only(url: str | None) -> str | None:
    """``host[:port]`` of a URL — never its userinfo, path or query."""
    try:
        parts = urlsplit(url or "")
        return f"{parts.hostname}:{parts.port}" if parts.hostname and parts.port else parts.hostname
    except ValueError:
        return None


def _absolute(path: str) -> Path:
    """Full path for display: "briefings/" means nothing to someone who double-clicked a launcher."""
    return Path(path).expanduser().absolute()


def _channels_json(config: AppConfig) -> dict[str, Any]:
    """Per channel: ``configured`` (has what it needs), ``enabled`` (will deliver) and a masked address."""
    c = config.channels
    details: dict[str, dict[str, Any]] = {
        "desktop": {"masked": None},
        "ntfy": {"masked": mask_secret(c.ntfy_topic), "server": public_url(c.ntfy_server),
                 "token_set": bool(c.ntfy_token)},
        "bark": {"masked": mask_secret(c.bark_url)},
        "serverchan": {"masked": mask_secret(c.serverchan_sendkey)},
        "feishu": {"masked": mask_secret(c.feishu_webhook_url), "secret_set": bool(c.feishu_secret)},
        "dingtalk": {"masked": mask_secret(c.dingtalk_webhook_url), "secret_set": bool(c.dingtalk_secret)},
        "telegram": {"masked": mask_secret(c.telegram_bot_token), "chat_id_set": bool(c.telegram_chat_id)},
        "slack": {"masked": mask_secret(c.slack_webhook_url)},
        "discord": {"masked": mask_secret(c.discord_webhook_url)},
        "webhook": {"masked": mask_secret(c.generic_webhook_url)},
        "markdown": {"masked": str(_absolute(c.markdown_dir))},  # a path, not a secret
    }
    return {name: {"configured": c.is_configured(name), "enabled": c.is_enabled(name), **details[name]}
            for name in SETTINGS_CHANNELS}


def _sources_json(config: AppConfig) -> dict[str, Any]:
    x = config.x
    return {"x": {"configured": x.backend() is not None, "backend": x.backend(), "masked": mask_secret(x.bearer_token),
                  "rss_base_url": public_url(x.rss_base_url)}}


def _preset_json(preset: Preset) -> dict[str, Any]:
    data = preset.model_dump(mode="json", exclude={"sort_order"})
    data["interval"] = format_interval(preset.interval_seconds)
    template = TEMPLATES.get(preset.id) if preset.is_builtin else None
    if template is not None:  # built-ins are bilingual; what the user writes is shown as written
        data.update({
            "emoji": template.emoji, "url_required": template.url_required,
            "title_en": template.title_en, "title_zh": template.title_zh,
            "prompt_en": template.prompt_en, "prompt_zh": template.prompt_zh,
            "description_en": template.description_en, "description_zh": template.description_zh,
        })
    return data


def _chat_json(message: ChatMessage) -> dict[str, Any]:
    return message.model_dump(mode="json", exclude={"scope_key"})


def scrub_secrets(config: AppConfig, text: str, limit: int = 400) -> str:
    """Remove every configured secret (and anything token-shaped) from third-party error text."""
    values: list[str] = []
    for section in (config.llm, config.channels, config.x):
        for name in SECRET_KEYS & set(type(section).model_fields):
            value = getattr(section, name)
            if value:
                values.append(str(value))
    if config.channels.bark_url:
        values.append(bark_endpoint(config.channels.bark_url).rsplit("/", 1)[-1])
    if config.x.rss_base_url and public_url(config.x.rss_base_url) != config.x.rss_base_url:
        values.append(config.x.rss_base_url)
    for part in split_cli_command(config.llm.cli_command)[1:] if config.llm.cli_command else []:
        # Custom commands may embed credentials ("--key=…"); plain flags stay readable.
        values.append(part.partition("=")[2] if part.startswith("-") else part)
    for value in sorted(values, key=len, reverse=True):
        if len(value) >= 6 and value != "{prompt}":
            text = text.replace(value, "[redacted]")
    return truncate(redact_tokens(text), limit)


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
        self.cli_logins = CLILoginManager(on_success=self._login_succeeded)
        self.cli_installs = CLIInstallManager()
        #: provider -> (monotonic time, status) from the CLI's own status command
        self._live_auth: dict[str, tuple[float, AuthStatus]] = {}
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
            ("GET", r"/api/presets", self.list_presets),
            ("POST", r"/api/presets", self._local_admin(self.create_preset)),
            ("POST", r"/api/presets/reset", self._local_admin(self.reset_presets)),
            ("DELETE", r"/api/presets/(?P<preset_id>[^/]+)", self._local_admin(self.delete_preset)),
            ("GET", r"/api/chat", self._local_admin(self.get_chat)),
            ("POST", r"/api/chat", self._local_admin(self.post_chat)),
            ("DELETE", r"/api/chat", self._local_admin(self.clear_chat)),
            ("GET", r"/api/providers", self.providers),
            ("POST", r"/api/demo", self.demo),
            ("GET", r"/api/settings", self._local_admin(self.get_settings)),
            ("PUT", r"/api/settings", self._local_admin(self.put_settings)),
            ("POST", r"/api/settings/test-brain", self._local_admin(self.test_brain)),
            ("POST", r"/api/settings/test-channel", self._local_admin(self.test_channel)),
            ("POST", r"/api/cli/(?P<provider>[^/]+)/login", self._local_admin(self.cli_login)),
            ("GET", r"/api/cli/login/(?P<session_id>[^/]+)", self._local_admin(self.cli_login_status)),
            ("POST", r"/api/cli/login/(?P<session_id>[^/]+)/code", self._local_admin(self.cli_login_code)),
            ("POST", r"/api/cli/login/(?P<session_id>[^/]+)/cancel", self._local_admin(self.cli_login_cancel)),
            ("POST", r"/api/cli/(?P<provider>[^/]+)/install", self._local_admin(self.cli_install)),
            ("GET", r"/api/cli/install/(?P<session_id>[^/]+)", self._local_admin(self.cli_install_status)),
            ("POST", r"/api/cli/install/(?P<session_id>[^/]+)/cancel", self._local_admin(self.cli_install_cancel)),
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
            response = _error_response(exc.status, exc.message, exc.headers, exc.extra)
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
                await asyncio.gather(self.cli_logins.shutdown(), self.cli_installs.shutdown())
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
            client_host=(scope.get("client") or (None,))[0],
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

    def _local_admin(self, handler: Handler) -> Handler:
        """Wrap a handler that only the owner of this machine may use with :meth:`_check_local_admin`."""

        async def guarded(request: Request) -> Response:
            self._check_local_admin(request)
            return await handler(request)

        return guarded

    @staticmethod
    def _check_local_admin(request: Request) -> None:
        if os.environ.get("WAKEME_UI_TRUST_REMOTE", "").strip().lower() in ("1", "true", "yes", "on"):
            return
        if request.client_host:
            try:
                ip = ipaddress.ip_address(request.client_host.split("%", 1)[0])
                local = (getattr(ip, "ipv4_mapped", None) or ip).is_loopback
            except ValueError:  # a UNIX-socket peer or a test client, not a remote address
                local = True
            if not local:
                raise HTTPError(403, "This only works from the computer WakeMe runs on "
                                     "(set WAKEME_UI_TRUST_REMOTE=1 to allow remote access)")
        try:
            host = urlsplit("//" + request.headers.get("host", "")).hostname or ""
        except ValueError:
            host = "invalid."
        try:
            ipaddress.ip_address(host)
        except ValueError:
            # DNS rebinding needs a public (dotted) name. "localhost", bare LAN names and IPs are fine.
            if "." in host and not host.endswith((".localhost", ".local")):
                raise HTTPError(403, "Open WakeMe via http://127.0.0.1 or http://localhost to do this") from None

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
            channels = [CHANNEL_ALIASES.get(c.lower(), c.lower()) for c in _str_list(body["channels"], "channels")]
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

    # ------------------------------------------------------------------ quick-start presets
    def _presets_response(self, status: int = 200, **extra: Any) -> Response:
        items = [_preset_json(p) for p in self.storage.list_presets()]
        # The UI offers "restore defaults" only when there is something to restore.
        missing = len(TEMPLATES) - sum(1 for p in items if p["is_builtin"])
        return json_response({**extra, "count": len(items), "missing_defaults": max(0, missing), "presets": items},
                             status)

    async def list_presets(self, request: Request) -> Response:
        return self._presets_response()

    async def create_preset(self, request: Request) -> Response:
        body = request.json()
        values: dict[str, Any] = {"url": "", "interval": None, "tags": []}
        if body.get("from_watch_id") not in (None, ""):
            if not isinstance(body["from_watch_id"], str):
                raise HTTPError(400, "'from_watch_id' must be a string")
            watch = self._resolve(body["from_watch_id"])
            # Request headers are left behind on purpose: they may hold credentials.
            values = {"title": watch.name, "prompt": watch.prompt or watch.name, "tags": watch.tags,
                      "url": watch.urls[0] if watch.urls else "", "interval": watch.interval_seconds}
        values.update({k: body[k] for k in ("title", "prompt", "url", "interval") if body.get(k) not in (None, "")})
        for name, limit in (("title", 120), ("prompt", MAX_PROMPT_CHARS), ("url", 2000)):
            text = values.get(name, "")
            if not isinstance(text, str):
                raise HTTPError(400, f"'{name}' must be a string")
            values[name] = text.strip() if body.get(name) else truncate(text.strip(), limit)
            if not values[name] and name != "url":
                raise HTTPError(400, f"'{name}' is required")
            if len(values[name]) > limit:
                raise HTTPError(400, f"'{name}' is too long (max {limit} characters)")
        if re.search(r"[\x00-\x20\x7f]", values["url"]):
            raise HTTPError(400, "'url' must be a single address without spaces")
        interval = values["interval"]
        if isinstance(interval, bool) or not isinstance(interval, (str, int, type(None))):
            raise HTTPError(400, "'interval' must be a string like '30m' or a number of seconds")
        try:
            # Not chosen: "every 6h" in the prompt counts, as it does when deploying.
            seconds = parse_interval(interval, default=extract_interval(values["prompt"])
                                     or self.config.default_interval_seconds)
        except ValueError as exc:
            raise HTTPError(400, str(exc)) from None
        if seconds < 10:
            raise HTTPError(400, "'interval' must be at least 10 seconds")

        wanted = (values["title"], values["prompt"], values["url"], seconds)
        existing = self.storage.list_presets()
        for preset in existing:
            if (preset.title, preset.prompt, preset.url, preset.interval_seconds) == wanted:
                return json_response({"created": False, "preset": _preset_json(preset)})
        if len(existing) >= MAX_PRESETS:
            raise HTTPError(400, f"There are already {MAX_PRESETS} presets — delete some first")
        preset = self.storage.save_preset(*wanted, tags=values["tags"])
        return json_response({"created": True, "preset": _preset_json(preset)}, 201)

    async def delete_preset(self, request: Request) -> Response:
        preset_id = request.params["preset_id"]
        if not self.storage.delete_preset(preset_id):
            raise HTTPError(404, f"No preset matches '{truncate(preset_id, 80)}'")
        return json_response({"deleted": True, "id": preset_id})

    async def reset_presets(self, request: Request) -> Response:
        self.storage.reset_presets()
        return self._presets_response(reset=True)

    # ------------------------------------------------------------------ follow-up chat
    def _chat_context(self, scope: Any) -> ChatContext:
        if scope is not None and not isinstance(scope, str):
            raise HTTPError(400, "'scope' must be a string")
        try:
            return build_context(self.storage, (scope or "global").strip())
        except InvalidScopeError as exc:
            raise HTTPError(400, str(exc)) from None
        except ScopeNotFoundError as exc:
            raise HTTPError(404, str(exc)) from None

    def _brain_json(self) -> dict[str, Any]:
        llm = self.config.llm
        provider = "none" if self.config.offline else llm.resolved_provider()
        return {"brain_ready": provider != "none", "provider": provider,
                "model": llm.active_model if provider != "none" else None}

    async def get_chat(self, request: Request) -> Response:
        context = self._chat_context(request.arg("scope"))
        messages = self.storage.list_chat_messages(context.scope)
        return json_response({"scope": context.scope, "title": context.title,
                              "messages": [_chat_json(m) for m in messages], **self._brain_json()})

    async def post_chat(self, request: Request) -> Response:
        body = request.json()
        question = body.get("message")
        if not isinstance(question, str) or not question.strip():
            raise HTTPError(400, "'message' is required")
        question = question.strip()
        if len(question) > MAX_CHAT_CHARS:
            raise HTTPError(400, f"'message' is too long (max {MAX_CHAT_CHARS} characters)")
        context = self._chat_context(body.get("scope"))
        asked_at, config = utcnow(), self.config
        reply = await answer(config, context, self.storage.list_chat_messages(context.scope), question,
                             http_client=self.engine.http_client)
        # Stored together once the answer is in, so a conversation never ends in an unanswered question.
        user = self.storage.add_chat_message(context.scope, "user", question, created_at=asked_at)
        assistant = self.storage.add_chat_message(context.scope, "assistant", reply.text, provider=reply.provider,
                                                  model=reply.model)
        return json_response({
            "scope": context.scope, "reply": reply.text, "user_message": _chat_json(user),
            "assistant_message": _chat_json(assistant), "mode": reply.mode, "provider": reply.provider or "none",
            "model": reply.model, "tokens_used": reply.tokens_used,
            "error": scrub_secrets(config, reply.error, 300) if reply.error else None,
        })

    async def clear_chat(self, request: Request) -> Response:
        # Works even when the alert or watch is gone, so its conversation can still be removed.
        scope = request.arg("scope") or "global"
        try:
            parse_scope(scope)
        except InvalidScopeError as exc:
            raise HTTPError(400, str(exc)) from None
        return json_response({"scope": scope, "cleared": self.storage.clear_chat_messages(scope)})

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


    # ------------------------------------------------------------------ settings center
    def _login_succeeded(self, provider: str) -> None:
        self._live_auth[provider] = (time.monotonic(), "logged_in")

    async def _settings_json(self, *, live: bool = False) -> dict[str, Any]:
        """Everything the Settings Center shows — an explicit allow-list, secrets masked or omitted."""
        config = self.config
        llm = config.llm
        report = detect_available_providers(config)
        active = report.active
        states = await asyncio.gather(*(
            inspect_cli_auth(name, check_live=live, cli_command=llm.cli_command) for name in CLI_AUTH_SPECS
        ))
        now = time.monotonic()
        clis = []
        for state in states:
            spec, backend = CLI_AUTH_SPECS[state.provider], CLI_BACKENDS[state.provider]
            auth_status = state.auth_status
            if live and state.installed and spec.status_cmd:
                self._live_auth[state.provider] = (now, auth_status)
            elif state.installed and state.provider in self._live_auth:
                seen, verdict = self._live_auth[state.provider]
                if now - seen < LIVE_AUTH_TTL_SECONDS:
                    auth_status = verdict
            can_install = bool(spec.install_methods)
            missing_runtime = missing_install_runtime(state.provider)
            clis.append({
                "name": state.provider,
                "label": backend.label,
                "vendor": backend.vendor,
                "binary": spec.binary,
                "installed": state.installed,
                "auth_status": auth_status,
                "login_mode": spec.login_mode,
                "install_cmd": spec.install_cmd,
                "can_install": can_install,
                "installer_available": can_install and missing_runtime is None,
                "missing_runtime": missing_runtime,
                "tui_steps_en": list(spec.tui_steps_en),
                "tui_steps_zh": list(spec.tui_steps_zh),
                "copy_command": spec.copy_command,
                "active": active.provider == state.provider,
            })
        return {
            "active": {
                "provider": active.provider,
                "display": brain_display_name(active.provider),
                "mode": active.mode,
                "requested": active.requested,
                "model": active.model if active.mode == "api" else None,
                "base_url_host": _host_only(active.base_url) if active.mode == "api" else None,
                "allow_cli_auto": active.allow_cli_auto,
                "cli_command_configured": bool(llm.cli_command),
                "config_path": str(settings_path(config)),
                "warning": active.warning,
            },
            "llm_presets": [
                {
                    "name": row.name,
                    "label": row.label,
                    "region": row.region,
                    "env_vars": row.env_vars,
                    "default_model": row.default_model,
                    "requires_key": row.requires_key,
                    "key_field": API_PRESETS[row.name].config_field,
                    "docs_url": API_PRESETS[row.name].docs_url,
                    "configured": row.configured,
                    "masked_key": mask_secret(llm.api_key_for(row.name)),
                    "active": row.active,
                }
                for row in report.api
            ],
            "cli_backends": clis,
            "channels": _channels_json(config),
            "sources": _sources_json(config),
            "default_channels": list(config.default_channels),
            # Names only: these win over the saved file after a restart.
            "env_overrides": active_env_overrides(),
        }

    async def get_settings(self, request: Request) -> Response:
        return json_response(await self._settings_json(live=_parse_bool(request.arg("live"), "live")))

    async def put_settings(self, request: Request) -> Response:
        patch = request.json()
        if not patch:
            raise HTTPError(400, "Nothing to save")
        try:
            # No await between reading and replacing self.config, so concurrent saves cannot interleave.
            saved = save_settings_to_yaml(settings_path(self.config), patch, self.config)
        except SettingsError as exc:
            raise HTTPError(400, str(exc)) from None
        except OSError as exc:
            raise HTTPError(500, f"Could not write the config file: {exc.strerror or type(exc).__name__}") from None
        self.config = saved.config
        self.engine = self.engine.reconfigured(saved.config)
        return json_response({"saved": True, **await self._settings_json()})

    async def test_brain(self, request: Request) -> Response:
        """One tiny request. Body: ``provider`` plus optional *unsaved* ``api_key`` / ``model`` / ``provider_base_url``."""
        body = request.json()
        unknown = set(body) - {"provider", "api_key", "model", "provider_base_url"}
        if unknown:
            raise HTTPError(400, f"Unknown field(s): {', '.join(sorted(map(str, unknown)))}")
        provider = body.get("provider")
        if provider is not None and not isinstance(provider, str):
            raise HTTPError(400, "'provider' must be a string")
        try:
            name = normalize_provider_name(provider) if provider else self.config.llm.resolved_provider()
        except ValueError:
            raise HTTPError(400, "Unknown provider") from None
        result: dict[str, Any] = {"ok": True, "provider": name, "model": None, "latency_ms": 0}
        if name == "none":
            return json_response({**result, "message": "Offline heuristic judge is ready (no AI call needed)."})
        try:
            config = apply_settings_patch(self.config, {k: v for k, v in body.items() if v} | {"provider": name})
        except SettingsError as exc:
            return json_response({**result, "ok": False, "message": str(exc)})
        llm = config.llm.model_copy(update={
            "max_retries": 0,
            "timeout_seconds": min(config.llm.timeout_seconds, TEST_BRAIN_TIMEOUT_SECONDS),
            "cli_timeout_seconds": min(config.llm.cli_timeout_seconds, TEST_BRAIN_TIMEOUT_SECONDS),
        })
        result.update(provider=llm.resolved_provider(), model=llm.active_model)
        started = time.perf_counter()
        try:
            await LLMClient(llm, client=self.engine.http_client).complete_json(
                "You are a connectivity check. Reply with one JSON object and nothing else.",
                'Reply with exactly this JSON object: {"ok": true}',
            )
            message = f"{brain_display_name(result['provider'])} answered."
        except LLMError as exc:
            result["ok"], message = False, scrub_secrets(config, str(exc))
        except Exception as exc:  # noqa: BLE001 — a failed test is a result, not a server error
            log.warning("test-brain failed: %s", type(exc).__name__)
            result["ok"], message = False, f"Unexpected reply ({type(exc).__name__})"
        result["latency_ms"] = int((time.perf_counter() - started) * 1000)
        return json_response({**result, "message": message})

    async def test_channel(self, request: Request) -> Response:
        raw = request.json().get("channel")
        channel = CHANNEL_ALIASES.get(raw.strip().lower(), raw.strip().lower()) if isinstance(raw, str) else ""
        if channel not in SETTINGS_CHANNELS:
            raise HTTPError(400, f"'channel' must be one of: {', '.join(SETTINGS_CHANNELS)}")
        report = IntelReport(
            should_alert=True,
            urgency=Urgency.LOW,
            title="🔔 WakeMe test wake-up!",
            summary="This channel works. WakeMe will wake you up here. / 渠道已连通，有要紧事时会在这里叫醒你。",
            why_it_matters="You clicked “Send Test” in WakeMe settings. / 你在 WakeMe 设置中点击了「发送测试」。",
            recommended_action="Nothing to do. / 无需任何操作。",
        )
        statuses = await self.engine.dispatcher.dispatch(report, None, [channel], force=True)
        status = statuses.get(channel, "error: not sent")
        if channel == "markdown" and status.startswith("ok: "):
            status = f"ok: {_absolute(status[4:])}"
        return json_response({
            "ok": status.startswith("ok"), "channel": channel, "detail": scrub_secrets(self.config, status),
        })

    # ------------------------------------------------------------------ CLI login
    async def cli_login(self, request: Request) -> Response:
        try:
            return json_response(await self.cli_logins.start_login(request.params["provider"]))
        except LoginNotSupportedError as exc:
            raise HTTPError(400, truncate(str(exc), 300)) from None
        except CLINotInstalledError as exc:
            raise HTTPError(409, str(exc)) from None

    async def cli_login_status(self, request: Request) -> Response:
        try:
            return json_response(self.cli_logins.get_session(request.params["session_id"]))
        except KeyError:
            raise HTTPError(404, "No such login session") from None

    async def cli_login_code(self, request: Request) -> Response:
        code = request.json().get("code")
        if not isinstance(code, str):
            raise HTTPError(400, "'code' is required")
        try:
            return json_response(await self.cli_logins.submit_code(request.params["session_id"], code))
        except KeyError:
            raise HTTPError(404, "No such login session") from None
        except ValueError as exc:
            raise HTTPError(400, str(exc)) from None

    async def cli_login_cancel(self, request: Request) -> Response:
        try:
            return json_response(await self.cli_logins.cancel_session(request.params["session_id"]))
        except KeyError:
            raise HTTPError(404, "No such login session") from None

    # ------------------------------------------------------------------ CLI install
    async def cli_install(self, request: Request) -> Response:
        """Only the provider name in the path matters: the body is never read, so it cannot pick a command."""
        try:
            return json_response(await self.cli_installs.start_install(request.params["provider"]))
        except InstallNotSupportedError as exc:
            raise HTTPError(400, truncate(str(exc), 300)) from None
        except MissingRuntimeError as exc:
            raise HTTPError(400, str(exc), extra={"missing_runtime": exc.missing_runtime, "hint_url": exc.url}) from None
        except InstallInProgressError as exc:
            # The id lets a reloaded page pick the running installation up again.
            raise HTTPError(409, str(exc), extra={"session_id": exc.session_id}) from None

    async def cli_install_status(self, request: Request) -> Response:
        try:
            return json_response(self.cli_installs.get_session(request.params["session_id"]))
        except KeyError:
            raise HTTPError(404, "No such install session") from None

    async def cli_install_cancel(self, request: Request) -> Response:
        try:
            return json_response(await self.cli_installs.cancel_session(request.params["session_id"]))
        except KeyError:
            raise HTTPError(404, "No such install session") from None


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
