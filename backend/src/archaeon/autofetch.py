"""Optional automatic fetch-and-index on a per-repository interval.

A repository opts in with the ``auto_fetch_minutes`` setting. While ``archaeon serve`` is
running, a background thread checks every ``tick`` seconds and queues the same job as
"Fetch and index new commits" (downloaded repositories are fetched first; local folders
are only re-indexed). Any index job, manual or automatic, restarts the interval, and a
repository whose job is still queued or running is skipped.
"""

from __future__ import annotations

import json
import sqlite3
import threading
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from archaeon.storage.db import Database, transaction

DEFAULT_MINUTES = 30
MIN_MINUTES = 5
MAX_MINUTES = 7 * 24 * 60

StartIndex = Callable[[sqlite3.Connection, int], int]


def _parse(ts: str | None) -> datetime | None:
    if not ts:
        return None
    parsed = datetime.fromisoformat(ts)
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _iso(ts: datetime | None) -> str | None:
    return ts.replace(microsecond=0).isoformat() if ts else None


def interval(settings: dict) -> int:
    """Minutes between automatic runs, 0 when switched off."""
    minutes = settings.get("auto_fetch_minutes") or 0
    return int(minutes) if minutes >= MIN_MINUTES else 0


def status(conn: sqlite3.Connection, rid: int, settings: dict, error: str | None = None) -> dict:
    """What the Index settings page shows: interval, last automatic run and next run."""
    minutes = interval(settings)
    last_auto = conn.execute(
        """
        SELECT id, status, created_at, finished_at, message FROM index_jobs
        WHERE repository_id = ? AND json_extract(options, '$.trigger') = 'auto'
        ORDER BY id DESC LIMIT 1
        """,
        (rid,),
    ).fetchone()
    next_run = None
    if minutes:
        base = _base_time(conn, rid, settings)
        next_run = _iso(base + timedelta(minutes=minutes)) if base else None
    return {
        "minutes": minutes,
        "enabled": bool(minutes),
        "last_run": dict(last_auto) if last_auto else None,
        "next_run": next_run,
        "last_error": error,
    }


def _base_time(conn: sqlite3.Connection, rid: int, settings: dict) -> datetime | None:
    """The later of: when auto-fetch was switched on, and the latest index job."""
    row = conn.execute(
        "SELECT MAX(created_at) FROM index_jobs WHERE repository_id = ?", (rid,)
    ).fetchone()
    times = [t for t in (_parse(settings.get("auto_fetch_since")), _parse(row[0])) if t]
    return max(times) if times else None


class AutoFetcher:
    def __init__(self, db: Database, start_index: StartIndex, tick: float = 30.0):
        self.db = db
        self.start_index = start_index
        self.tick = tick
        self.errors: dict[int, str] = {}
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread is None:
            self._thread = threading.Thread(target=self._loop, name="auto-fetch", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=5)
            self._thread = None

    def _loop(self) -> None:
        while not self._stop.wait(self.tick):
            try:
                self.run_due()
            except Exception as exc:  # keep the scheduler alive whatever one pass hits
                self.errors[0] = f"{type(exc).__name__}: {exc}"

    def run_due(self, now: datetime | None = None) -> list[int]:
        """Queue a job for every repository whose interval has passed; return job ids."""
        now = now or datetime.now(UTC)
        conn = self.db.new_connection()
        started = []
        try:
            for rid, raw in conn.execute("SELECT id, settings FROM repositories").fetchall():
                settings = json.loads(raw or "{}")
                minutes = interval(settings)
                if not minutes:
                    continue
                base = _base_time(conn, rid, settings)
                if base is not None and now < base + timedelta(minutes=minutes):
                    continue
                active = conn.execute(
                    "SELECT 1 FROM index_jobs WHERE repository_id = ? "
                    "AND status IN ('queued', 'running')",
                    (rid,),
                ).fetchone()
                if active:
                    continue
                try:
                    started.append(self.start_index(conn, rid))
                    self.errors.pop(rid, None)
                except Exception as exc:
                    # e.g. a chosen branch was deleted: report it and try again next interval
                    self.errors[rid] = str(getattr(exc, "detail", exc))
                    _touch(conn, rid, settings, now)
        finally:
            conn.close()
        return started


def _touch(conn: sqlite3.Connection, rid: int, settings: dict, now: datetime) -> None:
    """Restart the interval after a run that could not start, so it is not retried every tick."""
    settings = settings | {"auto_fetch_since": _iso(now)}
    with transaction(conn):
        conn.execute(
            "UPDATE repositories SET settings = ? WHERE id = ?", (json.dumps(settings), rid)
        )
