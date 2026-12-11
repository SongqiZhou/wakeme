"""Web Settings Center: settings API, config persistence, CLI auth inspection, login sessions, launchers.

Fully offline. "CLIs" are tiny fake scripts on a private ``PATH``; the real ``claude`` / ``codex``
are never reachable because every test replaces ``PATH`` and ``HOME``.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import stat
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Awaitable, Callable

import httpx
import pytest
import yaml
from rich.console import Console

from conftest import FakeWeb, mock_client, run
from wakeme import cli_auth, providers
from wakeme.cli_auth import (
    CLI_AUTH_SPECS,
    CLIInstallManager,
    CLILoginManager,
    CLINotInstalledError,
    InstallInProgressError,
    InstallNotSupportedError,
    LoginNotSupportedError,
    MissingRuntimeError,
    extract_auth_url,
    extract_device_code,
    inspect_cli_auth,
    redact_tokens,
    strip_ansi,
)
from wakeme.config import (
    SECRET_KEYS,
    SettingsError,
    apply_settings_patch,
    load_config,
    mask_secret,
    save_settings_to_yaml,
)
from wakeme.engine import WatchEngine
from wakeme.models import AppConfig, ChannelConfig, LLMConfig
from wakeme.providers import API_PRESETS, CLI_BACKENDS
from wakeme.storage import Storage
from wakeme.web import create_app
from wakeme.web.app import WakeMeWebApp

ROOT = Path(__file__).resolve().parents[1]
INDEX_HTML = ROOT / "src/wakeme/web/index.html"
LAUNCHERS = ROOT / "launchers"
GUIDED = ("gemini-cli", "qwen-cli", "iflow-cli", "codebuddy-cli", "opencode-cli", "grok-cli")
posix_only = pytest.mark.skipif(os.name != "posix", reason="POSIX modes / shebang scripts")


# ======================================================================= fixtures & helpers
@pytest.fixture(autouse=True)
def sandbox(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """Private HOME and PATH: no real CLI and no real credential file is reachable."""
    home = tmp_path / "home"
    home.mkdir()
    (tmp_path / "bin").mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("PATH", str(tmp_path / "bin"))
    for name in ("GEMINI_API_KEY", "WAKEME_UI_TRUST_REMOTE"):
        monkeypatch.delenv(name, raising=False)
    return home


@pytest.fixture
def fake_cli(tmp_path: Path) -> Callable[[str, str], Path]:
    def make(name: str, body: str = "") -> Path:
        path = tmp_path / "bin" / name
        path.write_text(f"#!{sys.executable}\nimport os, sys, time\n{body}\n", encoding="utf-8")
        path.chmod(0o755)
        return path

    return make


@pytest.fixture
def config_path(tmp_path: Path) -> Path:
    return tmp_path / "wh-home" / "config.yaml"  # $WAKEME_HOME from conftest


@pytest.fixture
def web_app(config: AppConfig, storage: Storage, quiet_console: Console, fake_web: FakeWeb) -> WakeMeWebApp:
    return create_app(config, engine=WatchEngine(config, storage, console=quiet_console, fetch_func=fake_web))


def with_client(app: Any, fn: Callable[[httpx.AsyncClient], Awaitable[Any]], *, base: str = "http://test",
                client: tuple[str, int] = ("127.0.0.1", 5000)) -> Any:
    """Run ``fn`` in one event loop (login subprocesses live and die with their loop)."""
    async def go() -> Any:
        transport = httpx.ASGITransport(app=app, client=client)
        async with httpx.AsyncClient(transport=transport, base_url=base) as http:
            try:
                return await fn(http)
            finally:
                await app.cli_logins.shutdown()
                await app.cli_installs.shutdown()

    return run(go())


def call(app: Any, method: str, path: str, *, base: str = "http://test",
         client: tuple[str, int] = ("127.0.0.1", 5000), **kwargs: Any) -> httpx.Response:
    return with_client(app, lambda http: http.request(method, path, **kwargs), base=base, client=client)


def mode_of(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


async def wait_for(check: Callable[[], Any], timeout: float = 10.0) -> Any:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = check()
        if value:
            return value
        await asyncio.sleep(0.03)
    raise AssertionError("condition not met in time")


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        # A zombie still answers signal 0 (no /proc on macOS: rely on the signal alone).
        return Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0] != "Z"
    except FileNotFoundError:
        return not Path("/proc/self").exists()
    except ProcessLookupError:
        return False


ALL_SECRETS = {
    "llm": {p.config_field: f"sk-{name}-TOPSECRET-value" for name, p in API_PRESETS.items() if p.config_field},
    "channels": {
        "feishu_webhook_url": "https://open.feishu.cn/open-apis/bot/v2/hook/TOPSECRET-1",
        "feishu_secret": "TOPSECRET-2",
        "dingtalk_webhook_url": "https://oapi.dingtalk.com?access_token=TOPSECRET-3",
        "dingtalk_secret": "SECTOPSECRET-4",
        "telegram_bot_token": "123456:TOPSECRET-5",
        "telegram_chat_id": "987654321",
        "slack_webhook_url": "https://hooks.slack.com/services/T/B/TOPSECRET-6",
        "discord_webhook_url": "https://user:TOPSECRET-7@discord.com/api/webhooks/1/TOPSECRET-7",
        "generic_webhook_url": "https://example.com#TOPSECRET-8",
        "ntfy_topic": "wakeme-TOPSECRET-10",
        "ntfy_server": "https://ntfy.example.com",
        "ntfy_token": "tk_TOPSECRET-11",
        "bark_url": "https://api.day.app/TOPSECRET-12",
    },
    "x": {"x_bearer_token": "AAAA-TOPSECRET-14-BBBB", "x_rss_base_url": "https://rsshub.example.com?key=TOPSECRET-15"},
}


# ======================================================================= GET /api/settings
def test_settings_lists_everything_unconfigured(web_app: WakeMeWebApp, config_path: Path) -> None:
    data = call(web_app, "GET", "/api/settings").json()
    assert [p["name"] for p in data["llm_presets"]] == list(API_PRESETS) and len(data["llm_presets"]) == 14
    assert [c["name"] for c in data["cli_backends"]] == list(CLI_AUTH_SPECS) and len(data["cli_backends"]) == 10
    assert list(data["channels"]) == ["desktop", "ntfy", "bark", "feishu", "dingtalk", "telegram", "slack",
                                      "discord", "webhook", "markdown"]  # easiest first
    assert data["sources"] == {"x": {"configured": False, "backend": None, "masked": None, "rss_base_url": None}}
    active = data["active"]
    assert active["mode"] == "heuristic" and active["provider"] == "none"
    assert active["config_path"] == str(config_path) and active["cli_command_configured"] is False
    for preset in data["llm_presets"]:
        assert {"name", "label", "region", "env_vars", "default_model", "configured", "masked_key"} <= set(preset)
        assert preset["masked_key"] is None
        assert preset["configured"] is (preset["name"] == "ollama")
    for cli in data["cli_backends"]:
        assert {"name", "label", "binary", "installed", "auth_status", "login_mode", "install_cmd", "tui_steps_en",
                "tui_steps_zh", "copy_command", "can_install", "installer_available", "missing_runtime"} <= set(cli)
        assert cli["installed"] is False and cli["auth_status"] == "unknown"
    for name, channel in data["channels"].items():
        assert channel["configured"] is (name in ("markdown", "desktop"))  # these two need no credentials
        assert channel["enabled"] is (name == "markdown") and "masked" in channel


def test_settings_never_leak_secrets(tmp_path: Path, quiet_console: Console) -> None:
    config = AppConfig(
        db_path=str(tmp_path / "s.db"), channels=ChannelConfig(**ALL_SECRETS["channels"]),
        x={"bearer_token": ALL_SECRETS["x"]["x_bearer_token"], "rss_base_url": ALL_SECRETS["x"]["x_rss_base_url"]},
        llm=LLMConfig(**ALL_SECRETS["llm"], provider="deepseek", cli_command=["my-cli", "--key=TOPSECRET-9"],
                      provider_base_url="https://me:TOPSECRET@proxy.example:8443/v1?k=TOPSECRET"),
    )
    storage = Storage(config.db_path)
    try:
        resp = call(create_app(config, engine=WatchEngine(config, storage, console=quiet_console)), "GET", "/api/settings")
    finally:
        storage.close()
    assert "TOPSECRET" not in resp.text and "my-cli" not in resp.text and "987654321" not in resp.text
    data = resp.json()
    assert data["active"]["base_url_host"] == "proxy.example:8443"
    assert all(p["configured"] for p in data["llm_presets"]) and all(c["configured"] for c in data["channels"].values())
    assert all("••••••" in p["masked_key"] for p in data["llm_presets"] if p["requires_key"])
    assert data["channels"]["feishu"]["masked"] == "https://open.feishu.cn/••••••"
    assert data["channels"]["discord"]["masked"] == "https://discord.com/••••••"
    assert data["channels"]["bark"]["masked"] == "https://api.day.app/••••••"
    assert data["sources"]["x"] == {"configured": True, "backend": "api", "masked": "AAAA••••••BBB",
                                    "rss_base_url": "https://rsshub.example.com/••••••"}


def test_mask_secret_hides_userinfo_queries_and_short_values() -> None:
    assert mask_secret("https://u:pw@h.example/x") == "https://h.example/••••••"
    assert mask_secret("https://h.example?token=abc") == "https://h.example/••••••"
    assert mask_secret("abcdefghi") == "••••••"  # 4 + 3 of 9 characters would give it away


# ======================================================================= PUT /api/settings
@posix_only
def test_put_saves_0600_hot_reloads_and_backs_up(web_app: WakeMeWebApp, config_path: Path, storage: Storage) -> None:
    old_engine = web_app.engine
    resp = call(web_app, "PUT", "/api/settings", json={"provider": "deepseek", "api_key": "sk-TOPSECRET-one-two"})
    assert resp.status_code == 200, resp.text
    assert "TOPSECRET" not in resp.text
    data = resp.json()
    assert data["saved"] is True
    assert data["active"]["provider"] == "deepseek" and data["active"]["model"] == "deepseek-chat"
    assert mode_of(config_path) == 0o600 and mode_of(config_path.parent) == 0o700
    assert not config_path.with_name("config.yaml.bak").exists()

    # Hot reload: config, engine, judge and dispatcher are all new; storage and plumbing are kept.
    assert web_app.engine is not old_engine and web_app.engine.config is web_app.config
    assert web_app.engine.judge.llm.client.config.deepseek_api_key == "sk-TOPSECRET-one-two"
    assert web_app.engine.storage is storage and web_app.engine._fetch_func is old_engine._fetch_func
    assert call(web_app, "GET", "/api/providers").json()["active"]["provider"] == "deepseek"

    first = config_path.read_text(encoding="utf-8")
    assert call(web_app, "PUT", "/api/settings", json={"slack_webhook_url": "https://hooks.slack.com/x"}).status_code == 200
    backup = config_path.with_name("config.yaml.bak")
    assert backup.read_text(encoding="utf-8") == first and mode_of(backup) == 0o600 and mode_of(config_path) == 0o600
    assert not list(config_path.parent.glob("*.tmp"))

    # A restart sees the same thing.
    reloaded = load_config()
    assert reloaded.config_path == str(config_path) and reloaded.llm.resolved_provider() == "deepseek"
    assert reloaded.channels.slack_webhook_url == "https://hooks.slack.com/x"


def test_blank_secrets_are_kept_and_cleared_only_on_request(web_app: WakeMeWebApp, config_path: Path) -> None:
    def put(**body: Any) -> dict[str, Any]:
        resp = call(web_app, "PUT", "/api/settings", json=body)
        assert resp.status_code == 200, resp.text
        return resp.json()

    put(provider="deepseek", api_key="sk-deepseek-123456", feishu_webhook_url="https://open.feishu.cn/hook/abc",
        feishu_secret="sign-me")
    put(provider="deepseek", api_key="", model="deepseek-reasoner", feishu_webhook_url="", feishu_secret="  ")
    for config in (web_app.config, load_config()):
        assert config.llm.deepseek_api_key == "sk-deepseek-123456" and config.llm.active_model == "deepseek-reasoner"
        assert config.channels.feishu_webhook_url == "https://open.feishu.cn/hook/abc"
        assert config.channels.feishu_secret == "sign-me"

    put(provider="deepseek", model="")  # an explicit blank model means "preset default"
    assert web_app.config.llm.active_model == "deepseek-chat"

    data = put(clear_secrets=["deepseek_api_key", "feishu_secret"])
    assert data["active"]["mode"] == "heuristic" and data["active"]["warning"]
    for config in (web_app.config, load_config()):
        assert config.llm.deepseek_api_key is None and config.channels.feishu_secret is None
        assert config.channels.feishu_webhook_url == "https://open.feishu.cn/hook/abc"
    assert "sk-deepseek-123456" not in config_path.read_text(encoding="utf-8")


def test_switching_presets_does_not_carry_model_or_url_over(web_app: WakeMeWebApp) -> None:
    call(web_app, "PUT", "/api/settings", json={"provider": "deepseek", "api_key": "sk-deepseek-123456",
                                                "model": "deepseek-reasoner", "provider_base_url": "https://proxy.example/v1"})
    assert web_app.config.llm.resolved_base_url() == "https://proxy.example/v1"
    call(web_app, "PUT", "/api/settings", json={"provider": "qwen", "api_key": "sk-qwen-123456"})
    for llm in (web_app.config.llm, load_config().llm):
        assert llm.resolved_provider() == "qwen" and llm.active_model == "qwen-plus"
        assert llm.resolved_base_url() == API_PRESETS["qwen"].base_url
        assert llm.deepseek_api_key == "sk-deepseek-123456"  # other providers' keys stay
    call(web_app, "PUT", "/api/settings", json={"provider": "anthropic", "api_key": "ant-123456789", "model": "claude-x"})
    assert web_app.config.llm.anthropic_model == "claude-x" and web_app.config.llm.model is None


def test_new_channels_become_defaults_for_new_watches(web_app: WakeMeWebApp) -> None:
    call(web_app, "PUT", "/api/settings", json={"telegram_bot_token": "123456:ABCDEF"})
    assert "telegram" not in web_app.config.default_channels  # still needs a chat id
    call(web_app, "PUT", "/api/settings", json={"telegram_chat_id": "42"})
    assert load_config().default_channels == ["console", "markdown", "telegram"]
    watch = call(web_app, "POST", "/api/watches", json={"prompt": "Watch https://acme.example/pricing for price drops"})
    assert watch.json()["watch"]["channels"] == ["console", "markdown", "telegram"]
    call(web_app, "PUT", "/api/settings", json={"clear_secrets": ["telegram_bot_token", "telegram_chat_id"]})
    assert web_app.config.default_channels == load_config().default_channels == ["console", "markdown"]


@pytest.mark.parametrize(("body", "fragment"), [
    ({"provider": "skynet"}, "provider"),
    ({"provider": "deepseek"}, "needs an API key"),
    ({"provider": "custom-cli"}, "cli_command"),
    ({"provider": "claude-cli", "api_key": "sk-TOPSECRET"}, "api_key"),
    ({"provider": "custom-cli", "cli_command": "my-cli 'TOPSECRET"}, "unbalanced"),
    ({"provider": "custom-cli", "cli_command": "{prompt}"}, "cli_command"),
    ({"provider": "custom-cli", "cli_command": {"TOPSECRET": 1}}, "cli_command"),
    ({"feishu_webhook_url": "javascript:TOPSECRET"}, "feishu_webhook_url"),
    ({"slack_webhook_url": "https://"}, "slack_webhook_url"),
    ({"generic_webhook_url": "https://h:TOPSECRET/"}, "generic_webhook_url"),
    ({"provider": "ollama", "provider_base_url": "file:///etc/passwd"}, "provider_base_url"),
    ({"provider": "openai", "api_key": "sk-TOPSECRET\nX-Evil: 1"}, "api_key"),
    ({"provider": "openai", "api_key": ["sk-TOPSECRET"]}, "api_key"),
    ({"allow_cli_auto": "TOPSECRET"}, "allow_cli_auto"),
    ({"clear_secrets": ["db_path"]}, "clear_secrets"),
    ({"db_path": "/tmp/TOPSECRET.db"}, "db_path"),
    ({}, "Nothing to save"),
])
def test_put_rejects_bad_input_without_writing_or_echoing(web_app: WakeMeWebApp, config_path: Path,
                                                         body: dict[str, Any], fragment: str) -> None:
    before = web_app.config
    resp = call(web_app, "PUT", "/api/settings", json=body)
    assert resp.status_code == 400, resp.text
    assert fragment in resp.json()["error"] and "TOPSECRET" not in resp.text
    assert web_app.config is before and not config_path.exists()


def test_every_secret_field_is_editable_and_clearable() -> None:
    everything = {**ALL_SECRETS["llm"], **ALL_SECRETS["channels"], **ALL_SECRETS["x"]}
    assert SECRET_KEYS <= {name.removeprefix("x_") for name in everything} | set(everything)
    config = apply_settings_patch(AppConfig(), {"provider": "openai", **everything})
    assert config.llm.model_dump(include=set(ALL_SECRETS["llm"])) == ALL_SECRETS["llm"]
    assert config.channels.model_dump(include=set(ALL_SECRETS["channels"])) == ALL_SECRETS["channels"]
    assert config.x.bearer_token == ALL_SECRETS["x"]["x_bearer_token"]
    assert config.x.rss_base_url == ALL_SECRETS["x"]["x_rss_base_url"]
    cleared = apply_settings_patch(config, {"clear_secrets": sorted(everything)})
    assert not any(getattr(cleared.llm, k) for k in ALL_SECRETS["llm"])
    assert cleared.channels.ntfy_server == "https://ntfy.sh"  # has a default rather than "nothing"
    assert not any(getattr(cleared.channels, k) for k in ALL_SECRETS["channels"] if k != "ntfy_server")
    assert cleared.x.backend() is None


def test_env_secrets_are_never_copied_to_disk(config_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    config_path.parent.mkdir()
    config_path.write_text("# mine\ndatabase: /tmp/x.db\nnotify:\n  telegram_chat_id: '7'\nllm:\n  temperature: 0.5\n")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-ENVSECRET-123456")
    monkeypatch.setenv("SLACK_WEBHOOK_URL", "https://hooks.slack.com/ENVSECRET")
    saved = save_settings_to_yaml(config_path, {"discord_webhook_url": "https://discord.com/x"}, load_config())
    text = config_path.read_text(encoding="utf-8")
    assert "ENVSECRET" not in text
    assert saved.config.llm.api_key == "sk-ENVSECRET-123456"  # ...but the running app keeps using them
    data = yaml.safe_load(text)
    assert data["db_path"] == "/tmp/x.db" and data["llm"] == {"temperature": 0.5}  # unrelated settings survive
    assert data["channels"] == {"telegram_chat_id": "7", "discord_webhook_url": "https://discord.com/x"}
    assert saved.backup is not None and saved.backup.read_text().startswith("# mine")


def test_env_overrides_are_reported_by_name(web_app: WakeMeWebApp, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-ENVSECRET")
    monkeypatch.setenv("WAKEME_DB", "/tmp/irrelevant.db")
    resp = call(web_app, "GET", "/api/settings")
    assert resp.json()["env_overrides"] == ["DEEPSEEK_API_KEY"] and "ENVSECRET" not in resp.text


def test_broken_yaml_is_left_alone(config_path: Path) -> None:
    config_path.parent.mkdir()
    config_path.write_text("llm: {api_key: TOPSECRET\n")
    with pytest.raises(SettingsError) as err:
        save_settings_to_yaml(config_path, {"provider": "none"}, AppConfig())
    assert "TOPSECRET" not in str(err.value) and config_path.read_text() == "llm: {api_key: TOPSECRET\n"


@posix_only
def test_symlinked_config_stays_a_symlink(tmp_path: Path) -> None:
    real = tmp_path / "dotfiles.yaml"
    real.write_text("llm:\n  provider: none\n")
    real.chmod(0o644)
    link = tmp_path / "link.yaml"
    link.symlink_to(real)
    save_settings_to_yaml(link, {"provider": "ollama"}, AppConfig())
    assert link.is_symlink() and yaml.safe_load(real.read_text())["llm"]["provider"] == "ollama"
    assert mode_of(real) == 0o600


# ======================================================================= who may use these routes
SENSITIVE = [
    ("PUT", "/api/settings", {"provider": "none"}),
    ("POST", "/api/settings/test-brain", {"provider": "heuristic"}),
    ("POST", "/api/settings/test-channel", {"channel": "markdown"}),
    ("POST", "/api/cli/qwen-cli/login", {}),
    ("POST", "/api/cli/login/nope/cancel", {}),
    ("POST", "/api/cli/login/nope/code", {"code": "x"}),
    ("POST", "/api/cli/claude-cli/install", {}),
    ("POST", "/api/cli/install/nope/cancel", {}),
]


@pytest.mark.parametrize(("method", "path", "body"), SENSITIVE)
def test_write_routes_reject_foreign_callers(web_app: WakeMeWebApp, config_path: Path, method: str, path: str,
                                             body: dict[str, Any]) -> None:
    for origin in ("https://evil.example", "null"):
        assert call(web_app, method, path, json=body, headers={"origin": origin}).status_code == 403
    form = call(web_app, method, path, content=json.dumps(body | {"x": 1}).encode(), headers={"content-type": "text/plain"})
    assert form.status_code == 415
    # DNS rebinding: the attacker's name resolves to 127.0.0.1, so Origin *does* match Host.
    assert call(web_app, method, path, json=body, base="http://evil.example:8765",
                headers={"origin": "http://evil.example:8765"}).status_code == 403
    # Another machine (`wakeme ui --host 0.0.0.0`).
    assert call(web_app, method, path, json=body, client=("192.168.1.50", 4242)).status_code == 403
    assert not config_path.exists()


def test_read_route_is_local_only_unless_opted_in(web_app: WakeMeWebApp, monkeypatch: pytest.MonkeyPatch) -> None:
    for base in ("http://127.0.0.1:8765", "http://localhost:8765", "http://[::1]:8765", "http://mybox:8765"):
        assert call(web_app, "GET", "/api/settings", base=base).status_code == 200, base
    assert call(web_app, "GET", "/api/settings", client=("::ffff:127.0.0.1", 1)).status_code == 200
    assert call(web_app, "GET", "/api/settings", base="http://evil.example").status_code == 403
    assert call(web_app, "GET", "/api/settings", client=("10.0.0.9", 1)).status_code == 403
    assert call(web_app, "GET", "/api/stats", client=("10.0.0.9", 1)).status_code == 200  # dashboard unaffected
    monkeypatch.setenv("WAKEME_UI_TRUST_REMOTE", "1")
    assert call(web_app, "GET", "/api/settings", base="https://wakeme.example", client=("10.0.0.9", 1)).status_code == 200


# ======================================================================= auth registry & inspection
def test_auth_registry_matches_the_provider_registry() -> None:
    assert set(CLI_AUTH_SPECS) == set(CLI_BACKENDS)
    for name, spec in CLI_AUTH_SPECS.items():
        assert spec.binary == CLI_BACKENDS[name].binary
        assert set(spec.ambiguous_paths) <= set(spec.cred_paths)
        for cmd in filter(None, (spec.status_cmd, spec.login_cmd)):
            assert isinstance(cmd, tuple) and cmd[0] == spec.binary
        assert bool(spec.login_cmd) is (spec.login_mode == "web_oauth")
        assert bool(spec.tui_steps_en) is bool(spec.tui_steps_zh) is (spec.login_mode == "tui_guided")
    assert {n for n, s in CLI_AUTH_SPECS.items() if s.login_mode == "tui_guided"} == set(GUIDED)


@posix_only
def test_inspect_uses_files_and_env_without_reading_contents(sandbox: Path, fake_cli: Any,
                                                             monkeypatch: pytest.MonkeyPatch) -> None:
    def status(name: str) -> tuple[bool, str]:
        state = run(inspect_cli_auth(name))
        return state.installed, state.auth_status

    monkeypatch.setattr(sys, "platform", "linux")
    assert status("gemini-cli") == (False, "unknown")
    for binary in ("gemini", "claude", "codex"):
        fake_cli(binary)
    assert status("gemini-cli") == (True, "logged_out")
    (sandbox / ".gemini").mkdir()
    (sandbox / ".gemini/settings.json").write_text("{}")
    assert status("gemini-cli") == (True, "unknown")  # a settings file alone proves nothing
    creds = sandbox / ".gemini/oauth_creds.json"
    creds.write_text("")
    assert status("gemini-cli") == (True, "unknown")  # empty file
    creds.write_text("TOPSECRET")
    creds.chmod(0)  # unreadable on purpose: only existence and size may matter
    assert status("gemini-cli") == (True, "logged_in")
    creds.unlink()
    monkeypatch.setenv("GEMINI_API_KEY", "x")
    assert status("gemini-cli") == (True, "logged_in")
    assert status("claude-cli") == (True, "logged_out")
    monkeypatch.setattr(sys, "platform", "darwin")
    assert status("claude-cli") == (True, "unknown")  # macOS: Keychain
    with pytest.raises(LoginNotSupportedError):
        run(inspect_cli_auth("bash"))


@posix_only
def test_inspect_live_status(fake_cli: Any, sandbox: Path) -> None:
    def live(name: str, **kw: Any) -> str:
        return run(inspect_cli_auth(name, check_live=True, **kw)).auth_status

    fake_cli("claude", 'assert sys.argv[1:] == ["auth", "status"]\nprint(\'{"loggedIn": true, "email": "a@b.c"}\')')
    assert live("claude-cli") == "logged_in"
    fake_cli("claude", 'print(\'{"loggedIn": false}\')')  # the verdict beats exit code 0
    assert live("claude-cli") == "logged_out"
    fake_cli("codex", 'print("Not logged in", file=sys.stderr); sys.exit(1)')
    assert live("codex-cli") == "logged_out"
    # Hangs or crashes: fall back to the credential file.
    (sandbox / ".codex").mkdir()
    (sandbox / ".codex/auth.json").write_text("{}")
    fake_cli("codex", "time.sleep(30)")
    started = time.monotonic()
    assert live("codex-cli", timeout=0.3) == "logged_in" and time.monotonic() - started < 5
    fake_cli("codex", "sys.exit(3)")
    assert live("codex-cli") == "logged_in"


@posix_only
def test_settings_live_flag_asks_the_cli_and_is_remembered(web_app: WakeMeWebApp, fake_cli: Any) -> None:
    fake_cli("claude", 'print(\'{"loggedIn": true, "email": "person@example.com"}\')')

    def claude(path: str) -> str:
        resp = call(web_app, "GET", path)
        assert "person@example.com" not in resp.text
        return next(c for c in resp.json()["cli_backends"] if c["name"] == "claude-cli")["auth_status"]

    assert claude("/api/settings") != "logged_in"  # default load never spawns anything
    assert claude("/api/settings?live=1") == "logged_in"
    assert claude("/api/settings") == "logged_in"


# ======================================================================= output parsing
def test_output_parsing() -> None:
    assert strip_ansi("\x1b[94mWC5A-C88IG\x1b[0m\x1b]0;title\x07!\x08") == "WC5A-C88IG!"
    assert extract_auth_url("Visit (https://a.example/x?y=1&z=2).") == "https://a.example/x?y=1&z=2"
    assert extract_auth_url("http://insecure.example") is None
    for text, code in {
        "   WC5A-C88IG": "WC5A-C88IG",
        "Your code is: ABCD-1234": "ABCD-1234",
        "code: 493817": "493817",
        "验证码：AB12CD": "AB12CD",
        "https://kimi.example/device?user_code=QWER-7788": "QWER-7788",
        "Enter one-time code 1234-5678": "1234-5678",
        "years 2024-2026": None,
        "id 3f2a1b4c-1A2B-4C3D-9E8F-001122334455": None,
        "error code: ECONNREFUSED": None,
        "https://a.example/ABCD-1234": None,
        "Paste code here if prompted >": None,
    }.items():
        assert extract_device_code(text) == code, text


def test_redaction() -> None:
    for secret in ("xai-" + "a1B2" * 8, "gsk_" + "a1B2" * 8, "npm_" + "a1B2" * 9, "sk-or-v1-abcdef123456", "sk-ant-abc123DEF456", "gho_abcdef123456", "github_pat_abcdef123", "ya29.abcdef123",
                   "eyJhbGciOi.eyJzdWIiOi.c2lnbmF0"):
        assert secret not in redact_tokens(f"saved {secret} ok") and "[redacted]" in redact_tokens(secret)
    assert redact_tokens("Authorization: Bearer abc.def-ghi123") == "Authorization: Bearer [redacted]"
    assert "hunter22" not in redact_tokens('{"refresh_token": "hunter22"}')
    assert "hunter22" not in redact_tokens("//registry.example/:_authToken=hunter22")
    assert redact_tokens("GET https://me:hunter22@npm.example/x") == "GET https://[redacted]@npm.example/x"
    assert redact_tokens("npm install -g @xai-official/grok") == "npm install -g @xai-official/grok"
    assert redact_tokens("Enter WC5A-C88IG at https://a.example/device") == "Enter WC5A-C88IG at https://a.example/device"


# ======================================================================= login sessions
DEVICE_LOGIN = r'''
assert sys.argv[1:] == ["login", "--device-auth"] and os.environ["NO_BROWSER"] == "true"
print("docs: https://docs.example/codex")
print("\x1b[90mopen\x1b[0m \x1b[94mhttps://auth.openai.com/codex/device\x1b[0m")
print("   \x1b[94mWC5A-C88IG\x1b[0m")
print("debug token gho_LEAKLEAKLEAK and Bearer LEAKLEAKLEAK", file=sys.stderr, flush=True)
while not os.path.exists(os.path.expanduser("~/approved")): time.sleep(0.02)
print("Successfully logged in")
'''


@posix_only
def test_device_login_over_http(web_app: WakeMeWebApp, fake_cli: Any, sandbox: Path) -> None:
    fake_cli("codex", DEVICE_LOGIN)

    async def flow(http: httpx.AsyncClient) -> None:
        started = (await http.post("/api/cli/codex-cli/login", json={})).json()
        assert started["status"] == "running" and started["session_id"] and started["guided_steps"] is None
        path = f"/api/cli/login/{started['session_id']}"
        # One login per provider: a second click re-attaches.
        again = (await http.post("/api/cli/codex-cli/login", json={})).json()
        assert again["session_id"] == started["session_id"]

        async def until(done: Callable[[dict], bool]) -> dict[str, Any]:
            for _ in range(300):
                data = (await http.get(path)).json()
                if done(data):
                    return data
                await asyncio.sleep(0.03)
            raise AssertionError(data)

        data = await until(lambda d: len(d["output_lines"]) == 4)
        assert data["auth_url"] == "https://auth.openai.com/codex/device"  # not the docs link before it
        assert data["device_code"] == "WC5A-C88IG" and data["needs_code"] is False
        assert "LEAK" not in json.dumps(data) and "\\u001b" not in json.dumps(data)
        assert 0 < data["expires_in"] <= 180
        (sandbox / "approved").touch()
        data = await until(lambda d: d["status"] != "running")
        assert data["status"] == "succeeded" and data["output_lines"][-1] == "Successfully logged in"
        # The card flips to "Logged in" without another probe.
        rows = (await http.get("/api/settings")).json()["cli_backends"]
        assert next(r for r in rows if r["name"] == "codex-cli")["auth_status"] == "logged_in"

    with_client(web_app, flow)


@posix_only
def test_paste_code_login(web_app: WakeMeWebApp, fake_cli: Any) -> None:
    """`claude auth login` prints a URL, then waits on stdin at a prompt without a newline."""
    fake_cli("claude", r'''
assert sys.argv[1:] == ["auth", "login"]
sys.stdout.write("If the browser didn't open, visit:\nhttps://claude.ai/oauth/authorize?state=1\nPaste code here if prompted > ")
sys.stdout.flush()
sys.exit(0 if sys.stdin.readline() == "abc#def\n" else 1)
''')

    async def flow(http: httpx.AsyncClient) -> None:
        sid = (await http.post("/api/cli/claude-cli/login")).json()["session_id"]
        get = web_app.cli_logins.get_session
        await wait_for(lambda: get(sid)["needs_code"])
        assert get(sid)["auth_url"] == "https://claude.ai/oauth/authorize?state=1" and get(sid)["device_code"] is None
        for bad in ("", "two\nlines", "a b", "x" * 5000, None):
            assert (await http.post(f"/api/cli/login/{sid}/code", json={"code": bad})).status_code == 400
        assert (await http.post(f"/api/cli/login/{sid}/code", json={"code": " abc#def "})).status_code == 200
        await wait_for(lambda: get(sid)["status"] == "succeeded")
        assert (await http.post(f"/api/cli/login/{sid}/code", json={"code": "late"})).status_code == 400

    with_client(web_app, flow)


@pytest.mark.parametrize("provider", GUIDED)
def test_guided_clis_never_spawn(web_app: WakeMeWebApp, provider: str, monkeypatch: pytest.MonkeyPatch) -> None:
    async def no_spawn(*args: Any, **kwargs: Any) -> None:
        raise AssertionError(f"spawned {args}")

    monkeypatch.setattr(asyncio, "create_subprocess_exec", no_spawn)
    data = call(web_app, "POST", f"/api/cli/{provider}/login", json={}).json()
    assert data["status"] == "guided" and data["session_id"] is None
    assert data["copy_command"] == CLI_AUTH_SPECS[provider].binary
    assert len(data["guided_steps"]["en"]) == len(data["guided_steps"]["zh"]) >= 3
    assert all(re.search(r"[一-鿿]", step) for step in data["guided_steps"]["zh"])


def test_only_whitelisted_providers_can_log_in(web_app: WakeMeWebApp, monkeypatch: pytest.MonkeyPatch) -> None:
    async def no_spawn(*args: Any, **kwargs: Any) -> None:
        raise AssertionError(f"spawned {args}")

    monkeypatch.setattr(asyncio, "create_subprocess_exec", no_spawn)
    for name in ("bash", "claude", "custom-cli", "deepseek", "..", "claude-cli;id", "%2Fbin%2Fsh"):
        resp = call(web_app, "POST", f"/api/cli/{name}/login", json={"command": ["id"], "login_cmd": ["id"]})
        assert resp.status_code in (400, 404), (name, resp.text)
    assert call(web_app, "POST", "/api/cli/bash/login").status_code == 400
    missing = call(web_app, "POST", "/api/cli/claude-cli/login")
    assert missing.status_code == 409 and "npm i -g @anthropic-ai/claude-code" in missing.json()["error"]
    assert call(web_app, "GET", "/api/cli/login/nope").status_code == 404
    assert call(web_app, "POST", "/api/cli/login/nope/cancel").status_code == 404
    with pytest.raises(CLINotInstalledError):
        run(CLILoginManager().start_login("kimi-cli"))


#: Like an npm shim: the real work happens in a grandchild that ignores SIGTERM.
STUBBORN = r'''
import signal, subprocess
child = subprocess.Popen([sys.executable, "-c",
    "import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); print('ready', flush=True); time.sleep(60)"],
    stdout=subprocess.PIPE)
child.stdout.readline()
print("pids", os.getpid(), child.pid, flush=True)
time.sleep(60)
'''


@posix_only
@pytest.mark.parametrize("how", ["cancel", "timeout", "shutdown"])
def test_cancel_timeout_and_shutdown_kill_the_whole_tree(fake_cli: Any, how: str) -> None:
    fake_cli("kimi", STUBBORN)

    async def flow() -> None:
        manager = CLILoginManager(timeout=1.5 if how == "timeout" else 60)
        sid = (await manager.start_login("kimi-cli"))["session_id"]
        line = await wait_for(lambda: next((x for x in manager.get_session(sid)["output_lines"] if "pids" in x), None))
        pids = [int(p) for p in line.split()[1:]]
        assert all(alive(p) for p in pids)
        if how == "cancel":
            assert (await manager.cancel_session(sid))["status"] == "cancelled"
            assert (await manager.cancel_session(sid))["status"] == "cancelled"  # idempotent
        elif how == "shutdown":
            await manager.shutdown()
        await wait_for(lambda: manager.get_session(sid)["status"] != "running")
        assert manager.get_session(sid)["status"] == ("timeout" if how == "timeout" else "cancelled")
        await wait_for(lambda: not any(alive(p) for p in pids))
        # A finished session does not block a new attempt.
        second = await manager.start_login("kimi-cli")
        assert second["session_id"] != sid
        await manager.shutdown()

    run(flow())


@posix_only
def test_failed_login_and_bounded_output(fake_cli: Any) -> None:
    fake_cli("kimi", 'print("\\n".join(f"line {i}" for i in range(500))); print("x" * 9000); sys.exit(2)')

    async def flow() -> dict[str, Any]:
        manager = CLILoginManager()
        sid = (await manager.start_login("kimi-cli"))["session_id"]
        await wait_for(lambda: manager.get_session(sid)["status"] != "running")
        return manager.get_session(sid)

    data = run(flow())
    assert data["status"] == "failed" and data["expires_in"] is None
    assert len(data["output_lines"]) == 60 and max(map(len, data["output_lines"])) == 1000


@posix_only
def test_lifespan_shutdown_stops_logins(web_app: WakeMeWebApp, fake_cli: Any) -> None:
    fake_cli("kimi", 'print("up", flush=True); time.sleep(60)')

    async def flow() -> None:
        sid = (await web_app.cli_logins.start_login("kimi-cli"))["session_id"]
        messages = [{"type": "lifespan.startup"}, {"type": "lifespan.shutdown"}]

        async def receive() -> dict:
            return messages.pop(0)

        async def send(message: dict) -> None:
            pass

        await web_app({"type": "lifespan"}, receive, send)
        assert web_app.cli_logins.get_session(sid)["status"] == "cancelled"

    run(flow())


# ======================================================================= one-click installs
INSTALLABLE = [name for name, spec in CLI_AUTH_SPECS.items() if spec.install_methods]
NPM_PACKAGES = {
    "claude-cli": "@anthropic-ai/claude-code", "codex-cli": "@openai/codex", "gemini-cli": "@google/gemini-cli",
    "qwen-cli": "@qwen-code/qwen-code", "iflow-cli": "@iflow-ai/iflow-cli",
    "codebuddy-cli": "@tencent-ai/codebuddy-code", "opencode-cli": "@opencode/cli", "grok-cli": "@xai-official/grok",
}

#: ``npm install -g <package>`` that drops an executable into the per-user folder npm is told to use.
FAKE_NPM = r'''
assert sys.argv[1:3] == ["install", "-g"] and len(sys.argv) == 4, sys.argv
print("\x1b[32mnpm http fetch\x1b[0m GET 200 https://registry.npmjs.org/" + sys.argv[3], flush=True)
print("token npm_" + "LEAK" * 9, "secrets in env:", sorted(k for k in os.environ if "API_KEY" in k or "WEBHOOK" in k), flush=True)
while not os.path.exists(os.path.expanduser("~/go")): time.sleep(0.02)
target = os.path.expanduser("~/.npm-global/bin/grok")
os.makedirs(os.path.dirname(target), exist_ok=True)
open(target, "w").write("#!/bin/sh\n")
os.chmod(target, 0o755)
print("added 3 packages in 2s")
'''


@pytest.fixture
def user_bins(monkeypatch: pytest.MonkeyPatch) -> None:
    """The real per-user folders, minus machine-wide ones (conftest disables all of them)."""
    monkeypatch.setattr(providers, "USER_BIN_DIRS", ("~/.local/bin", "~/.npm-global/bin", "~/.opencode/bin"))


@pytest.fixture
def no_spawn(monkeypatch: pytest.MonkeyPatch) -> None:
    async def boom(*args: Any, **kwargs: Any) -> None:
        raise AssertionError(f"spawned {args}")

    monkeypatch.setattr(asyncio, "create_subprocess_exec", boom)


def test_install_whitelist_is_exact() -> None:
    npm = {name: (("npm", ("npm", "install", "-g", package)),) for name, package in NPM_PACKAGES.items()}
    kimi = (("uv", ("uv", "tool", "install", "kimi-cli")),
            ("pip", (sys.executable, "-m", "pip", "install", "--user", "kimi-cli")))
    assert {n: s.install_methods for n, s in CLI_AUTH_SPECS.items()} == {**npm, "kimi-cli": kimi, "custom-cli": ()}
    # The command people copy installs the same package as the button.
    for name in INSTALLABLE:
        package = CLI_AUTH_SPECS[name].install_methods[0][1][-1]
        assert CLI_AUTH_SPECS[name].install_cmd.split()[-1] == package and package in CLI_BACKENDS[name].install_hint


@posix_only
def test_install_over_http(web_app: WakeMeWebApp, fake_cli: Any, sandbox: Path, user_bins: None,
                           monkeypatch: pytest.MonkeyPatch) -> None:
    fake_cli("npm", FAKE_NPM)
    monkeypatch.setenv("OPENAI_API_KEY", "sk-ENVSECRET")
    monkeypatch.setenv("FEISHU_WEBHOOK_URL", "https://open.feishu.cn/ENVSECRET")

    async def flow(http: httpx.AsyncClient) -> None:
        async def card() -> dict[str, Any]:
            rows = (await http.get("/api/settings")).json()["cli_backends"]
            return next(r for r in rows if r["name"] == "grok-cli")

        before = await card()
        assert before["installed"] is False and before["can_install"] is True
        assert before["installer_available"] is True and before["missing_runtime"] is None

        resp = await http.post("/api/cli/grok-cli/install", json={})
        assert resp.status_code == 200, resp.text
        started = resp.json()
        assert started["status"] == "running" and started["provider"] == "grok-cli" and started["method"] == "npm"
        assert started["installed_now"] is False and started["error"] is None and 0 < started["expires_in"] <= 300
        path = f"/api/cli/install/{started['session_id']}"

        # One install per provider; the conflict names the running session so the page can follow it.
        again = await http.post("/api/cli/grok-cli/install", json={})
        assert again.status_code == 409 and again.json()["session_id"] == started["session_id"]

        get = web_app.cli_installs.get_session
        await wait_for(lambda: len(get(started["session_id"])["output_lines"]) == 2)
        live = await http.get(path)
        assert live.json()["status"] == "running"
        assert live.json()["output_lines"][0] == "npm http fetch GET 200 https://registry.npmjs.org/@xai-official/grok"
        assert "LEAK" not in live.text and "\\u001b" not in live.text
        assert live.json()["output_lines"][1].endswith("secrets in env: []")  # packages may run install scripts

        (sandbox / "go").touch()
        await wait_for(lambda: get(started["session_id"])["status"] != "running")
        done = (await http.get(path)).json()
        assert done["status"] == "succeeded" and done["installed_now"] is True and done["error"] is None
        assert done["expires_in"] is None
        # ~/.npm-global/bin is not on PATH, yet the card flips at once and can be logged in to.
        assert (await card())["installed"] is True
        guided = (await http.post("/api/cli/grok-cli/login", json={})).json()
        assert guided["copy_command"] == str(sandbox / ".npm-global/bin/grok")

    with_client(web_app, flow)


def test_install_rejects_everything_that_is_not_whitelisted(web_app: WakeMeWebApp, no_spawn: None, fake_cli: Any) -> None:
    fake_cli("npm")
    for name in ("bash", "npm", "custom-cli", "deepseek", "claude", "claude-cli;id", "claude-cli%20%26%26%20id", "$(id)",
                 "@evil%2Fpackage", "..%2Fclaude-cli"):
        resp = call(web_app, "POST", f"/api/cli/{name}/install", json={"package": "evil", "command": ["id"]})
        assert resp.status_code in (400, 404), (name, resp.text)
    for name in ("bash", "custom-cli", "claude-cli;id"):
        assert call(web_app, "POST", f"/api/cli/{name}/install").status_code == 400
        with pytest.raises(InstallNotSupportedError):
            run(CLIInstallManager().start_install(name))
    assert call(web_app, "GET", "/api/cli/install/nope").status_code == 404
    assert call(web_app, "POST", "/api/cli/install/nope/cancel").status_code == 404
    assert call(web_app, "GET", "/api/cli/claude-cli/install").status_code == 405


@pytest.mark.parametrize("provider", INSTALLABLE)
def test_request_body_never_reaches_the_command(web_app: WakeMeWebApp, fake_cli: Any, provider: str,
                                                monkeypatch: pytest.MonkeyPatch) -> None:
    for installer in ("npm", "uv"):
        fake_cli(installer)
    calls: list[tuple[tuple[str, ...], dict[str, Any]]] = []
    real_exec = asyncio.create_subprocess_exec

    async def spy(*argv: str, **kwargs: Any) -> Any:
        calls.append((argv, kwargs))
        return await real_exec(*argv, **kwargs)

    async def no_shell(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("a shell was used")

    monkeypatch.setattr(asyncio, "create_subprocess_exec", spy)
    monkeypatch.setattr(asyncio, "create_subprocess_shell", no_shell)
    hostile = {"package": "evil; rm -rf ~", "install_methods": [["sh", ["sh", "-c", "id"]]], "args": ["--prefix", "/"]}
    assert call(web_app, "POST", f"/api/cli/{provider}/install?package=evil", json=hostile).status_code == 200
    [(argv, kwargs)] = calls
    assert argv[1:] == CLI_AUTH_SPECS[provider].install_methods[0][1][1:]
    assert Path(argv[0]).is_absolute() and "shell" not in kwargs and kwargs["stdin"] == asyncio.subprocess.DEVNULL


def test_missing_runtime_is_a_clean_400(web_app: WakeMeWebApp, no_spawn: None, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cli_auth, "find_spec", lambda name: None)  # no pip either
    rows = {c["name"]: c for c in call(web_app, "GET", "/api/settings").json()["cli_backends"]}
    for provider in INSTALLABLE:
        runtime, url = ("uv", "https://docs.astral.sh/uv/") if provider == "kimi-cli" else ("npm", "https://nodejs.org/")
        assert (rows[provider]["can_install"], rows[provider]["installer_available"], rows[provider]["missing_runtime"]) \
            == (True, False, runtime)
        resp = call(web_app, "POST", f"/api/cli/{provider}/install", json={})
        assert resp.status_code == 400 and resp.json()["missing_runtime"] == runtime
        assert url in resp.json()["error"] and resp.json()["hint_url"].startswith(url)
        with pytest.raises(MissingRuntimeError) as err:
            run(CLIInstallManager().start_install(provider))
        assert err.value.missing_runtime == runtime
    custom = rows["custom-cli"]
    assert custom["can_install"] is custom["installer_available"] is False and custom["missing_runtime"] is None


def test_kimi_prefers_uv_then_pip_but_not_in_a_private_venv(fake_cli: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    spec = CLI_AUTH_SPECS["kimi-cli"]

    def pick() -> Any:
        return cli_auth._pick_install_method(spec, os.environ)

    monkeypatch.setattr(sys, "prefix", sys.base_prefix)
    assert pick() == ("pip", list(spec.install_methods[1][1]))
    monkeypatch.setattr(sys, "prefix", "/some/.venv")  # what the launchers create: pip refuses --user there
    monkeypatch.setattr(cli_auth.site, "ENABLE_USER_SITE", False)
    assert pick() is None
    uv = fake_cli("uv")
    assert pick() == ("uv", [str(uv), "tool", "install", "kimi-cli"])


@posix_only
@pytest.mark.parametrize(("body", "code", "fix"), [
    ('print("npm error code E404"); sys.exit(1)', "failed", None),
    ('print("npm error code EACCES\\nnpm error path /usr/lib/node_modules"); sys.exit(243)', "permission",
     "npm config set prefix ~/.npm-global"),
])
def test_failed_install_explains_itself(fake_cli: Any, body: str, code: str, fix: str | None) -> None:
    fake_cli("npm", body)

    async def flow() -> dict[str, Any]:
        manager = CLIInstallManager()
        sid = (await manager.start_install("codex-cli"))["session_id"]
        await wait_for(lambda: manager.get_session(sid)["status"] != "running")
        return manager.get_session(sid)

    data = run(flow())
    assert data["status"] == "failed" and data["installed_now"] is False
    assert data["error_code"] == code and data["error"] and data["fix_command"] == fix
    assert data["output_lines"][0].startswith("npm error code")


@posix_only
def test_installer_success_without_the_binary_is_not_reported_as_installed(fake_cli: Any) -> None:
    fake_cli("npm", 'print("added 1 package")')

    async def flow() -> dict[str, Any]:
        manager = CLIInstallManager()
        sid = (await manager.start_install("codex-cli"))["session_id"]
        await wait_for(lambda: manager.get_session(sid)["status"] != "running")
        return manager.get_session(sid)

    data = run(flow())
    assert data["status"] == "succeeded" and data["installed_now"] is False and data["error_code"] == "not_on_path"


@posix_only
@pytest.mark.parametrize("how", ["cancel", "timeout", "shutdown"])
def test_stopping_an_install_kills_the_whole_tree(web_app: WakeMeWebApp, fake_cli: Any, how: str) -> None:
    fake_cli("npm", STUBBORN)
    manager = web_app.cli_installs
    assert manager.timeout == 300
    if how == "timeout":
        manager.timeout = 1.5

    async def flow(http: httpx.AsyncClient) -> None:
        sid = (await http.post("/api/cli/qwen-cli/install")).json()["session_id"]
        line = await wait_for(lambda: next((x for x in manager.get_session(sid)["output_lines"] if "pids" in x), None))
        pids = [int(p) for p in line.split()[1:]]
        assert all(alive(p) for p in pids)
        if how == "cancel":
            for _ in range(2):  # idempotent
                resp = await http.post(f"/api/cli/install/{sid}/cancel", json={})
                assert resp.status_code == 200 and resp.json()["status"] == "cancelled"
        elif how == "shutdown":
            messages = [{"type": "lifespan.shutdown"}]

            async def receive() -> dict:
                return messages.pop(0)

            async def send(message: dict) -> None:
                pass

            await web_app({"type": "lifespan"}, receive, send)
        await wait_for(lambda: manager.get_session(sid)["status"] != "running")
        assert manager.get_session(sid)["status"] == ("timeout" if how == "timeout" else "cancelled")
        await wait_for(lambda: not any(alive(p) for p in pids))
        # A stopped install does not block a new attempt.
        assert (await http.post("/api/cli/qwen-cli/install")).status_code == 200

    with_client(web_app, flow)


@posix_only
def test_simultaneous_installs(fake_cli: Any) -> None:
    fake_cli("npm", "time.sleep(60)")

    async def flow() -> None:
        manager = CLIInstallManager()
        results = await asyncio.gather(*(manager.start_install("claude-cli") for _ in range(5)), return_exceptions=True)
        assert sum(isinstance(r, dict) for r in results) == 1
        assert sum(isinstance(r, InstallInProgressError) for r in results) == 4
        assert (await manager.start_install("codex-cli"))["status"] == "running"  # other providers are independent
        await manager.shutdown()

    run(flow())


def test_install_status_is_local_only(web_app: WakeMeWebApp) -> None:
    assert call(web_app, "GET", "/api/cli/install/nope", client=("10.0.0.9", 1)).status_code == 403
    assert call(web_app, "GET", "/api/cli/install/nope", base="http://evil.example").status_code == 403


@posix_only
def test_new_cli_auth_inspection(sandbox: Path, fake_cli: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    def status(name: str) -> str:
        return run(inspect_cli_auth(name)).auth_status

    fake_cli("opencode")
    fake_cli("grok")
    for name, settings, creds in (
        ("opencode-cli", ".config/opencode/opencode.json", ".local/share/opencode/auth.json"),
        ("grok-cli", ".config/grok/config.json", ".grok/auth.json"),
    ):
        assert status(name) == "logged_out"
        for path, expected in ((settings, "unknown"), (creds, "logged_in")):  # settings alone prove nothing
            (sandbox / path).parent.mkdir(parents=True)
            (sandbox / path).write_text("{}")
            assert status(name) == expected
        (sandbox / creds).unlink()
    monkeypatch.setenv("XAI_API_KEY", "x")
    assert status("grok-cli") == "logged_in" and status("opencode-cli") == "unknown"


# ======================================================================= POST /api/settings/test-brain
def test_brain_heuristic_is_instant(web_app: WakeMeWebApp) -> None:
    for body in ({}, {"provider": "heuristic"}):
        data = call(web_app, "POST", "/api/settings/test-brain", json=body).json()
        assert data["ok"] is True and data["provider"] == "none" and data["latency_ms"] == 0


def test_brain_api(web_app: WakeMeWebApp, config_path: Path) -> None:
    seen: list[httpx.Request] = []
    reply: dict[str, Any] = {"status": 200, "json": {"choices": [{"message": {"content": '{"ok": true}'}}]}}

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(reply["status"], json=reply["json"])

    web_app.engine.http_client = mock_client(handler)
    body = {"provider": "deepseek", "api_key": "sk-unsaved-123456", "model": "deepseek-reasoner"}
    data = call(web_app, "POST", "/api/settings/test-brain", json=body).json()
    assert data["ok"] is True and data["provider"] == "deepseek" and data["model"] == "deepseek-reasoner"
    assert seen[0].headers["authorization"] == "Bearer sk-unsaved-123456"
    assert str(seen[0].url) == "https://api.deepseek.com/v1/chat/completions"
    # A test changes nothing.
    assert web_app.config.llm.deepseek_api_key is None and not config_path.exists()

    reply.update(status=500, json={"error": {"message": "bad key sk-unsaved-123456"}})
    failed = call(web_app, "POST", "/api/settings/test-brain", json=body)
    assert failed.status_code == 200 and failed.json()["ok"] is False
    assert "HTTP 500" in failed.json()["message"] and "sk-unsaved" not in failed.text
    assert len(seen) == 2  # no retries: the user is waiting

    no_key = call(web_app, "POST", "/api/settings/test-brain", json={"provider": "qwen"}).json()
    assert no_key["ok"] is False and "API key" in no_key["message"]
    for bad in ({"provider": "skynet"}, {"provider": 3}, {"provider": "custom-cli", "cli_command": "id"}):
        assert call(web_app, "POST", "/api/settings/test-brain", json=bad).status_code == 400


@posix_only
def test_brain_cli(web_app: WakeMeWebApp, fake_cli: Any) -> None:
    fake_cli("claude", 'assert "connectivity" in sys.stdin.read()\nprint(\'{"ok": true}\')')
    data = call(web_app, "POST", "/api/settings/test-brain", json={"provider": "claude-cli"}).json()
    assert data["ok"] is True and data["provider"] == "claude-cli" and data["latency_ms"] > 0
    fake_cli("claude", 'print("Please run /login. key sk-ant-LEAKLEAK", file=sys.stderr); sys.exit(1)')
    resp = call(web_app, "POST", "/api/settings/test-brain", json={"provider": "claude-cli"})
    assert resp.json()["ok"] is False and "Please run /login" in resp.text and "LEAK" not in resp.text


@posix_only
def test_custom_cli_saved_then_tested_without_leaking_its_flags(web_app: WakeMeWebApp, fake_cli: Any) -> None:
    fake_cli("my-cli", 'print("denied", sys.argv[1], file=sys.stderr); sys.exit(1)')
    saved = call(web_app, "PUT", "/api/settings",
                 json={"provider": "custom-cli", "cli_command": "my-cli --key=TOPSECRET -p {prompt}"})
    assert saved.status_code == 200 and "TOPSECRET" not in saved.text
    data = saved.json()
    assert data["active"]["provider"] == "custom-cli" and data["active"]["cli_command_configured"] is True
    assert next(c for c in data["cli_backends"] if c["name"] == "custom-cli")["installed"] is True
    tested = call(web_app, "POST", "/api/settings/test-brain", json={})
    assert tested.json()["ok"] is False and "denied" in tested.text and "TOPSECRET" not in tested.text


# ======================================================================= POST /api/settings/test-channel
def test_channel_markdown(web_app: WakeMeWebApp, config: AppConfig) -> None:
    data = call(web_app, "POST", "/api/settings/test-channel", json={"channel": "markdown"}).json()
    assert data["ok"] is True and data["channel"] == "markdown"
    path = Path(data["detail"].removeprefix("ok: "))
    assert path.is_absolute() and path.parent == Path(config.channels.markdown_dir)
    assert "🔔 WakeMe test wake-up!" in path.read_text(encoding="utf-8")


def test_channel_webhooks(web_app: WakeMeWebApp) -> None:
    sent: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        if "slack" in str(request.url):
            return httpx.Response(404, text="no such hook https://hooks.slack.com/services/T/B/TOPSECRET-6")
        return httpx.Response(200, json={"code": 0, "errcode": 0, "ok": True})

    web_app.engine.http_client = mock_client(handler)  # carried across the hot reload
    assert call(web_app, "PUT", "/api/settings", json=ALL_SECRETS["channels"]).status_code == 200
    for channel in ("feishu", "dingtalk", "telegram", "discord", "webhook"):
        data = call(web_app, "POST", "/api/settings/test-channel", json={"channel": channel}).json()
        assert data == {"ok": True, "channel": channel, "detail": "ok"}
        assert "WakeMe test wake-up!" in json.loads(sent[-1].content).__repr__()
    failed = call(web_app, "POST", "/api/settings/test-channel", json={"channel": "slack"})
    assert failed.json()["ok"] is False and "HTTP 404" in failed.text and "TOPSECRET" not in failed.text


def test_channel_unconfigured_and_unknown(web_app: WakeMeWebApp) -> None:
    data = call(web_app, "POST", "/api/settings/test-channel", json={"channel": "feishu"}).json()
    assert data["ok"] is False and "not configured" in data["detail"]
    for bad in ("pager", "console", "", None, 7):
        assert call(web_app, "POST", "/api/settings/test-channel", json={"channel": bad}).status_code == 400


# ======================================================================= dashboard markup
def test_settings_ui_is_wired_and_bilingual() -> None:
    page = INDEX_HTML.read_text(encoding="utf-8")
    header = page.split('<header class="top">', 1)[1].split("</header>", 1)[0]
    assert 'id="settings-btn"' in header and 'data-i18n="settings.button"' in header
    assert 'id="setup-banner" hidden' in page and 'id="settings-dialog"' in page
    assert re.findall(r'role="tab" id="tab-(\w+)"', page) == ["cli", "api", "channels"]
    for endpoint in ("/api/settings", "/api/settings/test-brain", "/api/settings/test-channel", "/api/cli/login/", "/cancel", "/code",
                     "/api/cli/install/", "/install`"):
        assert endpoint in page, endpoint
    strings = json.loads(re.search(r'id="i18n-dict">(.*?)</script>', page, re.S).group(1))
    assert strings["en"]["settings.button"] == "⚙ Settings" and strings["zh"]["settings.button"] == "⚙ 设置"
    for prefix in ("settings.", "auth.", "chan.", "field.", "login.", "signin.", "install."):
        keys = [k for k in strings["en"] if k.startswith(prefix)]
        assert keys and all(re.search(r"[一-鿿]", strings["zh"][k]) for k in keys), prefix
    # Keys looked up dynamically exist for every value the API can send.
    for key in ("auth.logged_in", "auth.logged_out", "auth.unknown", "login.running", "login.succeeded",
                "login.failed", "login.cancelled", "login.timeout", "login.guided",
                "install.running", "install.succeeded", "install.failed", "install.cancelled", "install.timeout",
                "install.permission", "install.not_on_path",
                *(f"chan.{c}" for c in ("feishu", "dingtalk", "telegram", "slack", "discord", "webhook", "markdown"))):
        assert key in strings["en"], key


def test_settings_ui_keeps_secrets_out_of_browser_storage() -> None:
    page = INDEX_HTML.read_text(encoding="utf-8")
    written = re.findall(r"localStorage\.setItem\(([^,]+),", page)
    assert set(written) == {"LANG_KEY", "BANNER_KEY", '"wakeme.autoRefresh"'}
    assert "sessionStorage" not in page and "document.cookie" not in page


# ======================================================================= launchers & `wakeme ui --open`
def test_launcher_files() -> None:
    for name in ("start_wakeme.sh", "start_wakeme.command"):
        data = (LAUNCHERS / name).read_bytes()
        assert data.startswith(b"#!/usr/bin/env bash\n") and b"\r" not in data
        if os.name == "posix":
            assert os.access(LAUNCHERS / name, os.X_OK), name
            subprocess.run(["/bin/bash", "-n", str(LAUNCHERS / name)], check=True)
    bat = (LAUNCHERS / "start_wakeme.bat").read_bytes()
    bat.decode("ascii")  # cmd.exe misparses UTF-8 batch files
    assert bat.count(b"\n") == bat.count(b"\r\n") > 50
    labels = set(re.findall(rb"^:(\w+)", bat, re.M))
    assert set(re.findall(rb"goto (\w+)", bat)) <= labels
    for name in ("start_wakeme.sh", "start_wakeme.bat"):
        text = (LAUNCHERS / name).read_text(encoding="utf-8")
        assert "wakeme ui --open" in text and "http://127.0.0.1:" in text and "8765" in text
    for path in LAUNCHERS.iterdir():  # installation speaks English only
        assert not re.search(r"[\u3000-\u9fff\uff00-\uffef]", path.read_text(encoding="utf-8")), path.name


@posix_only
def test_launcher_explains_a_missing_python(tmp_path: Path, sandbox: Path) -> None:
    root = tmp_path / "copy" / "launchers"
    root.mkdir(parents=True)
    script = root / "start_wakeme.sh"
    # Drop the PATH extension so a system Python cannot be found.
    script.write_text(re.sub(r"(?m)^export PATH=.*$", "", (LAUNCHERS / "start_wakeme.sh").read_text(encoding="utf-8")),
                      encoding="utf-8")
    (tmp_path / "bin" / "dirname").symlink_to("/usr/bin/dirname")
    result = subprocess.run(["/bin/bash", str(script)], capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=30)
    assert result.returncode == 1 and "https://www.python.org/downloads/" in result.stderr and result.stderr.count("\n") <= 2
    assert not re.search(r"[\u3000-\u9fff]", result.stdout + result.stderr)


def test_ui_open_flag(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    import webbrowser

    import uvicorn
    from typer.testing import CliRunner

    from wakeme import cli

    opened: list[str] = []
    served: list[Any] = []
    running = iter([True])
    monkeypatch.setattr(webbrowser, "open", opened.append)
    monkeypatch.setattr(uvicorn, "run", lambda asgi, **kw: served.append(asgi))
    monkeypatch.setattr(cli, "_running_wakeme", lambda url: next(running))
    # Already running (second double-click): just show it.
    result = CliRunner().invoke(cli.app, ["--db", str(tmp_path / "u.db"), "ui", "--open", "--host", "0.0.0.0"])
    assert result.exit_code == 0, result.output
    assert opened == ["http://127.0.0.1:8765"] and served == []
    # Otherwise the browser opens once the server answers.
    answers = iter([False, True])
    monkeypatch.setattr(cli, "_running_wakeme", lambda url: next(answers))
    cli._open_when_ready("http://127.0.0.1:1", timeout=5)
    assert opened[-1] == "http://127.0.0.1:1"
