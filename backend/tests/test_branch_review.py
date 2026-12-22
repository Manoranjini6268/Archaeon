"""Branch review: checklist, full-file diffs, merge bases after merges, branch summaries."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from archaeon.api import create_app
from archaeon.indexing.ingest import IndexOptions, index_repository
from archaeon.services import branch_summary, compare, export, history
from archaeon.services.common import BadRequest, NotFound
from archaeon.storage import connect

API_V1 = "def handle(x):\n    return x\n\n\ndef legacy():\n    return 0\n"
API_V2 = "def handle(x, y):\n    return x + y\n"
API_V3 = "import json\n\n\ndef handle(x, y):\n    return json.dumps(x + y)\n"
API_V4 = "import json\n\n\ndef handle(x, y):\n    # Use the sum because callers pass pairs.\n    return json.dumps(x + y)\n"


@pytest.fixture
def review_repo(repo_builder, tmp_path):
    rb = repo_builder
    rb.write("app/api.py", API_V1)
    rb.write("config.yaml", "mode: fast\n")
    fork = rb.commit("Initial")
    rb.git("checkout", "-q", "-b", "feature")
    rb.write("app/api.py", API_V2)
    rb.commit("Take a second argument in handle")
    rb.write("app/api.py", API_V3)
    rb.write("config.yaml", "mode: safe\n")
    rb.commit("Serialize handle output")
    rb.git("checkout", "-q", "main")
    rb.write("app/other.py", "def other():\n    return 1\n")
    m1 = rb.commit("Add other")
    rb.git("checkout", "-q", "feature")
    rb.git("merge", "-q", "--no-edit", "main")
    merge = rb.git("rev-parse", "HEAD").strip()
    rb.write("app/api.py", API_V4)
    f3 = rb.commit("Document handle because callers were confused")
    rb.git("checkout", "-q", "main")
    db = tmp_path / "review.sqlite3"
    conn = connect(db)
    stats = index_repository(
        conn,
        rb.path,
        IndexOptions(max_commits=None, revisions=["refs/heads/main", "refs/heads/feature"]),
    )
    return conn, stats.repository_id, db, {"fork": fork, "m1": m1, "merge": merge, "f3": f3}


def test_merge_base_follows_a_merge_from_main(review_repo):
    conn, rid, _, shas = review_repo
    r = compare.compare(conn, rid, "main", "feature", mode="merge_base")
    # main was merged into the branch, so the merge base is main's tip, not the fork.
    assert r["merge_base"] == shas["m1"]
    assert r["behind"] == 0
    assert "app.other.other" not in {s["qualified_name"] for s in r["added"]}
    # The merge commit and the branch's own commits are listed; main's commit is not.
    listed = {c["sha"] for c in r["commits"]}
    assert shas["merge"] in listed and shas["f3"] in listed and shas["m1"] not in listed


def test_review_checklist(review_repo):
    conn, rid, _, _ = review_repo
    review = compare.compare(conn, rid, "main", "feature", mode="merge_base")["review"]
    assert [s["qualified_name"] for s in review["removed_public"]] == ["app.api.legacy"]
    sig = review["signature_changes"]
    assert [s["qualified_name"] for s in sig] == ["app.api.handle"]
    assert "x, y" in sig[0]["after"] and "x, y" not in sig[0]["before"]
    assert any(e["target"] == "json" for e in review["new_imports"])
    assert review["hot_files"] == [{"path": "app/api.py", "commits": 3}]


def test_export_has_review_checklist(review_repo):
    conn, rid, _, _ = review_repo
    md = export.to_markdown(
        export.build_dossier(
            conn,
            rid,
            {"kind": "compare", "base": "main", "head": "feature", "mode": "merge_base"},
        )
    )
    section = md.split("## Review checklist", 1)[1]
    assert "- [ ] Public function removed: `app.api.legacy`" in section
    assert "Signature changed: `app.api.handle`" in section
    assert "Hotspot: `app/api.py` changed in 3" in section


def test_file_diff_covers_unparsed_added_and_missing_files(review_repo):
    conn, rid, _, shas = review_repo
    d = history.file_diff(conn, rid, shas["fork"], "feature", "config.yaml", "config.yaml")
    assert d["a"]["content"] == "mode: fast\n" and d["b"]["content"] == "mode: safe\n"
    added = history.file_diff(conn, rid, shas["fork"], "main", None, "app/other.py")
    assert added["a"] is None and "def other" in added["b"]["content"]
    with pytest.raises(NotFound):
        history.file_diff(conn, rid, shas["fork"], "main", None, "nope.txt")
    with pytest.raises(BadRequest):
        history.file_diff(conn, rid, shas["fork"], "main", None, None)


def test_branch_summary(review_repo):
    conn, rid, _, shas = review_repo
    # The workbench passes SHAs; the summary still names the branches.
    main_sha = conn.execute(
        "SELECT sha FROM refs WHERE repository_id = ? AND name = 'refs/heads/main'", (rid,)
    ).fetchone()[0]
    s = branch_summary.summarize_branch(conn, rid, main_sha, "feature")
    assert s["question"] == "What does feature change compared with main?"
    assert s["status"] == "documented"  # one commit message states a reason
    labels = {e["label"] for e in s["evidence"]}
    assert all(set(c["evidence"]) <= labels for c in s["claims"])
    assert any(c["kind"] == "documented" and "because" in c["text"] for c in s["claims"])
    pr = s["pr_description"]
    assert pr.startswith("## feature → main")
    assert "Serialize handle output" in pr and "Add other" not in pr
    assert "Removes public `app.api.legacy`" in pr
    assert s["compare"]["merge_base"] == shas["m1"]


def test_branch_summary_with_nothing_new(review_repo):
    conn, rid, _, _ = review_repo
    s = branch_summary.summarize_branch(conn, rid, "feature", "main")
    assert s["status"] == "no_evidence" and s["claims"] == []


def test_api_file_diff_and_branch_summary(review_repo):
    _, rid, db, shas = review_repo
    client = TestClient(create_app(db))
    res = client.get(
        "/api/file-diff",
        params={
            "repository_id": rid,
            "base": shas["fork"],
            "head": "feature",
            "new_path": "config.yaml",
            "old_path": "config.yaml",
        },
    )
    assert res.status_code == 200 and res.json()["b"]["content"] == "mode: safe\n"
    res = client.post(
        "/api/branch-summary", json={"repository_id": rid, "base": "main", "head": "feature"}
    )
    assert res.status_code == 200, res.text
    assert res.json()["kind"] == "branch_summary"
