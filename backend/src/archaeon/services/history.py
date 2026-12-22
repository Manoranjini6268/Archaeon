"""Repository overview, commits, snapshots, symbols and lineage queries."""

from __future__ import annotations

import json
import sqlite3
from collections import Counter

from archaeon.services.common import (
    ANCESTORS_CTE,
    REACHABLE_CTE,
    BadRequest,
    NotFound,
    RepoInfo,
    blob_permalink,
    commit_dict,
    commit_row,
    get_repo,
    git_for,
    read_symbol_source,
    resolve_revision,
    symbol_dict,
    symbols_at,
    version_row,
)

MAX_LINEAGE_DEPTH = 500
MAX_FILE_BYTES = 1_000_000


def list_repositories(conn: sqlite3.Connection) -> list[dict]:
    out = []
    for row in conn.execute("SELECT id FROM repositories ORDER BY updated_at DESC"):
        repo = get_repo(conn, row[0])
        stats = conn.execute(
            "SELECT COUNT(*), SUM(is_boundary) FROM commits WHERE repository_id = ?", (repo.id,)
        ).fetchone()
        out.append({**repo.to_dict(), "commit_count": stats[0], "boundary_count": stats[1] or 0})
    return out


def overview(conn: sqlite3.Connection, rid: int) -> dict:
    repo = get_repo(conn, rid)
    commits = conn.execute(
        """
        SELECT COUNT(*), SUM(is_boundary), MIN(authored_at), MAX(authored_at), MAX(generation)
        FROM commits WHERE repository_id = ?
        """,
        (rid,),
    ).fetchone()
    refs = [
        dict(r)
        | {
            "indexed": conn.execute(
                "SELECT 1 FROM commits WHERE repository_id = ? AND sha = ?", (rid, r["sha"])
            ).fetchone()
            is not None
        }
        for r in conn.execute(
            "SELECT name, sha, kind FROM refs WHERE repository_id = ? ORDER BY kind, name", (rid,)
        )
    ]
    head = None
    languages: dict[str, int] = {}
    parse_status: dict[str, int] = {}
    skipped: list[dict] = []
    if commits[0]:
        head = resolve_revision(conn, rid, None)
        tree = commit_row(conn, rid, head)["tree_sha"]
        for lang, status, count in conn.execute(
            """
            SELECT COALESCE(b.language, 'other'), COALESCE(b.parse_status, 'not parsed'), COUNT(*)
            FROM snapshot_entries se LEFT JOIN blobs b ON b.sha = se.blob_sha
            WHERE se.repository_id = ? AND se.tree_sha = ?
            GROUP BY 1, 2
            """,
            (rid, tree),
        ):
            languages[lang] = languages.get(lang, 0) + count
            if lang != "other":
                parse_status[status] = parse_status.get(status, 0) + count
        skipped = [
            dict(r)
            for r in conn.execute(
                "SELECT path, reason FROM skipped_paths WHERE repository_id = ? AND tree_sha = ? LIMIT 200",
                (rid, tree),
            )
        ]
    totals = conn.execute(
        """
        SELECT (SELECT COUNT(*) FROM symbol_versions WHERE repository_id = :rid),
               (SELECT COUNT(*) FROM lineage_edges WHERE repository_id = :rid),
               (SELECT COUNT(*) FROM lineage_edges WHERE repository_id = :rid AND confidence = 'high'),
               (SELECT COUNT(*) FROM lineage_edges WHERE repository_id = :rid AND ambiguous = 1),
               (SELECT COUNT(*) FROM hunks WHERE repository_id = :rid)
        """,
        {"rid": rid},
    ).fetchone()
    jobs = [
        dict(r)
        for r in conn.execute(
            "SELECT * FROM index_jobs WHERE repository_id = ? ORDER BY id DESC LIMIT 5", (rid,)
        )
    ]
    coverage_notes = []
    if not commits[0]:
        coverage_notes.append("No commits are indexed yet: run an index job from Index settings.")
    if repo.is_shallow:
        coverage_notes.append("Shallow clone: history before the shallow boundary is missing.")
    if commits[1]:
        coverage_notes.append(
            f"{commits[1]} boundary commit(s) have parents outside the indexed range; "
            "lineage does not extend past them."
        )
    return {
        "repository": repo.to_dict(),
        "head": head,
        "commits": {
            "indexed": commits[0],
            "boundary": commits[1] or 0,
            "first_authored": commits[2],
            "last_authored": commits[3],
            "max_generation": commits[4],
        },
        "coverage_complete": bool(commits[0]) and not repo.is_shallow and not commits[1],
        "coverage_notes": coverage_notes,
        "refs": refs,
        "languages": languages,
        "parse_status": parse_status,
        "skipped_paths": skipped,
        "symbol_versions": totals[0],
        "lineage_edges": totals[1],
        "high_confidence_edges": totals[2],
        "ambiguous_edges": totals[3],
        "hunks": totals[4],
        "jobs": jobs,
    }


