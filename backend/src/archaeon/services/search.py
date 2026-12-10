"""Evidence search: FTS5 over symbols, commit messages and diff hunks.

Results are constrained to the selected revision's ancestry and pinned to commit SHAs.
Optional semantic reranking uses sentence-transformers when installed and enabled with
``ARCHAEON_EMBEDDINGS=1``; without it, ranking is BM25 only and fully deterministic.
"""

from __future__ import annotations

import os
import sqlite3
from functools import lru_cache

from archaeon.services.common import (
    ANCESTORS_CTE,
    blob_permalink,
    commit_permalink,
    fts_query,
    get_repo,
    resolve_revision,
)

KINDS = ("symbol", "commit", "hunk")
SNIPPET_CHARS = 600


def _embeddings_enabled() -> bool:
    return os.environ.get("ARCHAEON_EMBEDDINGS") == "1"


@lru_cache(maxsize=1)
def _encoder():
    from sentence_transformers import SentenceTransformer  # optional dependency

    return SentenceTransformer(os.environ.get("ARCHAEON_EMBEDDING_MODEL", "all-MiniLM-L6-v2"))


def _rerank(query: str, results: list[dict]) -> list[dict]:
    try:
        model = _encoder()
    except Exception:  # missing package or model download failure: stay deterministic
        return results
    texts = [f"{r['title']}\n{r['snippet']}" for r in results]
    vectors = model.encode([query, *texts], normalize_embeddings=True)
    q = vectors[0]
    for r, v in zip(results, vectors[1:], strict=True):
        r["semantic"] = float((q * v).sum())
        r["score"] = 0.5 * r["score"] + 0.5 * r["semantic"]
    return sorted(results, key=lambda r: -r["score"])


