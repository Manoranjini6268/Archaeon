from __future__ import annotations

import json
import time

from fastapi.testclient import TestClient
from typer.testing import CliRunner

from archaeon.api import create_app
from archaeon.cli import app as cli_app


def wait_job(client, job_id, timeout=60):
    deadline = time.time() + timeout
    while time.time() < deadline:
        job = client.get(f"/api/jobs/{job_id}").json()
        if job["status"] in ("done", "failed", "cancelled"):
            return job
        time.sleep(0.1)
    raise AssertionError("job did not finish")


def test_api_end_to_end(sample_history, tmp_path):
    rb, (c1, c2, c3, c4) = sample_history
    client = TestClient(create_app(tmp_path / "api.sqlite3"))
    assert client.get("/api/health").json()["status"] == "ok"

    bad = client.post("/api/repositories/import", json={"path": str(tmp_path / "missing")})
    assert bad.status_code == 400

    resp = client.post("/api/repositories/import", json={"path": str(rb.path), "index": True})
    assert resp.status_code == 200, resp.text
    rid = resp.json()["repository"]["id"]
    job = wait_job(client, resp.json()["job_id"])
    assert job["status"] == "done", job
    assert job["stats"]["commits_indexed"] == 4

    ov = client.get(f"/api/repositories/{rid}").json()
    assert ov["commits"]["indexed"] == 4 and ov["head"] == c4

    commits = client.get("/api/commits", params={"repository_id": rid}).json()
    assert commits["total"] == 4
    detail = client.get(f"/api/commits/{c3[:10]}", params={"repository_id": rid}).json()
    assert any(s["kind"] == "moved" for s in detail["symbol_changes"])

    syms = client.get("/api/symbols", params={"repository_id": rid, "q": "validate"}).json()
    vid = syms["symbols"][0]["version_id"]
    lin = client.get(f"/api/symbols/{vid}/lineage", params={"repository_id": rid}).json()
    assert lin["introduced_in"][0]["first_commit"] == c1

    g = client.get("/api/graph", params={"repository_id": rid, "root": vid, "depth": 2}).json()
    assert g["nodes"] and g["edges"]

    old_file = client.get(
        "/api/file", params={"repository_id": rid, "revision": c1, "path": "app/auth.py"}
    )
    assert old_file.status_code == 200 and "def helper" in old_file.json()["content"]
    missing = client.get(
        "/api/file", params={"repository_id": rid, "revision": c4, "path": "app/auth.py"}
    )
    assert missing.status_code == 404

    cmp = client.post("/api/compare", json={"repository_id": rid, "base": c1, "head": c4}).json()
    assert cmp["summary"]["moved"] >= 1

    s = client.post("/api/search", json={"repository_id": rid, "query": "cache"}).json()
    assert s["results"]

    q = client.post(
        "/api/questions",
        json={"repository_id": rid, "question": "Why was strict mode added to validate?"},
    ).json()
    assert q["status"] == "documented"

    md = client.post(
        "/api/export",
        json={
            "repository_id": rid,
            "kind": "question",
            "format": "markdown",
            "question": "Why strict validate?",
        },
    )
    assert md.headers["content-type"].startswith("text/markdown")
    js = client.post(
        "/api/export", json={"repository_id": rid, "kind": "compare", "base": c1, "head": c4}
    )
    assert json.loads(js.text)["schema"] == "archaeon.dossier/v1"

    settings = client.patch(f"/api/repositories/{rid}/settings", json={"max_commits": 50}).json()
    assert settings["settings"]["max_commits"] == 50
    again = client.post(f"/api/repositories/{rid}/index")
    assert wait_job(client, again.json()["job_id"])["stats"]["commits_skipped"] == 4


def test_api_rejects_foreign_host(tmp_path):
    client = TestClient(create_app(tmp_path / "api.sqlite3"))
    resp = client.get("/api/health", headers={"Host": "evil.example.com"})
    assert resp.status_code == 403
    assert client.get("/api/health", headers={"Host": "127.0.0.1:8765"}).status_code == 200
    assert client.get("/api/health", headers={"Host": "[::1]:8765"}).status_code == 200


def test_cli_flow(sample_history, tmp_path):
    rb, (c1, c2, c3, c4) = sample_history
    db = str(tmp_path / "cli.sqlite3")
    runner = CliRunner()
    res = runner.invoke(cli_app, ["index", str(rb.path), "--max-commits", "0", "--db", db])
    assert res.exit_code == 0, res.output
    assert "4 commits indexed" in res.output

    res = runner.invoke(cli_app, ["history", "validate", "--repo", str(rb.path), "--db", db])
    assert res.exit_code == 0, res.output
    assert "introduced" in res.output and "file_renamed" in res.output

    res = runner.invoke(
        cli_app,
        [
            "ask",
            "Why was strict mode added?",
            "--symbol",
            "validate",
            "--repo",
            str(rb.path),
            "--db",
            db,
        ],
    )
    assert res.exit_code == 0, res.output
    assert "cache poisoning" in res.output

    out = tmp_path / "dossier.md"
    res = runner.invoke(
        cli_app,
        [
            "export",
            "Why was strict mode added?",
            "--repo",
            str(rb.path),
            "--db",
            db,
            "--out",
            str(out),
        ],
    )
    assert res.exit_code == 0, res.output
    assert "Archaeon dossier" in out.read_text(encoding="utf-8")

    res = runner.invoke(cli_app, ["compare", c1, c4, "--repo", str(rb.path), "--db", db])
    assert res.exit_code == 0 and "moved" in res.output

    res = runner.invoke(cli_app, ["history", "nope", "--repo", str(rb.path), "--db", db])
    assert res.exit_code == 1
