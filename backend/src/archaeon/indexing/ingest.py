"""Revision ingestion: commit DAG, snapshots, changes, hunks, parsing and lineage.

Commits are processed parents-first in batches. Each batch is one SQLite transaction
and ends by writing a checkpoint per commit, so an interrupted run resumes after the
last published batch and never exposes half-indexed commits.
"""

from __future__ import annotations

import difflib
import hashlib
import json
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from archaeon import INGEST_VERSION
from archaeon.gitio import CommitInfo, FileChange, GitRepository
from archaeon.indexing.lineage import (
    MATCHER_VERSION,
    FilePair,
    Sym,
    load_symbols,
    match,
    store_edges,
)
from archaeon.indexing.modules import qualified_name
from archaeon.parsing import PARSER_VERSION, SUPPORTED_LANGUAGES, parse
from archaeon.paths import (
    DEFAULT_IGNORES,
    GITLINK_MODE,
    SYMLINK_MODE,
    detect_language,
    is_ignored,
    looks_binary,
    unsafe_reason,
)
from archaeon.storage.db import intern_path, transaction, utcnow

BATCH_SIZE = 20
MAX_HUNK_FILE_LINES = 20_000
MAX_HUNK_CHARS = 8_000
MAX_ADDED_FILE_LINES = 400


class IndexCancelled(Exception):
    pass


@dataclass
class IndexOptions:
    max_commits: int | None = 500
    revisions: list[str] = field(default_factory=lambda: ["HEAD"])
    first_parent: bool = False
    languages: tuple[str, ...] = SUPPORTED_LANGUAGES
    ignore_patterns: tuple[str, ...] = DEFAULT_IGNORES
    rebuild: bool = False

    def to_json(self) -> str:
        return json.dumps(
            {
                "max_commits": self.max_commits,
                "revisions": self.revisions,
                "first_parent": self.first_parent,
                "languages": list(self.languages),
                "ignore_patterns": list(self.ignore_patterns),
                "rebuild": self.rebuild,
            }
        )


@dataclass
class IndexStats:
    repository_id: int = 0
    commits_seen: int = 0
    commits_indexed: int = 0
    commits_skipped: int = 0
    blobs_parsed: int = 0
    symbol_versions: int = 0
    lineage_edges: int = 0
    rebuilt: bool = False


ProgressFn = Callable[[int, int, str], None]
CancelFn = Callable[[], bool]


def fingerprint(root_commits: list[str]) -> str:
    return hashlib.sha256("\n".join(sorted(root_commits)).encode()).hexdigest()[:32]


