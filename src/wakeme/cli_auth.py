"""Login status + whitelisted login / install sessions for the local AI CLIs (``claude``, ``codex``, …).

Three jobs, all built for the Web Settings Center:

* :func:`inspect_cli_auth` — "is this CLI installed, and is somebody logged in?". It looks at
  ``PATH``, at whether credential files exist and are non-empty (**their contents are never
  read**), at whether an API-key env var is set and, with ``check_live=True``, at the exit code /
  verdict of the CLI's own ``status`` command.
* :class:`CLILoginManager` — runs a CLI's official login command in the background and extracts
  the OAuth URL and device code from its output so a browser UI can show them.
* :class:`CLIInstallManager` — runs a CLI's official install command (``npm install -g …``) in the
  background and reports its progress.

Security model: the only commands this module ever starts are the constant argv tuples in
:data:`CLI_AUTH_SPECS`. Callers pick a *provider name*; nothing from an HTTP request reaches an
argv, and no shell is involved. Installers additionally run without the API keys and webhook
secrets in WakeMe's environment, because packages may execute install scripts. Output is ANSI-stripped, token-redacted and length-capped.
"""

from __future__ import annotations

import asyncio
import codecs
import os
import re
import secrets
import shutil
import signal
import site
import sys
import tempfile
import time
from dataclasses import dataclass, field
from importlib.util import find_spec
from pathlib import Path
from typing import Any, Callable, ClassVar, Generic, Literal, Mapping, TypeVar

from .config import ENV_OVERRIDES, SECRET_KEYS
from .providers import cli_search_path, split_cli_command

__all__ = [
    "AuthStatus",
    "CLIAuthSpec",
    "CLIAuthState",
    "CLIInstallManager",
    "CLILoginManager",
    "CLI_AUTH_SPECS",
    "CLINotInstalledError",
    "INSTALL_TIMEOUT_SECONDS",
    "InstallInProgressError",
    "InstallNotSupportedError",
    "LOGIN_TIMEOUT_SECONDS",
    "LoginNotSupportedError",
    "MissingRuntimeError",
    "extract_auth_url",
    "extract_device_code",
    "inspect_cli_auth",
    "missing_install_runtime",
    "redact_tokens",
    "strip_ansi",
]

AuthStatus = Literal["logged_in", "logged_out", "unknown"]
LoginMode = Literal["web_oauth", "tui_guided", "custom"]

LOGIN_TIMEOUT_SECONDS = 180.0
INSTALL_TIMEOUT_SECONDS = 300.0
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


class InstallNotSupportedError(ValueError):
    """The provider cannot be installed by WakeMe (unknown name, or ``custom-cli``)."""


class InstallInProgressError(RuntimeError):
    """This CLI is already being installed."""

    def __init__(self, provider: str, session_id: str) -> None:
        super().__init__(f"{provider} is already being installed")
        self.session_id = session_id


class MissingRuntimeError(RuntimeError):
    """The program that would run the installation (``npm`` / ``uv``) is not on this computer."""

    def __init__(self, provider: str, runtime: str) -> None:
        name, self.url = INSTALL_RUNTIMES[runtime]
        super().__init__(f"'{runtime}' was not found. Install {name} first ({self.url}), then try again.")
        self.missing_runtime = runtime


#: Runtimes an install may need: name -> (what to install, official download page).
INSTALL_RUNTIMES: dict[str, tuple[str, str]] = {
    "npm": ("Node.js", "https://nodejs.org/"),
    "uv": ("uv", "https://docs.astral.sh/uv/getting-started/installation/"),
}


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
    #: What to copy into a terminal. Display only — never executed.
    install_cmd: str = ""
    #: ``(installer, argv)`` in order of preference: the only install commands WakeMe ever runs.
    install_methods: tuple[tuple[str, tuple[str, ...]], ...] = ()
    copy_command: str = ""
    tui_steps_en: tuple[str, ...] = ()
    tui_steps_zh: tuple[str, ...] = ()