def list_commits(
    conn: sqlite3.Connection,
    rid: int,
    limit: int = 200,
    offset: int = 0,
    path: str | None = None,
    revision: str | None = None,
) -> dict:
    repo = get_repo(conn, rid)
    limit = max(1, min(limit, 2000))
    params: dict = {"rid": rid, "limit": limit, "offset": offset}
    where = "c.repository_id = :rid"
    if path:
        where += """ AND c.sha IN (
            SELECT fc.commit_sha FROM file_changes fc
            JOIN paths p ON p.id IN (fc.old_path_id, fc.new_path_id)
            WHERE fc.repository_id = :rid AND (p.path = :path OR p.path LIKE :prefix))"""
        params["path"] = path
        params["prefix"] = path.rstrip("/") + "/%"
    if revision:
        params["rev"] = resolve_revision(conn, rid, revision)
        sql_prefix = ANCESTORS_CTE
        where += " AND c.sha IN (SELECT sha FROM anc)"
    else:
        params["head"] = resolve_revision(conn, rid, None)
        sql_prefix = REACHABLE_CTE
        where += " AND c.sha IN (SELECT sha FROM reach)"
    rows = conn.execute(
        sql_prefix
        + f"""
        SELECT c.*, (SELECT COUNT(*) FROM file_changes fc
                     WHERE fc.repository_id = c.repository_id AND fc.commit_sha = c.sha) AS changed
        FROM commits c WHERE {where}
        ORDER BY c.generation DESC, c.seq DESC
        LIMIT :limit OFFSET :offset
        """,
        params,
    ).fetchall()
    shas = [r["sha"] for r in rows]
    parents: dict[str, list[str]] = {s: [] for s in shas}
    for i in range(0, len(shas), 500):
        chunk = shas[i : i + 500]
        marks = ",".join("?" * len(chunk))
        for child, parent in conn.execute(
            f"SELECT child_sha, parent_sha FROM commit_parents WHERE repository_id = ? AND child_sha IN ({marks}) ORDER BY position",
            (rid, *chunk),
        ):
            parents[child].append(parent)
    total = conn.execute(
        sql_prefix + f"SELECT COUNT(*) FROM commits c WHERE {where}",
        {k: v for k, v in params.items() if k not in ("limit", "offset")},
    ).fetchone()[0]
    return {
        "total": total,
        "commits": [
            commit_dict(repo, r) | {"parents": parents[r["sha"]], "files_changed": r["changed"]}
            for r in rows
        ],
    }


