"""CLI end-to-end via ``typer.testing.CliRunner`` against an isolated temp database."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
import yaml
from typer.testing import CliRunner

from wakeme import __version__
from wakeme.cli import app
from wakeme.storage import Storage


@pytest.fixture
def db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> str:
    monkeypatch.setenv("WAKEME_BRIEFINGS_DIR", str(tmp_path / "briefings"))
    monkeypatch.setenv("COLUMNS", "200")
    return str(tmp_path / "cli.db")


@pytest.fixture
def page(tmp_path: Path) -> Path:
    target = tmp_path / "acme.html"
    target.write_text(
        "<html><body><main><h1>Acme pricing</h1><h2>Pro</h2><p>$99/mo</p>"
        "<p>Last updated: 2026-12-12 01:40:00</p></main></body></html>",
        encoding="utf-8",
    )
    return target


runner = CliRunner()


def cli(db: str, *args: str, input: str | None = None) -> Any:
    return runner.invoke(app, ["--db", db, *args], input=input, catch_exceptions=False)


def add_watch(db: str, page: Path, *extra: str) -> dict[str, Any]:
    result = cli(db, "add", f"Watch {page.as_uri()} for price drops every 30 minutes", "--offline", "--json", *extra)
    assert result.exit_code == 0, result.output
    return json.loads(result.stdout)


def test_help_lists_commands() -> None:
    result = runner.invoke(app, ["--help"])
    assert result.exit_code == 0
    for command in ("add", "list", "run", "daemon", "alerts", "status", "demo", "ui", "mcp", "import", "export",
                    "remove", "pause", "resume", "init", "templates", "providers"):
        assert command in result.stdout
    assert runner.invoke(app, ["--version"]).stdout.strip() == f"wakeme {__version__}"


def test_no_args_shows_welcome_not_usage_error() -> None:
    result = runner.invoke(app, [])
    assert result.exit_code == 0, result.output
    assert "Usage" not in result.output and "Missing command" not in result.output
    assert "WakeMe · Only wakes you up when it matters" in result.output


def test_demo_passes_cleanly(db: str) -> None:
    result = cli(db, "demo", "--fast")
    assert result.exit_code == 0, result.output
    assert "L1 GATE: BLOCKED" in result.stdout
    assert "WAKEME INTEL BRIEFING" in result.stdout
    assert not Path(db).exists()  # the demo never touches your database


def test_add_list_run_status_alerts(db: str, page: Path) -> None:
    watch = add_watch(db, page, "--channel", "markdown", "--tag", "vip")
    assert watch["urls"] == [page.as_uri()]
    assert watch["source_type"] == "local" and watch["interval_seconds"] == 1800
    assert watch["channels"] == ["markdown"] and "vip" in watch["tags"]
    wid = watch["id"]

    listing = cli(db, "list")
    assert listing.exit_code == 0 and wid in listing.stdout
    as_json = json.loads(cli(db, "list", "--json").stdout)
    assert [w["id"] for w in as_json] == [wid]

    baseline = cli(db, "run", wid)
    assert baseline.exit_code == 0 and "baseline" in baseline.stdout

    noise = cli(db, "run", wid[:4], "--json")  # unique prefix
    [unchanged] = json.loads(noise.stdout)
    assert unchanged["status"] == "no_change" and unchanged["tokens_used"] == 0

    page.write_text(
        "<html><body><main><h1>Acme pricing</h1><h2>Pro</h2><p>$49/mo</p>"
        "<p>Price drop: Pro is now 50% off</p><p>Last updated: 2026-12-12 09:00:00</p></main></body></html>",
        encoding="utf-8",
    )
    alerted = cli(db, "run", "--offline", "--json")
    outcomes = json.loads(alerted.stdout)
    assert outcomes[0]["status"] == "alerted"

    status = cli(db, "status", "--json")
    data = json.loads(status.stdout)
    assert data["stats"]["total_checks"] == 3 and data["stats"]["alerts_triggered"] == 1
    assert data["config"]["db_path"] == db
    assert "Active watches" in cli(db, "status").stdout

    alerts = cli(db, "alerts", "--json", "--urgency", "medium")
    records = json.loads(alerts.stdout)
    assert len(records) == 1 and records[0]["watch_id"] == wid
    assert "recent alert" in cli(db, "alerts").stdout
    assert "WAKEME INTEL BRIEFING" in cli(db, "alerts", "--full", "--watch", wid).stdout


def test_run_dry_run_persists_nothing(db: str, page: Path) -> None:
    wid = add_watch(db, page)["id"]
    result = cli(db, "run", wid, "--dry-run")
    assert result.exit_code == 0 and "dry-run" in result.stdout
    with Storage(db) as storage:
        assert storage.list_runs(10) == []


def test_run_reports_errors_with_exit_code_2(db: str, page: Path) -> None:
    wid = add_watch(db, page)["id"]
    page.unlink()
    result = cli(db, "run", wid)
    assert result.exit_code == 2
    assert "error" in result.stdout


def test_pause_resume(db: str, page: Path) -> None:
    wid = add_watch(db, page)["id"]
    assert "Paused" in cli(db, "pause", wid).stdout
    with Storage(db) as storage:
        assert storage.get_watch(wid).enabled is False
    skipped = json.loads(cli(db, "run", wid, "--json").stdout)
    assert skipped[0]["status"] == "skipped"
    assert "Resumed" in cli(db, "resume", wid).stdout
    with Storage(db) as storage:
        assert storage.get_watch(wid).enabled is True


def test_export_and_import_roundtrip(db: str, page: Path, tmp_path: Path) -> None:
    wid = add_watch(db, page, "--name", "Acme radar")["id"]
    out = tmp_path / "export" / "watches.yaml"
    result = cli(db, "export", str(out))
    assert result.exit_code == 0 and out.exists()
    doc = yaml.safe_load(out.read_text(encoding="utf-8"))
    assert doc["version"] == 1
    assert doc["watches"][0]["id"] == wid and doc["watches"][0]["interval"] == "30m"

    stdout_export = cli(db, "export")
    assert yaml.safe_load(stdout_export.stdout)["watches"][0]["name"] == "Acme radar"

    other_db = str(tmp_path / "other.db")
    imported = cli(other_db, "import", str(out), "--offline")
    assert imported.exit_code == 0 and "1 created" in imported.stdout
    again = cli(other_db, "import", str(out), "--offline")
    assert "1 updated" in again.stdout  # idempotent
    with Storage(other_db) as storage:
        [watch] = storage.list_watches()
        assert watch.id == wid and watch.interval_seconds == 1800 and watch.name == "Acme radar"


def test_import_prompt_only_entries(db: str, tmp_path: Path) -> None:
    sheet = tmp_path / "list.yaml"
    sheet.write_text(yaml.safe_dump({"watches": [
        {"prompt": "Watch github://astral-sh/uv for new releases every 6h"},
        {"name": "Status", "url": "https://status.example.com", "interval": "5m", "channels": ["console"]},
    ]}), encoding="utf-8")
    dry = cli(db, "import", str(sheet), "--offline", "--dry-run")
    assert dry.exit_code == 0 and "dry-run" in dry.stdout
    assert cli(db, "import", str(sheet), "--offline").exit_code == 0
    with Storage(db) as storage:
        by_name = {w.name: w for w in storage.list_watches()}
    assert by_name["astral-sh/uv releases"].interval_seconds == 6 * 3600
    assert by_name["Status"].interval_seconds == 300 and by_name["Status"].urls == ["https://status.example.com"]


def test_remove(db: str, page: Path) -> None:
    wid = add_watch(db, page)["id"]
    declined = runner.invoke(app, ["--db", db, "remove", wid], input="n\n")
    assert declined.exit_code == 1
    result = cli(db, "remove", wid, "--yes")
    assert result.exit_code == 0 and "Removed" in result.stdout
    with Storage(db) as storage:
        assert storage.list_watches() == []


def test_friendly_errors(db: str, page: Path) -> None:
    missing = cli(db, "pause", "nope")
    assert missing.exit_code == 1 and "Watch not found" in missing.output
    bad_channel = cli(db, "add", f"Watch {page.as_uri()}", "--channel", "pager")
    assert bad_channel.exit_code == 1 and "Unknown channel" in bad_channel.output
    bad_interval = cli(db, "add", f"Watch {page.as_uri()}", "--interval", "whenever")
    assert bad_interval.exit_code == 1 and "Invalid input" in bad_interval.output
    no_target = cli(db, "add", "tell me about anything")
    assert no_target.exit_code == 1 and "Where should WakeMe look?" in no_target.output
    assert "--url" in no_target.output and "wakeme templates" in no_target.output
    empty = cli(db, "run")
    assert empty.exit_code == 1 and "Nothing to run" in empty.output


def test_list_empty_state(db: str) -> None:
    result = cli(db, "list")
    assert result.exit_code == 0 and "No watches yet" in result.stdout


def test_ui_wires_create_app_into_uvicorn(db: str, monkeypatch: pytest.MonkeyPatch) -> None:
    import uvicorn

    from wakeme.web.app import WakeMeWebApp

    captured: dict[str, Any] = {}

    def fake_run(asgi: Any, **kwargs: Any) -> None:
        captured["app"], captured["kwargs"] = asgi, kwargs

    monkeypatch.setattr(uvicorn, "run", fake_run)
    result = cli(db, "ui", "--port", "9911")
    assert result.exit_code == 0, result.output
    assert isinstance(captured["app"], WakeMeWebApp)
    assert captured["app"].config.db_path == db
    assert captured["kwargs"] == {"host": "127.0.0.1", "port": 9911, "log_level": "info"}
    assert "http://127.0.0.1:9911" in result.stdout
    captured["app"].close()
