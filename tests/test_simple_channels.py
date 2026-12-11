"""Desktop, ntfy, Bark and ServerChan notifications, and the on/off switch of every channel."""

from __future__ import annotations

import asyncio
import base64
import json
from pathlib import Path
from typing import Any

import httpx
import pytest
import yaml
from rich.console import Console

from conftest import mock_client, run, web_call
from wakeme.config import SettingsError, apply_settings_patch, load_config, redact_config
from wakeme.models import AppConfig, ChannelConfig, IntelReport, Urgency, WatchSpec
from wakeme.notifiers import NotifierDispatcher, desktop
from wakeme.notifiers.desktop import DesktopNotifier, applescript_string, build_desktop_command
from wakeme.notifiers.webhook import NotifyError, WebhookNotifier, bark_endpoint, serverchan_endpoint
from wakeme.planner import extract_channels
from wakeme.web.app import WakeMeWebApp, create_app

WATCH = WatchSpec(id="w1", name="Acme", prompt="p", urls=["https://acme.example"])


def report(**changes: Any) -> IntelReport:
    data = {"should_alert": True, "urgency": Urgency.CRITICAL, "title": "Pro $99 → $49", "summary": "Price cut",
            "why_it_matters": "Rival", "recommended_action": "Respond", "evidence": ["- $99", "+ $49"],
            "source_url": "https://acme.example/pricing"}
    return IntelReport(**{**data, **changes})


def deliver(channels: ChannelConfig, channel: str, answer: httpx.Response | Exception, **changes: Any,
            ) -> tuple[str, list[httpx.Request]]:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if isinstance(answer, Exception):
            raise answer
        return answer

    async def go() -> str:
        async with mock_client(handler) as client:
            return await WebhookNotifier(channels, client=client).send(channel, report(**changes), WATCH)

    return run(go()), seen


# ======================================================================= ntfy
def test_ntfy_posts_text_with_headers() -> None:
    channels = ChannelConfig(ntfy_topic="wakeme-mysecret99", ntfy_token="tk_abc123")
    status, [request] = deliver(channels, "ntfy", httpx.Response(200, json={"id": "1"}))
    assert status == "ok"
    assert request.method == "POST" and str(request.url) == "https://ntfy.sh/wakeme-mysecret99"
    assert request.headers["Priority"] == "5" and request.headers["Tags"] == "rotating_light"
    assert request.headers["Authorization"] == "Bearer tk_abc123"
    assert request.headers["Click"] == "https://acme.example/pricing"
    encoded = request.headers["Title"]  # headers are ASCII, so anything else travels as RFC 2047
    assert encoded.startswith("=?UTF-8?B?") and base64.b64decode(encoded[10:-2]).decode() == "Pro $99 → $49"
    assert request.content.decode().startswith("Price cut")


def test_ntfy_ascii_title_own_server_and_size_cap() -> None:
    channels = ChannelConfig(ntfy_topic="t", ntfy_server="https://push.example.com/")
    _, [request] = deliver(channels, "ntfy", httpx.Response(200), title="Price\r\nX-Evil: 1", summary="价" * 5000,
                           source_url="file:///tmp/x", urgency=Urgency.LOW)
    assert str(request.url) == "https://push.example.com/t"
    assert request.headers["Title"] == "Price X-Evil: 1" and "X-Evil" not in request.headers
    assert "Click" not in request.headers and "Authorization" not in request.headers
    assert len(request.content) <= 4096 and request.content.decode()  # cut between characters, not inside one


# ======================================================================= Bark
def test_bark_posts_json() -> None:
    status, [request] = deliver(ChannelConfig(bark_url="https://api.day.app/KEY123/"), "bark",
                                httpx.Response(200, json={"code": 200}))
    assert status == "ok" and str(request.url) == "https://api.day.app/KEY123"
    body = json.loads(request.content)
    assert set(body) == {"title", "body", "url", "group"}
    assert body["group"] == "WakeMe" and body["url"] == "https://acme.example/pricing" and "Pro $99" in body["title"]


