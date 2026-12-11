"""Background indexing jobs with progress, cancellation and persisted status."""

from __future__ import annotations

import contextlib
import json
import threading
from dataclasses import asdict

from archaeon.gitio import GitError
from archaeon.indexing.ingest import IndexCancelled, IndexOptions, index_repository
from archaeon.remote import RemoteError
from archaeon.services.common import get_repo
from archaeon.services.remotes import FetchPlan, run_fetch
from archaeon.storage.db import Database, transaction, utcnow


class JobManager:
    def __init__(self, db: Database):
        self.db = db
        self._cancel: dict[int, threading.Event] = {}
        self._threads: dict[int, threading.Thread] = {}
        self._repo_locks: dict[int, threading.Lock] = {}
        self._lock = threading.Lock()
        self._recover()

    def _recover(self) -> None:
        conn = self.db.conn()
        with transaction(conn):
            conn.execute(
                "UPDATE index_jobs SET status = 'failed', message = 'server restarted during job', "
                "finished_at = ? WHERE status IN ('queued', 'running')",
                (utcnow(),),
            )

    def submit(
        self,
        repository_id: int,
        options: IndexOptions,
        fetch: FetchPlan | None = None,
        trigger: str = "manual",
    ) -> int:
        """Queue an index job; with ``fetch`` the branches are downloaded first.

        ``trigger`` ("manual" or "auto") is kept with the job's options for display.
        """
        conn = self.db.conn()
        repo = get_repo(conn, repository_id)
        with self._lock:
            active = conn.execute(
                "SELECT id FROM index_jobs WHERE repository_id = ? AND status IN ('queued', 'running')",
                (repository_id,),
            ).fetchone()
            if active:
                return int(active[0])
            with transaction(conn):
                cur = conn.execute(
                    "INSERT INTO index_jobs(repository_id, status, options, created_at) VALUES (?, 'queued', ?, ?)",
                    (
                        repository_id,
                        json.dumps(json.loads(options.to_json()) | {"trigger": trigger}),
                        utcnow(),
                    ),
                )
            job_id = int(cur.lastrowid or 0)
            event = threading.Event()
            self._cancel[job_id] = event
            lock = self._repo_locks.setdefault(repository_id, threading.Lock())
            thread = threading.Thread(
                target=self._run,
                args=(job_id, repo.path, options, event, lock, fetch),
                daemon=True,
            )
            self._threads[job_id] = thread
            thread.start()
        return job_id

    def _run(
        self,
        job_id: int,
        path: str,
        options: IndexOptions,
        cancel: threading.Event,
        lock: threading.Lock,
        fetch: FetchPlan | None = None,
    ) -> None:
        conn = self.db.new_connection()
        # Status updates use their own connection so progress is visible while the
        # indexer holds a write transaction open for a batch of commits.
        status_conn = self.db.new_connection()

        def update(**fields: object) -> None:
            cols = ", ".join(f"{k} = ?" for k in fields)
            with transaction(status_conn):
                status_conn.execute(
                    f"UPDATE index_jobs SET {cols} WHERE id = ?", (*fields.values(), job_id)
                )

        def progress(done: int, total: int, msg: str) -> None:
            update(done=done, total=total, message=msg)

        with lock:
            update(status="running", started_at=utcnow())
            try:
                if fetch is not None:
                    names = ", ".join(fetch.branches)
                    update(done=0, total=100, message=f"downloading {names}")
                    run_fetch(
                        path,
                        fetch,
                        lambda pct, msg: update(done=pct, total=100, message=msg),
                        cancel.is_set,
                    )
                    if cancel.is_set():
                        raise IndexCancelled("cancelled during download")
                stats = index_repository(conn, path, options, progress, cancel.is_set)
            except RemoteError as exc:
                if cancel.is_set():
                    update(
                        status="cancelled",
                        message="cancelled during download",
                        finished_at=utcnow(),
                    )
                else:
                    update(status="failed", message=str(exc), finished_at=utcnow())
            except IndexCancelled as exc:
                update(status="cancelled", message=str(exc), finished_at=utcnow())
            except (GitError, OSError, ValueError) as exc:
                update(
                    status="failed", message=f"{type(exc).__name__}: {exc}", finished_at=utcnow()
                )
            except Exception as exc:  # surface unexpected failures on the job, not the server
                update(
                    status="failed",
                    message=f"internal error: {type(exc).__name__}: {exc}",
                    finished_at=utcnow(),
                )
            else:
                update(status="done", message=json.dumps(asdict(stats)), finished_at=utcnow())
            finally:
                conn.close()
                status_conn.close()
                self._cancel.pop(job_id, None)

    def cancel(self, job_id: int) -> bool:
        event = self._cancel.get(job_id)
        if event is None:
            return False
        event.set()
        return True

    def stop_repository(self, repository_id: int, timeout: float = 30.0) -> bool:
        """Cancel this repository's active jobs and wait for them; True when none remain."""
        conn = self.db.conn()
        active = [
            int(r[0])
            for r in conn.execute(
                "SELECT id FROM index_jobs WHERE repository_id = ? AND status IN ('queued', 'running')",
                (repository_id,),
            )
        ]
        for job_id in active:
            self.cancel(job_id)
        for job_id in active:
            thread = self._threads.get(job_id)
            if thread is not None:
                thread.join(timeout)
                if thread.is_alive():
                    return False
        return True

    def get(self, job_id: int) -> dict | None:
        row = self.db.conn().execute("SELECT * FROM index_jobs WHERE id = ?", (job_id,)).fetchone()
        if row is None:
            return None
        job = dict(row)
        job["options"] = json.loads(job["options"] or "{}")
        if job["status"] == "done" and job["message"]:
            with contextlib.suppress(json.JSONDecodeError):
                job["stats"] = json.loads(job["message"])
        return job

    def wait(self, job_id: int, timeout: float | None = None) -> None:
        thread = self._threads.get(job_id)
        if thread is not None:
            thread.join(timeout)
