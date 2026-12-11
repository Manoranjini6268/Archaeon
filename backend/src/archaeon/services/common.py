"""Shared lookups: repositories, revisions, ancestry, snapshots and permalinks."""

from __future__ import annotations

import contextlib
import json
import re
import sqlite3
from dataclasses import dataclass
from functools import lru_cache

from archaeon.gitio import GitError, GitRepository


class NotFound(LookupError):
    """A repository, revision, symbol or evidence item does not exist."""


class BadRequest(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class RepoInfo:
    id: int
    path: str
    name: str
    origin: str | None
    fingerprint: str
    is_shallow: bool
    head_ref: str | None
    settings: dict
    source_url: str | None = None  # set for repositories downloaded from a URL

    @property
    def web_base(self) -> str | None:
        return web_base_url(self.origin)

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "path": self.path,
            "name": self.name,
            "origin": self.origin,
            "fingerprint": self.fingerprint,
            "is_shallow": self.is_shallow,
            "head_ref": self.head_ref,
            "web_base": self.web_base,
            "settings": self.settings,
            "source_url": self.source_url,
            "managed": self.source_url is not None,
        }


_GITHUB_SSH = re.compile(r"^git@([\w.-]+):([\w.-]+)/([\w.-]+?)(?:\.git)?/?$")
_HTTPS = re.compile(r"^https?://(?:[^@/]+@)?([\w.-]+)/([\w.-]+)/([\w.-]+?)(?:\.git)?/?$")


def web_base_url(origin: str | None) -> str | None:
    """Return https://host/owner/repo for GitHub/GitLab-style remotes (credentials dropped)."""
    if not origin:
        return None
    for pattern in (_GITHUB_SSH, _HTTPS):
        m = pattern.match(origin.strip())
        if m:
            host, owner, repo = m.groups()
            return f"https://{host}/{owner}/{repo}"
    return None


def blob_permalink(
    repo: RepoInfo, sha: str, path: str, start: int | None = None, end: int | None = None
) -> str | None:
    base = repo.web_base
    if base is None:
        return None
    sep = "/-/blob/" if "gitlab" in base else "/blob/"
    anchor = ""
    if start is not None:
        anchor = f"#L{start}" + (f"-L{end}" if end is not None and end != start else "")
    return f"{base}{sep}{sha}/{path}{anchor}"


def commit_permalink(repo: RepoInfo, sha: str) -> str | None:
    base = repo.web_base
    if base is None:
        return None
    return f"{base}/-/commit/{sha}" if "gitlab" in base else f"{base}/commit/{sha}"


def get_repo(conn: sqlite3.Connection, repository_id: int) -> RepoInfo:
    row = conn.execute("SELECT * FROM repositories WHERE id = ?", (repository_id,)).fetchone()
    if row is None:
        raise NotFound(f"repository {repository_id} not found")
    return RepoInfo(
        id=row["id"],
        path=row["path"],
        name=row["name"],
        origin=row["origin"],
        fingerprint=row["fingerprint"],
        is_shallow=bool(row["is_shallow"]),
        head_ref=row["head_ref"],
        settings=json.loads(row["settings"] or "{}"),
        source_url=row["source_url"] if "source_url" in row.keys() else None,  # noqa: SIM118
    )


@lru_cache(maxsize=32)
def _git(path: str) -> GitRepository:
    return GitRepository(path)


def git_for(repo: RepoInfo) -> GitRepository:
    return _git(repo.path)


