"""Login status + whitelisted login sessions for the local AI CLIs (``claude``, ``codex``, …).

Two jobs, both built for the Web Settings Center:

* :func:`inspect_cli_auth` — "is this CLI installed, and is somebody logged in?". It looks at
  ``PATH``, at whether credential files exist and are non-empty (**their contents are never
  read**), at whether an API-key env var is set and, with ``check_live=True``, at the exit code /
  verdict of the CLI's own ``status`` command.
* :class:`CLILoginManager` — runs a CLI's official login command in the background and extracts
  the OAuth URL and device code from its output so a browser UI can show them.

Security model: the only commands this module ever starts are the constant argv tuples in
:data:`CLI_AUTH_SPECS`. Callers pick a *provider name*; nothing from an HTTP request reaches an
argv, and no shell is involved. Output is ANSI-stripped, token-redacted and length-capped.
"""

from __future__ import annotations

import asyncio
import codecs
import os
import re
import secrets
import shutil
import signal
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Literal, Mapping

from .providers import split_cli_command

__all__ = [
    "AuthStatus",
    "CLIAuthSpec",
    "CLIAuthState",
    "CLILoginManager",
    "CLI_AUTH_SPECS",
    "CLINotInstalledError",
    "LOGIN_TIMEOUT_SECONDS",
    "LoginNotSupportedError",
    "extract_auth_url",
    "extract_device_code",
    "inspect_cli_auth",
    "redact_tokens",
    "strip_ansi",
]

AuthStatus = Literal["logged_in", "logged_out", "unknown"]
LoginMode = Literal["web_oauth", "tui_guided", "custom"]

LOGIN_TIMEOUT_SECONDS = 180.0
STATUS_TIMEOUT_SECONDS = 3.0
MAX_OUTPUT_LINES = 60
MAX_LINE_CHARS = 1000
MAX_CODE_CHARS = 2048
#: Finished sessions kept around so a slow poller can still read the final status.
MAX_FINISHED_SESSIONS = 16


class LoginNotSupportedError(ValueError):
    """The provider has no web login (unknown name, or ``custom-cli``)."""


class CLINotInstalledError(RuntimeError):
    """The CLI binary is not on ``PATH``."""


# --------------------------------------------------------------------------- registry
@dataclass(frozen=True)
class CLIAuthSpec:
    name: str
    binary: str | None
    login_mode: LoginMode
    status_cmd: tuple[str, ...] | None = None
    login_cmd: tuple[str, ...] | None = None
    cred_paths: tuple[str, ...] = ()
    #: Members of ``cred_paths`` that are general settings files: they also exist on machines
    #: where nobody is logged in, so on their own they only justify "unknown", not "logged in".
    ambiguous_paths: tuple[str, ...] = ()
    env_keys: tuple[str, ...] = ()
    install_cmd: str = ""
    copy_command: str = ""
    tui_steps_en: tuple[str, ...] = ()
    tui_steps_zh: tuple[str, ...] = ()