@pytest.mark.parametrize(("pasted", "endpoint"), [
    ("https://api.day.app/KEY/Title/Body?icon=x", "https://api.day.app/KEY"),
    ("https://bark.example.com/sub/KEY", "https://bark.example.com/sub/KEY"),
])
def test_bark_accepts_the_example_links_of_the_app(pasted: str, endpoint: str) -> None:
    assert bark_endpoint(pasted) == endpoint


# ======================================================================= ServerChan
@pytest.mark.parametrize(("key", "url"), [
    ("SCT123abc", "https://sctapi.ftqq.com/SCT123abc.send"),
    ("sctp456tXyZ", "https://456.push.ft07.com/send/sctp456tXyZ.send"),
])
def test_serverchan_endpoint(key: str, url: str) -> None:
    status, [request] = deliver(ChannelConfig(serverchan_sendkey=key), "serverchan", httpx.Response(200, json={"code": 0}))
    body = json.loads(request.content)
    assert status == "ok" and str(request.url) == url
    assert len(body["title"]) <= 32 and "Price cut" in body["desp"] and "https://acme.example/pricing" in body["desp"]


def test_serverchan_key_cannot_choose_the_host() -> None:
    for key in ("sctp1t@evil.example/x", "../x", "SCT?x"):
        with pytest.raises(NotifyError):
            serverchan_endpoint(key)


# ======================================================================= errors
@pytest.mark.parametrize(("channels", "channel", "answer", "secret"), [
    ({"ntfy_topic": "SECRETTOPIC"}, "ntfy", httpx.Response(403, text="no access to SECRETTOPIC"), "SECRETTOPIC"),
    ({"bark_url": "https://api.day.app/SECRETKEY"}, "bark",
     httpx.Response(200, json={"code": 400, "message": "failed to get SECRETKEY"}), "SECRETKEY"),
    ({"serverchan_sendkey": "SCTSECRET"}, "serverchan",
     httpx.Response(200, json={"code": 40001, "message": "bad SCTSECRET"}), "SCTSECRET"),
    ({"ntfy_topic": "SECRETTOPIC"}, "ntfy", httpx.ConnectError("SECRETTOPIC"), "SECRETTOPIC"),
    ({"ntfy_topic": "t"}, "ntfy", httpx.Response(301, headers={"location": "https://x"}), "nothing"),
])
def test_failures_are_reported_without_secrets(channels: dict[str, str], channel: str, answer: Any, secret: str) -> None:
    with pytest.raises(NotifyError) as err:
        deliver(ChannelConfig(**channels), channel, answer)
    assert str(err.value).startswith(channel) and secret not in str(err.value)


# ======================================================================= desktop
class FakeProcess:
    def __init__(self, returncode: int = 0, stderr: bytes = b"", hang: bool = False) -> None:
        self.returncode, self._stderr, self.hang, self.killed = returncode, stderr, hang, False

    async def communicate(self) -> tuple[None, bytes]:
        if self.hang:
            await asyncio.sleep(3600)
        return None, self._stderr

    def kill(self) -> None:
        self.killed = True

    async def wait(self) -> int:
        return -9


@pytest.fixture
def spawned(monkeypatch: pytest.MonkeyPatch) -> list[tuple[tuple[str, ...], dict[str, Any]]]:
    """Every program is "installed" and every start is recorded instead of carried out."""
    calls: list[tuple[tuple[str, ...], dict[str, Any]]] = []

    async def spawn(*argv: str, **kwargs: Any) -> FakeProcess:
        calls.append((argv, kwargs))
        return FakeProcess()

    monkeypatch.setattr(desktop.shutil, "which", lambda name: f"/bin/{name}")
    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
    return calls


EVIL = 'x" & (do shell script "touch /tmp/pwned") & "\\'


def test_applescript_strings_cannot_be_escaped() -> None:
    assert applescript_string('say "hi" \\ bye\nnow') == '"say \\"hi\\" \\\\ bye now"'
    literal = applescript_string(EVIL)
    body = literal[1:-1].replace("\\\\", "").replace('\\"', "")
    assert literal[0] == literal[-1] == '"' and '"' not in body and "\\" not in body


