"""Two-revision comparison: symbol and dependency-edge changes with provenance."""

from __future__ import annotations

import difflib
import sqlite3
from collections import defaultdict

from archaeon.services.common import (
    BadRequest,
    ancestors,
    blob_permalink,
    commit_dict,
    commit_row,
    get_repo,
    git_for,
    resolve_revision,
    symbol_dict,
    symbols_at,
)
from archaeon.services.graph import edge_keys

MAX_DIFF_LINES = 400
MAX_LISTED = 1000


def _source(reader, cache: dict[str, bytes], row: sqlite3.Row) -> list[str]:
    blob = row["blob_sha"]
    if blob not in cache:
        cache[blob] = reader.read(blob) or b""
    text = cache[blob][row["start_byte"] : row["end_byte"]].decode("utf-8", errors="replace")
    return text.splitlines()


def _lineage_links(
    conn: sqlite3.Connection, rid: int, commits: set[str], start: list[int]
) -> dict[int, set[int]]:
    """Versions reachable from each start version through one-to-one lineage edges
    (high or medium confidence, not splits or merges) recorded in ``commits``."""
    if not commits or not start:
        return {}
    forward: dict[int, set[int]] = defaultdict(set)
    rows = conn.execute(
        "SELECT commit_sha, from_version, to_version FROM lineage_edges "
        "WHERE repository_id = ? AND kind NOT IN ('split', 'merged') "
        "AND confidence IN ('high', 'medium') AND ambiguous = 0",
        (rid,),
    )
    for sha, frm, to in rows:
        if sha in commits and frm != to:
            forward[frm].add(to)
    out: dict[int, set[int]] = {}
    for v in start:
        seen = {v}
        frontier = [v]
        while frontier:
            nxt = []
            for x in frontier:
                for y in forward.get(x, ()):
                    if y not in seen:
                        seen.add(y)
                        nxt.append(y)
            frontier = nxt
        seen.discard(v)
        out[v] = seen
    return out


def _newest_first(
    conn: sqlite3.Connection, rid: int, shas: set[str], limit: int
) -> list[sqlite3.Row]:
    """Indexed commits among ``shas``, newest (highest generation) first, at most ``limit``."""
    out: list[sqlite3.Row] = []
    if not shas or limit <= 0:
        return out
    rows = conn.execute(
        "SELECT * FROM commits WHERE repository_id = ? ORDER BY generation DESC, seq DESC",
        (rid,),
    )
    for row in rows:
        if row["sha"] in shas:
            out.append(row)
            if len(out) >= limit:
                break
    return out