CLI_AUTH_SPECS: dict[str, CLIAuthSpec] = {
    s.name: s
    for s in (
        CLIAuthSpec(
            "claude-cli", "claude", "web_oauth",
            status_cmd=("claude", "auth", "status"),
            login_cmd=("claude", "auth", "login"),
            cred_paths=("~/.claude/.credentials.json", "~/.claude.json"),
            ambiguous_paths=("~/.claude.json",),
            install_cmd="npm i -g @anthropic-ai/claude-code",
            copy_command="claude auth login",
        ),
        CLIAuthSpec(
            "codex-cli", "codex", "web_oauth",
            status_cmd=("codex", "login", "status"),
            login_cmd=("codex", "login", "--device-auth"),
            cred_paths=("~/.codex/auth.json",),
            install_cmd="npm i -g @openai/codex",
            copy_command="codex login --device-auth",
        ),
        CLIAuthSpec(
            "gemini-cli", "gemini", "tui_guided",
            cred_paths=("~/.gemini/oauth_creds.json", "~/.gemini/settings.json"),
            ambiguous_paths=("~/.gemini/settings.json",),
            env_keys=("GEMINI_API_KEY",),
            install_cmd="npm i -g @google/gemini-cli",
            copy_command="gemini",
            tui_steps_en=(
                "Open a terminal and run: gemini",
                "Choose “Sign in with Google” and finish the login in your browser.",
                "Alternatively, set the GEMINI_API_KEY environment variable.",
                "Come back here and click “Check status”.",
            ),
            tui_steps_zh=(
                "打开终端，运行：gemini",
                "选择「Sign in with Google」，并在浏览器中完成登录。",
                "也可以改为设置环境变量 GEMINI_API_KEY。",
                "回到本页面，点击「检查状态」。",
            ),
        ),
        CLIAuthSpec(
            "qwen-cli", "qwen", "tui_guided",
            cred_paths=("~/.qwen/oauth_creds.json", "~/.qwen/settings.json"),
            ambiguous_paths=("~/.qwen/settings.json",),
            env_keys=("DASHSCOPE_API_KEY",),
            install_cmd="npm i -g @qwen-code/qwen-code",
            copy_command="qwen",
            tui_steps_en=(
                "Open a terminal and run: qwen",
                "Type /auth, pick a login method and finish it in your browser.",
                "Prefer no terminal at all? Use the Qwen (DashScope) card in the API Keys tab instead.",
                "Come back here and click “Check status”.",
            ),
            tui_steps_zh=(
                "打开终端，运行：qwen",
                "输入 /auth，选择登录方式，并在浏览器中完成登录。",
                "完全不想用终端？可改用「大模型 API 配置」里的通义千问（DashScope）卡片。",
                "回到本页面，点击「检查状态」。",
            ),
        ),
        CLIAuthSpec(
            "kimi-cli", "kimi", "web_oauth",
            login_cmd=("kimi", "login"),
            cred_paths=("~/.kimi/credentials.json", "~/.kimi/config.toml", "~/.config/kimi/config.toml"),
            ambiguous_paths=("~/.kimi/config.toml", "~/.config/kimi/config.toml"),
            install_cmd="uv tool install kimi-cli",
            copy_command="kimi login",
        ),
        CLIAuthSpec(
            "iflow-cli", "iflow", "tui_guided",
            cred_paths=("~/.iflow/settings.json", "~/.iflow/auth.json"),
            ambiguous_paths=("~/.iflow/settings.json",),
            install_cmd="npm i -g @iflow-ai/iflow-cli",
            copy_command="iflow",
            tui_steps_en=(
                "Open a terminal and run: iflow",
                "Type /auth and complete the login in your browser.",
                "Come back here and click “Check status”.",
            ),
            tui_steps_zh=(
                "打开终端，运行：iflow",
                "输入 /auth，并在浏览器中完成登录。",
                "回到本页面，点击「检查状态」。",
            ),
        ),
        CLIAuthSpec(
            "codebuddy-cli", "codebuddy", "tui_guided",
            cred_paths=("~/.codebuddy/config.json", "~/.codebuddy/auth.json"),
            ambiguous_paths=("~/.codebuddy/config.json",),
            install_cmd="npm i -g @tencent-ai/codebuddy-code",
            copy_command="codebuddy",
            tui_steps_en=(
                "Open a terminal and run: codebuddy",
                "Choose the Chinese or the International site, then authorize in your browser.",
                "Come back here and click “Check status”.",
            ),
            tui_steps_zh=(
                "打开终端，运行：codebuddy",
                "选择中国站或国际站，然后在浏览器中完成授权。",
                "回到本页面，点击「检查状态」。",
            ),
        ),
        CLIAuthSpec("custom-cli", None, "custom"),
    )
}


# --------------------------------------------------------------------------- text helpers
_ANSI_RE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b[@-Z\\-_=>]")
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")
_URL_RE = re.compile(r"https://[^\s\"'<>`\\]+")
_AUTH_URL_HINT_RE = re.compile(r"oauth|auth|login|device|activate|verif", re.IGNORECASE)
#: ``WC5A-C88IG`` / ``ABCD-1234`` — not part of a longer id such as a UUID.
_DEVICE_CODE_RE = re.compile(r"(?<![\w-])([A-Z0-9]{4}-[A-Z0-9]{4,5})(?![\w-])")
_LABELLED_CODE_RE = re.compile(
    r"(?:(?<!error )(?<!exit )(?<!status )\b(?i:code)|验证码|授权码|设备码)\s*(?:is\s*)?[:：=]\s*([A-Z0-9](?:[A-Z0-9-]{2,14})[A-Z0-9])(?![\w-])"
)
_USER_CODE_PARAM_RE = re.compile(r"[?&]user_code=([A-Za-z0-9-]{4,16})(?:&|$)")
_PASTE_CODE_RE = re.compile(r"\bpaste\b.*\bcode\b", re.IGNORECASE)