def register_repository(
    conn: sqlite3.Connection,
    repo: GitRepository,
    *,
    source_url: str | None = None,
    name: str | None = None,
) -> int:
    """Insert or refresh a repository row. ``source_url``/``name`` are only set on insert
    or when given, so re-registering a downloaded repository keeps its remote."""
    path = str(repo.path)
    roots = repo.root_commits() if _has_commits(repo) else []
    fp = fingerprint(roots)
    now = utcnow()
    with transaction(conn):
        row = conn.execute("SELECT id FROM repositories WHERE path = ?", (path,)).fetchone()
        if row is None:
            cur = conn.execute(
                """
                INSERT INTO repositories(path, name, origin, fingerprint, is_shallow, head_ref,
                                         source_url, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    path,
                    name or Path(path).name,
                    repo.origin_url(),
                    fp,
                    int(repo.is_shallow()),
                    repo.head(),
                    source_url,
                    now,
                    now,
                ),
            )
            return int(cur.lastrowid or 0)
        if source_url is not None:
            conn.execute(
                "UPDATE repositories SET source_url = ? WHERE id = ?", (source_url, row[0])
            )
        conn.execute(
            """
            UPDATE repositories SET origin = ?, fingerprint = ?, is_shallow = ?, head_ref = ?,
                   updated_at = ?
            WHERE id = ?
            """,
            (repo.origin_url(), fp, int(repo.is_shallow()), repo.head(), now, row[0]),
        )
        return int(row[0])


def _has_commits(repo: GitRepository) -> bool:
    return bool(repo.run("rev-parse", "--verify", "--quiet", "HEAD", check=False).strip())


def clear_repository_index(conn: sqlite3.Connection, repository_id: int) -> None:
    tables = (
        "commits",
        "commit_parents",
        "snapshots",
        "snapshot_entries",
        "skipped_paths",
        "file_changes",
        "hunks",
        "symbol_versions",
        "lineage_edges",
        "index_checkpoints",
        "commits_fts",
        "hunks_fts",
        "symbols_fts",
    )
    with transaction(conn):
        for table in tables:
            conn.execute(f"DELETE FROM {table} WHERE repository_id = ?", (repository_id,))


def _unified_hunks(old: list[str], new: list[str]) -> list[tuple[int, int, int, int, str]]:
    hunks: list[tuple[int, int, int, int, str]] = []
    matcher = difflib.SequenceMatcher(a=old, b=new, autojunk=False)
    for group in matcher.get_grouped_opcodes(3):
        i1, i2 = group[0][1], group[-1][2]
        j1, j2 = group[0][3], group[-1][4]
        lines: list[str] = []
        for tag, a1, a2, b1, b2 in group:
            if tag == "equal":
                lines += [" " + line for line in old[a1:a2]]
                continue
            if tag in ("replace", "delete"):
                lines += ["-" + line for line in old[a1:a2]]
            if tag in ("replace", "insert"):
                lines += ["+" + line for line in new[b1:b2]]
        body = "\n".join(lines)
        if len(body) > MAX_HUNK_CHARS:
            body = body[:MAX_HUNK_CHARS] + "\n… (truncated)"
        hunks.append((i1 + 1, i2 - i1, j1 + 1, j2 - j1, body))
    return hunks


class Indexer:
    def __init__(
        self,
        conn: sqlite3.Connection,
        repo: GitRepository,
        options: IndexOptions | None = None,
        progress: ProgressFn | None = None,
        should_cancel: CancelFn | None = None,
    ):
        self.conn = conn
        self.repo = repo
        self.options = options or IndexOptions()
        self.progress = progress or (lambda done, total, msg: None)
        self.should_cancel = should_cancel or (lambda: False)
        self.stats = IndexStats()
        self._path_ids: dict[str, int] = {}
        self._known_trees: set[str] = set()
        self._shallow: set[str] = repo.shallow_commits()

    # -- public ------------------------------------------------------------------------

    def run(self) -> IndexStats:
        repo_id = register_repository(self.conn, self.repo)
        self.repo_id = repo_id
        self.stats.repository_id = repo_id
        if not _has_commits(self.repo):
            return self.stats
        self._sync_refs()

        if self.options.rebuild or self._stale_versions() or self._unshallowed():
            clear_repository_index(self.conn, repo_id)
            self.stats.rebuilt = True

        revisions = [self.repo.resolve(r) for r in self.options.revisions]
        commits = list(
            self.repo.iter_commits(
                revisions,
                max_count=self.options.max_commits,
                first_parent=self.options.first_parent,
            )
        )
        self.stats.commits_seen = len(commits)
        indexed = self._indexed_commits()
        todo = [c for c in commits if c.sha not in indexed]

        # Deepening history below already-indexed commits changes the ancestry of
        # indexed work; rebuild so lineage stays equivalent to a clean index.
        if indexed and todo and self._deepens_history(todo):
            clear_repository_index(self.conn, repo_id)
            self.stats.rebuilt = True
            indexed = set()
            todo = commits

        self.stats.commits_skipped = len(commits) - len(todo)
        self._known_trees = {
            r[0]
            for r in self.conn.execute(
                "SELECT tree_sha FROM snapshots WHERE repository_id = ?", (repo_id,)
            )
        }
        next_seq = (
            self.conn.execute(
                "SELECT COALESCE(MAX(seq), 0) FROM commits WHERE repository_id = ?", (repo_id,)
            ).fetchone()[0]
            + 1
        )
        total = len(todo)
        with self.repo.blob_reader() as reader:
            self._reader = reader
            for start in range(0, total, BATCH_SIZE):
                if self.should_cancel():
                    raise IndexCancelled(f"cancelled after {start} of {total} commits")
                batch = todo[start : start + BATCH_SIZE]
                self.progress(
                    start, total, f"indexing commits {start + 1}-{start + len(batch)} of {total}"
                )
                with transaction(self.conn):
                    for commit in batch:
                        self._index_commit(commit, next_seq)
                        next_seq += 1
                self.stats.commits_indexed += len(batch)
                self.progress(start + len(batch), total, f"indexed {batch[-1].sha[:12]}")
        with transaction(self.conn):
            self.conn.execute(
                "UPDATE repositories SET updated_at = ? WHERE id = ?", (utcnow(), repo_id)
            )
        return self.stats

    # -- bookkeeping ---------------------------------------------------------------------

    def _sync_refs(self) -> None:
        refs = self.repo.refs()
        with transaction(self.conn):
            self.conn.execute("DELETE FROM refs WHERE repository_id = ?", (self.repo_id,))
            self.conn.executemany(
                "INSERT OR REPLACE INTO refs(repository_id, name, sha, kind) VALUES (?, ?, ?, ?)",
                [(self.repo_id, r.name, r.sha, r.kind) for r in refs],
            )

    def _stale_versions(self) -> bool:
        row = self.conn.execute(
            """
            SELECT COUNT(*) FROM index_checkpoints
            WHERE repository_id = ? AND (ingest_version != ? OR parser_version != ?
                                         OR matcher_version != ?)
            """,
            (self.repo_id, INGEST_VERSION, PARSER_VERSION, MATCHER_VERSION),
        ).fetchone()
        return bool(row[0])

    def _indexed_commits(self) -> set[str]:
        return {
            r[0]
            for r in self.conn.execute(
                "SELECT revision FROM index_checkpoints WHERE repository_id = ? AND stage = 'complete'",
                (self.repo_id,),
            )
        }

    def _unshallowed(self) -> bool:
        """True when commits indexed as shallow-clone grafts now have their parents."""
        rows = self.conn.execute(
            """
            SELECT sha FROM commits c
            WHERE c.repository_id = ? AND c.is_boundary = 1 AND NOT EXISTS (
                SELECT 1 FROM commit_parents cp
                WHERE cp.repository_id = c.repository_id AND cp.child_sha = c.sha)
            """,
            (self.repo_id,),
        ).fetchall()
        return any(r[0] not in self._shallow for r in rows)

    def _deepens_history(self, todo: list[CommitInfo]) -> bool:
        shas = [c.sha for c in todo]
        for i in range(0, len(shas), 500):
            chunk = shas[i : i + 500]
            marks = ",".join("?" * len(chunk))
            row = self.conn.execute(
                f"SELECT 1 FROM commit_parents WHERE repository_id = ? AND parent_sha IN ({marks}) LIMIT 1",
                (self.repo_id, *chunk),
            ).fetchone()
            if row:
                return True
        return False

    def _path_id(self, path: str) -> int:
        return intern_path(self.conn, path, self._path_ids)

    # -- per commit ----------------------------------------------------------------------

    def _index_commit(self, commit: CommitInfo, seq: int) -> None:
        conn, repo_id = self.conn, self.repo_id
        parent_rows = []
        if commit.parents:
            marks = ",".join("?" * len(commit.parents))
            parent_rows = conn.execute(
                f"SELECT sha, generation FROM commits WHERE repository_id = ? AND sha IN ({marks})",
                (repo_id, *commit.parents),
            ).fetchall()
        indexed_parents = {r[0]: r[1] for r in parent_rows}
        generation = 1 + max(indexed_parents.values(), default=0)
        # Missing parents (outside max_commits) or parents removed by a shallow clone.
        is_boundary = int(len(indexed_parents) < len(commit.parents) or commit.sha in self._shallow)
        conn.execute(
            """
            INSERT INTO commits(repository_id, sha, tree_sha, author_name, author_email,
                authored_at, committer_name, committer_email, committed_at, message, seq,
                generation, is_boundary)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                repo_id,
                commit.sha,
                commit.tree,
                commit.author_name,
                commit.author_email,
                commit.authored_at,
                commit.committer_name,
                commit.committer_email,
                commit.committed_at,
                commit.message,
                seq,
                generation,
                is_boundary,
            ),
        )
        conn.executemany(
            "INSERT INTO commit_parents(repository_id, child_sha, parent_sha, position) VALUES (?, ?, ?, ?)",
            [(repo_id, commit.sha, p, i) for i, p in enumerate(commit.parents)],
        )
        conn.execute(
            "INSERT INTO commits_fts(repository_id, sha, message) VALUES (?, ?, ?)",
            (repo_id, commit.sha, commit.message),
        )
        self._ensure_snapshot(commit.tree)

        # Symbol versions for every source file of a commit with no indexed parent:
        # everything in its snapshot is "first seen" here.
        if not indexed_parents:
            for path, blob, language in self._snapshot_sources(commit.tree):
                self._ensure_versions(path, blob, language, commit.sha)

        for parent in commit.parents:
            if parent not in indexed_parents:
                continue
            changes = self.repo.diff_tree(parent, commit.sha)
            self._record_changes(commit.sha, parent, changes)
        if not commit.parents:
            self._record_changes(commit.sha, None, self.repo.diff_tree(None, commit.sha))

        conn.execute(
            """
            INSERT OR REPLACE INTO index_checkpoints(repository_id, revision, stage,
                ingest_version, parser_version, matcher_version, completed_at)
            VALUES (?, ?, 'complete', ?, ?, ?, ?)
            """,
            (repo_id, commit.sha, INGEST_VERSION, PARSER_VERSION, MATCHER_VERSION, utcnow()),
        )

    def _accept(self, path: str | None, mode: str | None = None) -> str | None:
        """Return the parser language for an indexable path, or None."""
        if path is None or unsafe_reason(path) or is_ignored(path, self.options.ignore_patterns):
            return None
        if mode in (SYMLINK_MODE, GITLINK_MODE):
            return None
        language = detect_language(path)
        if language not in self.options.languages:
            return None
        return language

    def _ensure_snapshot(self, tree_sha: str) -> None:
        if tree_sha in self._known_trees:
            return
        entries = self.repo.ls_tree(tree_sha)
        rows = []
        skipped = []
        for e in entries:
            if e.type != "blob":
                continue
            reason = unsafe_reason(e.path)
            if reason is None and is_ignored(e.path, self.options.ignore_patterns):
                reason = "ignored by pattern"
            if reason is None and e.mode == SYMLINK_MODE:
                reason = "symlink (not followed)"
            if reason is not None:
                skipped.append((self.repo_id, tree_sha, e.path, reason))
                continue
            rows.append((self.repo_id, tree_sha, self._path_id(e.path), e.sha, e.mode))
            language = detect_language(e.path)
            if language in self.options.languages:
                self.conn.execute(
                    "INSERT OR IGNORE INTO blobs(sha, language, size) VALUES (?, ?, ?)",
                    (e.sha, language, e.size),
                )
        self.conn.executemany(
            "INSERT OR IGNORE INTO snapshot_entries(repository_id, tree_sha, path_id, blob_sha, mode) VALUES (?, ?, ?, ?, ?)",
            rows,
        )
        self.conn.executemany(
            "INSERT INTO skipped_paths(repository_id, tree_sha, path, reason) VALUES (?, ?, ?, ?)",
            skipped,
        )
        self.conn.execute(
            "INSERT INTO snapshots(repository_id, tree_sha, file_count, skipped_count) VALUES (?, ?, ?, ?)",
            (self.repo_id, tree_sha, len(rows), len(skipped)),
        )
        self._known_trees.add(tree_sha)

    def _snapshot_sources(self, tree_sha: str) -> list[tuple[str, str, str]]:
        rows = self.conn.execute(
            """
            SELECT p.path, se.blob_sha, se.mode FROM snapshot_entries se
            JOIN paths p ON p.id = se.path_id
            WHERE se.repository_id = ? AND se.tree_sha = ?
            """,
            (self.repo_id, tree_sha),
        ).fetchall()
        out = []
        for path, blob, mode in rows:
            language = self._accept(path, mode)
            if language:
                out.append((path, blob, language))
        return out

    # -- blobs ---------------------------------------------------------------------------

    def _read_text(self, blob_sha: str) -> str | None:
        data = self._reader.read(blob_sha)
        if data is None or looks_binary(data):
            return None
        return data.decode("utf-8", errors="replace")

    def _ensure_parsed(self, blob_sha: str, language: str) -> None:
        row = self.conn.execute(
            "SELECT parse_status, parser_version FROM blobs WHERE sha = ?", (blob_sha,)
        ).fetchone()
        if row is not None and row[0] != "pending" and row[1] == PARSER_VERSION:
            return
        self.conn.execute(
            "INSERT OR IGNORE INTO blobs(sha, language) VALUES (?, ?)", (blob_sha, language)
        )
        for table in ("blob_symbols", "blob_imports", "blob_refs"):
            self.conn.execute(f"DELETE FROM {table} WHERE blob_sha = ?", (blob_sha,))
        data = self._reader.read(blob_sha)
        if data is None:
            status, err, errors = "skipped", "missing or larger than size cap", 0
            result = None
        elif looks_binary(data):
            status, err, errors = "binary", None, 0
            result = None
        else:
            try:
                result = parse(language, data)
            except Exception as exc:  # parser bugs must not abort indexing
                result = None
                status, err, errors = "failed", f"{type(exc).__name__}: {exc}", 0
            else:
                if result is None:
                    status, err, errors = "skipped", "unsupported language", 0
                else:
                    status, err, errors = result.status, None, result.error_count
        if result is not None:
            self.conn.executemany(
                """
                INSERT INTO blob_symbols(blob_sha, local_name, name, kind, parent_name,
                    start_line, end_line, start_byte, end_byte, signature, docstring,
                    body_hash, shape_hash, tokens, has_error)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        blob_sha,
                        s.local_name,
                        s.name,
                        s.kind,
                        s.parent_name,
                        s.start_line,
                        s.end_line,
                        s.start_byte,
                        s.end_byte,
                        s.signature,
                        s.docstring,
                        s.body_hash,
                        s.shape_hash,
                        " ".join(t.replace(" ", "") for t in s.tokens),
                        int(s.has_error),
                    )
                    for s in result.symbols
                ],
            )
            self.conn.executemany(
                "INSERT INTO blob_imports(blob_sha, module, level, name, alias, line, scope) VALUES (?, ?, ?, ?, ?, ?, ?)",
                [
                    (blob_sha, i.module, i.level, i.name, i.alias, i.line, i.scope)
                    for i in result.imports
                ],
            )
            self.conn.executemany(
                """
                INSERT INTO blob_refs(blob_sha, scope, target, kind, line, start_col, end_line, end_col)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        blob_sha,
                        r.scope,
                        r.target,
                        r.kind,
                        r.line,
                        r.start_col,
                        r.end_line,
                        r.end_col,
                    )
                    for r in result.refs
                ],
            )
        self.conn.execute(
            """
            UPDATE blobs SET parse_status = ?, parser_version = ?, error_count = ?, parse_error = ?,
                   size = COALESCE(size, ?)
            WHERE sha = ?
            """,
            (
                status,
                PARSER_VERSION,
                errors,
                err,
                len(data) if data is not None else None,
                blob_sha,
            ),
        )
        self.stats.blobs_parsed += 1

    def _ensure_versions(self, path: str, blob_sha: str, language: str, commit_sha: str) -> int:
        self._ensure_parsed(blob_sha, language)
        path_id = self._path_id(path)
        rows = self.conn.execute(
            """
            SELECT bs.id, bs.local_name, bs.signature, bs.docstring FROM blob_symbols bs
            WHERE bs.blob_sha = ? AND NOT EXISTS (
                SELECT 1 FROM symbol_versions sv
                WHERE sv.repository_id = ? AND sv.path_id = ? AND sv.blob_symbol_id = bs.id)
            """,
            (blob_sha, self.repo_id, path_id),
        ).fetchall()
        for bs_id, local, signature, docstring in rows:
            qname = qualified_name(path, language, local)
            cur = self.conn.execute(
                """
                INSERT INTO symbol_versions(repository_id, path_id, blob_symbol_id,
                    qualified_name, first_commit)
                VALUES (?, ?, ?, ?, ?)
                """,
                (self.repo_id, path_id, bs_id, qname, commit_sha),
            )
            self.conn.execute(
                """
                INSERT INTO symbols_fts(version_id, repository_id, qualified_name, path, signature,
                    docstring)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (cur.lastrowid, self.repo_id, qname, path, signature, docstring or ""),
            )
            self.stats.symbol_versions += 1
        return path_id

    # -- changes, hunks and lineage ------------------------------------------------------

    def _record_changes(
        self, commit_sha: str, parent: str | None, changes: list[FileChange]
    ) -> None:
        old_files: dict[str, list[Sym]] = {}
        new_files: dict[str, list[Sym]] = {}
        pairs: list[FilePair] = []
        for ch in changes:
            old_ok = ch.old_path is not None and unsafe_reason(ch.old_path) is None
            new_ok = ch.new_path is not None and unsafe_reason(ch.new_path) is None
            if not old_ok and not new_ok:
                continue
            old_pid = self._path_id(ch.old_path) if old_ok and ch.old_path else None
            new_pid = self._path_id(ch.new_path) if new_ok and ch.new_path else None
            self.conn.execute(
                """
                INSERT INTO file_changes(repository_id, commit_sha, parent_sha, status, similarity,
                    old_path_id, new_path_id, old_blob, new_blob)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    self.repo_id,
                    commit_sha,
                    parent,
                    ch.status,
                    ch.similarity,
                    old_pid,
                    new_pid,
                    ch.old_sha,
                    ch.new_sha,
                ),
            )
            old_lang = self._accept(ch.old_path, ch.old_mode) if old_ok else None
            new_lang = self._accept(ch.new_path, ch.new_mode) if new_ok else None
            self._record_hunks(commit_sha, parent, ch, old_lang, new_lang)
            if parent is None:
                continue  # root commit: versions were created from the snapshot
            if new_lang and ch.new_path and ch.new_sha:
                new_pid = self._ensure_versions(ch.new_path, ch.new_sha, new_lang, commit_sha)
                new_files[ch.new_path] = load_symbols(
                    self.conn, self.repo_id, new_pid, ch.new_path, ch.new_sha
                )
            if old_lang and ch.old_path and ch.old_sha and ch.status != "C":
                old_pid = self._ensure_versions(ch.old_path, ch.old_sha, old_lang, parent)
                old_files[ch.old_path] = load_symbols(
                    self.conn, self.repo_id, old_pid, ch.old_path, ch.old_sha
                )
            if ch.status in ("M", "T", "R") and old_lang and new_lang:
                pairs.append(FilePair(ch.old_path, ch.new_path, ch.status == "R"))
        if parent is not None and (old_files or new_files):
            edges = match(old_files, new_files, pairs)
            store_edges(self.conn, self.repo_id, commit_sha, parent, edges)
            self.stats.lineage_edges += len(edges)

    def _record_hunks(
        self,
        commit_sha: str,
        parent: str | None,
        ch: FileChange,
        old_lang: str | None,
        new_lang: str | None,
    ) -> None:
        if ch.status == "D" or not new_lang or not ch.new_sha or not ch.new_path:
            return
        new_text = self._read_text(ch.new_sha)
        if new_text is None:
            return
        new_lines = new_text.splitlines()
        if ch.status in ("A", "C") or not ch.old_sha or not old_lang:
            if not new_lines:
                return
            shown = new_lines[:MAX_ADDED_FILE_LINES]
            body = "\n".join("+" + line for line in shown)
            hunks = [(0, 0, 1, len(new_lines), body[:MAX_HUNK_CHARS])]
        else:
            old_text = self._read_text(ch.old_sha)
            if old_text is None:
                return
            old_lines = old_text.splitlines()
            if len(old_lines) > MAX_HUNK_FILE_LINES or len(new_lines) > MAX_HUNK_FILE_LINES:
                return
            hunks = _unified_hunks(old_lines, new_lines)
        path_id = self._path_id(ch.new_path)
        for old_start, old_count, new_start, new_count, body in hunks:
            cur = self.conn.execute(
                """
                INSERT INTO hunks(repository_id, commit_sha, parent_sha, path_id, old_start,
                    old_lines, new_start, new_lines, text, text_hash)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    self.repo_id,
                    commit_sha,
                    parent,
                    path_id,
                    old_start,
                    old_count,
                    new_start,
                    new_count,
                    body,
                    hashlib.sha256(body.encode()).hexdigest(),
                ),
            )
            self.conn.execute(
                "INSERT INTO hunks_fts(hunk_id, repository_id, path, text) VALUES (?, ?, ?, ?)",
                (cur.lastrowid, self.repo_id, ch.new_path, body),
            )


def index_repository(
    conn: sqlite3.Connection,
    path: str | Path,
    options: IndexOptions | None = None,
    progress: ProgressFn | None = None,
    should_cancel: CancelFn | None = None,
) -> IndexStats:
    repo = GitRepository(path)
    return Indexer(conn, repo, options, progress, should_cancel).run()