def commit_detail(conn: sqlite3.Connection, rid: int, rev: str) -> dict:
    repo = get_repo(conn, rid)
    sha = resolve_revision(conn, rid, rev)
    row = commit_row(conn, rid, sha)
    parents = [
        r[0]
        for r in conn.execute(
            "SELECT parent_sha FROM commit_parents WHERE repository_id = ? AND child_sha = ? ORDER BY position",
            (rid, sha),
        )
    ]
    changes = [
        dict(r)
        for r in conn.execute(
            """
            SELECT fc.status, fc.similarity, fc.parent_sha, po.path AS old_path, pn.path AS new_path,
                   fc.old_blob, fc.new_blob
            FROM file_changes fc
            LEFT JOIN paths po ON po.id = fc.old_path_id
            LEFT JOIN paths pn ON pn.id = fc.new_path_id
            WHERE fc.repository_id = ? AND fc.commit_sha = ?
            ORDER BY COALESCE(pn.path, po.path)
            """,
            (rid, sha),
        )
    ]
    lineage = [
        dict(r)
        for r in conn.execute(
            """
            SELECT le.kind, le.score, le.confidence, le.ambiguous, a.qualified_name AS from_name,
                   b.qualified_name AS to_name, le.from_version, le.to_version
            FROM lineage_edges le
            JOIN symbol_versions a ON a.id = le.from_version
            JOIN symbol_versions b ON b.id = le.to_version
            WHERE le.repository_id = ? AND le.commit_sha = ? AND le.kind != 'identical'
            ORDER BY le.score DESC
            """,
            (rid, sha),
        )
    ]
    return commit_dict(repo, row) | {
        "parents": parents,
        "changes": changes,
        "symbol_changes": lineage,
    }


def tree(conn: sqlite3.Connection, rid: int, rev: str | None) -> dict:
    sha = resolve_revision(conn, rid, rev)
    tree_sha = commit_row(conn, rid, sha)["tree_sha"]
    files = [
        dict(r)
        for r in conn.execute(
            """
            SELECT p.path, se.blob_sha, se.mode, b.language, b.parse_status,
                   (SELECT COUNT(*) FROM blob_symbols bs WHERE bs.blob_sha = se.blob_sha) AS symbols
            FROM snapshot_entries se JOIN paths p ON p.id = se.path_id
            LEFT JOIN blobs b ON b.sha = se.blob_sha
            WHERE se.repository_id = ? AND se.tree_sha = ?
            ORDER BY p.path
            """,
            (rid, tree_sha),
        )
    ]
    return {"revision": sha, "tree_sha": tree_sha, "files": files}


def file_at(conn: sqlite3.Connection, rid: int, rev: str | None, path: str) -> dict:
    repo = get_repo(conn, rid)
    sha = resolve_revision(conn, rid, rev)
    tree_sha = commit_row(conn, rid, sha)["tree_sha"]
    row = conn.execute(
        """
        SELECT se.blob_sha, b.language FROM snapshot_entries se
        JOIN paths p ON p.id = se.path_id LEFT JOIN blobs b ON b.sha = se.blob_sha
        WHERE se.repository_id = ? AND se.tree_sha = ? AND p.path = ?
        """,
        (rid, tree_sha, path),
    ).fetchone()
    if row is None:
        raise NotFound(f"{path} does not exist at {sha[:12]}")
    with git_for(repo).blob_reader() as reader:
        data = reader.read(row["blob_sha"])
    if data is None:
        raise BadRequest("file is too large to display")
    binary = b"\x00" in data[:8000]
    symbols = [symbol_dict(repo, r, sha) for r in symbols_at(conn, rid, sha) if r["path"] == path]
    return {
        "revision": sha,
        "path": path,
        "blob_sha": row["blob_sha"],
        "language": row["language"],
        "binary": binary,
        "content": None if binary else data[:MAX_FILE_BYTES].decode("utf-8", errors="replace"),
        "truncated": len(data) > MAX_FILE_BYTES,
        "symbols": symbols,
        "permalink": blob_permalink(repo, sha, path),
    }


def _file_side(conn: sqlite3.Connection, rid: int, sha: str, path: str | None) -> dict | None:
    """A file's content at an indexed commit, or None when the path does not exist there."""
    if not path:
        return None
    try:
        data = file_at(conn, rid, sha, path)
    except NotFound:
        return None
    data.pop("symbols", None)
    return data