def test_macos_command(spawned: list, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(desktop.sys, "platform", "darwin")
    assert run(DesktopNotifier().send(report(title=EVIL), WATCH)) == "ok"
    [(argv, kwargs)] = spawned
    assert argv[:2] == ("/bin/osascript", "-e") and len(argv) == 3 and "shell" not in kwargs
    assert argv[2].startswith('display notification "Price cut" with title "') and '\\"' in argv[2]


def test_linux_command(spawned: list, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(desktop.sys, "platform", "linux")
    assert run(DesktopNotifier().send(report(summary="<b>50%</b> & \\n"), WATCH)) == "ok"
    argv = spawned[0][0]
    assert argv[0] == "/bin/notify-send" and "--urgency=critical" in argv
    assert argv[argv.index("--") + 1:] == ("🚨 Pro $99 → $49", "&lt;b&gt;50%&lt;/b&gt; &amp; \\\\n")


def test_windows_text_stays_out_of_the_script(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(desktop.shutil, "which", lambda name: name)
    argv, env = build_desktop_command("$(evil)", "'; evil", platform="win32")
    assert argv[0] == "powershell.exe" and not any("evil" in part for part in argv)
    assert env == {"WAKEME_TOAST_TITLE": "$(evil)", "WAKEME_TOAST_BODY": "'; evil"}


def test_desktop_failures_are_friendly(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(desktop.sys, "platform", "linux")
    monkeypatch.setattr(desktop.shutil, "which", lambda name: None)
    with pytest.raises(NotifyError, match="libnotify-bin"):
        run(DesktopNotifier().send(report()))
    monkeypatch.setattr(desktop.shutil, "which", lambda name: name)
    process = FakeProcess(1, b"Cannot autolaunch D-Bus without X11")

    async def spawn(*argv: str, **kwargs: Any) -> FakeProcess:
        return process

    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
    with pytest.raises(NotifyError, match="ntfy or Bark.*D-Bus"):
        run(DesktopNotifier().send(report()))
    process = FakeProcess(hang=True)
    with pytest.raises(NotifyError, match="no answer"):
        run(DesktopNotifier(timeout=0.01).send(report()))
    assert process.killed


# ======================================================================= on/off switches
def test_disabled_channels_are_skipped_but_keep_their_secrets(tmp_path: Path, quiet_console: Console) -> None:
    config = AppConfig(channels=ChannelConfig(
        ntfy_topic="t", slack_webhook_url="https://hooks.slack.com/x", markdown_dir=str(tmp_path / "md"),
        disabled_channels=["Slack", "md"]))
    assert config.channels.disabled_channels == ["slack", "markdown"]
    assert config.channels.configured_channels() == ["console", "ntfy"]
    hosts: list[str] = []

    async def go(**kwargs: Any) -> dict[str, str]:
        def handler(request: httpx.Request) -> httpx.Response:
            hosts.append(request.url.host)
            return httpx.Response(200)

        async with mock_client(handler) as client:
            dispatcher = NotifierDispatcher(config, console=quiet_console, client=client)
            return await dispatcher.dispatch(report(), WATCH, ["slack", "ntfy", "markdown", "desktop"], **kwargs)

    assert run(go()) == {"slack": "disabled", "ntfy": "ok", "markdown": "disabled", "desktop": "disabled"}
    assert hosts == ["ntfy.sh"] and not (tmp_path / "md").exists()
    assert config.channels.slack_webhook_url == "https://hooks.slack.com/x"


def test_toggles_survive_a_restart_and_never_touch_credentials(config: AppConfig, storage: Any) -> None:
    app = create_app(config, storage=storage)

    def put(**body: Any) -> dict[str, Any]:
        resp = web_call(app, "PUT", "/api/settings", json=body)
        assert resp.status_code == 200, resp.text
        return resp.json()["channels"]

    assert put(feishu_webhook_url="https://open.feishu.cn/hook/abc")["feishu"]["enabled"] is True
    before = list(app.config.default_channels)
    channels = put(channel_toggles={"feishu": False, "desktop": True})
    assert channels["feishu"] == {"configured": True, "enabled": False, "masked": "https://open.feishu.cn/••••••",
                                  "secret_set": False}
    assert channels["desktop"] == {"configured": True, "enabled": True, "masked": None}
    for loaded in (app.config, load_config()):
        assert loaded.channels.feishu_webhook_url == "https://open.feishu.cn/hook/abc"
        assert loaded.channels.disabled_channels == ["feishu"] and loaded.channels.desktop_enabled
        assert loaded.default_channels == [*before, "desktop"]  # off is not "removed": watches still list it
    put(channel_toggles={"feishu": True, "desktop": False})
    assert load_config().channels.configured_channels() == ["console", "markdown", "feishu"]

    put(channel_toggles={"feishu": False})
    put(clear_secrets=["feishu_webhook_url"])
    assert put(feishu_webhook_url="https://open.feishu.cn/hook/new")["feishu"]["enabled"] is True  # a fresh start


def test_toggle_keeps_env_secrets_out_of_the_file(config: AppConfig, storage: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NTFY_TOPIC", "ENVSECRET-topic")
    config.channels.ntfy_topic = "ENVSECRET-topic"
    app = create_app(config, storage=storage)
    data = web_call(app, "PUT", "/api/settings", json={"channel_toggles": {"ntfy": False}}).json()
    assert data["env_overrides"] == ["NTFY_TOPIC"] and data["channels"]["ntfy"]["enabled"] is False
    text = Path(app.config.config_path or "").read_text(encoding="utf-8")
    assert "ENVSECRET" not in text and yaml.safe_load(text)["channels"]["disabled_channels"] == ["ntfy"]


@pytest.mark.parametrize("patch", [
    {"channel_toggles": {"pager": True}}, {"channel_toggles": {"console": False}}, {"channel_toggles": {"ntfy": "no"}},
    {"ntfy_topic": "https://ntfy.sh/x"}, {"ntfy_topic": "a b"}, {"bark_url": "https://api.day.app/"},
    {"serverchan_sendkey": "SCT/../x"}, {"x_rss_base_url": "ftp://x"}, {"x_rss_base_url": "https://h/••••••"},
    {"x_bearer_token": "a b"},
])
def test_bad_channel_settings_are_rejected(patch: dict[str, Any]) -> None:
    with pytest.raises(SettingsError):
        apply_settings_patch(AppConfig(), patch)


def test_new_secrets_are_redacted_and_read_from_the_environment() -> None:
    config = load_config(use_file=False, env={
        "WAKEME_DESKTOP": "1", "NTFY_TOPIC": "topic-TOPSECRET", "NTFY_TOKEN": "tk-TOPSECRET", "NTFY_SERVER": "https://n.example",
        "BARK_URL": "https://api.day.app/TOPSECRET", "SERVERCHAN_SENDKEY": "SCT-TOPSECRET"})
    assert config.channels.configured_channels() == ["console", "markdown", "desktop", "ntfy", "bark", "serverchan"]
    assert "TOPSECRET" not in json.dumps(redact_config(config)) and "TOPSECRET" not in repr(config)


@pytest.mark.parametrize(("channel", "settings"), [
    ("ntfy", {"ntfy_topic": "t"}), ("bark", {"bark_url": "https://api.day.app/K"}), ("wechat", {"serverchan_sendkey": "SCT1"}),
])
def test_send_test_works_even_while_switched_off(config: AppConfig, storage: Any, channel: str,
                                                 settings: dict[str, str]) -> None:
    from wakeme.engine import WatchEngine

    config.channels = ChannelConfig(**settings, disabled_channels=[channel])
    client = mock_client(lambda request: httpx.Response(200, json={}))
    app: WakeMeWebApp = create_app(config, engine=WatchEngine(config, storage, http_client=client))
    resp = web_call(app, "POST", "/api/settings/test-channel", json={"channel": channel})
    assert resp.status_code == 200 and resp.json()["ok"] is True, resp.text


def test_planner_understands_the_new_channels() -> None:
    assert extract_channels("降价就发微信推送") == ["serverchan"]
    assert extract_channels("ping me via ntfy and a desktop notification") == ["desktop", "ntfy"]
    assert extract_channels("watch the dog bark collar price") == []
