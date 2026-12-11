"""Automatic fetch-and-index on a per-repository interval."""

from __future__ import annotations

import time
from datetime import UTC, datetime, timedelta

from fastapi.testclient import TestClient

from archaeon import autofetch
from archaeon.api import create_app


def _wait(client, job_id, timeout=60):
    deadline = time.time() + timeout
    while time.time() < deadline:
        job = client.get(f"/api/jobs/{job_id}").json()
        if job["status"] not in ("queued", "running"):
            return job
        time.sleep(0.1)
    raise AssertionError("job did not finish")


def _later(minutes):
    return datetime.now(UTC) + timedelta(minutes=minutes)


def test_interval_is_off_unless_at_least_five_minutes():
    assert autofetch.interval({}) == 0
    assert autofetch.interval({"auto_fetch_minutes": 0}) == 0
    assert autofetch.interval({"auto_fetch_minutes": 3}) == 0
    assert autofetch.interval({"auto_fetch_minutes": 30}) == 30


def test_downloaded_repository_fetches_new_commits_on_its_interval(remote, tmp_path):
    rb, url, _extra = remote
    app = create_app(tmp_path / "a.sqlite3")
    client = TestClient(app)  # not entered: the timer thread stays off, run_due drives it
    fetcher = app.state.autofetch
    resp = client.post(
        "/api/repositories/import-url",
        json={"url": url, "branches": ["main"], "default_branch": "main"},
    )
    rid = resp.json()["repository"]["id"]
    _wait(client, resp.json()["job_id"])

    # Off by default: nothing runs however much time passes.
    assert fetcher.run_due(_later(600)) == []
    off = client.get(f"/api/repositories/{rid}/auto-fetch").json()
    assert off == {
        "minutes": 0,
        "enabled": False,
        "last_run": None,
        "next_run": None,
        "last_error": None,
    }

    bad = client.patch(f"/api/repositories/{rid}/settings", json={"auto_fetch_minutes": 2})
    assert bad.status_code == 400
    on = client.patch(f"/api/repositories/{rid}/settings", json={"auto_fetch_minutes": 30})
    assert on.status_code == 200
    status = client.get(f"/api/repositories/{rid}/auto-fetch").json()
    assert status["enabled"] and status["minutes"] == 30 and status["next_run"]

    # Not due before the interval has passed since it was switched on.
    assert fetcher.run_due(_later(20)) == []

    rb.write("app/core.py", "def core():\n    return 5\n")
    rb.commit("Return five")
    [job_id] = fetcher.run_due(_later(31))
    job = _wait(client, job_id)
    assert job["status"] == "done", job
    assert job["options"]["trigger"] == "auto"
    assert job["stats"]["commits_indexed"] == 1  # the new upstream commit was fetched

    status = client.get(f"/api/repositories/{rid}/auto-fetch").json()
    assert status["last_run"]["id"] == job_id and status["last_run"]["status"] == "done"
    next_run = datetime.fromisoformat(status["next_run"])
    assert next_run == datetime.fromisoformat(job["created_at"]) + timedelta(minutes=30)

    # Any index job restarts the interval, so a manual run postpones the next automatic one.
    manual = client.post(f"/api/repositories/{rid}/index").json()["job_id"]
    _wait(client, manual)
    assert fetcher.run_due(_later(20)) == []

    # Switching it off stops it.
    client.patch(f"/api/repositories/{rid}/settings", json={"auto_fetch_minutes": 0})
    assert fetcher.run_due(_later(600)) == []


def test_skips_a_repository_with_a_job_in_progress(sample_history, tmp_path):
    rb, _shas = sample_history
    app = create_app(tmp_path / "b.sqlite3")
    client = TestClient(app)
    resp = client.post("/api/repositories/import", json={"path": str(rb.path), "index": True})
    rid = resp.json()["repository"]["id"]
    _wait(client, resp.json()["job_id"])
    client.patch(f"/api/repositories/{rid}/settings", json={"auto_fetch_minutes": 5})
    conn = app.state.db.new_connection()
    with conn:
        conn.execute(
            "INSERT INTO index_jobs(repository_id, status, options, created_at) "
            "VALUES (?, 'running', '{}', '2000-01-01T00:00:00+00:00')",
            (rid,),
        )
    assert app.state.autofetch.run_due(_later(60)) == []
    conn.close()


def test_local_folder_is_reindexed_and_a_failure_is_reported(sample_history, tmp_path):
    rb, _shas = sample_history
    app = create_app(tmp_path / "c.sqlite3")
    client = TestClient(app)
    fetcher = app.state.autofetch
    resp = client.post("/api/repositories/import", json={"path": str(rb.path), "index": True})
    rid = resp.json()["repository"]["id"]
    _wait(client, resp.json()["job_id"])
    client.patch(f"/api/repositories/{rid}/settings", json={"auto_fetch_minutes": 10})

    rb.write("app/new.py", "def fresh():\n    return 1\n")
    rb.commit("Add fresh")
    [job_id] = fetcher.run_due(_later(11))
    assert _wait(client, job_id)["stats"]["commits_indexed"] == 1

    # A chosen branch that no longer exists: no job, the reason is shown, and the
    # interval restarts so it is not retried on every check.
    client.patch(f"/api/repositories/{rid}/settings", json={"revisions": ["refs/heads/gone"]})
    assert fetcher.run_due(_later(30)) == []
    status = client.get(f"/api/repositories/{rid}/auto-fetch").json()
    assert "unknown revision" in status["last_error"]
    assert fetcher.run_due(_later(35)) == []


def test_timer_runs_while_the_server_is_up(sample_history, tmp_path, monkeypatch):
    import json

    monkeypatch.setenv("ARCHAEON_AUTO_FETCH_TICK", "0.1")
    rb, _shas = sample_history
    app = create_app(tmp_path / "d.sqlite3")
    with TestClient(app) as client:  # entering runs the server lifespan, which starts the timer
        resp = client.post("/api/repositories/import", json={"path": str(rb.path), "index": True})
        rid = resp.json()["repository"]["id"]
        _wait(client, resp.json()["job_id"])
        # Pretend it was switched on, and last indexed, more than an interval ago.
        conn = app.state.db.new_connection()
        with conn:
            conn.execute("UPDATE index_jobs SET created_at = '2000-01-01T00:00:00+00:00'")
            settings = {"auto_fetch_minutes": 5, "auto_fetch_since": "2000-01-01T00:00:00+00:00"}
            conn.execute(
                "UPDATE repositories SET settings = ? WHERE id = ?", (json.dumps(settings), rid)
            )
        conn.close()
        deadline = time.time() + 20
        while time.time() < deadline:
            last = client.get(f"/api/repositories/{rid}/auto-fetch").json()["last_run"]
            if last and last["status"] == "done":
                break
            time.sleep(0.1)
        else:
            raise AssertionError("the timer did not run")
    assert app.state.autofetch._thread is None  # stopped with the server