def resolve_revision(conn: sqlite3.Connection, repository_id: int, rev: str | None) -> str:
    """Resolve a SHA, unique SHA prefix, ref name or HEAD to an *indexed* commit SHA."""
    rid = repository_id
    if not rev or rev == "HEAD":
        repo = get_repo(conn, rid)
        if repo.head_ref:
            row = conn.execute(
                "SELECT sha FROM refs WHERE repository_id = ? AND name = ?", (rid, repo.head_ref)
            ).fetchone()
            if row and _indexed(conn, rid, row[0]):
                return row[0]
        row = conn.execute(
            "SELECT sha FROM commits WHERE repository_id = ? ORDER BY generation DESC, seq DESC LIMIT 1",
            (rid,),
        ).fetchone()
        if row is None:
            raise NotFound("repository has no indexed commits")
        return row[0]
    rev = rev.strip()
    if re.fullmatch(r"[0-9a-fA-F]{4,64}", rev):
        rows = conn.execute(
            "SELECT sha FROM commits WHERE repository_id = ? AND sha LIKE ? LIMIT 2",
            (rid, rev.lower() + "%"),
        ).fetchall()
        if len(rows) == 1:
            return rows[0][0]
        if len(rows) > 1:
            raise BadRequest(f"ambiguous revision prefix {rev!r}")
    for candidate in (rev, f"refs/heads/{rev}", f"refs/tags/{rev}", f"refs/remotes/{rev}"):
        row = conn.execute(
            "SELECT sha FROM refs WHERE repository_id = ? AND name = ?", (rid, candidate)
        ).fetchone()
        if row:
            if not _indexed(conn, rid, row[0]):
                raise NotFound(f"revision {rev!r} ({row[0][:12]}) is not indexed")
            return row[0]
    # Revision expressions (HEAD~2, main^2, v1.0^{commit}) via Git, still limited to
    # commits that are indexed.
    if not rev.startswith("-") and len(rev) <= 256:
        with contextlib.suppress(GitError, OSError):
            sha = git_for(get_repo(conn, rid)).resolve(rev)
            if _indexed(conn, rid, sha):
                return sha
            raise NotFound(f"revision {rev!r} ({sha[:12]}) is not indexed")
    raise NotFound(f"unknown or unindexed revision {rev!r}")


def _indexed(conn: sqlite3.Connection, rid: int, sha: str) -> bool:
    return (
        conn.execute(
            "SELECT 1 FROM commits WHERE repository_id = ? AND sha = ?", (rid, sha)
        ).fetchone()
        is not None
    )


def commit_row(conn: sqlite3.Connection, rid: int, sha: str) -> sqlite3.Row:
    row = conn.execute(
        "SELECT * FROM commits WHERE repository_id = ? AND sha = ?", (rid, sha)
    ).fetchone()
    if row is None:
        raise NotFound(f"commit {sha} is not indexed")
    return row


def commit_dict(repo: RepoInfo, row: sqlite3.Row) -> dict:
    message = row["message"]
    return {
        "sha": row["sha"],
        "subject": message.split("\n", 1)[0],
        "message": message,
        "author_name": row["author_name"],
        "authored_at": row["authored_at"],
        "committed_at": row["committed_at"],
        "generation": row["generation"],
        "is_boundary": bool(row["is_boundary"]),
        "permalink": commit_permalink(repo, row["sha"]),
    }


ANCESTORS_CTE = """
WITH RECURSIVE anc(sha) AS (
    SELECT :rev
    UNION
    SELECT cp.parent_sha FROM commit_parents cp JOIN anc ON cp.child_sha = anc.sha
    WHERE cp.repository_id = :rid
)
"""


REACHABLE_CTE = """
WITH RECURSIVE reach(sha) AS (
    SELECT :head
    UNION
    SELECT r.sha FROM refs r
    WHERE r.repository_id = :rid
      AND EXISTS (SELECT 1 FROM commits c WHERE c.repository_id = :rid AND c.sha = r.sha)
    UNION
    SELECT cp.parent_sha FROM commit_parents cp JOIN reach ON cp.child_sha = reach.sha
    WHERE cp.repository_id = :rid
)
"""
"""Commits reachable from HEAD or any current ref. Commits orphaned by a history
rewrite (amend, rebase, reset) stay in the index for old links but drop out of listings."""


def ancestors(conn: sqlite3.Connection, rid: int, sha: str) -> set[str]:
    rows = conn.execute(ANCESTORS_CTE + "SELECT sha FROM anc", {"rev": sha, "rid": rid})
    return {r[0] for r in rows}


SYMBOLS_AT_REVISION = """
SELECT sv.id AS version_id, sv.qualified_name, sv.first_commit, p.path, se.blob_sha,
       bs.local_name, bs.name, bs.kind, bs.parent_name, bs.start_line, bs.end_line,
       bs.start_byte, bs.end_byte, bs.signature, bs.docstring, bs.body_hash, bs.shape_hash,
       bs.has_error, b.language
FROM commits c
JOIN snapshot_entries se ON se.repository_id = c.repository_id AND se.tree_sha = c.tree_sha
JOIN paths p ON p.id = se.path_id
JOIN blob_symbols bs ON bs.blob_sha = se.blob_sha
JOIN blobs b ON b.sha = se.blob_sha
JOIN symbol_versions sv ON sv.repository_id = c.repository_id AND sv.path_id = se.path_id
                       AND sv.blob_symbol_id = bs.id
WHERE c.repository_id = :rid AND c.sha = :sha
"""


