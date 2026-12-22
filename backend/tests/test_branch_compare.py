"""Comparing a branch with main from their merge base (three-dot compare)."""

from __future__ import annotations

import time

import pytest
from fastapi.testclient import TestClient

from archaeon.api import create_app
from archaeon.indexing.ingest import IndexOptions, index_repository
from archaeon.services import compare, export
from archaeon.services.common import BadRequest
from archaeon.storage import connect


@pytest.fixture
def diverged(repo_builder, tmp_path):
    """main and feature both moved on after the feature branch was cut."""
    rb = repo_builder
    rb.write("app/core.py", "def core():\n    return 1\n")
    fork = rb.commit("Initial")
    rb.git("checkout", "-q", "-b", "feature")
    rb.write("app/core.py", "def core():\n    return 1 + 1\n")
    f1 = rb.commit("Tweak core on feature")
    rb.write("app/feature.py", "def feat():\n    return 'f'\n")
    f2 = rb.commit("Add feature module")
    rb.git("checkout", "-q", "main")
    rb.write("app/mainline.py", "def mainline():\n    return 'm'\n")
    m1 = rb.commit("Add mainline module")
    conn = connect(tmp_path / "bc.sqlite3")
    stats = index_repository(
        conn,
        rb.path,
        IndexOptions(max_commits=None, revisions=["refs/heads/main", "refs/heads/feature"]),
    )
    return conn, stats.repository_id, rb, {"fork": fork, "f1": f1, "f2": f2, "m1": m1}


def _wait(client, job_id, timeout=60):
    deadline = time.time() + timeout
    while time.time() < deadline:
        job = client.get(f"/api/jobs/{job_id}").json()
        if job["status"] not in ("queued", "running"):
            return job
        time.sleep(0.1)
    raise AssertionError("job did not finish")


def _names(symbols):
    return {s["qualified_name"] for s in symbols}


def test_direct_compare_mixes_in_main_changes(diverged):
    conn, rid, _, shas = diverged
    r = compare.compare(conn, rid, "main", "feature")
    assert r["mode"] == "direct" and r["merge_base"] is None
    assert r["relation"] == "diverged"
    assert r["diff_base"]["sha"] == shas["m1"]
    # main's new function looks "removed" when diffing the two tips directly.
    assert "app.mainline.mainline" in _names(r["removed"])


def test_merge_base_compare_shows_only_branch_changes(diverged):
    conn, rid, _, shas = diverged
    r = compare.compare(conn, rid, "main", "feature", mode="merge_base")
    assert r["merge_base"] == shas["fork"]
    assert r["base"]["sha"] == shas["m1"]  # A is still main's tip
    assert r["diff_base"]["sha"] == shas["fork"]
    assert (r["ahead"], r["behind"]) == (2, 1)
    assert [c["sha"] for c in r["commits"]] == [shas["f2"], shas["f1"]]
    assert r["commits_between"] == 2 and not r["commits_truncated"]
    assert _names(r["added"]) == {"app.feature.feat"}
    assert r["removed"] == []
    assert {c["head"]["qualified_name"] for c in r["changed"]} == {"app.core.core"}
    paths = {f["new_path"] or f["old_path"] for f in r["file_changes"]}
    assert paths == {"app/core.py", "app/feature.py"}


def test_merge_base_when_branch_is_behind(diverged):
    conn, rid, _, shas = diverged
    # Comparing main's own ancestor against main: nothing on the head side.
    r = compare.compare(conn, rid, "main", shas["fork"], mode="merge_base")
    assert r["merge_base"] == shas["fork"]
    assert r["commits"] == [] and r["added"] == [] and r["changed"] == []


def test_unknown_mode_rejected(diverged):
    conn, rid, _, _ = diverged
    with pytest.raises(BadRequest):
        compare.compare(conn, rid, "main", "feature", mode="sideways")


def test_export_markdown_lists_commits(diverged):
    conn, rid, _, shas = diverged
    md = export.to_markdown(
        export.build_dossier(
            conn,
            rid,
            {"kind": "compare", "base": "main", "head": "feature", "mode": "merge_base"},
        )
    )
    assert "merge base" in md and "## Commits" in md
    commits = md.split("## Commits", 1)[1].split("\n## ", 1)[0]
    assert "Add feature module" in commits and "Tweak core on feature" in commits
    assert "Add mainline module" not in commits


def test_api_compare_merge_base(diverged, tmp_path):
    _, _, rb, shas = diverged
    client = TestClient(create_app(tmp_path / "api.sqlite3"))
    rid = client.post("/api/repositories/import", json={"path": str(rb.path)}).json()["repository"][
        "id"
    ]
    revs = ["refs/heads/main", "refs/heads/feature"]
    client.patch(f"/api/repositories/{rid}/settings", json={"revisions": revs})
    job = client.post(f"/api/repositories/{rid}/index").json()["job_id"]
    assert _wait(client, job)["status"] == "done"
    body = {"repository_id": rid, "base": "main", "head": "feature", "mode": "merge_base"}
    res = client.post("/api/compare", json=body)
    assert res.status_code == 200, res.text
    data = res.json()
    assert data["merge_base"] == shas["fork"]
    assert [c["subject"] for c in data["commits"]] == [
        "Add feature module",
        "Tweak core on feature",
    ]
    bad = client.post("/api/compare", json=body | {"mode": "nope"})
    assert bad.status_code == 422