_REDACTED = "[redacted]"
_TOKEN_RES: tuple[re.Pattern[str], ...] = (
    re.compile(r"\bsk-[A-Za-z0-9_\-]{6,}"),
    re.compile(r"\bgh[opusr]_[A-Za-z0-9]{6,}"),
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{6,}"),
    re.compile(r"\bxox[a-z]-[A-Za-z0-9-]{6,}"),
    re.compile(r"\bAIza[A-Za-z0-9_\-]{10,}"),
    re.compile(r"\bya29\.[A-Za-z0-9_\-]{6,}"),
    re.compile(r"\beyJ[A-Za-z0-9_\-]{6,}(?:\.[A-Za-z0-9_\-]+){1,2}"),
)
_BEARER_RE = re.compile(r"\b(bearer)\s+[A-Za-z0-9._~+/=\-]{6,}", re.IGNORECASE)
_NAMED_TOKEN_RE = re.compile(
    r"((?:access|refresh|id|session)[_-]?token|api[_-]?key|client[_-]?secret|password)"
    r"([\"']?\s*[:=]\s*[\"']?)[^\s\"',;&}]{4,}",
    re.IGNORECASE,
)


def strip_ansi(text: str) -> str:
    """Drop ANSI/OSC escapes and control characters (tabs and newlines stay)."""
    return _CONTROL_RE.sub("", _ANSI_RE.sub("", text))


def redact_tokens(text: str) -> str:
    """Mask anything that looks like a credential: ``sk-…``, ``gho_…``, ``Bearer …``, JWTs, …"""
    for pattern in _TOKEN_RES:
        text = pattern.sub(_REDACTED, text)
    text = _BEARER_RE.sub(rf"\1 {_REDACTED}", text)
    return _NAMED_TOKEN_RE.sub(rf"\1\2{_REDACTED}", text)


def extract_auth_url(text: str) -> str | None:
    """First ``https://`` URL in ``text`` (trailing sentence punctuation removed)."""
    match = _URL_RE.search(text)
    if not match:
        return None
    return match.group(0).rstrip(".,;:!?)]}。，；）") or None


def extract_device_code(text: str) -> str | None:
    """Device code in ``text``: ``ABCD-1234`` shaped, or labelled like ``code: 123456``."""
    param = _USER_CODE_PARAM_RE.search(extract_auth_url(text) or "")
    if param:
        return param.group(1)
    text = _URL_RE.sub(" ", text)
    labelled = _LABELLED_CODE_RE.search(text)
    if labelled:
        return labelled.group(1)
    match = _DEVICE_CODE_RE.search(text)
    # An all-digit "1234-5678" is more likely a range than a code unless the line says so.
    if match and (re.search(r"[A-Z]", match.group(1)) or re.search(r"code|码", text, re.IGNORECASE)):
        return match.group(1)
    return None


# --------------------------------------------------------------------------- status
@dataclass(frozen=True)
class CLIAuthState:
    provider: str
    installed: bool
    auth_status: AuthStatus


def _expand(path: str, home: Path | None) -> Path:
    if home is not None and path.startswith("~/"):
        return home / path[2:]
    return Path(path).expanduser()


def _non_empty(path: Path) -> bool:
    """Existence + size only. Credential contents are never opened."""
    try:
        return path.is_file() and path.stat().st_size > 0
    except OSError:
        return False


def _which(binary: str, env: Mapping[str, str]) -> str | None:
    return shutil.which(binary, path=env.get("PATH"))


def _status_from_files(spec: CLIAuthSpec, env: Mapping[str, str], home: Path | None) -> AuthStatus:
    if any(env.get(key) for key in spec.env_keys):
        return "logged_in"
    present = [p for p in spec.cred_paths if _non_empty(_expand(p, home))]
    if any(p not in spec.ambiguous_paths for p in present):
        return "logged_in"
    if present:
        return "unknown"
    if spec.name == "claude-cli" and sys.platform == "darwin":
        return "unknown"  # macOS keeps Claude Code credentials in the Keychain, not in a file
    return "logged_out"