def file_diff(
    conn: sqlite3.Connection,
    rid: int,
    base: str | None,
    head: str,
    old_path: str | None,
    new_path: str | None,
) -> dict:
    """One file at two revisions, for a full-file side-by-side diff. Either side may be
    missing (an added or deleted file); a rename passes both paths. Without ``base`` (a
    root commit has no parent) the left side is empty."""
    if not old_path and not new_path:
        raise BadRequest("old_path or new_path is required")
    base_sha = resolve_revision(conn, rid, base) if base else None
    head_sha = resolve_revision(conn, rid, head)
    a = _file_side(conn, rid, base_sha, old_path or new_path) if base_sha else None
    b = _file_side(conn, rid, head_sha, new_path or old_path)
    if a is None and b is None:
        raise NotFound("the file exists at neither revision")
    return {"base": base_sha, "head": head_sha, "a": a, "b": b}


def list_symbols(
    conn: sqlite3.Connection,
    rid: int,
    rev: str | None,
    query: str | None = None,
    path: str | None = None,
    kind: str | None = None,
    limit: int = 500,
) -> dict:
    repo = get_repo(conn, rid)
    sha = resolve_revision(conn, rid, rev)
    rows = symbols_at(conn, rid, sha)
    if path:
        rows = [
            r for r in rows if r["path"] == path or r["path"].startswith(path.rstrip("/") + "/")
        ]
    if kind:
        rows = [r for r in rows if r["kind"] == kind]
    if query:
        q = query.lower()
        rows = [r for r in rows if q in r["qualified_name"].lower()]
        rows.sort(key=lambda r: (r["name"].lower() != q, len(r["qualified_name"])))
    return {
        "revision": sha,
        "total": len(rows),
        "symbols": [symbol_dict(repo, r, sha) for r in rows[: max(1, min(limit, 5000))]],
    }


def symbol_detail(conn: sqlite3.Connection, rid: int, version_id: int) -> dict:
    repo = get_repo(conn, rid)
    row = version_row(conn, rid, version_id)
    return symbol_dict(repo, row) | {"source": read_symbol_source(repo, row)}


