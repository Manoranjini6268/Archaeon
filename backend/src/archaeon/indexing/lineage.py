"""Temporal symbol lineage between a commit and one of its parents.

The matcher never forces one-to-one identity. It proceeds in stages:

1. Same file (or Git-detected file rename): symbols with the same local name.
2. Exact normalized shape (comments, whitespace and the symbol's own name ignored):
   moved or renamed symbols, ambiguous when several candidates share the shape.
3. Scored similarity over body tokens, signature, name and path proximity. Splits,
   merges and near-ties are recorded as such, with every scored candidate kept.
"""

from __future__ import annotations

import json
import posixpath
import sqlite3
from collections import defaultdict
from dataclasses import dataclass

from rapidfuzz import fuzz
from rapidfuzz.distance import Indel

MATCHER_VERSION = 1  # bump when matching output changes
CANDIDATE_THRESHOLD = 0.6
TIE_MARGIN = 0.05
HIGH_CONFIDENCE = 0.9
MEDIUM_CONFIDENCE = 0.75
MAX_PAIRWISE = 40_000
MAX_COMPARE_TOKENS = 800


@dataclass(slots=True)
class Sym:
    version_id: int
    path: str
    local_name: str
    name: str
    kind: str
    signature: str
    body_hash: str
    shape_hash: str
    tokens: list[str]


@dataclass(slots=True)
class Edge:
    old: Sym
    new: Sym
    kind: str
    score: float
    ambiguous: bool
    reasons: dict[str, object]

    @property
    def confidence(self) -> str:
        if (
            self.score >= HIGH_CONFIDENCE
            and not self.ambiguous
            and self.kind
            not in (
                "split",
                "merged",
            )
        ):
            return "high"
        if self.score >= MEDIUM_CONFIDENCE:
            return "medium"
        return "low"


@dataclass(slots=True)
class FilePair:
    old_path: str | None
    new_path: str | None
    git_rename: bool


def _kind_compatible(a: str, b: str) -> bool:
    callable_kinds = {"function", "method"}
    return a == b or (a in callable_kinds and b in callable_kinds)


def _params(signature: str, name: str) -> str:
    idx = signature.find(name)
    return signature[idx + len(name) :] if idx >= 0 else signature


def _path_proximity(a: str, b: str) -> float:
    if a == b:
        return 1.0
    da, db = posixpath.dirname(a), posixpath.dirname(b)
    if da == db:
        return 0.6
    if da.split("/", 1)[0] == db.split("/", 1)[0]:
        return 0.3
    return 0.0


def similarity(old: Sym, new: Sym) -> tuple[float, dict[str, float]]:
    body = Indel.normalized_similarity(
        old.tokens[:MAX_COMPARE_TOKENS], new.tokens[:MAX_COMPARE_TOKENS]
    )
    name = fuzz.ratio(old.name, new.name) / 100.0
    sig = fuzz.ratio(_params(old.signature, old.name), _params(new.signature, new.name)) / 100.0
    path = _path_proximity(old.path, new.path)
    score = 0.55 * body + 0.15 * sig + 0.15 * name + 0.15 * path
    return score, {
        "body": round(body, 3),
        "name": round(name, 3),
        "signature": round(sig, 3),
        "path": round(path, 3),
    }


def _move_kind(old: Sym, new: Sym) -> str:
    if old.path == new.path:
        return "renamed" if old.local_name != new.local_name else "modified"
    return "moved"