async def _status_live(spec: CLIAuthSpec, binary: str, env: Mapping[str, str], timeout: float) -> AuthStatus:
    """Ask the CLI itself. Only a verdict leaves this function (the output may name the account)."""
    assert spec.status_cmd is not None
    with tempfile.TemporaryDirectory(prefix="wakeme-auth-") as workdir:
        try:
            proc = await asyncio.create_subprocess_exec(
                binary, *spec.status_cmd[1:],
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
                cwd=workdir,
                env={**env, "NO_COLOR": "1", "TERM": "dumb"},
                start_new_session=os.name == "posix",
            )
        except (OSError, ValueError):
            return "unknown"
        try:
            out, _ = await asyncio.wait_for(proc.communicate(), timeout=timeout)
        except asyncio.TimeoutError:
            await _terminate_tree(proc, grace=0.5)
            return "unknown"
        except asyncio.CancelledError:
            await _terminate_tree(proc, grace=0.5)
            raise
    text = strip_ansi(out.decode("utf-8", errors="replace")).lower()
    if re.search(r"not logged in|logged out|\"loggedin\"\s*:\s*false|not authenticated", text):
        return "logged_out"
    return "logged_in" if proc.returncode == 0 else "unknown"


async def inspect_cli_auth(
    provider: str,
    env: Mapping[str, str] | None = None,
    *,
    check_live: bool = False,
    cli_command: str | list[str] | None = None,
    home: Path | None = None,
    timeout: float = STATUS_TIMEOUT_SECONDS,
) -> CLIAuthState:
    """Installed? Logged in? — without ever reading or returning a token.

    ``check_live=True`` additionally runs the CLI's own status command (if it has one); when that
    is inconclusive the credential-file check decides. ``cli_command`` is ``llm.cli_command`` and
    only matters for ``custom-cli``.
    """
    spec = CLI_AUTH_SPECS.get(provider)
    if spec is None:
        raise LoginNotSupportedError(f"Unknown CLI provider {provider!r}")
    env = os.environ if env is None else env
    if spec.binary is None:
        try:
            argv = split_cli_command(cli_command)
        except ValueError:
            argv = []
        return CLIAuthState(provider, bool(argv and _which(argv[0], env)), "unknown")
    binary = _which(spec.binary, env)
    if binary is None:
        return CLIAuthState(provider, False, "unknown")
    if check_live and spec.status_cmd:
        verdict = await _status_live(spec, binary, env, timeout)
        if verdict != "unknown":
            return CLIAuthState(provider, True, verdict)
    return CLIAuthState(provider, True, _status_from_files(spec, env, home))


# --------------------------------------------------------------------------- login sessions
async def _terminate_tree(proc: asyncio.subprocess.Process, grace: float = 3.0) -> None:
    """Stop a child *and its children* (npm shims spawn the real CLI), then reap it."""

    def _signal(sig: int) -> None:
        try:
            if os.name == "posix":
                os.killpg(proc.pid, sig)  # started with start_new_session=True → pgid == pid
            elif proc.returncode is None:
                proc.terminate() if sig == signal.SIGTERM else proc.kill()
        except (ProcessLookupError, PermissionError):
            pass

    if proc.returncode is None:
        _signal(signal.SIGTERM)
        try:
            await asyncio.wait_for(proc.wait(), timeout=grace)
        except asyncio.TimeoutError:
            pass
    _signal(getattr(signal, "SIGKILL", signal.SIGTERM))
    if proc.returncode is None:
        try:
            await asyncio.wait_for(proc.wait(), timeout=grace)
        except asyncio.TimeoutError:
            pass


LoginStatus = Literal["running", "succeeded", "failed", "cancelled", "timeout", "guided"]


