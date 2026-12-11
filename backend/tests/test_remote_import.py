"""Importing a repository from a URL: branch preview, managed clone, updates, removal."""

from __future__ import annotations

import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from archaeon.api import create_app
from archaeon.remote import (
    RemoteError,
    clones_root,
    friendly_error,
    looks_like_url,
    managed_path,
    parse_remote_url,
    remove_clone,
)


def _wait(client, job_id, timeout=60):
    deadline = time.time() + timeout
    while time.time() < deadline:
        job = client.get(f"/api/jobs/{job_id}").json()
        if job["status"] not in ("queued", "running"):
            return job
        time.sleep(0.1)
    raise AssertionError("job did not finish")


@pytest.fixture
def remote(repo_builder, monkeypatch, tmp_path):
    """A repository reachable through a file:// URL, with two branches."""
    monkeypatch.setenv("ARCHAEON_ALLOW_FILE_REMOTES", "1")
    monkeypatch.setenv("ARCHAEON_CLONES", str(tmp_path / "clones"))
    rb = repo_builder
    rb.write("app/core.py", "def core():\n    return 1\n")
    rb.commit("Initial")
    rb.write("app/core.py", "def core():\n    return 2\n")
    rb.commit("Return two\n\nBecause one was off by one.")
    rb.git("checkout", "-q", "-b", "feature/extra")
    rb.write("app/extra.py", "def extra():\n    return 3\n")
    extra = rb.commit("Add extra")
    rb.git("checkout", "-q", "main")
    return rb, rb.path.resolve().as_uri(), extra


@pytest.mark.parametrize(
    ("raw", "url", "path"),
    [
        ("https://github.com/owner/repo", "https://github.com/owner/repo.git", "owner/repo"),
        ("https://github.com/owner/repo.git/", "https://github.com/owner/repo.git", "owner/repo"),
        ("github.com/owner/repo", "https://github.com/owner/repo.git", "owner/repo"),
        ("git@github.com:owner/repo.git", "git@github.com:owner/repo.git", "owner/repo"),
        (
            "https://gitlab.com/group/sub/proj",
            "https://gitlab.com/group/sub/proj.git",
            "group/sub/proj",
        ),
        ("ssh://git@host.example:2222/a/b.git", "ssh://git@host.example:2222/a/b.git", "a/b"),
    ],
)
def test_parse_remote_url_accepts_common_forms(raw, url, path):
    parsed = parse_remote_url(raw)
    assert parsed.url == url and parsed.path == path
    assert looks_like_url(raw)


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "http://github.com/owner/repo",
        "https://ghp_secret@github.com/owner/repo",
        "https://user:pass@github.com/owner/repo",
        "ext::sh -c id",
        "-uexploit",
        "file:///tmp/repo",
        "https://github.com/owner/.hidden",
        "C:\\code\\repo",
    ],
)
def test_parse_remote_url_rejects_unsafe_or_invalid(raw, monkeypatch):
    monkeypatch.delenv("ARCHAEON_ALLOW_FILE_REMOTES", raising=False)
    with pytest.raises(RemoteError):
        parse_remote_url(raw)


def test_credentials_are_never_echoed_in_errors():
    msg = friendly_error(
        "remote: Repository not found.\nfatal: repository not found", "https://h/a/b.git"
    )
    assert "private" in msg and "git ls-remote https://h/a/b.git" in msg


def test_managed_paths_stay_inside_the_clones_folder(tmp_path):
    root = tmp_path / "clones"
    path = managed_path(root, parse_remote_url("https://github.com/owner/repo"))
    assert path == (root / "github.com" / "owner" / "repo.git").resolve()
    with pytest.raises(RemoteError):
        remove_clone(tmp_path / "elsewhere", root)


def test_clones_live_next_to_the_database(tmp_path, monkeypatch):
    monkeypatch.delenv("ARCHAEON_CLONES", raising=False)
    assert clones_root(tmp_path / "db" / "a.sqlite3") == (tmp_path / "db" / "clones").resolve()


def test_preview_lists_branches_without_downloading(remote, tmp_path):
    _rb, url, extra = remote
    client = TestClient(create_app(tmp_path / "p.sqlite3"))
    resp = client.post("/api/remote/branches", json={"url": url})
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["default_branch"] == "main"
    assert [b["name"] for b in data["branches"]] == ["main", "feature/extra"]
    assert {b["name"]: b["sha"] for b in data["branches"]}["feature/extra"] == extra
    assert not (tmp_path / "clones").exists()
    bad = client.post("/api/remote/branches", json={"url": "https://ghp_x@github.com/a/b"})
    assert bad.status_code == 400