def search(
    conn: sqlite3.Connection,
    rid: int,
    query: str,
    revision: str | None = None,
    kinds: tuple[str, ...] = KINDS,
    limit: int = 20,
    rerank: bool | None = None,
) -> dict:
    repo = get_repo(conn, rid)
    sha = resolve_revision(conn, rid, revision)
    limit = max(1, min(limit, 100))
    results: list[dict] = []
    match = fts_query(query)
    prefix_match = fts_query(query, prefix=True)
    params = {"rid": rid, "rev": sha, "limit": limit * 3}

    if "symbol" in kinds and prefix_match:
        rows = conn.execute(
            ANCESTORS_CTE
            + """
            SELECT f.version_id, bm25(symbols_fts, 0, 0, 4.0, 1.0, 2.0, 1.0) AS rank,
                   sv.qualified_name, sv.first_commit, p.path, bs.kind, bs.signature,
                   bs.docstring, bs.start_line, bs.end_line
            FROM symbols_fts f
            JOIN symbol_versions sv ON sv.id = f.version_id
            JOIN blob_symbols bs ON bs.id = sv.blob_symbol_id
            JOIN paths p ON p.id = sv.path_id
            WHERE symbols_fts MATCH :q AND f.repository_id = :rid
              AND sv.first_commit IN (SELECT sha FROM anc)
            ORDER BY rank LIMIT :limit
            """,
            params | {"q": prefix_match},
        ).fetchall()
        # Prefer versions present at the revision; keep one hit per qualified name.
        present = {
            r[0]
            for r in conn.execute(
                """
                SELECT sv.id FROM commits c
                JOIN snapshot_entries se ON se.repository_id = c.repository_id AND se.tree_sha = c.tree_sha
                JOIN blob_symbols bs ON bs.blob_sha = se.blob_sha
                JOIN symbol_versions sv ON sv.repository_id = c.repository_id
                     AND sv.path_id = se.path_id AND sv.blob_symbol_id = bs.id
                WHERE c.repository_id = :rid AND c.sha = :rev
                """,
                {"rid": rid, "rev": sha},
            )
        }
        seen: set[str] = set()
        for r in sorted(rows, key=lambda r: (r["version_id"] not in present, r["rank"])):
            if r["qualified_name"] in seen:
                continue
            seen.add(r["qualified_name"])
            at = sha if r["version_id"] in present else r["first_commit"]
            results.append(
                {
                    "kind": "symbol",
                    "id": f"symbol:{r['version_id']}",
                    "version_id": r["version_id"],
                    "title": r["qualified_name"],
                    "snippet": (r["signature"] + ("\n" + r["docstring"] if r["docstring"] else ""))[
                        :SNIPPET_CHARS
                    ],
                    "commit_sha": at,
                    "path": r["path"],
                    "span": {"start_line": r["start_line"], "end_line": r["end_line"]},
                    "present_at_revision": r["version_id"] in present,
                    "score": -r["rank"],
                    "permalink": blob_permalink(
                        repo, at, r["path"], r["start_line"], r["end_line"]
                    ),
                }
            )

    if "commit" in kinds and match:
        for r in conn.execute(
            ANCESTORS_CTE
            + """
            SELECT f.sha, bm25(commits_fts) AS rank, c.message, c.authored_at,
                   snippet(commits_fts, 2, '[', ']', '…', 24) AS snip
            FROM commits_fts f JOIN commits c ON c.repository_id = :rid AND c.sha = f.sha
            WHERE commits_fts MATCH :q AND f.repository_id = :rid AND f.sha IN (SELECT sha FROM anc)
            ORDER BY rank LIMIT :limit
            """,
            params | {"q": match},
        ):
            results.append(
                {
                    "kind": "commit",
                    "id": f"commit:{r['sha']}",
                    "title": r["message"].split("\n", 1)[0],
                    "snippet": r["snip"][:SNIPPET_CHARS],
                    "commit_sha": r["sha"],
                    "authored_at": r["authored_at"],
                    "path": None,
                    "span": None,
                    "score": -r["rank"],
                    "permalink": commit_permalink(repo, r["sha"]),
                }
            )

    if "hunk" in kinds and match:
        for r in conn.execute(
            ANCESTORS_CTE
            + """
            SELECT h.id, h.commit_sha, h.new_start, h.new_lines, h.text_hash, f.path,
                   bm25(hunks_fts, 0, 0, 1.0, 1.0) AS rank,
                   snippet(hunks_fts, 3, '[', ']', '…', 32) AS snip,
                   c.message
            FROM hunks_fts f JOIN hunks h ON h.id = f.hunk_id
            JOIN commits c ON c.repository_id = h.repository_id AND c.sha = h.commit_sha
            WHERE hunks_fts MATCH :q AND f.repository_id = :rid
              AND h.commit_sha IN (SELECT sha FROM anc)
            ORDER BY rank LIMIT :limit
            """,
            params | {"q": match},
        ):
            end = r["new_start"] + max(r["new_lines"], 1) - 1
            results.append(
                {
                    "kind": "hunk",
                    "id": f"hunk:{r['id']}",
                    "hunk_id": r["id"],
                    "title": f"{r['path']} @ {r['commit_sha'][:12]} — {r['message'].split(chr(10), 1)[0]}",
                    "snippet": r["snip"][:SNIPPET_CHARS],
                    "commit_sha": r["commit_sha"],
                    "path": r["path"],
                    "span": {"start_line": r["new_start"], "end_line": end},
                    "text_hash": r["text_hash"],
                    "score": -r["rank"],
                    "permalink": blob_permalink(
                        repo, r["commit_sha"], r["path"], r["new_start"], end
                    ),
                }
            )

    # bm25 scales differ per table; normalize within each kind before merging.
    for kind in KINDS:
        group = [r for r in results if r["kind"] == kind]
        if group:
            top = max(r["score"] for r in group) or 1.0
            for r in group:
                r["score"] = round(r["score"] / top, 4) if top > 0 else 0.0
                if r["kind"] == "symbol" and not r["present_at_revision"]:
                    r["score"] = round(r["score"] * 0.8, 4)  # historical versions rank lower
    results.sort(key=lambda r: -r["score"])
    use_rerank = _embeddings_enabled() if rerank is None else rerank
    if use_rerank and results:
        results = _rerank(query, results)
    return {
        "revision": sha,
        "query": query,
        "reranked": bool(use_rerank and results and "semantic" in results[0]),
        "results": results[:limit],
    }