@dataclass
class _LoginSession:
    session_id: str
    provider: str
    proc: asyncio.subprocess.Process
    started: float
    status: LoginStatus = "running"
    auth_url: str | None = None
    device_code: str | None = None
    needs_code: bool = False
    lines: list[str] = field(default_factory=list)
    partial: str = ""
    task: asyncio.Task[None] | None = None

    def add_text(self, text: str) -> None:
        self.partial += text.replace("\r\n", "\n").replace("\r", "\n")
        *complete, self.partial = self.partial.split("\n")
        for line in complete:
            self._add_line(line)
        self.partial = self.partial[-8 * MAX_LINE_CHARS:]

    def flush(self) -> None:
        """Treat a pending unterminated line (an interactive prompt) as complete."""
        if self.partial.strip():
            self._add_line(self.partial)
        self.partial = ""

    def _add_line(self, raw: str) -> None:
        line = strip_ansi(raw).strip()
        if not line:
            return
        url = extract_auth_url(line)
        # First URL wins, unless it was e.g. a docs/update link and a real sign-in URL follows.
        if url and (self.auth_url is None or (
            _AUTH_URL_HINT_RE.search(url) and not _AUTH_URL_HINT_RE.search(self.auth_url)
        )):
            self.auth_url = url
        if self.device_code is None:
            self.device_code = extract_device_code(line)
        if _PASTE_CODE_RE.search(line):
            self.needs_code = True
        self.lines.append(redact_tokens(line)[:MAX_LINE_CHARS])
        del self.lines[:-MAX_OUTPUT_LINES]


def _payload(
    provider: str, status: LoginStatus, *, session_id: str | None = None, auth_url: str | None = None,
    device_code: str | None = None, needs_code: bool = False, output_lines: list[str] | None = None,
    expires_in: int | None = None,
) -> dict[str, Any]:
    spec = CLI_AUTH_SPECS[provider]
    guided = {"en": list(spec.tui_steps_en), "zh": list(spec.tui_steps_zh)} if spec.tui_steps_en else None
    return {
        "session_id": session_id,
        "provider": provider,
        "login_mode": spec.login_mode,
        "status": status,
        "auth_url": auth_url,
        "device_code": device_code,
        "needs_code": needs_code,
        "output_lines": output_lines or [],
        "guided_steps": guided,
        "copy_command": spec.copy_command,
        "expires_in": expires_in,
    }


