"""Choosing which branches an index job walks."""

from __future__ import annotations

import time

from fastapi.testclient import TestClient

from archaeon.api import create_app


def _wait(client, job_id, timeout=60):
    deadline = time.time() + timeout
    while time.time() < deadline:
        job = client.get(f"/api/jobs/{job_id}").json()
        if job["status"] not in ("queued", "running"):
            return job
        time.sleep(0.1)
    raise AssertionError("job did not finish")


def test_branch_picker_indexes_selected_branches(repo_builder, tmp_path):
    rb = repo_builder
    rb.write("app/core.py", "def core():\n    return 1\n")
    rb.commit("Initial")
    rb.git("checkout", "-q", "-b", "feature/extra")
    rb.write("app/extra.py", "def extra():\n    return 2\n")
    extra = rb.commit("Add extra")
    rb.git("checkout", "-q", "main")

    client = TestClient(create_app(tmp_path / "b.sqlite3"))
    rid = client.post("/api/repositories/import", json={"path": str(rb.path)}).json()["repository"][
        "id"
    ]

    listed = client.get(f"/api/repositories/{rid}/branches").json()
    assert listed["head"] == "refs/heads/main"
    by_name = {b["name"]: b for b in listed["branches"]}
    assert by_name["main"]["current"] and not by_name["feature/extra"]["current"]
    assert not by_name["feature/extra"]["indexed"]

    # Default: only the checked-out branch.
    job = client.post(f"/api/repositories/{rid}/index").json()["job_id"]
    assert _wait(client, job)["status"] == "done"
    assert extra not in {
        c["sha"]
        for c in client.get("/api/commits", params={"repository_id": rid}).json()["commits"]
    }

    # Saved branch selection is used by a plain "index new commits" request.
    revs = ["refs/heads/main", "refs/heads/feature/extra"]
    saved = client.patch(f"/api/repositories/{rid}/settings", json={"revisions": revs})
    assert saved.status_code == 200 and saved.json()["settings"]["revisions"] == revs
    job = client.post(f"/api/repositories/{rid}/index").json()["job_id"]
    assert _wait(client, job)["status"] == "done"
    assert client.get(f"/api/commits/{extra}", params={"repository_id": rid}).status_code == 200
    listed = client.get(f"/api/repositories/{rid}/branches").json()
    assert all(b["indexed"] for b in listed["branches"])

    # A branch deleted since it was saved is rejected up front, not in the job.
    rb.git("branch", "-q", "-D", "feature/extra")
    gone = client.post(f"/api/repositories/{rid}/index")
    assert gone.status_code == 400 and "feature/extra" in gone.json()["detail"]


def test_revision_lists_are_validated(repo_builder, tmp_path):
    rb = repo_builder
    rb.write("a.py", "x = 1\n")
    rb.commit("Initial")
    client = TestClient(create_app(tmp_path / "v.sqlite3"))
    rid = client.post("/api/repositories/import", json={"path": str(rb.path)}).json()["repository"][
        "id"
    ]
    for bad in ([], ["--all"], ["has space"], ["x" * 300]):
        assert (
            client.patch(f"/api/repositories/{rid}/settings", json={"revisions": bad}).status_code
            == 422
        ), bad
        assert (
            client.post(f"/api/repositories/{rid}/index", json={"revisions": bad}).status_code
            == 422
        ), bad
