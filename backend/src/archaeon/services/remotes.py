"""Import repositories from a URL: preview branches, register a managed copy, plan fetches."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from pathlib import Path

from archaeon.gitio import GitRepository
from archaeon.indexing.ingest import register_repository
from archaeon.remote import (
    RemoteError,
    RemoteURL,
    ensure_bare_clone,
    fetch_branches,
    github_size_kb,
    list_remote_branches,
    managed_path,
    parse_remote_url,
    set_head,
)
from archaeon.services.common import BadRequest, RepoInfo, get_repo, web_base_url
from archaeon.storage.db import transaction, utcnow

LARGE_REPO_KB = 500 * 1024  # warn above ~500 MB


@dataclass(frozen=True, slots=True)
class FetchPlan:
    """Branches to download before an index job runs on a managed repository."""

    url: str
    branches: tuple[str, ...]
    head: str | None


def _existing(conn: sqlite3.Connection, remote: RemoteURL) -> list[dict]:
    """Repositories already imported for the same remote (managed or a local clone)."""
    out = []
    for row in conn.execute("SELECT id, name, path, origin, source_url FROM repositories"):
        same_source = row["source_url"] == remote.url
        same_web = remote.web_url is not None and (
            (web_base_url(row["origin"]) or "").lower() == remote.web_url.lower()
        )
        if same_source or same_web:
            out.append(
                {
                    "id": row["id"],
                    "name": row["name"],
                    "path": row["path"],
                    "managed": row["source_url"] is not None,
                }
            )
    return out


def preview(conn: sqlite3.Connection, url: str, *, check_size: bool = True) -> dict:
    """Branch list for a URL, without downloading any history."""
    remote = parse_remote_url(url)
    info = list_remote_branches(remote)
    if not info["branches"]:
        raise RemoteError("the repository has no branches yet")
    size_kb = github_size_kb(remote) if check_size else None
    return {
        "url": remote.url,
        "web_url": remote.web_url,
        "name": remote.name,
        "host": remote.host,
        "default_branch": info["default_branch"],
        "branches": [{"name": b.name, "sha": b.sha} for b in info["branches"]],
        "size_kb": size_kb,
        "large": bool(size_kb and size_kb > LARGE_REPO_KB),
        "existing": _existing(conn, remote),
    }


def import_remote(
    conn: sqlite3.Connection,
    url: str,
    branches: list[str],
    clones: Path,
    *,
    default_branch: str | None = None,
    max_commits: int | None = None,
) -> tuple[int, FetchPlan]:
    """Register (or reuse) the managed copy for ``url`` and save the branch selection."""
    remote = parse_remote_url(url)
    names = list(dict.fromkeys(b.strip() for b in branches if b.strip()))
    if not names:
        raise BadRequest("choose at least one branch")
    path = managed_path(clones, remote)
    ensure_bare_clone(path, remote)
    rid = register_repository(conn, GitRepository(path), source_url=remote.url, name=remote.name)
    repo = get_repo(conn, rid)
    settings = repo.settings | {"revisions": [f"refs/heads/{b}" for b in names]}
    if default_branch:
        settings["default_branch"] = default_branch
    if max_commits is not None:
        settings["max_commits"] = max_commits
    with transaction(conn):
        conn.execute(
            "UPDATE repositories SET settings = ?, updated_at = ? WHERE id = ?",
            (json.dumps(settings), utcnow(), rid),
        )
    head = default_branch if default_branch in names else names[0]
    return rid, FetchPlan(url=remote.url, branches=tuple(names), head=head)


def plan_for(repo: RepoInfo, revisions: list[str]) -> FetchPlan | None:
    """Branches a managed repository must download before indexing ``revisions``."""
    if not repo.source_url:
        return None
    default = repo.settings.get("default_branch")
    names: list[str] = []
    for rev in revisions:
        if rev == "HEAD" and default:
            names.append(default)
        elif rev.startswith("refs/heads/"):
            names.append(rev.removeprefix("refs/heads/"))
    names = list(dict.fromkeys(names))
    if not names:
        return None  # revisions are already-downloaded commits; nothing to fetch
    head = default if default in names else names[0]
    return FetchPlan(url=repo.source_url, branches=tuple(names), head=head)


def run_fetch(path: str | Path, plan: FetchPlan, progress=None, should_cancel=None) -> None:
    remote = parse_remote_url(plan.url)
    target = Path(path)
    ensure_bare_clone(target, remote)
    fetch_branches(target, remote, list(plan.branches), progress, should_cancel)
    if plan.head:
        set_head(target, plan.head)


def remote_branches(conn: sqlite3.Connection, rid: int) -> dict:
    """Branch list for a managed repository: what the remote has now, and what is indexed."""
    repo = get_repo(conn, rid)
    if not repo.source_url:
        raise BadRequest("repository was not imported from a URL")
    info = list_remote_branches(parse_remote_url(repo.source_url))
    indexed = {
        r[0] for r in conn.execute("SELECT sha FROM commits WHERE repository_id = ?", (rid,))
    }
    default = info["default_branch"] or repo.settings.get("default_branch")
    return {
        "head": f"refs/heads/{default}" if default else None,
        "branches": [
            {
                "ref": f"refs/heads/{b.name}",
                "name": b.name,
                "kind": "branch",
                "sha": b.sha,
                "current": b.name == default,
                "indexed": b.sha in indexed,
            }
            for b in info["branches"]
        ],
        "remote": True,
    }