def match(
    old_files: dict[str, list[Sym]],
    new_files: dict[str, list[Sym]],
    pairs: list[FilePair],
) -> list[Edge]:
    edges: list[Edge] = []
    matched_old: set[int] = set()
    matched_new: set[int] = set()

    # Stage 1: same file or Git file rename, same local name.
    for pair in pairs:
        if pair.old_path is None or pair.new_path is None:
            continue
        olds: dict[str, list[Sym]] = defaultdict(list)
        for sym in old_files.get(pair.old_path, []):
            olds[sym.local_name].append(sym)
        for new in new_files.get(pair.new_path, []):
            bucket = olds.get(new.local_name)
            if not bucket:
                continue
            old = bucket.pop(0)
            if not _kind_compatible(old.kind, new.kind):
                continue
            same_body = old.shape_hash == new.shape_hash
            if pair.old_path != pair.new_path:
                kind = "file_renamed"
            else:
                kind = "identical" if same_body else "modified"
            if same_body:
                score = 1.0
                reasons: dict[str, object] = {"stage": "qualified_name", "body": 1.0}
            else:
                sim, parts = similarity(old, new)
                score = round(0.9 + 0.1 * parts["body"], 4)
                reasons = {"stage": "qualified_name", **parts, "similarity": round(sim, 3)}
            if pair.git_rename:
                reasons["git_rename"] = True
            edges.append(Edge(old, new, kind, score, False, reasons))
            matched_old.add(old.version_id)
            matched_new.add(new.version_id)

    rest_old = [s for syms in old_files.values() for s in syms if s.version_id not in matched_old]
    rest_new = [s for syms in new_files.values() for s in syms if s.version_id not in matched_new]

    # Stage 2: exact normalized shape.
    by_shape: dict[str, list[Sym]] = defaultdict(list)
    for sym in rest_old:
        by_shape[sym.shape_hash].append(sym)
    new_by_shape: dict[str, list[Sym]] = defaultdict(list)
    for sym in rest_new:
        new_by_shape[sym.shape_hash].append(sym)
    for shape, news in new_by_shape.items():
        olds = [o for o in by_shape.get(shape, []) if o.version_id not in matched_old]
        if not olds:
            continue
        if len(olds) == 1 and len(news) == 1:
            old, new = olds[0], news[0]
            edges.append(
                Edge(old, new, _move_kind(old, new), 0.97, False, {"stage": "shape", "body": 1.0})
            )
            matched_old.add(old.version_id)
            matched_new.add(new.version_id)
            continue
        # Ambiguous: several identical bodies. Prefer exact local-name agreement.
        for new in news:
            same_name = [o for o in olds if o.local_name == new.local_name]
            cands = same_name if len(same_name) == 1 else olds
            ambiguous = len(cands) > 1
            for old in cands:
                score = 0.97 if not ambiguous else round(0.97 / len(cands) + 0.3, 3)
                edges.append(
                    Edge(
                        old,
                        new,
                        _move_kind(old, new),
                        score,
                        ambiguous,
                        {"stage": "shape", "body": 1.0, "candidates": len(cands)},
                    )
                )
                matched_old.add(old.version_id)
            matched_new.add(new.version_id)

    rest_old = [s for s in rest_old if s.version_id not in matched_old]
    rest_new = [s for s in rest_new if s.version_id not in matched_new]
    if not rest_old or not rest_new:
        return edges

    # Stage 3: scored candidates.
    restrict = len(rest_old) * len(rest_new) > MAX_PAIRWISE
    old_names: dict[str, int] = defaultdict(int)
    new_names: dict[str, int] = defaultdict(int)
    for s in rest_old:
        old_names[s.name] += 1
    for s in rest_new:
        new_names[s.name] += 1
    scored: dict[int, list[tuple[float, Sym, dict[str, float]]]] = defaultdict(list)
    for new in rest_new:
        for old in rest_old:
            if not _kind_compatible(old.kind, new.kind):
                continue
            if restrict and old.name != new.name and old.path != new.path:
                continue
            score, parts = similarity(old, new)
            if (
                old.name == new.name
                and old_names[old.name] == 1
                and new_names[new.name] == 1
                and parts["body"] >= 0.8
            ):
                # A unique same-name pair with a highly similar body: moved and tweaked.
                score = max(score, 0.85 + 0.15 * parts["body"])
            if score >= CANDIDATE_THRESHOLD and parts["body"] >= 0.5:
                scored[new.version_id].append((score, old, parts))
    new_by_id = {s.version_id: s for s in rest_new}

    # Which new symbols chose each old symbol as their best candidate.
    best_for_old: dict[int, list[int]] = defaultdict(list)
    for new_id, cands in scored.items():
        cands.sort(key=lambda c: (-c[0], c[1].version_id))
        best_for_old[cands[0][1].version_id].append(new_id)

    for new_id, cands in scored.items():
        new = new_by_id[new_id]
        top_score = cands[0][0]
        near = [c for c in cands if top_score - c[0] <= TIE_MARGIN]
        merged = [
            c
            for c in cands
            if len(best_for_old[c[1].version_id]) == 1 and c[0] >= MEDIUM_CONFIDENCE
        ]
        if len(merged) >= 2 and all(best_for_old[c[1].version_id] == [new_id] for c in merged):
            for score, old, parts in merged:
                edges.append(
                    Edge(
                        old, new, "merged", round(score, 4), False, {"stage": "similarity", **parts}
                    )
                )
            continue
        ambiguous = len(near) > 1
        for score, old, parts in near:
            siblings = best_for_old[old.version_id]
            kind = "split" if len(siblings) > 1 else _move_kind(old, new)
            reasons: dict[str, object] = {"stage": "similarity", **parts}
            if ambiguous:
                reasons["candidates"] = len(near)
            edges.append(Edge(old, new, kind, round(score, 4), ambiguous, reasons))
    return edges


# -- persistence ------------------------------------------------------------------------


def load_symbols(
    conn: sqlite3.Connection, repository_id: int, path_id: int, path: str, blob_sha: str
) -> list[Sym]:
    rows = conn.execute(
        """
        SELECT sv.id, bs.local_name, bs.name, bs.kind, bs.signature, bs.body_hash,
               bs.shape_hash, bs.tokens
        FROM blob_symbols bs
        JOIN symbol_versions sv
          ON sv.blob_symbol_id = bs.id AND sv.repository_id = ? AND sv.path_id = ?
        WHERE bs.blob_sha = ?
        ORDER BY bs.start_byte
        """,
        (repository_id, path_id, blob_sha),
    ).fetchall()
    return [
        Sym(
            version_id=r[0],
            path=path,
            local_name=r[1],
            name=r[2],
            kind=r[3],
            signature=r[4],
            body_hash=r[5],
            shape_hash=r[6],
            tokens=r[7].split(" ") if r[7] else [],
        )
        for r in rows
    ]


def store_edges(
    conn: sqlite3.Connection,
    repository_id: int,
    commit_sha: str,
    parent_sha: str,
    edges: list[Edge],
) -> None:
    conn.executemany(
        """
        INSERT OR IGNORE INTO lineage_edges
            (repository_id, commit_sha, parent_sha, from_version, to_version, kind, score,
             confidence, ambiguous, matcher_version, reasons)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        [
            (
                repository_id,
                commit_sha,
                parent_sha,
                e.old.version_id,
                e.new.version_id,
                e.kind,
                e.score,
                e.confidence,
                int(e.ambiguous),
                MATCHER_VERSION,
                json.dumps(e.reasons, sort_keys=True),
            )
            for e in edges
        ],
    )