class CLILoginManager:
    """Runs at most one whitelisted login subprocess per provider.

    ``env`` exists for tests; ``on_success`` is told the provider when a login finishes.
    """

    def __init__(
        self,
        *,
        timeout: float = LOGIN_TIMEOUT_SECONDS,
        env: Mapping[str, str] | None = None,
        on_success: Callable[[str], None] | None = None,
    ) -> None:
        self.timeout = timeout
        self._env = env
        self._on_success = on_success
        self._sessions: dict[str, _LoginSession] = {}
        #: Providers whose subprocess is being spawned right now (closes the double-click race).
        self._starting: dict[str, asyncio.Lock] = {}

    async def start_login(self, provider: str) -> dict[str, Any]:
        """Start (or re-attach to) a login. Guided CLIs return instructions without spawning anything."""
        spec = CLI_AUTH_SPECS.get(provider)
        if spec is None:
            raise LoginNotSupportedError(f"Unknown CLI provider {provider!r}. Choose one of: "
                                         + ", ".join(n for n, s in CLI_AUTH_SPECS.items() if s.login_mode != "custom"))
        if spec.login_mode == "tui_guided":
            return _payload(provider, "guided")
        if spec.login_cmd is None or spec.binary is None:
            raise LoginNotSupportedError(f"{provider} has no web login — configure llm.cli_command instead")
        async with self._starting.setdefault(provider, asyncio.Lock()):
            running = next((s for s in self._sessions.values()
                            if s.provider == provider and s.status == "running"), None)
            if running is not None:
                return self._session_payload(running)
            return self._session_payload(await self._spawn(spec))

    async def _spawn(self, spec: CLIAuthSpec) -> _LoginSession:
        assert spec.binary and spec.login_cmd
        base = dict(os.environ if self._env is None else self._env)
        binary = _which(spec.binary, base)
        if binary is None:
            raise CLINotInstalledError(f"'{spec.binary}' is not installed. Install it with: {spec.install_cmd}")
        env = {
            **base, "NO_BROWSER": "true", "NO_COLOR": "1", "TERM": "dumb",
            "PYTHONUNBUFFERED": "1",  # Python CLIs (kimi) block-buffer a pipe and would hide the URL
        }
        try:
            # The resolved path also lets Windows start npm's ``*.cmd`` shims.
            proc = await asyncio.create_subprocess_exec(
                binary, *spec.login_cmd[1:],
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
                cwd=Path.home(),  # not /tmp: agent CLIs load config from their working directory
                env=env,
                start_new_session=os.name == "posix",
            )
        except OSError as exc:
            raise CLINotInstalledError(f"Could not start '{spec.binary}': {exc.strerror or type(exc).__name__}") from exc
        session = _LoginSession(secrets.token_urlsafe(16), spec.name, proc, time.monotonic())
        self._sessions[session.session_id] = session
        session.task = asyncio.create_task(self._watch(session))
        self._prune()
        return session

    async def _watch(self, session: _LoginSession) -> None:
        proc = session.proc
        try:
            await asyncio.wait_for(self._pump(session), timeout=self.timeout)
            final: LoginStatus = "succeeded" if proc.returncode == 0 else "failed"
        except asyncio.TimeoutError:
            final = "timeout"
        except Exception:  # noqa: BLE001 — a broken pipe must not leave a zombie "running" session
            final = "failed"
        finally:
            # Also runs on cancellation; the leader may be gone while a helper still lives.
            await _terminate_tree(proc, grace=2.0)
        if session.status == "running":
            session.status = final
            if final == "succeeded" and self._on_success is not None:
                self._on_success(session.provider)

    @staticmethod
    async def _pump(session: _LoginSession) -> None:
        proc = session.proc
        assert proc.stdout is not None
        decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        exited = asyncio.create_task(proc.wait())
        try:
            while True:
                try:
                    chunk = await asyncio.wait_for(proc.stdout.read(4096), timeout=0.4)
                except asyncio.TimeoutError:
                    session.flush()  # quiet for a moment: it is probably waiting at a prompt
                    if exited.done():
                        break  # a detached helper may keep the pipe open after the CLI exits
                    continue
                if not chunk:
                    break
                session.add_text(decoder.decode(chunk))
            session.flush()
            await exited
        finally:
            exited.cancel()

    def get_session(self, session_id: str) -> dict[str, Any]:
        """Live status; raises ``KeyError`` for an unknown session."""
        return self._session_payload(self._sessions[session_id])

    async def submit_code(self, session_id: str, code: str) -> dict[str, Any]:
        """Type an authorization code into the waiting CLI (``Paste code here if prompted >``)."""
        session = self._sessions[session_id]
        code = code.strip()
        if not code or len(code) > MAX_CODE_CHARS or not re.fullmatch(r"[!-~]+", code):
            raise ValueError("'code' must be a single line of printable characters without spaces")
        if session.status != "running" or not session.needs_code:
            raise ValueError("This login is not waiting for a code")
        stdin = session.proc.stdin
        try:
            assert stdin is not None
            stdin.write(code.encode("ascii") + b"\n")
            await stdin.drain()
        except (ConnectionError, RuntimeError):
            raise ValueError("The login process has already finished") from None
        return self._session_payload(session)

    async def cancel_session(self, session_id: str) -> dict[str, Any]:
        session = self._sessions[session_id]
        if session.status == "running":
            session.status = "cancelled"
            await _terminate_tree(session.proc)
            if session.task is not None:
                await asyncio.wait({session.task}, timeout=5.0)
        return self._session_payload(session)

    async def shutdown(self) -> None:
        """Cancel every running login (called when the web app stops)."""
        running = [sid for sid, s in self._sessions.items() if s.status == "running"]
        await asyncio.gather(*(self.cancel_session(sid) for sid in running), return_exceptions=True)

    def _session_payload(self, session: _LoginSession) -> dict[str, Any]:
        running = session.status == "running"
        return _payload(
            session.provider, session.status, session_id=session.session_id,
            auth_url=session.auth_url, device_code=session.device_code,
            needs_code=running and session.needs_code, output_lines=list(session.lines),
            expires_in=max(0, int(self.timeout - (time.monotonic() - session.started))) if running else None,
        )

    def _prune(self) -> None:
        finished = [sid for sid, s in self._sessions.items() if s.status != "running"]
        for sid in finished[:-MAX_FINISHED_SESSIONS]:
            del self._sessions[sid]