def compare(
    conn: sqlite3.Connection,
    rid: int,
    base_rev: str,
    head_rev: str,
    path: str | None = None,
    include_diffs: bool = True,
    mode: str = "direct",
) -> dict:
    """Compare two revisions.

    ``mode="direct"`` diffs the two revisions as they are. ``mode="merge_base"`` diffs
    ``head`` against its merge base with ``base`` (Git's three-dot ``base...head``), so
    only the changes made on the head side are shown, as on a branch-compare page.
    """
    if mode not in ("direct", "merge_base"):
        raise BadRequest(f"unknown compare mode {mode!r}")
    repo = get_repo(conn, rid)
    base_tip = resolve_revision(conn, rid, base_rev)
    head = resolve_revision(conn, rid, head_rev)
    git = git_for(repo)

    def in_scope(p: str) -> bool:
        return path is None or p == path or p.startswith(path.rstrip("/") + "/")

    base_anc = ancestors(conn, rid, base_tip)
    head_anc = ancestors(conn, rid, head)
    if base_tip == head:
        relation = "same"
    elif base_tip in head_anc:
        relation = "ancestor"
    elif head in base_anc:
        relation = "descendant"
    else:
        relation = "diverged"
    ahead = head_anc - base_anc
    behind = base_anc - head_anc

    merge_base: str | None = None
    if mode == "merge_base":
        # The common ancestor with the highest generation is a best common ancestor:
        # no other common ancestor can descend from it.
        found = _newest_first(conn, rid, base_anc & head_anc, 1)
        if not found:
            raise BadRequest(
                "these revisions have no indexed common ancestor; compare them directly"
            )
        merge_base = found[0]["sha"]
        base = merge_base
        between = ahead
        diff_relation = "same" if base == head else "ancestor"
    else:
        base = base_tip
        # Commits reachable from the newer side only (head side unless head is older).
        between = behind if relation == "descendant" else ahead
        diff_relation = relation
    listed_commits = _newest_first(conn, rid, between, MAX_LISTED + 1)

    base_rows = [r for r in symbols_at(conn, rid, base) if in_scope(r["path"])]
    head_rows = [r for r in symbols_at(conn, rid, head) if in_scope(r["path"])]

    file_changes = [
        {
            "status": c.status,
            "similarity": c.similarity,
            "old_path": c.old_path,
            "new_path": c.new_path,
        }
        for c in git.diff_tree(base, head)
        if (c.old_path and in_scope(c.old_path)) or (c.new_path and in_scope(c.new_path))
    ]
    renamed_to = {c["old_path"]: c["new_path"] for c in file_changes if c["status"] == "R"}

    head_by_key = {(r["path"], r["local_name"]): r for r in head_rows}
    unmatched_head = dict(head_by_key)
    unmatched_base: list[sqlite3.Row] = []
    pairs: list[tuple[sqlite3.Row, sqlite3.Row, str]] = []
    for r in base_rows:
        new_path = renamed_to.get(r["path"], r["path"])
        h = unmatched_head.pop((new_path, r["local_name"]), None)
        if h is None:
            unmatched_base.append(r)
            continue
        if r["body_hash"] == h["body_hash"]:
            status = "unchanged" if new_path == r["path"] else "file_renamed"
        elif r["shape_hash"] == h["shape_hash"]:
            status = "reformatted"
        else:
            status = "modified"
        pairs.append((r, h, status))

    # Moves / renames: exact shape first, then same local name in a different file.
    head_by_shape: dict[str, list[sqlite3.Row]] = defaultdict(list)
    for h in unmatched_head.values():
        head_by_shape[h["shape_hash"]].append(h)
    still_base = []
    for r in unmatched_base:
        cands = [
            h
            for h in head_by_shape.get(r["shape_hash"], [])
            if (h["path"], h["local_name"]) in unmatched_head
        ]
        if len(cands) == 1:
            h = cands[0]
            unmatched_head.pop((h["path"], h["local_name"]))
            status = "moved" if h["path"] != r["path"] else "renamed"
            pairs.append((r, h, status))
        else:
            still_base.append(r)
    by_local: dict[str, list[sqlite3.Row]] = defaultdict(list)
    for h in unmatched_head.values():
        by_local[h["local_name"]].append(h)
    removed = []
    for r in still_base:
        cands = by_local.get(r["local_name"], [])
        cands = [h for h in cands if (h["path"], h["local_name"]) in unmatched_head]
        if len(cands) == 1:
            h = cands[0]
            unmatched_head.pop((h["path"], h["local_name"]))
            pairs.append((r, h, "moved_modified"))
        else:
            removed.append(r)
    # Recorded lineage across the commits in between catches renames and moves combined
    # with edits that the structural passes above cannot pair.
    if removed and unmatched_head and diff_relation == "ancestor":
        links = _lineage_links(conn, rid, between, [r["version_id"] for r in removed])
        head_by_version = {h["version_id"]: h for h in unmatched_head.values()}
        still_removed = []
        for r in removed:
            hits = [
                head_by_version[v]
                for v in links.get(r["version_id"], ())
                if v in head_by_version
                and (head_by_version[v]["path"], head_by_version[v]["local_name"]) in unmatched_head
            ]
            if len(hits) != 1:
                still_removed.append(r)
                continue
            h = hits[0]
            unmatched_head.pop((h["path"], h["local_name"]))
            if h["path"] != r["path"]:
                status = "moved_modified"
            elif h["local_name"] != r["local_name"]:
                status = "renamed"
            else:
                status = "modified"
            pairs.append((r, h, status))
        removed = still_removed
    added = list(unmatched_head.values())

    changed = [p for p in pairs if p[2] != "unchanged"]
    blob_cache: dict[str, bytes] = {}
    entities = []
    with git.blob_reader() as reader:
        for b, h, status in changed[:MAX_LISTED]:
            item = {
                "status": status,
                "base": symbol_dict(repo, b, base),
                "head": symbol_dict(repo, h, head),
            }
            if include_diffs and status not in ("file_renamed",):
                diff = list(
                    difflib.unified_diff(
                        _source(reader, blob_cache, b),
                        _source(reader, blob_cache, h),
                        fromfile=f"{b['path']}@{base[:12]}",
                        tofile=f"{h['path']}@{head[:12]}",
                        lineterm="",
                        n=2,
                    )
                )
                item["diff"] = "\n".join(diff[:MAX_DIFF_LINES])
            entities.append(item)

    # Dependency edges, with base names mapped through detected moves/renames.
    rename_map = {b["qualified_name"]: h["qualified_name"] for b, h, _ in pairs}
    rename_map.update(renamed_to)  # module-level edges use file paths
    base_edges = edge_keys(conn, rid, base)
    head_edges = edge_keys(conn, rid, head)
    mapped_base = {(rename_map.get(s, s), rename_map.get(t, t), ty) for s, t, ty in base_edges}

    def scoped(edges: set[tuple[str, str, str]]) -> list[dict]:
        out = [
            {"source": s, "target": t, "type": ty, "unresolved": t.startswith("?")}
            for s, t, ty in sorted(edges)
        ]
        return out[:MAX_LISTED]

    counts = defaultdict(int)
    for _, _, status in pairs:
        counts[status] += 1
    return {
        "mode": mode,
        "base": commit_dict(repo, commit_row(conn, rid, base_tip)),
        "head": commit_dict(repo, commit_row(conn, rid, head)),
        # The revision the symbol and file changes are measured from: the merge base in
        # merge_base mode, otherwise ``base`` itself.
        "diff_base": commit_dict(repo, commit_row(conn, rid, base)),
        "merge_base": merge_base,
        "relation": relation,
        "ahead": len(ahead),
        "behind": len(behind),
        "commits_between": len(between),
        "commits": [commit_dict(repo, row) for row in listed_commits[:MAX_LISTED]],
        "commits_truncated": len(listed_commits) > MAX_LISTED,
        "path": path,
        "summary": {
            "added": len(added),
            "removed": len(removed),
            **{k: v for k, v in counts.items()},
            "edges_added": len(head_edges - mapped_base),
            "edges_removed": len(mapped_base - head_edges),
            "files_changed": len(file_changes),
        },
        "added": [symbol_dict(repo, h, head) for h in added[:MAX_LISTED]],
        "removed": [symbol_dict(repo, b, base) for b in removed[:MAX_LISTED]],
        "changed": entities,
        "edges_added": scoped(head_edges - mapped_base),
        "edges_removed": scoped(mapped_base - head_edges),
        "file_changes": [
            fc
            | {
                "base_link": blob_permalink(repo, base, fc["old_path"]) if fc["old_path"] else None,
                "head_link": blob_permalink(repo, head, fc["new_path"]) if fc["new_path"] else None,
            }
            for fc in file_changes[:MAX_LISTED]
        ],
    }