def test_import_url_downloads_selected_branches_and_indexes(remote, tmp_path):
    rb, url, extra = remote
    client = TestClient(create_app(tmp_path / "i.sqlite3"))
    resp = client.post(
        "/api/repositories/import-url",
        json={"url": url, "branches": ["main"], "default_branch": "main"},
    )
    assert resp.status_code == 200, resp.text
    repo = resp.json()["repository"]
    assert repo["managed"] and repo["source_url"] == url
    assert Path(repo["path"]).is_relative_to((tmp_path / "clones").resolve())
    job = _wait(client, resp.json()["job_id"])
    assert job["status"] == "done", job
    assert job["stats"]["commits_indexed"] == 2
    rid = repo["id"]

    # Only the chosen branch was downloaded; the other is offered for later.
    branches = client.get(f"/api/repositories/{rid}/branches").json()
    assert branches["remote"]
    state = {b["name"]: b for b in branches["branches"]}
    assert state["main"]["indexed"] and state["main"]["current"]
    assert not state["feature/extra"]["indexed"]
    assert client.get(f"/api/commits/{extra}", params={"repository_id": rid}).status_code == 404

    # Picking the second branch later fetches and indexes only its new commits.
    job = client.post(
        f"/api/repositories/{rid}/index",
        json={"revisions": ["refs/heads/main", "refs/heads/feature/extra"]},
    ).json()["job_id"]
    stats = _wait(client, job)["stats"]
    assert stats["commits_indexed"] == 1 and stats["commits_skipped"] == 2

    # New upstream commits arrive on the next run.
    rb.write("app/core.py", "def core():\n    return 4\n")
    rb.commit("Return four")
    job = client.post(f"/api/repositories/{rid}/index").json()["job_id"]
    assert _wait(client, job)["stats"]["commits_indexed"] == 1

    # Importing the same URL again reuses the repository instead of duplicating it.
    preview = client.post("/api/remote/branches", json={"url": url}).json()
    assert [e["id"] for e in preview["existing"]] == [rid]
    again = client.post(
        "/api/repositories/import-url", json={"url": url, "branches": ["main"], "index": False}
    )
    assert again.json()["repository"]["id"] == rid


def test_unknown_branch_fails_the_job_with_a_clear_message(remote, tmp_path):
    _rb, url, _extra = remote
    client = TestClient(create_app(tmp_path / "u.sqlite3"))
    resp = client.post("/api/repositories/import-url", json={"url": url, "branches": ["nope"]})
    job = _wait(client, resp.json()["job_id"])
    assert job["status"] == "failed" and "no longer exists" in job["message"]


def test_deleting_a_downloaded_repository_removes_its_clone(remote, tmp_path):
    rb, url, _extra = remote
    client = TestClient(create_app(tmp_path / "d.sqlite3"))
    resp = client.post(
        "/api/repositories/import-url", json={"url": url, "branches": ["main"]}
    ).json()
    _wait(client, resp["job_id"])
    clone = Path(resp["repository"]["path"])
    assert clone.exists()
    out = client.delete(f"/api/repositories/{resp['repository']['id']}").json()
    assert out["removed_clone"] and not clone.exists()
    assert rb.path.exists()  # the source repository is never touched

    local = client.post("/api/repositories/import", json={"path": str(rb.path)}).json()
    gone = client.delete(f"/api/repositories/{local['repository']['id']}").json()
    assert not gone["removed_clone"] and rb.path.exists()


def test_cli_indexes_a_url_and_accepts_it_as_repo(remote, tmp_path):
    from typer.testing import CliRunner

    from archaeon.cli import app as cli_app

    _rb, url, _extra = remote
    db = str(tmp_path / "cli.sqlite3")
    runner = CliRunner()
    listed = runner.invoke(cli_app, ["branches", url, "--db", db])
    assert listed.exit_code == 0, listed.output
    assert "main  (default)" in listed.output and "feature/extra" in listed.output
    out = runner.invoke(cli_app, ["index", url, "--rev", "feature/extra", "--db", db])
    assert out.exit_code == 0, out.output
    assert "3 commits indexed" in out.output
    commits = runner.invoke(cli_app, ["commits", "-r", url, "--db", db])
    assert commits.exit_code == 0 and "Add extra" in commits.output


def test_cli_progress_without_a_terminal_prints_plain_lines(capsys, monkeypatch):
    from archaeon import cli

    monkeypatch.setattr(cli.sys.stderr, "isatty", lambda: False, raising=False)
    live = cli._Progress()
    for pct in (0, 50, 100):
        live.show(f"downloading: receiving objects {pct}%", phase="downloading: receiving objects")
    live.show("download complete", phase="download complete")
    live.show("[3/3] indexed abc")
    live.end()
    err = capsys.readouterr().err
    assert "\r" not in err
    assert err.splitlines() == [
        "downloading: receiving objects 0%",
        "download complete",
        "[3/3] indexed abc",
    ]