def _npm(package: str) -> tuple[tuple[str, tuple[str, ...]], ...]:
    return (("npm", ("npm", "install", "-g", package)),)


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
            install_methods=_npm("@anthropic-ai/claude-code"),
            copy_command="claude auth login",
        ),
        CLIAuthSpec(
            "codex-cli", "codex", "web_oauth",
            status_cmd=("codex", "login", "status"),
            login_cmd=("codex", "login", "--device-auth"),
            cred_paths=("~/.codex/auth.json",),
            install_cmd="npm i -g @openai/codex",
            install_methods=_npm("@openai/codex"),
            copy_command="codex login --device-auth",
        ),
        CLIAuthSpec(
            "gemini-cli", "gemini", "tui_guided",
            cred_paths=("~/.gemini/oauth_creds.json", "~/.gemini/settings.json"),
            ambiguous_paths=("~/.gemini/settings.json",),
            env_keys=("GEMINI_API_KEY",),
            install_cmd="npm i -g @google/gemini-cli",
            install_methods=_npm("@google/gemini-cli"),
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
            install_methods=_npm("@qwen-code/qwen-code"),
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
            install_methods=(
                ("uv", ("uv", "tool", "install", "kimi-cli")),
                ("pip", (sys.executable, "-m", "pip", "install", "--user", "kimi-cli")),
            ),
            copy_command="kimi login",
        ),
        CLIAuthSpec(
            "iflow-cli", "iflow", "tui_guided",
            cred_paths=("~/.iflow/settings.json", "~/.iflow/auth.json"),
            ambiguous_paths=("~/.iflow/settings.json",),
            install_cmd="npm i -g @iflow-ai/iflow-cli",
            install_methods=_npm("@iflow-ai/iflow-cli"),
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
            install_methods=_npm("@tencent-ai/codebuddy-code"),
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
        CLIAuthSpec(
            "opencode-cli", "opencode", "tui_guided",
            cred_paths=("~/.local/share/opencode/auth.json", "~/.config/opencode/opencode.json"),
            ambiguous_paths=("~/.config/opencode/opencode.json",),
            install_cmd="npm install -g @opencode/cli",
            install_methods=_npm("@opencode/cli"),
            copy_command="opencode",
            tui_steps_en=(
                "Open a terminal and run: opencode",
                "Type /connect, then sign in or attach your own subscription or provider.",
                "Come back here and click “Check status”.",
            ),
            tui_steps_zh=(
                "打开终端，运行：opencode",
                "输入 /connect，登录账号，或接入你已有的订阅 / 模型服务商。",
                "回到本页面，点击「检查状态」。",
            ),
        ),
        CLIAuthSpec(
            "grok-cli", "grok", "tui_guided",
            cred_paths=("~/.grok/auth.json", "~/.config/grok/config.json"),
            ambiguous_paths=("~/.config/grok/config.json",),
            env_keys=("XAI_API_KEY",),
            install_cmd="npm install -g @xai-official/grok",
            install_methods=_npm("@xai-official/grok"),
            copy_command="grok",
            tui_steps_en=(
                "Open a terminal and run: grok",
                "Your browser opens on first launch — sign in with your xAI account there.",
                "Prefer no terminal at all? Add your xAI API key in the “LLM API Keys” tab instead.",
                "Come back here and click “Check status”.",
            ),
            tui_steps_zh=(
                "打开终端，运行：grok",
                "首次启动会自动打开浏览器，在其中登录你的 xAI 账号。",
                "完全不想用终端？可改在「大模型 API 配置」里填写 xAI API Key。",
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
    re.compile(r"\bxai-[A-Za-z0-9]{20,}"),
    re.compile(r"\bgsk_[A-Za-z0-9]{20,}"),
    re.compile(r"\bnpm_[A-Za-z0-9]{20,}"),
    re.compile(r"\bya29\.[A-Za-z0-9_\-]{6,}"),
    re.compile(r"\beyJ[A-Za-z0-9_\-]{6,}(?:\.[A-Za-z0-9_\-]+){1,2}"),
)
_BEARER_RE = re.compile(r"\b(bearer)\s+[A-Za-z0-9._~+/=\-]{6,}", re.IGNORECASE)
_URL_USERINFO_RE = re.compile(r"(https?://)[^\s/@]+@")
_NAMED_TOKEN_RE = re.compile(
    r"((?:access|refresh|id|session|auth)[_-]?token|api[_-]?key|client[_-]?secret|password)"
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
    text = _URL_USERINFO_RE.sub(rf"\1{_REDACTED}@", text)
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
    return shutil.which(binary, path=cli_search_path(env))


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


# --------------------------------------------------------------------------- background subprocesses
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


SessionStatus = Literal["running", "succeeded", "failed", "cancelled", "timeout"]


@dataclass
class _Session:
    """One background subprocess and the cleaned-up tail of its output."""

    session_id: str
    provider: str
    proc: asyncio.subprocess.Process
    started: float
    status: SessionStatus = "running"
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
        self._inspect(line)
        self.lines.append(redact_tokens(line)[:MAX_LINE_CHARS])
        del self.lines[:-MAX_OUTPUT_LINES]

    def _inspect(self, line: str) -> None:
        """Hook: look at a clean line before it is redacted."""


@dataclass
class _LoginSession(_Session):
    auth_url: str | None = None
    device_code: str | None = None
    needs_code: bool = False

    def _inspect(self, line: str) -> None:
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


_S = TypeVar("_S", bound=_Session)


class _SessionManager(Generic[_S]):
    """At most one background subprocess per provider, with a hard timeout and tree-wide cleanup.

    ``env`` exists for tests.
    """

    default_timeout: ClassVar[float]

    def __init__(self, *, timeout: float | None = None, env: Mapping[str, str] | None = None) -> None:
        self.timeout = self.default_timeout if timeout is None else timeout
        self._env = env
        self._sessions: dict[str, _S] = {}
        #: Providers whose subprocess is being spawned right now (closes the double-click race).
        self._starting: dict[str, asyncio.Lock] = {}

    def _lock(self, provider: str) -> asyncio.Lock:
        return self._starting.setdefault(provider, asyncio.Lock())

    def _running(self, provider: str) -> _S | None:
        return next((s for s in self._sessions.values() if s.provider == provider and s.status == "running"), None)

    def _base_env(self) -> dict[str, str]:
        return dict(os.environ if self._env is None else self._env)

    def _track(self, session: _S) -> _S:
        self._sessions[session.session_id] = session
        session.task = asyncio.create_task(self._watch(session))
        finished = [sid for sid, s in self._sessions.items() if s.status != "running"]
        for sid in finished[:-MAX_FINISHED_SESSIONS]:
            del self._sessions[sid]
        return session

    async def _watch(self, session: _S) -> None:
        proc = session.proc
        try:
            await asyncio.wait_for(self._pump(session), timeout=self.timeout)
            final: SessionStatus = "succeeded" if proc.returncode == 0 else "failed"
        except asyncio.TimeoutError:
            final = "timeout"
        except Exception:  # noqa: BLE001 — a broken pipe must not leave a zombie "running" session
            final = "failed"
        finally:
            # Also runs on cancellation; the leader may be gone while a helper still lives.
            await _terminate_tree(proc, grace=2.0)
        if session.status == "running":
            self._finish(session, final)
            session.status = final

    @staticmethod
    async def _pump(session: _S) -> None:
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

    def _finish(self, session: _S, final: SessionStatus) -> None:
        """Hook: the subprocess ended on its own (not cancelled). Runs before ``status`` changes."""

    def _session_payload(self, session: _S) -> dict[str, Any]:
        raise NotImplementedError

    def _expires_in(self, session: _S) -> int | None:
        if session.status != "running":
            return None
        return max(0, int(self.timeout - (time.monotonic() - session.started)))

    def get_session(self, session_id: str) -> dict[str, Any]:
        """Live status; raises ``KeyError`` for an unknown session."""
        return self._session_payload(self._sessions[session_id])

    async def cancel_session(self, session_id: str) -> dict[str, Any]:
        session = self._sessions[session_id]
        if session.status == "running":
            session.status = "cancelled"
            await _terminate_tree(session.proc)
            if session.task is not None:
                await asyncio.wait({session.task}, timeout=5.0)
        return self._session_payload(session)

    async def shutdown(self) -> None:
        """Cancel every running session (called when the web app stops)."""
        running = [sid for sid, s in self._sessions.items() if s.status == "running"]
        await asyncio.gather(*(self.cancel_session(sid) for sid in running), return_exceptions=True)


# --------------------------------------------------------------------------- login sessions
def _login_payload(
    provider: str, status: SessionStatus | Literal["guided"], *, session: _LoginSession | None = None,
    expires_in: int | None = None, copy_command: str | None = None,
) -> dict[str, Any]:
    spec = CLI_AUTH_SPECS[provider]
    return {
        "session_id": session.session_id if session else None,
        "provider": provider,
        "login_mode": spec.login_mode,
        "status": status,
        "auth_url": session.auth_url if session else None,
        "device_code": session.device_code if session else None,
        "needs_code": bool(session and status == "running" and session.needs_code),
        "output_lines": list(session.lines) if session else [],
        "guided_steps": {"en": list(spec.tui_steps_en), "zh": list(spec.tui_steps_zh)} if spec.tui_steps_en else None,
        "copy_command": copy_command or spec.copy_command,
        "expires_in": expires_in,
    }


class CLILoginManager(_SessionManager[_LoginSession]):
    """Runs at most one whitelisted login subprocess per provider.

    ``on_success`` is told the provider when a login finishes.
    """

    default_timeout = LOGIN_TIMEOUT_SECONDS

    def __init__(
        self,
        *,
        timeout: float | None = None,
        env: Mapping[str, str] | None = None,
        on_success: Callable[[str], None] | None = None,
    ) -> None:
        super().__init__(timeout=timeout, env=env)
        self._on_success = on_success

    async def start_login(self, provider: str) -> dict[str, Any]:
        """Start (or re-attach to) a login. Guided CLIs return instructions without spawning anything."""
        spec = CLI_AUTH_SPECS.get(provider)
        if spec is None:
            raise LoginNotSupportedError(f"Unknown CLI provider {provider!r}. Choose one of: "
                                         + ", ".join(n for n, s in CLI_AUTH_SPECS.items() if s.login_mode != "custom"))
        if spec.login_mode == "tui_guided":
            return _login_payload(provider, "guided", copy_command=self._terminal_command(spec))
        if spec.login_cmd is None or spec.binary is None:
            raise LoginNotSupportedError(f"{provider} has no web login — configure llm.cli_command instead")
        async with self._lock(provider):
            return self._session_payload(self._running(provider) or await self._spawn(spec))

    def _terminal_command(self, spec: CLIAuthSpec) -> str | None:
        """The full path when a CLI was found outside ``PATH``: its bare name would not work in a terminal."""
        env = self._base_env()
        found = _which(spec.binary, env) if spec.binary else None
        if not found or shutil.which(spec.binary or "", path=env.get("PATH")):
            return None
        return f'"{found}"' if " " in found else found

    async def _spawn(self, spec: CLIAuthSpec) -> _LoginSession:
        assert spec.binary and spec.login_cmd
        base = self._base_env()
        binary = _which(spec.binary, base)
        if binary is None:
            raise CLINotInstalledError(f"'{spec.binary}' is not installed. Install it with: {spec.install_cmd}")
        env = {
            **base, "PATH": cli_search_path(base), "NO_BROWSER": "true", "NO_COLOR": "1", "TERM": "dumb",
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
        return self._track(_LoginSession(secrets.token_urlsafe(16), spec.name, proc, time.monotonic()))

    def _finish(self, session: _LoginSession, final: SessionStatus) -> None:
        if final == "succeeded" and self._on_success is not None:
            self._on_success(session.provider)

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

    def _session_payload(self, session: _LoginSession) -> dict[str, Any]:
        return _login_payload(session.provider, session.status, session=session, expires_in=self._expires_in(session))


# --------------------------------------------------------------------------- install sessions
InstallErrorCode = Literal["failed", "permission", "timeout", "not_on_path"]

_PERMISSION_RE = re.compile(r"\bEACCES\b|\bEPERM\b|permission denied", re.IGNORECASE)
#: Lets ``npm install -g`` work without sudo when Node.js came from the system package manager.
NPM_USER_PREFIX_CMD = "npm config set prefix ~/.npm-global"

#: Keeps installers non-interactive, and npm talkative enough to show live progress.
_INSTALL_ENV = {
    "NO_COLOR": "1", "TERM": "dumb", "PYTHONUNBUFFERED": "1", "PYTHONSAFEPATH": "1",
    "PIP_NO_INPUT": "1", "PIP_DISABLE_PIP_VERSION_CHECK": "1",
    "npm_config_yes": "true", "npm_config_loglevel": "http", "npm_config_progress": "false",
    "npm_config_fund": "false", "npm_config_audit": "false", "npm_config_update_notifier": "false",
}
_SECRET_ENV_VARS = frozenset(
    name for name, dotted in ENV_OVERRIDES.items() if dotted.rpartition(".")[2] in SECRET_KEYS
)


def _find_installer(method: str, program: str, env: Mapping[str, str]) -> str | None:
    """Full path of an installer, or ``None`` when that method cannot work on this computer."""
    if method == "pip":
        # Inside a private venv (which is what the launchers create) pip refuses ``--user``.
        private_venv = sys.prefix != sys.base_prefix and not site.ENABLE_USER_SITE
        return program if find_spec("pip") and not private_venv else None
    # npm is ``npm.cmd`` on Windows; the extensionless ``npm`` next to it is a POSIX shell script.
    names = (f"{program}.cmd", f"{program}.exe", program) if os.name == "nt" else (program,)
    return next(filter(None, (_which(name, env) for name in names)), None)


def _pick_install_method(spec: CLIAuthSpec, env: Mapping[str, str]) -> tuple[str, list[str]] | None:
    """First usable whitelisted method as ``(name, argv with a resolved program)``."""
    for method, argv in spec.install_methods:
        program = _find_installer(method, argv[0], env)
        if program:
            return method, [program, *argv[1:]]
    return None


def missing_install_runtime(provider: str, env: Mapping[str, str] | None = None) -> str | None:
    """What must be installed first (``"npm"`` / ``"uv"``); ``None`` if ready, or nothing to install."""
    spec = CLI_AUTH_SPECS[provider]
    if not spec.install_methods or _pick_install_method(spec, os.environ if env is None else env):
        return None
    return spec.install_methods[0][0]


@dataclass
class _InstallSession(_Session):
    method: str = ""
    denied: bool = False
    installed_now: bool = False
    error_code: InstallErrorCode | None = None
    error: str | None = None

    def _inspect(self, line: str) -> None:
        self.denied = self.denied or bool(_PERMISSION_RE.search(line))


class CLIInstallManager(_SessionManager[_InstallSession]):
    """Runs at most one whitelisted install per provider.

    Callers choose a provider *name*. The command is always one of that provider's constant
    ``install_methods``; there is no parameter through which a package or flag could be passed.
    """

    default_timeout = INSTALL_TIMEOUT_SECONDS

    async def start_install(self, provider: str) -> dict[str, Any]:
        """Start an install.

        Raises :class:`InstallNotSupportedError`, :class:`MissingRuntimeError` or, if one is already
        running for this provider, :class:`InstallInProgressError`.
        """
        spec = CLI_AUTH_SPECS.get(provider)
        if spec is None or not spec.install_methods:
            raise InstallNotSupportedError(f"{provider!r} cannot be installed from here. Choose one of: "
                                           + ", ".join(n for n, s in CLI_AUTH_SPECS.items() if s.install_methods))
        async with self._lock(provider):
            running = self._running(provider)
            if running is not None:
                raise InstallInProgressError(provider, running.session_id)
            return self._session_payload(await self._spawn(spec))

    async def _spawn(self, spec: CLIAuthSpec) -> _InstallSession:
        base = {k: v for k, v in self._base_env().items() if k not in _SECRET_ENV_VARS}
        picked = _pick_install_method(spec, base)
        if picked is None:
            raise MissingRuntimeError(spec.name, spec.install_methods[0][0])
        method, argv = picked
        try:
            proc = await asyncio.create_subprocess_exec(
                *argv,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
                cwd=Path.home(),
                env={**base, **_INSTALL_ENV, "PATH": cli_search_path(base)},
                start_new_session=os.name == "posix",
            )
        except OSError as exc:
            raise InstallNotSupportedError(f"Could not start '{method}': {exc.strerror or type(exc).__name__}") from exc
        return self._track(_InstallSession(secrets.token_urlsafe(16), spec.name, proc, time.monotonic(), method=method))

    def _finish(self, session: _InstallSession, final: SessionStatus) -> None:
        binary = CLI_AUTH_SPECS[session.provider].binary
        if final == "succeeded":
            session.installed_now = bool(binary and _which(binary, self._base_env()))
            if not session.installed_now:
                session.error_code = "not_on_path"
                session.error = (f"The installer finished, but '{binary}' is in none of the usual places. "
                                 "Open a new terminal, check that it runs there, then restart WakeMe from it.")
        elif final == "timeout":
            session.error_code = "timeout"
            session.error = f"The installation was stopped after {self.timeout:g} seconds."
        elif session.method == "npm" and session.denied:
            session.error_code = "permission"
            session.error = ("npm may not write to its global folder. Run this once in a terminal, then try again: "
                             + NPM_USER_PREFIX_CMD)
        else:
            session.error_code = "failed"
            session.error = f"{session.method} exited with code {session.proc.returncode}. See the log for details."

    def _session_payload(self, session: _InstallSession) -> dict[str, Any]:
        return {
            "session_id": session.session_id,
            "provider": session.provider,
            "status": session.status,
            "method": session.method,
            "output_lines": list(session.lines),
            "installed_now": session.installed_now,
            "error_code": session.error_code,
            "error": session.error,
            "fix_command": NPM_USER_PREFIX_CMD if session.error_code == "permission" else None,
            "expires_in": self._expires_in(session),
        }
