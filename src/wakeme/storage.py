"""SQLite persistence for watches, snapshots, alerts and run logs.

* WAL journal mode for concurrent readers (web UI) + one writer (engine).
* Versioned, forward-only migrations tracked in ``PRAGMA user_version``.
* Datetimes are stored as ISO-8601 UTC strings (no deprecated sqlite3 adapters).
"""

from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable, Iterator

from .models import AlertRecord, RunLog, Snapshot, Urgency, WatchSpec, default_db_path
from .utils import from_iso, to_iso, utcnow

__all__ = ["Storage", "WatchNotFoundError", "AmbiguousWatchIdError"]


class WatchNotFoundError(LookupError):
    pass


class AmbiguousWatchIdError(LookupError):
    pass


MIGRATIONS: list[str] = [
    # v1 — initial schema
    """
    CREATE TABLE IF NOT EXISTS watches (
        id               TEXT PRIMARY KEY,
        name             TEXT NOT NULL,
        prompt           TEXT NOT NULL DEFAULT '',
        urls             TEXT NOT NULL DEFAULT '[]',
        source_type      TEXT NOT NULL DEFAULT 'web',
        interval_seconds INTEGER NOT NULL DEFAULT 3600,
        channels         TEXT NOT NULL DEFAULT '[]',
        enabled          INTEGER NOT NULL DEFAULT 1,
        tags             TEXT NOT NULL DEFAULT '[]',
        keywords         TEXT NOT NULL DEFAULT '[]',
        min_urgency      TEXT NOT NULL DEFAULT 'low',
        headers          TEXT NOT NULL DEFAULT '{}',
        created_at       TEXT NOT NULL,
        updated_at       TEXT NOT NULL,
        last_checked_at  TEXT
    );
    CREATE TABLE IF NOT EXISTS snapshots (
        id              TEXT PRIMARY KEY,
        watch_id        TEXT NOT NULL REFERENCES watches(id) ON DELETE CASCADE,
        url             TEXT NOT NULL,
        content_hash    TEXT NOT NULL,
        raw_excerpt     TEXT NOT NULL DEFAULT '',
        normalized_text TEXT NOT NULL DEFAULT '',
        metadata        TEXT NOT NULL DEFAULT '{}',
        fetched_at      TEXT NOT NULL
    );
    CREATE INDEX IF NOT EXISTS idx_snapshots_watch_url
        ON snapshots(watch_id, url, fetched_at DESC);
    CREATE TABLE IF NOT EXISTS alerts (
        id                 TEXT PRIMARY KEY,
        watch_id           TEXT NOT NULL,
        watch_name         TEXT NOT NULL DEFAULT '',
        source_url         TEXT NOT NULL DEFAULT '',
        urgency            TEXT NOT NULL,
        urgency_rank       INTEGER NOT NULL DEFAULT 0,
        title              TEXT NOT NULL,
        summary            TEXT NOT NULL DEFAULT '',
        why_it_matters     TEXT NOT NULL DEFAULT '',
        recommended_action TEXT NOT NULL DEFAULT '',
        evidence           TEXT NOT NULL DEFAULT '[]',
        mode               TEXT NOT NULL DEFAULT 'heuristic',
        tokens_used        INTEGER NOT NULL DEFAULT 0,
        channels           TEXT NOT NULL DEFAULT '{}',
        created_at         TEXT NOT NULL
    );
    CREATE INDEX IF NOT EXISTS idx_alerts_created ON alerts(created_at DESC);
    CREATE INDEX IF NOT EXISTS idx_alerts_watch ON alerts(watch_id, created_at DESC);
    CREATE TABLE IF NOT EXISTS runs (
        id           TEXT PRIMARY KEY,
        watch_id     TEXT NOT NULL,
        url          TEXT NOT NULL DEFAULT '',
        status       TEXT NOT NULL,
        l1_changed   INTEGER NOT NULL DEFAULT 0,
        l2_invoked   INTEGER NOT NULL DEFAULT 0,
        change_ratio REAL NOT NULL DEFAULT 0,
        tokens_used  INTEGER NOT NULL DEFAULT 0,
        tokens_saved INTEGER NOT NULL DEFAULT 0,
        duration_ms  INTEGER NOT NULL DEFAULT 0,
        error        TEXT,
        alert_id     TEXT,
        started_at   TEXT NOT NULL,
        finished_at  TEXT
    );
    CREATE INDEX IF NOT EXISTS idx_runs_started ON runs(started_at DESC);
    CREATE INDEX IF NOT EXISTS idx_runs_watch ON runs(watch_id, started_at DESC);
    """,
]


