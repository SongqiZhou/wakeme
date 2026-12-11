"""Shared fixtures: isolated config/DB per test, hermetic env, and a hard network kill-switch."""

from __future__ import annotations

import asyncio
import io
from pathlib import Path
from typing import Any, Awaitable, Callable, TypeVar

import httpx
import pytest
from rich.console import Console

from watchhound.fetchers import FetchResult
from watchhound.models import AppConfig, ChannelConfig, LLMConfig, SourceType
from watchhound.storage import Storage

T = TypeVar("T")

_ENV_VARS = [
    "OPENAI_API_KEY", "OPENAI_BASE_URL", "OPENAI_MODEL", "ANTHROPIC_API_KEY", "ANTHROPIC_BASE_URL",
    "ANTHROPIC_MODEL", "WATCHHOUND_LLM_PROVIDER", "WATCHHOUND_DB", "WATCHHOUND_BRIEFINGS_DIR",
    "WATCHHOUND_CONFIG", "WATCHHOUND_OFFLINE", "FEISHU_WEBHOOK_URL", "FEISHU_SECRET",
    "DINGTALK_WEBHOOK_URL", "DINGTALK_SECRET", "TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID",
    "SLACK_WEBHOOK_URL", "DISCORD_WEBHOOK_URL", "WATCHHOUND_WEBHOOK_URL", "GITHUB_TOKEN", "GH_TOKEN",
    # provider presets + local CLI backends
    "DEEPSEEK_API_KEY", "DASHSCOPE_API_KEY", "MOONSHOT_API_KEY", "KIMI_API_KEY", "ZHIPU_API_KEY",
    "ZHIPUAI_API_KEY", "MINIMAX_API_KEY", "ARK_API_KEY", "SILICONFLOW_API_KEY", "WATCHHOUND_LLM_MODEL",
    "WATCHHOUND_LLM_BASE_URL", "WATCHHOUND_CLI_COMMAND", "WATCHHOUND_CLI_TIMEOUT", "WATCHHOUND_CLI_AUTO",
]


def run(coro: Awaitable[T]) -> T:
    """Run a coroutine to completion (keeps the suite free of async-plugin dependencies)."""
    return asyncio.run(coro)  # type: ignore[arg-type]


@pytest.fixture(autouse=True)
def hermetic_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """No real keys, no real config files, no real network."""
    for name in _ENV_VARS:
        monkeypatch.delenv(name, raising=False)
    home = tmp_path / "wh-home"
    monkeypatch.setenv("WATCHHOUND_HOME", str(home))
    monkeypatch.chdir(tmp_path)

    async def _no_async_network(self: Any, request: httpx.Request) -> httpx.Response:
        raise RuntimeError(f"Real network access is disabled in tests: {request.method} {request.url}")

    def _no_sync_network(self: Any, request: httpx.Request) -> httpx.Response:
        raise RuntimeError(f"Real network access is disabled in tests: {request.method} {request.url}")

    # MockTransport / ASGITransport are separate classes and keep working.
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", _no_async_network)
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", _no_sync_network)


@pytest.fixture
def config(tmp_path: Path) -> AppConfig:
    return AppConfig(
        db_path=str(tmp_path / "watchhound.db"),
        llm=LLMConfig(provider="none"),
        channels=ChannelConfig(markdown_dir=str(tmp_path / "briefings")),
        offline=True,
    )


@pytest.fixture
def storage(config: AppConfig) -> Storage:
    store = Storage(config.db_path)
    yield store
    store.close()


@pytest.fixture
def quiet_console() -> Console:
    return Console(file=io.StringIO(), width=120, force_terminal=False, color_system=None)


class FakeWeb:
    """In-memory "internet" for the engine: ``pages[url] = text``; counts fetches."""

    def __init__(self) -> None:
        self.pages: dict[str, str] = {}
        self.fail: dict[str, Exception] = {}
        self.calls: list[str] = []

    async def __call__(self, url: str, source_type: SourceType, headers: dict[str, str]) -> FetchResult:
        self.calls.append(url)
        if url in self.fail:
            raise self.fail[url]
        return FetchResult(url=url, title=f"Page {url}", raw_text=self.pages[url], source_type=source_type)


@pytest.fixture
def fake_web() -> FakeWeb:
    return FakeWeb()


def mock_client(handler: Callable[[httpx.Request], httpx.Response]) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))