def symbols_at(conn: sqlite3.Connection, rid: int, sha: str) -> list[sqlite3.Row]:
    return conn.execute(
        SYMBOLS_AT_REVISION + " ORDER BY p.path, bs.start_byte", {"rid": rid, "sha": sha}
    ).fetchall()


def version_row(conn: sqlite3.Connection, rid: int, version_id: int) -> sqlite3.Row:
    row = conn.execute(
        """
        SELECT sv.id AS version_id, sv.qualified_name, sv.first_commit, p.path, bs.blob_sha,
               bs.local_name, bs.name, bs.kind, bs.parent_name, bs.start_line, bs.end_line,
               bs.start_byte, bs.end_byte, bs.signature, bs.docstring, bs.body_hash,
               bs.shape_hash, bs.has_error, b.language
        FROM symbol_versions sv
        JOIN blob_symbols bs ON bs.id = sv.blob_symbol_id
        JOIN paths p ON p.id = sv.path_id
        JOIN blobs b ON b.sha = bs.blob_sha
        WHERE sv.repository_id = ? AND sv.id = ?
        """,
        (rid, version_id),
    ).fetchone()
    if row is None:
        raise NotFound(f"symbol version {version_id} not found")
    return row


def symbol_dict(repo: RepoInfo, row: sqlite3.Row, revision: str | None = None) -> dict:
    sha = revision or row["first_commit"]
    return {
        "version_id": row["version_id"],
        "qualified_name": row["qualified_name"],
        "local_name": row["local_name"],
        "name": row["name"],
        "kind": row["kind"],
        "path": row["path"],
        "language": row["language"],
        "blob_sha": row["blob_sha"],
        "first_commit": row["first_commit"],
        "span": {"start_line": row["start_line"], "end_line": row["end_line"]},
        "signature": row["signature"],
        "docstring": row["docstring"],
        "body_hash": row["body_hash"],
        "has_error": bool(row["has_error"]),
        "permalink": blob_permalink(repo, sha, row["path"], row["start_line"], row["end_line"]),
    }


def read_symbol_source(repo: RepoInfo, row: sqlite3.Row) -> str:
    with git_for(repo).blob_reader() as reader:
        data = reader.read(row["blob_sha"]) or b""
    return data[row["start_byte"] : row["end_byte"]].decode("utf-8", errors="replace")


def fts_query(text: str, prefix: bool = False, max_terms: int = 12) -> str | None:
    """Turn free text into a safe FTS5 OR-query of quoted terms."""
    terms: list[str] = []
    for raw in re.findall(r"[A-Za-z_][A-Za-z0-9_]*|\d+", text):
        term = raw.lower()
        if term in STOPWORDS or len(term) < 2:
            continue
        if term not in terms:
            terms.append(term)
        # Split snake_case / camelCase identifiers so either form matches.
        for part in re.findall(r"[A-Z]?[a-z0-9]+|[A-Z]+(?![a-z])", raw):
            p = part.lower()
            if len(p) > 2 and p not in STOPWORDS and p not in terms:
                terms.append(p)
    terms = terms[:max_terms]
    if not terms:
        return None
    suffix = "*" if prefix else ""
    return " OR ".join(f'"{t}"{suffix}' for t in terms)


STOPWORDS = frozenset(
    [
        "a",
        "an",
        "and",
        "are",
        "as",
        "at",
        "be",
        "been",
        "but",
        "by",
        "can",
        "could",
        "did",
        "do",
        "does",
        "for",
        "from",
        "had",
        "has",
        "have",
        "how",
        "i",
        "if",
        "in",
        "into",
        "is",
        "it",
        "its",
        "me",
        "my",
        "not",
        "of",
        "on",
        "or",
        "our",
        "so",
        "than",
        "that",
        "the",
        "their",
        "them",
        "then",
        "there",
        "these",
        "they",
        "this",
        "to",
        "was",
        "we",
        "were",
        "what",
        "when",
        "where",
        "which",
        "who",
        "why",
        "will",
        "with",
        "would",
        "you",
        "your",
        "about",
        "after",
        "before",
        "introduced",
        "added",
        "change",
        "changed",
        "changes",
        "code",
        "function",
        "method",
        "class",
    ]
)