def lineage(
    conn: sqlite3.Connection, rid: int, version_id: int, include_identical: bool = False
) -> dict:
    """Walk lineage edges backwards and forwards from a symbol version (bounded)."""
    repo = get_repo(conn, rid)
    version_row(conn, rid, version_id)  # existence check
    edges: dict[int, sqlite3.Row] = {}
    seen = {version_id}
    frontier_back = [version_id]
    frontier_fwd = [version_id]
    steps = 0
    while (frontier_back or frontier_fwd) and steps < MAX_LINEAGE_DEPTH:
        steps += 1
        nxt_back: list[int] = []
        for vid in frontier_back:
            for e in conn.execute(
                "SELECT * FROM lineage_edges WHERE repository_id = ? AND to_version = ?", (rid, vid)
            ):
                edges[e["id"]] = e
                if e["from_version"] not in seen:
                    seen.add(e["from_version"])
                    nxt_back.append(e["from_version"])
        nxt_fwd: list[int] = []
        for vid in frontier_fwd:
            for e in conn.execute(
                "SELECT * FROM lineage_edges WHERE repository_id = ? AND from_version = ?",
                (rid, vid),
            ):
                edges[e["id"]] = e
                if e["to_version"] not in seen:
                    seen.add(e["to_version"])
                    nxt_fwd.append(e["to_version"])
        frontier_back, frontier_fwd = nxt_back, nxt_fwd
        if len(seen) > 2000:
            break

    versions = {vid: version_row(conn, rid, vid) for vid in seen}
    commit_cache: dict[str, dict] = {}

    def commit_info(sha: str) -> dict:
        if sha not in commit_cache:
            commit_cache[sha] = commit_dict(repo, commit_row(conn, rid, sha))
        return commit_cache[sha]

    edge_list = []
    for e in sorted(edges.values(), key=lambda e: e["id"]):
        edge_list.append(
            {
                "id": e["id"],
                "from_version": e["from_version"],
                "to_version": e["to_version"],
                "commit": commit_info(e["commit_sha"]),
                "parent_sha": e["parent_sha"],
                "kind": e["kind"],
                "score": e["score"],
                "confidence": e["confidence"],
                "ambiguous": bool(e["ambiguous"]),
                "reasons": json.loads(e["reasons"]),
            }
        )
    incoming = Counter(e["to_version"] for e in edge_list)
    nodes = []
    for vid, row in versions.items():
        info = symbol_dict(repo, row)
        commit = commit_info(row["first_commit"])
        info["first_commit_info"] = commit
        info["origin"] = None
        if incoming[vid] == 0:
            info["origin"] = "truncated" if commit["is_boundary"] else "introduced"
        nodes.append(info)
    nodes.sort(key=lambda n: (n["first_commit_info"]["generation"], n["version_id"]))

    # A readable timeline that collapses identical hops (symbol unchanged, file changed).
    timeline = []
    for e in sorted(edge_list, key=lambda e: (e["commit"]["generation"], e["id"])):
        if e["kind"] == "identical" and not include_identical:
            continue
        timeline.append(e)
    if not include_identical:
        identical_targets = {e["to_version"] for e in edge_list if e["kind"] == "identical"}
        meaningful = {e["to_version"] for e in timeline} | {e["from_version"] for e in timeline}
        nodes = [
            n
            for n in nodes
            if n["version_id"] not in identical_targets
            or n["version_id"] in meaningful
            or n["version_id"] == version_id
        ]
    return {
        "root": version_id,
        "nodes": nodes,
        "edges": edge_list if include_identical else timeline,
        "introduced_in": [n for n in nodes if n["origin"] == "introduced"],
        "truncated": any(n["origin"] == "truncated" for n in nodes),
    }


def hotspots(
    conn: sqlite3.Connection, rid: int, limit: int = 30, path: str | None = None
) -> list[dict]:
    try:
        head = resolve_revision(conn, rid, None)
    except NotFound:
        return []
    params: dict = {"rid": rid, "limit": limit, "head": head}
    where = "AND fc.commit_sha IN (SELECT sha FROM reach)"
    if path:
        where += " AND (p.path = :path OR p.path LIKE :prefix)"
        params |= {"path": path, "prefix": path.rstrip("/") + "/%"}
    rows = conn.execute(
        REACHABLE_CTE
        + f"""
        SELECT p.path, COUNT(DISTINCT fc.commit_sha) AS commits,
               MAX(c.generation) AS last_generation
        FROM file_changes fc
        JOIN paths p ON p.id = COALESCE(fc.new_path_id, fc.old_path_id)
        JOIN commits c ON c.repository_id = fc.repository_id AND c.sha = fc.commit_sha
        WHERE fc.repository_id = :rid {where}
        GROUP BY p.path ORDER BY commits DESC, p.path LIMIT :limit
        """,
        params,
    ).fetchall()
    return [dict(r) for r in rows]


def find_symbol(conn: sqlite3.Connection, rid: int, rev: str | None, name: str) -> list[dict]:
    """Resolve a user-typed symbol name (qualified, local or bare) at a revision."""
    repo: RepoInfo = get_repo(conn, rid)
    sha = resolve_revision(conn, rid, rev)
    rows = symbols_at(conn, rid, sha)
    exact = [r for r in rows if r["qualified_name"] == name]
    if not exact:
        exact = [r for r in rows if r["local_name"] == name]
    if not exact:
        exact = [r for r in rows if r["qualified_name"].endswith("." + name) or r["name"] == name]
    return [symbol_dict(repo, r, sha) for r in exact]
