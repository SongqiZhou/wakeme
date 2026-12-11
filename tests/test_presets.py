"""Quick-start presets: persistence, the REST API and the dashboard strip."""

from __future__ import annotations

import sqlite3
import threading
from pathlib import Path
from typing import Any

import pytest

from conftest import web_call
from wakeme.models import AlertRecord, AppConfig, Urgency, WatchSpec
from wakeme.storage import MIGRATIONS, Storage
from wakeme.templates import TEMPLATES
from wakeme.web.app import INDEX_PATH, WakeMeWebApp, create_app

BUILTIN = list(TEMPLATES)


@pytest.fixture
def web_app(config: AppConfig, storage: Storage) -> WakeMeWebApp:
    return create_app(config, storage=storage)


def ids(app: WakeMeWebApp) -> list[str]:
    return [p["id"] for p in web_call(app, "GET", "/api/presets").json()["presets"]]


# ======================================================================= storage
def test_builtins_are_seeded_once_and_stay_deleted_across_restarts(tmp_path: Path) -> None:
    path = tmp_path / "p.db"
    with Storage(path) as storage:
        assert [p.id for p in storage.list_presets()] == BUILTIN
        assert all(p.is_builtin and p.prompt and p.interval_seconds >= 1800 for p in storage.list_presets())
        for preset_id in BUILTIN:
            assert storage.delete_preset(preset_id) is True
        assert storage.delete_preset(BUILTIN[0]) is False
        assert storage.list_presets() == []
    with Storage(path) as storage:
        assert storage.list_presets() == []  # an empty list is a choice, not a first run
        assert [p.id for p in storage.reset_presets()] == BUILTIN


def test_deleting_before_ever_listing_still_counts(tmp_path: Path) -> None:
    with Storage(tmp_path / "p.db") as storage:
        assert storage.delete_preset("hn-ai") is True
        assert [p.id for p in storage.list_presets()] == [i for i in BUILTIN if i != "hn-ai"]


def test_reset_restores_builtins_first_and_keeps_custom_ones(storage: Storage) -> None:
    mine = storage.save_preset("Mine", "Watch it", "https://a.example", 2700, ["x"])
    storage.delete_preset("price-drop")
    assert [p.id for p in storage.reset_presets()] == [*BUILTIN, mine.id]
    assert [p.id for p in storage.reset_presets()] == [*BUILTIN, mine.id]  # idempotent
    stored = storage.list_presets()[-1]
    assert (stored.title, stored.prompt, stored.url, stored.interval_seconds, stored.tags, stored.is_builtin) == (
        "Mine", "Watch it", "https://a.example", 2700, ["x"], False)


def test_upgrading_a_v1_database_keeps_data_and_survives_a_race(tmp_path: Path) -> None:
    path = tmp_path / "old.db"
    conn = sqlite3.connect(path)
    conn.executescript(MIGRATIONS[0])
    conn.execute("PRAGMA user_version = 1")
    conn.execute("INSERT INTO alerts (id, watch_id, urgency, title, created_at) VALUES ('a1','w1','high','Old','2026-01-01')")
    conn.commit()
    conn.close()
    errors: list[BaseException] = []

    def start() -> None:  # a daemon and a web UI opening the old file together
        try:
            Storage(path).close()
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=start) for _ in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert errors == []
    with Storage(path) as storage:
        assert storage.schema_version == len(MIGRATIONS)
        alert = storage.get_alert("a1")
        assert alert is not None and alert.title == "Old" and alert.diff_snippet == ""
        storage.add_alert(AlertRecord(id="a2", watch_id="w", title="t", urgency=Urgency.LOW, diff_snippet="+new"))
        assert storage.get_alert("a2").diff_snippet == "+new"  # type: ignore[union-attr]
        assert "diff_snippet" not in storage.get_alert("a2").model_dump()  # type: ignore[union-attr]


# ======================================================================= REST API
def test_list_is_bilingual_and_templates_endpoint_still_works(web_app: WakeMeWebApp) -> None:
    data = web_call(web_app, "GET", "/api/presets").json()
    assert data["count"] == 5 and data["missing_defaults"] == 0
    first = data["presets"][0]
    assert first["id"] == "github-releases" and first["interval"] == "30m" and first["is_builtin"] is True
    assert first["title_zh"] == "GitHub 发版雷达" and first["prompt_en"] and first["emoji"]
    templates = web_call(web_app, "GET", "/api/templates").json()
    assert [t["slug"] for t in templates["templates"]] == BUILTIN