def _dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, default=str)


def _loads(value: str | None, default: Any) -> Any:
    if not value:
        return default
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return default


class Storage:
    """Thread-safe SQLite store. Use ``":memory:"`` for ephemeral/test databases."""

    def __init__(self, path: str | Path | None = None) -> None:
        if path is None:
            path = default_db_path()
        self.path = str(path)
        if self.path != ":memory:":
            resolved = Path(self.path).expanduser()
            resolved.parent.mkdir(parents=True, exist_ok=True)
            self.path = str(resolved)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(self.path, check_same_thread=False, timeout=30)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            if self.path != ":memory:":
                self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA foreign_keys=ON")
            self._conn.execute("PRAGMA synchronous=NORMAL")
            self._migrate()

    # ------------------------------------------------------------------ infra
    def _migrate(self) -> None:
        current = self._conn.execute("PRAGMA user_version").fetchone()[0]
        for version, script in enumerate(MIGRATIONS, start=1):
            if version > current:
                self._conn.executescript(script)
                self._conn.execute(f"PRAGMA user_version = {version}")
        self._conn.commit()

    @property
    def schema_version(self) -> int:
        with self._lock:
            return int(self._conn.execute("PRAGMA user_version").fetchone()[0])

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def __enter__(self) -> "Storage":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def _execute(self, sql: str, params: Iterable[Any] = ()) -> sqlite3.Cursor:
        with self._lock:
            cur = self._conn.execute(sql, tuple(params))
            self._conn.commit()
            return cur

    def _query(self, sql: str, params: Iterable[Any] = ()) -> list[sqlite3.Row]:
        with self._lock:
            return self._conn.execute(sql, tuple(params)).fetchall()

    # ---------------------------------------------------------------- watches
    @staticmethod
    def _watch_from_row(row: sqlite3.Row) -> WatchSpec:
        return WatchSpec(
            id=row["id"],
            name=row["name"],
            prompt=row["prompt"],
            urls=_loads(row["urls"], []),
            source_type=row["source_type"],
            interval_seconds=row["interval_seconds"],
            channels=_loads(row["channels"], []),
            enabled=bool(row["enabled"]),
            tags=_loads(row["tags"], []),
            keywords=_loads(row["keywords"], []),
            min_urgency=row["min_urgency"],
            headers=_loads(row["headers"], {}),
            created_at=from_iso(row["created_at"]) or utcnow(),
            updated_at=from_iso(row["updated_at"]) or utcnow(),
            last_checked_at=from_iso(row["last_checked_at"]),
        )

    def save_watch(self, watch: WatchSpec) -> WatchSpec:
        """Insert or replace a watch (upsert by id)."""
        self._execute(
            """
            INSERT INTO watches (id, name, prompt, urls, source_type, interval_seconds, channels,
                                 enabled, tags, keywords, min_urgency, headers, created_at,
                                 updated_at, last_checked_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                name=excluded.name, prompt=excluded.prompt, urls=excluded.urls,
                source_type=excluded.source_type, interval_seconds=excluded.interval_seconds,
                channels=excluded.channels, enabled=excluded.enabled, tags=excluded.tags,
                keywords=excluded.keywords, min_urgency=excluded.min_urgency,
                headers=excluded.headers, updated_at=excluded.updated_at,
                last_checked_at=excluded.last_checked_at
            """,
            (
                watch.id,
                watch.name,
                watch.prompt,
                _dumps(watch.urls),
                watch.source_type.value,
                watch.interval_seconds,
                _dumps(watch.channels),
                int(watch.enabled),
                _dumps(watch.tags),
                _dumps(watch.keywords),
                watch.min_urgency.value,
                _dumps(watch.headers),
                to_iso(watch.created_at),
                to_iso(watch.updated_at),
                to_iso(watch.last_checked_at),
            ),
        )
        return watch

    add_watch = save_watch

    def update_watch(self, watch_id: str, **changes: Any) -> WatchSpec:
        watch = self.get_watch(watch_id)
        if watch is None:
            raise WatchNotFoundError(watch_id)
        data = watch.model_dump()
        data.update(changes)
        data["updated_at"] = utcnow()
        updated = WatchSpec.model_validate(data)
        return self.save_watch(updated)

    def get_watch(self, watch_id: str) -> WatchSpec | None:
        rows = self._query("SELECT * FROM watches WHERE id = ?", (watch_id,))
        return self._watch_from_row(rows[0]) if rows else None

    def resolve_watch(self, id_or_prefix: str) -> WatchSpec:
        """Find a watch by exact id, unique id prefix, or exact (case-insensitive) name."""
        exact = self.get_watch(id_or_prefix)
        if exact:
            return exact
        rows = self._query(
            "SELECT * FROM watches WHERE id LIKE ? ESCAPE '\\'",
            (id_or_prefix.replace("%", r"\%").replace("_", r"\_") + "%",),
        )
        if len(rows) == 1:
            return self._watch_from_row(rows[0])
        if len(rows) > 1:
            raise AmbiguousWatchIdError(
                f"'{id_or_prefix}' matches {len(rows)} watches: " + ", ".join(r["id"] for r in rows)
            )
        rows = self._query("SELECT * FROM watches WHERE lower(name) = lower(?)", (id_or_prefix,))
        if len(rows) == 1:
            return self._watch_from_row(rows[0])
        raise WatchNotFoundError(f"No watch matches '{id_or_prefix}'")

    def list_watches(self, enabled_only: bool = False) -> list[WatchSpec]:
        sql = "SELECT * FROM watches"
        if enabled_only:
            sql += " WHERE enabled = 1"
        sql += " ORDER BY created_at ASC"
        return [self._watch_from_row(r) for r in self._query(sql)]

    def delete_watch(self, watch_id: str) -> bool:
        with self._lock:
            cur = self._conn.execute("DELETE FROM watches WHERE id = ?", (watch_id,))
            self._conn.execute("DELETE FROM snapshots WHERE watch_id = ?", (watch_id,))
            self._conn.execute("DELETE FROM runs WHERE watch_id = ?", (watch_id,))
            self._conn.commit()
            return cur.rowcount > 0

    def touch_watch(self, watch_id: str, when: datetime | None = None) -> None:
        self._execute(
            "UPDATE watches SET last_checked_at = ? WHERE id = ?",
            (to_iso(when or utcnow()), watch_id),
        )

    def alert_counts(self) -> dict[str, int]:
        rows = self._query("SELECT watch_id, COUNT(*) AS n FROM alerts GROUP BY watch_id")
        return {r["watch_id"]: int(r["n"]) for r in rows}

    # -------------------------------------------------------------- snapshots
    @staticmethod
    def _snapshot_from_row(row: sqlite3.Row) -> Snapshot:
        return Snapshot(
            id=row["id"],
            watch_id=row["watch_id"],
            url=row["url"],
            content_hash=row["content_hash"],
            raw_excerpt=row["raw_excerpt"],
            normalized_text=row["normalized_text"],
            metadata=_loads(row["metadata"], {}),
            fetched_at=from_iso(row["fetched_at"]) or utcnow(),
        )

    def save_snapshot(self, snapshot: Snapshot) -> Snapshot:
        self._execute(
            """
            INSERT OR REPLACE INTO snapshots
                (id, watch_id, url, content_hash, raw_excerpt, normalized_text, metadata, fetched_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                snapshot.id,
                snapshot.watch_id,
                snapshot.url,
                snapshot.content_hash,
                snapshot.raw_excerpt,
                snapshot.normalized_text,
                _dumps(snapshot.metadata),
                to_iso(snapshot.fetched_at),
            ),
        )
        return snapshot

    def get_latest_snapshot(self, watch_id: str, url: str) -> Snapshot | None:
        rows = self._query(
            """SELECT * FROM snapshots WHERE watch_id = ? AND url = ?
               ORDER BY fetched_at DESC, rowid DESC LIMIT 1""",
            (watch_id, url),
        )
        return self._snapshot_from_row(rows[0]) if rows else None

    def list_snapshots(self, watch_id: str, url: str | None = None, limit: int = 20) -> list[Snapshot]:
        if url:
            rows = self._query(
                """SELECT * FROM snapshots WHERE watch_id = ? AND url = ?
                   ORDER BY fetched_at DESC, rowid DESC LIMIT ?""",
                (watch_id, url, limit),
            )
        else:
            rows = self._query(
                "SELECT * FROM snapshots WHERE watch_id = ? ORDER BY fetched_at DESC, rowid DESC LIMIT ?",
                (watch_id, limit),
            )
        return [self._snapshot_from_row(r) for r in rows]

    def prune_snapshots(self, watch_id: str, url: str, keep: int = 30) -> int:
        cur = self._execute(
            """
            DELETE FROM snapshots WHERE watch_id = ? AND url = ? AND id NOT IN (
                SELECT id FROM snapshots WHERE watch_id = ? AND url = ?
                ORDER BY fetched_at DESC, rowid DESC LIMIT ?
            )
            """,
            (watch_id, url, watch_id, url, keep),
        )
        return cur.rowcount

    # ----------------------------------------------------------------- alerts
    @staticmethod
    def _alert_from_row(row: sqlite3.Row) -> AlertRecord:
        return AlertRecord(
            id=row["id"],
            watch_id=row["watch_id"],
            watch_name=row["watch_name"],
            source_url=row["source_url"],
            urgency=row["urgency"],
            title=row["title"],
            summary=row["summary"],
            why_it_matters=row["why_it_matters"],
            recommended_action=row["recommended_action"],
            evidence=_loads(row["evidence"], []),
            mode=row["mode"] if row["mode"] in ("llm", "heuristic") else "heuristic",
            tokens_used=row["tokens_used"],
            channels=_loads(row["channels"], {}),
            created_at=from_iso(row["created_at"]) or utcnow(),
        )

    def add_alert(self, alert: AlertRecord) -> AlertRecord:
        self._execute(
            """
            INSERT OR REPLACE INTO alerts
                (id, watch_id, watch_name, source_url, urgency, urgency_rank, title, summary,
                 why_it_matters, recommended_action, evidence, mode, tokens_used, channels, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                alert.id,
                alert.watch_id,
                alert.watch_name,
                alert.source_url,
                alert.urgency.value,
                alert.urgency.rank,
                alert.title,
                alert.summary,
                alert.why_it_matters,
                alert.recommended_action,
                _dumps(alert.evidence),
                alert.mode,
                alert.tokens_used,
                _dumps(alert.channels),
                to_iso(alert.created_at),
            ),
        )
        return alert

    def update_alert_channels(self, alert_id: str, channels: dict[str, str]) -> None:
        self._execute("UPDATE alerts SET channels = ? WHERE id = ?", (_dumps(channels), alert_id))

    def get_alert(self, alert_id: str) -> AlertRecord | None:
        rows = self._query("SELECT * FROM alerts WHERE id = ?", (alert_id,))
        return self._alert_from_row(rows[0]) if rows else None

    def list_alerts(
        self,
        limit: int = 20,
        *,
        watch_id: str | None = None,
        min_urgency: Urgency | str | None = None,
        offset: int = 0,
    ) -> list[AlertRecord]:
        clauses: list[str] = []
        params: list[Any] = []
        if watch_id:
            clauses.append("watch_id = ?")
            params.append(watch_id)
        if min_urgency:
            clauses.append("urgency_rank >= ?")
            params.append(Urgency.parse(min_urgency).rank)
        sql = "SELECT * FROM alerts"
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY created_at DESC, rowid DESC LIMIT ? OFFSET ?"
        params.extend([max(1, int(limit)), max(0, int(offset))])
        return [self._alert_from_row(r) for r in self._query(sql, params)]

    def delete_alert(self, alert_id: str) -> bool:
        return self._execute("DELETE FROM alerts WHERE id = ?", (alert_id,)).rowcount > 0

    # ------------------------------------------------------------------- runs
    @staticmethod
    def _run_from_row(row: sqlite3.Row) -> RunLog:
        return RunLog(
            id=row["id"],
            watch_id=row["watch_id"],
            url=row["url"],
            status=row["status"],
            l1_changed=bool(row["l1_changed"]),
            l2_invoked=bool(row["l2_invoked"]),
            change_ratio=row["change_ratio"],
            tokens_used=row["tokens_used"],
            tokens_saved=row["tokens_saved"],
            duration_ms=row["duration_ms"],
            error=row["error"],
            alert_id=row["alert_id"],
            started_at=from_iso(row["started_at"]) or utcnow(),
            finished_at=from_iso(row["finished_at"]),
        )

    def add_run(self, run: RunLog) -> RunLog:
        self._execute(
            """
            INSERT OR REPLACE INTO runs
                (id, watch_id, url, status, l1_changed, l2_invoked, change_ratio, tokens_used,
                 tokens_saved, duration_ms, error, alert_id, started_at, finished_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                run.id,
                run.watch_id,
                run.url,
                run.status,
                int(run.l1_changed),
                int(run.l2_invoked),
                float(run.change_ratio),
                run.tokens_used,
                run.tokens_saved,
                run.duration_ms,
                run.error,
                run.alert_id,
                to_iso(run.started_at),
                to_iso(run.finished_at),
            ),
        )
        return run

    def list_runs(self, limit: int = 50, *, watch_id: str | None = None) -> list[RunLog]:
        if watch_id:
            rows = self._query(
                "SELECT * FROM runs WHERE watch_id = ? ORDER BY started_at DESC, rowid DESC LIMIT ?",
                (watch_id, limit),
            )
        else:
            rows = self._query("SELECT * FROM runs ORDER BY started_at DESC, rowid DESC LIMIT ?", (limit,))
        return [self._run_from_row(r) for r in rows]

    # ------------------------------------------------------------------ stats
    def get_stats(self) -> dict[str, Any]:
        """KPIs for the status screen / dashboard."""
        w = self._query(
            "SELECT COUNT(*) AS total, COALESCE(SUM(enabled), 0) AS active FROM watches"
        )[0]
        r = self._query(
            """
            SELECT
                COUNT(*)                                                   AS total_checks,
                COALESCE(SUM(CASE WHEN status = 'no_change' THEN 1 END), 0) AS l1_skips,
                COALESCE(SUM(CASE WHEN status = 'baseline' THEN 1 END), 0)  AS baselines,
                COALESCE(SUM(l1_changed), 0)                                AS l1_passes,
                COALESCE(SUM(l2_invoked), 0)                                AS l2_invocations,
                COALESCE(SUM(CASE WHEN status = 'suppressed' THEN 1 END), 0) AS l2_suppressed,
                COALESCE(SUM(CASE WHEN status = 'error' THEN 1 END), 0)     AS errors,
                COALESCE(SUM(tokens_used), 0)                               AS tokens_used,
                COALESCE(SUM(tokens_saved), 0)                              AS tokens_saved,
                MAX(started_at)                                             AS last_run_at
            FROM runs
            """
        )[0]
        a = self._query("SELECT COUNT(*) AS n FROM alerts")[0]
        by_urgency = {
            row["urgency"]: int(row["n"])
            for row in self._query("SELECT urgency, COUNT(*) AS n FROM alerts GROUP BY urgency")
        }
        snaps = self._query("SELECT COUNT(*) AS n FROM snapshots")[0]
        total_checks = int(r["total_checks"])
        comparable = total_checks - int(r["baselines"]) - int(r["errors"])
        return {
            "total_watches": int(w["total"]),
            "active_watches": int(w["active"]),
            "total_checks": total_checks,
            "l1_skips": int(r["l1_skips"]),
            "l1_passes": int(r["l1_passes"]),
            "l2_invocations": int(r["l2_invocations"]),
            "l2_suppressed": int(r["l2_suppressed"]),
            "alerts_triggered": int(a["n"]),
            "alerts_by_urgency": by_urgency,
            "errors": int(r["errors"]),
            "tokens_used": int(r["tokens_used"]),
            "estimated_tokens_saved": int(r["tokens_saved"]),
            "noise_filter_rate": (int(r["l1_skips"]) / comparable) if comparable > 0 else 0.0,
            "snapshots": int(snaps["n"]),
            "last_run_at": r["last_run_at"],
        }

    def iter_all_watches_for_export(self) -> Iterator[dict[str, Any]]:
        for watch in self.list_watches():
            yield watch.model_dump(
                mode="json",
                exclude={"created_at", "updated_at", "last_checked_at"},
            )
