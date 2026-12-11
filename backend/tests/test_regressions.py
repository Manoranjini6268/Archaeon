"""Regression tests for defects found during end-to-end QA."""

from __future__ import annotations

import subprocess
import time

import pytest
from fastapi.testclient import TestClient

from archaeon.api import create_app
from archaeon.gitio import GitRepository
from archaeon.indexing.ingest import IndexOptions, index_repository
from archaeon.services import compare, evidence, history
from archaeon.services.common import NotFound, resolve_revision
from archaeon.storage import connect

BODY = "    total = 0\n    for v in values:\n        total += v * {k}\n    return total + {k}\n"


def wait_job(client, job_id, timeout=60):
    deadline = time.time() + timeout
    while time.time() < deadline:
        job = client.get(f"/api/jobs/{job_id}").json()
        if job["status"] not in ("queued", "running"):
            return job
        time.sleep(0.1)
    raise AssertionError("job did not finish")


def _index(conn, path, **opts):
    return index_repository(conn, path, IndexOptions(max_commits=None, **opts)).repository_id


@pytest.fixture
def rename_history(repo_builder, tmp_path):
    """add_item is renamed in one commit and its body changed in a later one."""
    rb = repo_builder
    rb.write("shop/__init__.py", "")
    rb.write("shop/cart.py", "def add_item(values):\n" + BODY.format(k=1))
    rb.write("shop/report.py", "import json\n\n\ndef dump(x):\n    return json.dumps(x)\n")
    c1 = rb.commit("Initial cart")
    rb.write("shop/cart.py", "def put_item(values):\n" + BODY.format(k=1))
    c2 = rb.commit("Rename add_item to put_item")
    rb.write("shop/cart.py", "def put_item(values):\n" + BODY.format(k=2))
    rb.move("shop/report.py", "shop/reporting.py")
    c3 = rb.commit("Double put_item and rename report module")
    rb.git("branch", "feature/limits", c2)
    conn = connect(tmp_path / "r.sqlite3")
    return rb, conn, _index(conn, rb.path), (c1, c2, c3)


def test_compare_relation_and_commit_counts(rename_history):
    _, conn, rid, (c1, _c2, c3) = rename_history
    same = compare.compare(conn, rid, c3, c3)
    assert same["relation"] == "same" and same["commits_between"] == 0
    forward = compare.compare(conn, rid, c1, c3)
    backward = compare.compare(conn, rid, c3, c1)
    assert forward["relation"] == "ancestor" and backward["relation"] == "descendant"
    assert forward["commits_between"] == backward["commits_between"] == 2


def test_compare_pairs_rename_then_modify_through_lineage(rename_history):
    _, conn, rid, (c1, _c2, c3) = rename_history
    result = compare.compare(conn, rid, c1, c3)
    pairs = {
        (c["base"]["local_name"], c["head"]["local_name"]): c["status"] for c in result["changed"]
    }
    assert pairs.get(("add_item", "put_item")) == "renamed"
    assert not any(s["local_name"] == "put_item" for s in result["added"])
    assert not any(s["local_name"] == "add_item" for s in result["removed"])
    # The module rename must not show up as a removed + added import edge.
    assert not [e for e in result["edges_removed"] if "json" in e["target"]]


def test_resolve_revision_accepts_git_expressions(rename_history):
    _, conn, rid, (_c1, c2, c3) = rename_history
    assert resolve_revision(conn, rid, "HEAD~1") == c2
    assert resolve_revision(conn, rid, "feature/limits") == c2
    assert resolve_revision(conn, rid, "HEAD^{commit}") == c3
    for bad in ("--output=x", "HEAD:shop/cart.py", "x" * 300):
        with pytest.raises(NotFound):
            resolve_revision(conn, rid, bad)


def test_who_and_when_questions_lead_with_commit_facts(rename_history):
    _, conn, rid, (_c1, c2, _c3) = rename_history
    answer = evidence.answer_question(conn, rid, "When was add_item renamed to put_item?")
    first = answer["answer"].splitlines()[0]
    assert c2[:12] in first and "Fixture Author" in first and "2024-01-01" in first
    assert answer["claims"][0]["kind"] == "observed"


def test_api_validation_and_slash_refs(rename_history, tmp_path):
    rb, _conn, _rid, (_c1, c2, _c3) = rename_history
    client = TestClient(create_app(tmp_path / "api.sqlite3"))
    for path in ("", "   ", "shop"):
        assert client.post("/api/repositories/import", json={"path": path}).status_code == 400
    sub = client.post("/api/repositories/import", json={"path": str(rb.path / "shop")})
    assert sub.status_code == 200
    root = client.post("/api/repositories/import", json={"path": str(rb.path)})
    assert sub.json()["repository"]["id"] == root.json()["repository"]["id"]
    assert client.post("/api/jobs/9999/cancel").status_code == 404

    rid = root.json()["repository"]["id"]
    job = client.post(f"/api/repositories/{rid}/index", json={})
    assert wait_job(client, job.json()["job_id"])["status"] == "done"
    detail = client.get("/api/commits/feature/limits", params={"repository_id": rid})
    assert detail.status_code == 200 and detail.json()["sha"] == c2
    assert client.get("/api/commits/HEAD~1", params={"repository_id": rid}).json()["sha"] == c2
    assert client.delete(f"/api/repositories/{rid}").status_code == 200
    assert client.get(f"/api/repositories/{rid}").status_code == 404


def test_subdirectory_resolves_to_repository_root(repo_builder):
    repo_builder.write("pkg/a.py", "x = 1\n")
    repo_builder.commit("init")
    assert GitRepository(repo_builder.path / "pkg").path == repo_builder.path.resolve()


def test_empty_repository_is_not_reported_as_complete(repo_builder, tmp_path):
    conn = connect(tmp_path / "e.sqlite3")
    rid = _index(conn, repo_builder.path)
    ov = history.overview(conn, rid)
    assert ov["coverage_complete"] is False and ov["coverage_notes"]


def test_listing_hides_commits_orphaned_by_history_rewrite(rename_history):
    rb, conn, rid, (_c1, c2, c3) = rename_history
    rb.git("reset", "-q", "--hard", c2)
    rb.write("shop/new.py", "def fresh():\n    return 1\n")
    c4 = rb.commit("Diverge")
    _index(conn, rb.path)
    listed = [c["sha"] for c in history.list_commits(conn, rid)["commits"]]
    assert c4 in listed and c3 not in listed
    assert all(h["path"] != "shop/reporting.py" for h in history.hotspots(conn, rid))


def test_shallow_clone_marks_boundary_and_rebuilds_when_deepened(rename_history, tmp_path):
    rb, _conn, _rid, (c1, _c2, _c3) = rename_history
    clone = tmp_path / "shallow"
    subprocess.run(
        ["git", "clone", "-q", "--depth", "1", rb.path.resolve().as_uri(), str(clone)], check=True
    )
    conn = connect(tmp_path / "s.sqlite3")
    rid = _index(conn, clone)
    ov = history.overview(conn, rid)
    assert ov["commits"]["boundary"] == 1 and not ov["coverage_complete"]
    match = history.find_symbol(conn, rid, None, "put_item")[0]
    assert history.lineage(conn, rid, match["version_id"])["truncated"]

    subprocess.run(["git", "-C", str(clone), "fetch", "-q", "--unshallow"], check=True)
    stats = index_repository(conn, clone, IndexOptions(max_commits=None))
    assert stats.rebuilt
    match = history.find_symbol(conn, rid, None, "put_item")[0]
    lin = history.lineage(conn, rid, match["version_id"])
    assert lin["introduced_in"][0]["first_commit"] == c1