def test_create_delete_and_reset(web_app: WakeMeWebApp) -> None:
    body = {"title": "  Rival pricing ", "prompt": "Tell me about price changes", "url": "x://@OpenAI", "interval": "45m"}
    created = web_call(web_app, "POST", "/api/presets", json=body)
    assert created.status_code == 201, created.text
    preset = created.json()["preset"]
    assert preset["title"] == "Rival pricing" and preset["interval_seconds"] == 2700 and preset["interval"] == "45m"
    assert preset["is_builtin"] is False and "title_en" not in preset
    again = web_call(web_app, "POST", "/api/presets", json=body)
    assert again.status_code == 200 and again.json() == {"created": False, "preset": preset}
    assert ids(web_app) == [*BUILTIN, preset["id"]]

    for preset_id in ("hn-ai", preset["id"]):
        assert web_call(web_app, "DELETE", f"/api/presets/{preset_id}").status_code == 200
    assert web_call(web_app, "DELETE", "/api/presets/hn-ai").status_code == 404
    assert web_call(web_app, "GET", "/api/presets").json()["missing_defaults"] == 1
    reset = web_call(web_app, "POST", "/api/presets/reset").json()
    assert reset["reset"] is True and [p["id"] for p in reset["presets"]] == BUILTIN


def test_interval_falls_back_to_the_prompt_then_the_default(web_app: WakeMeWebApp) -> None:
    def seconds(prompt: str) -> int:
        resp = web_call(web_app, "POST", "/api/presets", json={"title": "t", "prompt": prompt, "interval": None})
        return resp.json()["preset"]["interval_seconds"]

    assert seconds("check it every 6h") == 6 * 3600
    assert seconds("check it") == web_app.config.default_interval_seconds


def test_save_a_deployed_watch(web_app: WakeMeWebApp, storage: Storage) -> None:
    storage.save_watch(WatchSpec(
        id="w1", name="Acme pricing", prompt="Price drops only", interval_seconds=5400, tags=["pricing"],
        urls=["https://acme.example/pricing", "https://acme.example/blog"], headers={"Cookie": "session=TOPSECRET"}))
    resp = web_call(web_app, "POST", "/api/presets", json={"from_watch_id": "w1"})
    assert resp.status_code == 201 and "TOPSECRET" not in resp.text
    preset = resp.json()["preset"]
    assert (preset["title"], preset["prompt"], preset["url"], preset["interval"]) == (
        "Acme pricing", "Price drops only", "https://acme.example/pricing", "1h30m")
    storage.delete_watch("w1")
    assert preset["id"] in ids(web_app)  # outlives the watch
    assert web_call(web_app, "POST", "/api/presets", json={"from_watch_id": "nope"}).status_code == 404


@pytest.mark.parametrize("body", [
    {}, {"title": "t"}, {"prompt": "p"}, {"title": " ", "prompt": "p"}, {"title": "t" * 121, "prompt": "p"},
    {"title": "t", "prompt": "p" * 4001}, {"title": ["t"], "prompt": "p"}, {"title": "t", "prompt": "p", "interval": "soon"},
    {"title": "t", "prompt": "p", "interval": True}, {"title": "t", "prompt": "p", "interval": 5},
    {"title": "t", "prompt": "p", "url": "https://a b"}, {"from_watch_id": 7},
])
def test_bad_presets_are_rejected(web_app: WakeMeWebApp, body: dict[str, Any]) -> None:
    assert web_call(web_app, "POST", "/api/presets", json=body).status_code == 400
    assert ids(web_app) == BUILTIN


@pytest.mark.parametrize(("method", "path"), [
    ("POST", "/api/presets"), ("POST", "/api/presets/reset"), ("DELETE", "/api/presets/hn-ai")])
def test_writes_are_same_origin_and_local_only(web_app: WakeMeWebApp, method: str, path: str) -> None:
    body = {"json": {"title": "t", "prompt": "p"}} if method == "POST" else {}
    for extra in ({"headers": {"Origin": "https://evil.example"}}, {"client": ("203.0.113.9", 1)},
                  {"base": "http://rebound.evil.example"}):
        assert web_call(web_app, method, path, **body, **extra).status_code == 403
    assert ids(web_app) == BUILTIN


# ======================================================================= dashboard
def test_dashboard_strip_is_wired() -> None:
    page = INDEX_PATH.read_text(encoding="utf-8")
    for needle in ('api("/api/presets", { method: "POST", body })', '`/api/presets/${encodeURIComponent(tpl.id)}`',
                   'api("/api/presets/reset"', "{ from_watch_id: w.id }", 'id="preset-add"', 'id="preset-reset"',
                   '"aria-label": t("preset.delete", { name })'):
        assert needle in page, needle
