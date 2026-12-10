from __future__ import annotations

import contextlib

from archaeon.indexing.ingest import IndexCancelled, IndexOptions, index_repository
from archaeon.storage import connect

VALIDATE_V1 = """def validate(token):
    if not token:
        raise ValueError("empty")
    return token.strip()


def helper(x):
    return x * 2
"""

VALIDATE_V2 = '''def validate(token, strict=False):
    """Validate a token; reject whitespace when strict."""
    if not token:
        raise ValueError("empty")
    if strict and " " in token:
        raise ValueError("whitespace")
    return token.strip()


def helper(x):
    return x * 2
'''


def build_history(rb):
    rb.write("app/auth.py", VALIDATE_V1)
    rb.write("app/__init__.py", "")
    c1 = rb.commit("Add token validation")
    rb.write("app/auth.py", VALIDATE_V2)
    c2 = rb.commit("Add strict mode to validate\n\nBecause tokens with spaces broke the cache.")
    # Move helper to another module, unchanged.
    rb.write("app/auth.py", VALIDATE_V2.split("\n\ndef helper")[0] + "\n")
    rb.write("app/util.py", "def helper(x):\n    return x * 2\n")
    c3 = rb.commit("Move helper into util")
    # Rename the file containing validate.
    rb.move("app/auth.py", "app/security.py")
    c4 = rb.commit("Rename auth module to security")
    return c1, c2, c3, c4


def lineage(conn):
    rows = conn.execute(
        """
        SELECT le.commit_sha, a.qualified_name, b.qualified_name, le.kind, le.confidence
        FROM lineage_edges le
        JOIN symbol_versions a ON a.id = le.from_version
        JOIN symbol_versions b ON b.id = le.to_version
        ORDER BY le.id
        """
    ).fetchall()
    return [tuple(r) for r in rows]


def test_index_builds_lineage(repo_builder, tmp_path):
    c1, c2, c3, c4 = build_history(repo_builder)
    conn = connect(tmp_path / "idx.sqlite3")
    stats = index_repository(conn, repo_builder.path, IndexOptions(max_commits=None))
    assert stats.commits_indexed == 4

    edges = {(r[0], r[1], r[2], r[3]) for r in lineage(conn)}
    assert (c2, "app.auth.validate", "app.auth.validate", "modified") in edges
    assert (c3, "app.auth.helper", "app.util.helper", "moved") in edges
    assert (c4, "app.auth.validate", "app.security.validate", "file_renamed") in edges
    assert all(r[4] == "high" for r in lineage(conn))

    gens = dict(conn.execute("SELECT sha, generation FROM commits").fetchall())
    assert [gens[c] for c in (c1, c2, c3, c4)] == [1, 2, 3, 4]
    hunks = conn.execute("SELECT COUNT(*) FROM hunks WHERE commit_sha = ?", (c2,)).fetchone()[0]
    assert hunks >= 1
    hits = conn.execute("SELECT sha FROM commits_fts WHERE commits_fts MATCH 'cache'").fetchall()
    assert [h[0] for h in hits] == [c2]


def test_incremental_equals_clean(repo_builder, tmp_path):
    build_history(repo_builder)
    inc = connect(tmp_path / "inc.sqlite3")
    index_repository(inc, repo_builder.path, IndexOptions(max_commits=None))
    repo_builder.write("app/util.py", "def helper(x, y=1):\n    return x * 2 * y\n")
    repo_builder.commit("Generalize helper")
    second = index_repository(inc, repo_builder.path, IndexOptions(max_commits=None))
    assert second.commits_indexed == 1 and second.commits_skipped == 4

    clean = connect(tmp_path / "clean.sqlite3")
    index_repository(clean, repo_builder.path, IndexOptions(max_commits=None))
    assert sorted(lineage(inc)) == sorted(lineage(clean))


def test_deepening_history_rebuilds(repo_builder, tmp_path):
    build_history(repo_builder)
    conn = connect(tmp_path / "idx.sqlite3")
    index_repository(conn, repo_builder.path, IndexOptions(max_commits=2))
    boundary = conn.execute("SELECT COUNT(*) FROM commits WHERE is_boundary = 1").fetchone()[0]
    assert boundary == 1
    stats = index_repository(conn, repo_builder.path, IndexOptions(max_commits=None))
    assert stats.rebuilt
    assert conn.execute("SELECT COUNT(*) FROM commits").fetchone()[0] == 4


def test_cancellation_is_resumable(repo_builder, tmp_path):
    for i in range(45):
        repo_builder.write("m.py", f"def f():\n    return {i}\n")
        repo_builder.commit(f"c{i}")
    conn = connect(tmp_path / "idx.sqlite3")
    calls = {"n": 0}

    def cancel_after_first_batch():
        calls["n"] += 1
        return calls["n"] > 1

    with contextlib.suppress(IndexCancelled):
        index_repository(
            conn,
            repo_builder.path,
            IndexOptions(max_commits=None),
            should_cancel=cancel_after_first_batch,
        )
    partial = conn.execute("SELECT COUNT(*) FROM commits").fetchone()[0]
    assert 0 < partial < 45
    stats = index_repository(conn, repo_builder.path, IndexOptions(max_commits=None))
    assert stats.commits_skipped == partial
    assert conn.execute("SELECT COUNT(*) FROM commits").fetchone()[0] == 45


def test_unsafe_and_secret_paths_are_skipped(repo_builder, tmp_path):
    repo_builder.write("ok.py", "def a():\n    pass\n")
    repo_builder.write(".env", "SECRET=1\n")
    repo_builder.git("add", "-A")
    repo_builder.stage_raw("aux.py", b"def b():\n    pass\n")
    repo_builder.stage_raw("link.py", b"ok.py", mode="120000")
    repo_builder.commit_index("add")
    conn = connect(tmp_path / "idx.sqlite3")
    index_repository(conn, repo_builder.path, IndexOptions(max_commits=None))
    skipped = dict(conn.execute("SELECT path, reason FROM skipped_paths").fetchall())
    assert skipped[".env"] == "ignored by pattern"
    assert skipped["aux.py"] == "reserved device name"
    assert skipped["link.py"] == "symlink (not followed)"
    names = {r[0] for r in conn.execute("SELECT qualified_name FROM symbol_versions")}
    assert names == {"ok.a"}


def test_syntax_error_files_are_indexed_partially(repo_builder, tmp_path):
    repo_builder.write("bad.py", "def fine():\n    return 1\n\ndef broken(:\n    pass\n")
    repo_builder.commit("add broken file")
    conn = connect(tmp_path / "idx.sqlite3")
    index_repository(conn, repo_builder.path, IndexOptions(max_commits=None))
    status = conn.execute("SELECT parse_status, error_count FROM blobs").fetchone()
    assert status[0] == "partial" and status[1] > 0
    names = {r[0] for r in conn.execute("SELECT qualified_name FROM symbol_versions")}
    assert "bad.fine" in names
