"""Zero-SDK LLM client: HTTP APIs *and* zero-API-key local AI CLIs.

* OpenAI-compatible ``/chat/completions`` — OpenAI, DeepSeek, Qwen/DashScope, Kimi/Moonshot,
  Zhipu GLM, MiniMax, Doubao/Volcengine Ark, SiliconFlow, xAI Grok, Google Gemini, OpenRouter, Groq,
  Ollama, vLLM, … (see :mod:`wakeme.providers` for the one-key presets).
* Anthropic ``/v1/messages``.
* Local CLIs you are already logged in to (Claude Code, Codex, Gemini CLI, Qwen Code, Kimi CLI,
  iFlow, CodeBuddy, OpenCode, Grok CLI, or any custom command) — run with ``asyncio.create_subprocess_exec``
  (argv list, never a shell) under a hard timeout.

Nothing but ``httpx`` + the standard library.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import tempfile
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Sequence

import httpx

from .models import LLMConfig
from .providers import (
    API_PRESETS,
    CLI_BACKENDS,
    build_cli_argv,
    cli_search_path,
    is_cli_provider,
    split_cli_command,
)

__all__ = ["LLMClient", "LLMError", "LLMResponse", "build_cli_chat_prompt", "build_cli_prompt", "extract_json_object"]


class LLMError(RuntimeError):
    pass


@dataclass
class LLMResponse:
    data: dict[str, Any]
    text: str
    tokens_used: int
    provider: str
    model: str


_FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)```", re.DOTALL | re.IGNORECASE)


def _balanced_objects(text: str) -> list[str]:
    """Every top-level ``{...}`` span in ``text`` (string-aware brace matching)."""
    spans: list[str] = []
    start = text.find("{")
    while start != -1:
        depth = 0
        in_str = False
        escape = False
        end = -1
        for idx in range(start, len(text)):
            ch = text[idx]
            if in_str:
                if escape:
                    escape = False
                elif ch == "\\":
                    escape = True
                elif ch == '"':
                    in_str = False
                continue
            if ch == '"':
                in_str = True
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    end = idx
                    break
        if end == -1:
            break
        spans.append(text[start: end + 1])
        start = text.find("{", end + 1)
    return spans


def extract_json_object(text: str, *, prefer_last: bool = False) -> dict[str, Any]:
    """Strictly pull a JSON object out of a model reply (handles ``` fences / prose).

    ``prefer_last=True`` is for chatty CLI transcripts that may echo the prompt (including the
    JSON schema example) before the final answer: the *last* valid object wins.
    """
    if not text or not text.strip():
        raise LLMError("Empty model response")
    fenced = [m.group(1).strip() for m in _FENCE_RE.finditer(text)]
    objects = _balanced_objects(text)
    if prefer_last:
        candidates = [text.strip(), *reversed(fenced), *reversed(objects)]
    else:
        candidates = [text.strip(), *fenced, *objects[:1]]
    for candidate in candidates:
        try:
            value = json.loads(candidate)
        except ValueError:
            continue
        if isinstance(value, dict):
            return value
    raise LLMError(f"Model did not return a JSON object: {text[:200]!r}")


_ANSI_RE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07]*(?:\x07|\x1b\\)")

CLI_JSON_INSTRUCTION = (
    "OUTPUT CONTRACT: reply with ONLY one strict JSON object — no markdown fences, no prose before or "
    "after it, no tool calls, no file edits. Do not run commands; everything you need is above."
)


def build_cli_prompt(system: str, user: str) -> str:
    """Fold system + user turns into one prompt for single-shot CLIs."""
    return (
        "### INSTRUCTIONS\n" + system.strip()
        + "\n\n### INPUT\n" + user.strip()
        + "\n\n### " + CLI_JSON_INSTRUCTION + "\n"
    )


def build_cli_chat_prompt(system: str, messages: Sequence[dict[str, str]]) -> str:
    """Fold a conversation into one prompt for single-shot CLIs. ``messages`` must end with the user."""
    parts = ["### INSTRUCTIONS\n" + system.strip()]
    if len(messages) > 1:
        parts.append("### CONVERSATION SO FAR\n" + "\n\n".join(
            f"{'User' if m['role'] == 'user' else 'You'}: {m['content']}" for m in messages[:-1]))
    parts.append("### THE USER NOW SAYS\n" + messages[-1]["content"])
    parts.append("### Reply with the text of your answer only. Do not run commands, use tools or edit files; "
                 "everything you need is above.")
    return "\n\n".join(parts) + "\n"


def _chat_turns(messages: Sequence[dict[str, str]]) -> list[dict[str, str]]:
    """Alternating turns that start and end with the user, as every provider accepts."""
    turns: list[dict[str, str]] = []
    for message in messages:
        role, content = message.get("role"), str(message.get("content") or "").strip()
        if role not in ("user", "assistant"):
            raise LLMError(f"Unsupported chat role {role!r} (use 'user' or 'assistant')")
        if not content or (role == "assistant" and not turns):
            continue
        if turns and turns[-1]["role"] == role:
            turns[-1]["content"] += "\n\n" + content
        else:
            turns.append({"role": role, "content": content})
    if not turns or turns[-1]["role"] != "user":
        raise LLMError("A conversation must end with a user message")
    return turns


_RETRYABLE_STATUS = {408, 409, 425, 429, 500, 502, 503, 504, 529}


class LLMClient:
    """Minimal async chat client (JSON mode or plain text) with retry + exponential backoff."""

    def __init__(self, config: LLMConfig, *, client: httpx.AsyncClient | None = None) -> None:
        self.config = config
        self._client = client

    @property
    def provider(self) -> str:
        return self.config.resolved_provider()

    @property
    def available(self) -> bool:
        return self.provider != "none"

    @property
    def model(self) -> str | None:
        return self.config.active_model

    async def complete_json(self, system: str, user: str) -> LLMResponse:
        """Send one system+user turn, return the parsed JSON object and token usage."""
        provider = self._require_provider()
        if is_cli_provider(provider):
            # Local CLIs are not retried: a timeout already burned cli_timeout_seconds.
            resp = await self._cli(provider, build_cli_prompt(system, user))
            try:
                resp.data = extract_json_object(resp.text, prefer_last=True)
            except LLMError as exc:
                raise LLMError(f"{provider}: no JSON object in CLI output: {resp.text.strip()[-200:]!r}") from exc
            return resp
        resp = await self._api(provider, system, [{"role": "user", "content": user}], json_mode=True)
        resp.data = extract_json_object(resp.text)
        return resp

    async def complete_text(self, system: str, messages: list[dict[str, str]]) -> LLMResponse:
        """Continue a conversation and return the plain-text reply (``data`` stays empty).

        ``messages`` is a list of ``{"role": "user"|"assistant", "content": …}`` ending with the user's
        latest message. Works with every HTTP API preset and every local CLI. Raises :class:`LLMError`.
        """
        provider = self._require_provider()
        turns = _chat_turns(messages)
        if is_cli_provider(provider):
            resp = await self._cli(provider, build_cli_chat_prompt(system, turns))
        else:
            resp = await self._api(provider, system, turns, json_mode=False)
        resp.text = resp.text.strip()
        if not resp.text:
            raise LLMError(f"{provider}: empty reply")
        return resp

    def _require_provider(self) -> str:
        provider = self.provider
        if provider == "none":
            raise LLMError(
                "No LLM configured (set an API key such as OPENAI_API_KEY / DEEPSEEK_API_KEY, or pick a "
                "local CLI with --provider claude-cli) — run `wakeme providers` to see options"
            )
        return provider

    async def _api(
        self, provider: str, system: str, messages: list[dict[str, str]], *, json_mode: bool,
    ) -> LLMResponse:
        if provider == "anthropic":
            return await self._with_retries(lambda: self._anthropic(system, messages))
        return await self._with_retries(
            lambda: self._openai(system, messages, json_mode=json_mode, provider=provider))

    async def _with_retries(self, send: Callable[[], Awaitable[LLMResponse]]) -> LLMResponse:
        last_error: Exception | None = None
        for attempt in range(self.config.max_retries + 1):
            try:
                return await send()
            except _Retryable as exc:
                last_error = exc.__cause__ or exc
                if attempt >= self.config.max_retries:
                    break
                await asyncio.sleep(min(8.0, 0.75 * (2 ** attempt)) if exc.delay is None else exc.delay)
            except LLMError:
                raise
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                last_error = exc
                if attempt >= self.config.max_retries:
                    break
                await asyncio.sleep(min(8.0, 0.75 * (2 ** attempt)))
        raise LLMError(f"LLM request failed after {self.config.max_retries + 1} attempts: {last_error}")

    # ------------------------------------------------------------- transport
    async def _post(self, url: str, headers: dict[str, str], body: dict[str, Any]) -> httpx.Response:
        timeout = httpx.Timeout(self.config.timeout_seconds, connect=10.0)
        if self._client is not None:
            return await self._client.post(url, headers=headers, json=body, timeout=timeout)
        async with httpx.AsyncClient(timeout=timeout) as client:
            return await client.post(url, headers=headers, json=body)

    @staticmethod
    def _raise_for(resp: httpx.Response, provider: str) -> None:
        if resp.status_code < 400:
            return
        try:
            detail = resp.json()
            if isinstance(detail, dict):
                err = detail.get("error", detail)
                detail = err.get("message", err) if isinstance(err, dict) else err
        except ValueError:
            detail = resp.text[:300]
        message = f"{provider} API HTTP {resp.status_code}: {str(detail)[:300]}"
        if resp.status_code in _RETRYABLE_STATUS:
            retry_after = resp.headers.get("retry-after")
            delay = None
            if retry_after:
                try:
                    delay = min(30.0, float(retry_after))
                except ValueError:
                    delay = None
            raise _Retryable(message, delay)
        raise LLMError(message)

    async def _openai(
        self, system: str, messages: list[dict[str, str]], *, json_mode: bool, provider: str = "openai",
    ) -> LLMResponse:
        cfg = self.config
        base_url = cfg.resolved_base_url(provider) or API_PRESETS["openai"].base_url
        model = cfg.model_for(provider) or API_PRESETS["openai"].default_model
        api_key = cfg.resolved_api_key(provider)
        url = base_url.rstrip("/") + "/chat/completions"
        headers = {"Content-Type": "application/json"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        body: dict[str, Any] = {
            "model": model,
            "messages": [{"role": "system", "content": system}, *messages],
            "temperature": cfg.temperature,
            "max_tokens": min(cfg.max_tokens, 4096),
        }
        if json_mode:
            body["response_format"] = {"type": "json_object"}
        resp = await self._post(url, headers, body)
        if resp.status_code == 400 and json_mode and "response_format" in resp.text:
            # Some OpenAI-compatible servers don't implement JSON mode — retry without it.
            return await self._openai(system, messages, json_mode=False, provider=provider)
        self._raise_for(resp, provider)
        payload = resp.json()
        try:
            text = payload["choices"][0]["message"]["content"] or ""
        except (KeyError, IndexError, TypeError) as exc:
            raise LLMError(f"Unexpected OpenAI-compatible response shape: {str(payload)[:200]}") from exc
        usage = payload.get("usage") or {}
        tokens = int(usage.get("total_tokens") or (usage.get("prompt_tokens", 0) + usage.get("completion_tokens", 0)))
        return LLMResponse({}, text, tokens, provider, model)

    async def _anthropic(self, system: str, messages: list[dict[str, str]]) -> LLMResponse:
        cfg = self.config
        model = cfg.model_for("anthropic") or API_PRESETS["anthropic"].default_model
        url = cfg.anthropic_base_url.rstrip("/") + "/v1/messages"
        headers = {
            "Content-Type": "application/json",
            "x-api-key": cfg.anthropic_api_key or "",
            "anthropic-version": cfg.anthropic_version,
        }
        body: dict[str, Any] = {
            "model": model,
            "max_tokens": cfg.max_tokens,
            "system": system,
            "messages": messages,
        }
        if cfg.anthropic_effort:
            body["output_config"] = {"effort": cfg.anthropic_effort}
        resp = await self._post(url, headers, body)
        self._raise_for(resp, "anthropic")
        payload = resp.json()
        stop_reason = payload.get("stop_reason")
        if stop_reason == "refusal":
            raise LLMError("Anthropic model declined the request (stop_reason=refusal)")
        blocks = payload.get("content") or []
        text = "".join(b.get("text", "") for b in blocks if isinstance(b, dict) and b.get("type") == "text")
        if stop_reason == "max_tokens" and not text.strip():
            raise LLMError("Anthropic response hit max_tokens before producing text")
        usage = payload.get("usage") or {}
        tokens = int(usage.get("input_tokens") or 0) + int(usage.get("output_tokens") or 0)
        return LLMResponse({}, text, tokens, "anthropic", model)

    # ------------------------------------------------------------- local CLIs
    def cli_command_for(self, provider: str) -> list[str]:
        """argv template (may contain ``{prompt}``) for a CLI provider."""
        if provider == "custom-cli":
            argv = split_cli_command(self.config.cli_command)
            if not argv:
                raise LLMError("custom-cli needs llm.cli_command (or $WAKEME_CLI_COMMAND)")
            return argv
        backend = CLI_BACKENDS.get(provider)
        if backend is None:
            raise LLMError(f"Unknown CLI provider: {provider}")
        return backend.argv()

    async def _cli(self, provider: str, prompt: str) -> LLMResponse:
        """Run a local AI CLI once: prompt via ``{prompt}`` arg or stdin, its stdout as the reply."""
        template = self.cli_command_for(provider)
        argv, stdin_bytes = build_cli_argv(template, prompt)
        if os.name == "nt" and stdin_bytes is not None:
            # npm installs `claude.cmd` / `codex.cmd`, which CreateProcess only finds by full name. Never do
            # this with the prompt in argv: cmd.exe would re-parse that untrusted text.
            argv[0] = shutil.which(argv[0], path=cli_search_path()) or argv[0]
        timeout = float(self.config.cli_timeout_seconds)
        env = {**os.environ, "NO_COLOR": "1", "TERM": "dumb", "PATH": cli_search_path()}
        # Run inside an empty scratch dir: the prompt carries untrusted web content, so an agentic CLI
        # must not find your project files lying around in its working directory.
        with tempfile.TemporaryDirectory(prefix="wakeme-cli-") as workdir:
            try:
                proc = await asyncio.create_subprocess_exec(
                    *argv,
                    stdin=asyncio.subprocess.PIPE if stdin_bytes is not None else asyncio.subprocess.DEVNULL,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                    cwd=workdir,
                    env=env,
                )
            except FileNotFoundError as exc:
                raise LLMError(
                    f"{provider}: '{argv[0]}' not found in PATH — install it and log in, "
                    "or run `wakeme providers`"
                ) from exc
            except OSError as exc:  # permission denied, E2BIG, …
                raise LLMError(f"{provider}: could not start '{argv[0]}': {exc}") from exc
            try:
                stdout_b, stderr_b = await asyncio.wait_for(proc.communicate(stdin_bytes), timeout=timeout)
            except asyncio.TimeoutError as exc:
                await _terminate(proc)
                raise LLMError(f"{provider}: timed out after {timeout:g}s (raise llm.cli_timeout_seconds)") from exc
            except asyncio.CancelledError:
                await _terminate(proc)
                raise
        stdout = _ANSI_RE.sub("", (stdout_b or b"").decode("utf-8", errors="replace"))
        stderr = _ANSI_RE.sub("", (stderr_b or b"").decode("utf-8", errors="replace"))
        if proc.returncode != 0:
            detail = (stderr.strip() or stdout.strip() or "no output")[-400:]
            raise LLMError(f"{provider}: exited with code {proc.returncode}: {detail}")
        return LLMResponse(data={}, text=stdout, tokens_used=0, provider=provider, model=provider)


async def _terminate(proc: Any, grace: float = 3.0) -> None:
    """SIGTERM, then SIGKILL after ``grace`` seconds; always reaps the child."""
    if getattr(proc, "returncode", None) is not None:
        return
    try:
        proc.terminate()
    except ProcessLookupError:
        return
    try:
        await asyncio.wait_for(proc.wait(), timeout=grace)
    except asyncio.TimeoutError:
        try:
            proc.kill()
        except ProcessLookupError:
            return
        try:
            await asyncio.wait_for(proc.wait(), timeout=grace)
        except asyncio.TimeoutError:
            pass


class _Retryable(LLMError):
    def __init__(self, message: str, delay: float | None = None) -> None:
        super().__init__(message)
        self.delay = delay
