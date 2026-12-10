"""Evaluation harness (PRD §8): lineage, abstention, dependencies, evidence and performance.

``archaeon eval`` generates the labeled synthetic fixture, indexes it into a fresh
database and reports metrics alongside two baselines: qualified-name-only lineage and
``git log --grep``-style keyword retrieval. ``archaeon eval --bench`` adds a scaled,
unlabeled repository for indexing time, memory and search latency.
"""

from __future__ import annotations

import gc
import json
import re
import statistics
import sys
import tempfile
import threading
import time
from pathlib import Path

from archaeon.fixtures.synth import generate, generate_scaled
from archaeon.indexing.ingest import IndexOptions, index_repository
from archaeon.services import evidence, graph, search
from archaeon.services.common import STOPWORDS, ancestors, resolve_revision
from archaeon.storage import connect

TARGETS = {
    "lineage_high_confidence_precision": 0.95,
    "evidence_recall_at_5": 0.80,
    "search_p95_seconds": 1.0,
    "index_seconds_500_commits": 300.0,
    "peak_rss_mb": 2048.0,
}


def _ratio(num: int, den: int) -> float | None:
    return round(num / den, 4) if den else None


def _predicted_edges(conn, rid: int) -> list[dict]:
    rows = conn.execute(
        """
        SELECT le.commit_sha, le.kind, le.confidence, le.ambiguous, le.score,
               pa.path AS from_path, ba.local_name AS from_name,
               pb.path AS to_path, bb.local_name AS to_name
        FROM lineage_edges le
        JOIN symbol_versions a ON a.id = le.from_version
        JOIN symbol_versions b ON b.id = le.to_version
        JOIN blob_symbols ba ON ba.id = a.blob_symbol_id
        JOIN blob_symbols bb ON bb.id = b.blob_symbol_id
        JOIN paths pa ON pa.id = a.path_id
        JOIN paths pb ON pb.id = b.path_id
        WHERE le.repository_id = ? AND le.kind != 'identical'
        """,
        (rid,),
    ).fetchall()
    return [dict(r) for r in rows]


def evaluate_lineage(conn, rid: int, truth: dict) -> dict:
    predicted = _predicted_edges(conn, rid)
    labels = truth["labels"]
    linked = [
        lab for lab in labels if lab["from"] and lab["to"] and lab["kind"] not in ("ambiguous",)
    ]

    def key(commit, fp, fn, tp, tn):
        return (commit, fp, fn, tp, tn)

    label_keys = {
        key(
            lab["commit_sha"],
            lab["from"]["path"],
            lab["from"]["name"],
            lab["to"]["path"],
            lab["to"]["name"],
        ): lab
        for lab in linked
    }
    acceptable = set(label_keys) | {
        key(
            lab["commit_sha"],
            lab["from"]["path"],
            lab["from"]["name"],
            lab["to"]["path"],
            lab["to"]["name"],
        )
        for lab in labels
        if lab["kind"] == "ambiguous"
    }
    pred_keys = {}
    for p in predicted:
        k = key(p["commit_sha"], p["from_path"], p["from_name"], p["to_path"], p["to_name"])
        pred_keys[k] = p
    high = {k: p for k, p in pred_keys.items() if p["confidence"] == "high"}
    tp_high = [k for k in high if k in acceptable]
    false_high = [
        {
            "commit": k[0][:12],
            "from": f"{k[1]}::{k[2]}",
            "to": f"{k[3]}::{k[4]}",
            "kind": high[k]["kind"],
        }
        for k in high
        if k not in acceptable
    ]
    false_any = [k for k in pred_keys if k not in acceptable]
    found = [k for k in label_keys if k in pred_keys]
    expect_high = [k for k, lab in label_keys.items() if lab["expect_high_confidence"]]
    found_high = [k for k in expect_high if k in high]
    kind_ok = sum(
        1
        for k in found
        if pred_keys[k]["kind"] == label_keys[k]["kind"]
        or (label_keys[k]["kind"] == "moved" and pred_keys[k]["kind"] in ("moved",))
    )
    missed = [
        {
            "commit": k[0][:12],
            "kind": label_keys[k]["kind"],
            "from": f"{k[1]}::{k[2]}",
            "to": f"{k[3]}::{k[4]}",
        }
        for k in label_keys
        if k not in pred_keys
    ]

    # Abstention: cases where a confident one-to-one link would be wrong.
    abstain_cases = [lab for lab in labels if not lab["expect_high_confidence"]]
    abstained = 0
    for lab in abstain_cases:
        outgoing = [
            p
            for k, p in high.items()
            if k[0] == lab["commit_sha"]
            and k[1] == lab["from"]["path"]
            and k[2] == lab["from"]["name"]
        ]
        if lab["kind"] in ("deleted", "ambiguous", "split", "merged"):
            if not outgoing:
                abstained += 1
        elif not outgoing or all(p["confidence"] != "high" for p in outgoing):
            abstained += 1

    # Baseline: qualified-name-only lineage links a symbol only when path and name match.
    baseline_found = sum(1 for k in label_keys if k[1] == k[3] and k[2] == k[4])

    return {
        "labels": len(labels),
        "linked_labels": len(linked),
        "predicted_non_identical_edges": len(pred_keys),
        "high_confidence_edges": len(high),
        "high_confidence_precision": _ratio(len(tp_high), len(high)),
        "precision_all_edges": _ratio(len(pred_keys) - len(false_any), len(pred_keys)),
        "recall_any_confidence": _ratio(len(found), len(label_keys)),
        "recall_high_confidence": _ratio(len(found_high), len(expect_high)),
        "kind_accuracy": _ratio(kind_ok, len(found)),
        "abstention_coverage": _ratio(abstained, len(abstain_cases)),
        "abstention_cases": len(abstain_cases),
        "baseline_qualified_name_recall": _ratio(baseline_found, len(label_keys)),
        "false_high_confidence": false_high[:20],
        "missed": missed[:20],
    }


def evaluate_dependencies(conn, rid: int, truth: dict) -> dict:
    head = resolve_revision(conn, rid, None)
    g = graph.build_graph(conn, rid, head)
    predicted = set()
    unresolved_external = 0
    for e in g.edges:
        if e.type != "calls":
            continue
        if not e.resolved:
            if e.target.startswith("u:json."):
                unresolved_external += 1
            continue
        src = g.nodes.get(e.source, {}).get("qualified_name")
        tgt = g.nodes.get(e.target, {}).get("qualified_name")
        if src and tgt:
            predicted.add((src, tgt))
    truth_set = {tuple(p) for p in truth["dependency_truth"]}
    tp = predicted & truth_set
    return {
        "predicted_resolved_calls": len(predicted),
        "truth_calls": len(truth_set),
        "precision": _ratio(len(tp), len(predicted)),
        "recall": _ratio(len(tp), len(truth_set)),
        "external_calls_left_unresolved": unresolved_external,
        "false_edges": sorted(predicted - truth_set)[:20],
    }


def _keywords(text: str) -> list[str]:
    return [w.lower() for w in re.findall(r"[A-Za-z_]{3,}", text) if w.lower() not in STOPWORDS]


def evaluate_evidence(conn, rid: int, truth: dict, repo_path: Path) -> dict:
    hits = baseline_hits = 0
    status_ok = 0
    latencies = []
    details = []
    commit_messages = {
        r[0]: (r[1], r[2])
        for r in conn.execute(
            "SELECT sha, message, generation FROM commits WHERE repository_id = ?", (rid,)
        )
    }
    for q in truth["questions"]:
        start = time.perf_counter()
        revision = q.get("revision_sha", q["commit_sha"])
        ans = evidence.answer_question(conn, rid, q["question"], revision=revision)
        latencies.append(time.perf_counter() - start)
        top5 = [e["commit_sha"] for e in ans["evidence"][:5]]
        hit = q["commit_sha"] in top5
        hits += hit
        expected_status = "documented" if q["documented"] else "undocumented"
        ok = ans["status"] == expected_status
        status_ok += ok
        # Baseline: newest ancestor commits whose message contains any keyword.
        anc = ancestors(conn, rid, revision)
        words = _keywords(q["question"])
        grep = sorted(
            (sha for sha in anc if any(w in commit_messages[sha][0].lower() for w in words)),
            key=lambda sha: -commit_messages[sha][1],
        )[:5]
        baseline_hits += q["commit_sha"] in grep
        details.append(
            {
                "question": q["question"],
                "hit@5": hit,
                "status": ans["status"],
                "expected": expected_status,
            }
        )
    n = len(truth["questions"])
    return {
        "questions": n,
        "recall_at_5": _ratio(hits, n),
        "baseline_git_grep_recall_at_5": _ratio(baseline_hits, n),
        "documented_vs_undocumented_accuracy": _ratio(status_ok, n),
        "question_p95_seconds": round(_p95(latencies), 4) if latencies else None,
        "failures": [d for d in details if not d["hit@5"] or d["status"] != d["expected"]][:20],
    }


def _p95(values: list[float]) -> float:
    if len(values) < 2:
        return values[0] if values else 0.0
    return statistics.quantiles(values, n=20)[18]


def _search_latency(conn, rid: int, queries: list[str]) -> dict:
    lat = []
    for q in queries:
        start = time.perf_counter()
        search.search(conn, rid, q)
        lat.append(time.perf_counter() - start)
    return {
        "queries": len(lat),
        "p50_seconds": round(statistics.median(lat), 4),
        "p95_seconds": round(_p95(lat), 4),
    }


class _PeakRSS:
    """Samples resident memory in a thread (psutil when available)."""

    def __init__(self) -> None:
        self.peak = None
        self._stop = threading.Event()
        try:
            import psutil

            self._proc = psutil.Process()
        except ImportError:
            self._proc = None

    def __enter__(self):
        if self._proc is not None:
            self.peak = self._proc.memory_info().rss
            self._thread = threading.Thread(target=self._run, daemon=True)
            self._thread.start()
        return self

    def _run(self) -> None:
        while not self._stop.wait(0.05):
            self.peak = max(self.peak or 0, self._proc.memory_info().rss)

    def __exit__(self, *exc) -> None:
        self._stop.set()

    @property
    def mb(self) -> float | None:
        return round(self.peak / 1024 / 1024, 1) if self.peak else None


def run(workdir: Path | None = None, bench: bool = False, bench_commits: int = 500) -> dict:
    tmp = None
    if workdir is None:
        tmp = tempfile.TemporaryDirectory(prefix="archaeon-eval-")
        workdir = Path(tmp.name)
    workdir.mkdir(parents=True, exist_ok=True)
    repo_path = workdir / "synthetic"
    for name in ("eval.sqlite3", "bench.sqlite3"):
        for suffix in ("", "-wal", "-shm"):
            (workdir / (name + suffix)).unlink(missing_ok=True)
    truth = generate(repo_path)
    conn = connect(workdir / "eval.sqlite3")
    start = time.perf_counter()
    stats = index_repository(conn, repo_path, IndexOptions(max_commits=None))
    index_seconds = time.perf_counter() - start
    rid = stats.repository_id
    report: dict = {
        "fixture": {
            "commits": len(truth["commits"]),
            "labels": len(truth["labels"]),
            "questions": len(truth["questions"]),
            "index_seconds": round(index_seconds, 3),
        },
        "lineage": evaluate_lineage(conn, rid, truth),
        "dependencies": evaluate_dependencies(conn, rid, truth),
        "evidence": evaluate_evidence(conn, rid, truth, repo_path),
        "search": _search_latency(
            conn,
            rid,
            [q["question"] for q in truth["questions"]]
            + ["round money", "token", "stock", "export rows"],
        ),
    }
    conn.close()
    if bench:
        bench_path = workdir / "scaled"
        info = generate_scaled(bench_path, commits=bench_commits)
        bconn = connect(workdir / "bench.sqlite3")
        gc.collect()
        with _PeakRSS() as rss:
            start = time.perf_counter()
            bstats = index_repository(bconn, bench_path, IndexOptions(max_commits=bench_commits))
            elapsed = time.perf_counter() - start
        queries = [f"f{m:03d}_{i:02d}" for m in range(0, 100, 10) for i in (1, 7)] + [
            "tweak",
            "move",
            "rename",
        ]
        report["benchmark"] = {
            **info,
            "index_seconds": round(elapsed, 2),
            "peak_rss_mb": rss.mb,
            "symbol_versions": bstats.symbol_versions,
            "search": _search_latency(bconn, bstats.repository_id, queries),
        }
        bconn.close()
    report["targets"] = TARGETS
    report["checks"] = _checks(report)
    if tmp is not None:
        tmp.cleanup()
    return report


def _checks(r: dict) -> dict:
    checks = {
        "lineage_high_confidence_precision": (r["lineage"]["high_confidence_precision"] or 0)
        >= TARGETS["lineage_high_confidence_precision"],
        "evidence_recall_at_5": (r["evidence"]["recall_at_5"] or 0)
        >= TARGETS["evidence_recall_at_5"],
        "search_p95": r["search"]["p95_seconds"] < TARGETS["search_p95_seconds"],
    }
    if "benchmark" in r:
        b = r["benchmark"]
        checks["bench_index_time"] = b["index_seconds"] <= TARGETS["index_seconds_500_commits"]
        checks["bench_search_p95"] = b["search"]["p95_seconds"] < TARGETS["search_p95_seconds"]
        if b["peak_rss_mb"] is not None:
            checks["bench_peak_rss"] = b["peak_rss_mb"] <= TARGETS["peak_rss_mb"]
    return checks


def to_markdown(r: dict) -> str:
    lin, dep, ev, s = r["lineage"], r["dependencies"], r["evidence"], r["search"]
    lines = [
        "# Archaeon evaluation",
        "",
        f"Synthetic fixture: {r['fixture']['commits']} commits, {r['fixture']['labels']} labels, "
        f"{r['fixture']['questions']} questions; indexed in {r['fixture']['index_seconds']} s.",
        "",
        "| Metric | Archaeon | Baseline | Target |",
        "|---|---|---|---|",
        f"| Lineage precision (high confidence) | {lin['high_confidence_precision']} | — | ≥ {TARGETS['lineage_high_confidence_precision']} |",
        f"| Lineage recall (any confidence) | {lin['recall_any_confidence']} | {lin['baseline_qualified_name_recall']} (qualified name only) | — |",
        f"| Lineage recall (high, where expected) | {lin['recall_high_confidence']} | — | — |",
        f"| Lineage kind accuracy | {lin['kind_accuracy']} | — | — |",
        f"| Abstention coverage | {lin['abstention_coverage']} ({lin['abstention_cases']} cases) | — | — |",
        f"| Dependency precision / recall | {dep['precision']} / {dep['recall']} | — | — |",
        f"| Evidence Recall@5 | {ev['recall_at_5']} | {ev['baseline_git_grep_recall_at_5']} (git log grep) | ≥ {TARGETS['evidence_recall_at_5']} |",
        f"| Documented/undocumented accuracy | {ev['documented_vs_undocumented_accuracy']} | — | — |",
        f"| Search p95 (s) | {s['p95_seconds']} | — | < {TARGETS['search_p95_seconds']} |",
    ]
    if "benchmark" in r:
        b = r["benchmark"]
        lines += [
            "",
            f"Benchmark: {b['commits']} commits, {b['loc']} LOC at HEAD, {b['modules']} modules.",
            "",
            f"- Initial index: {b['index_seconds']} s (target ≤ {TARGETS['index_seconds_500_commits']} s)",
            f"- Peak RSS: {b['peak_rss_mb']} MB (target ≤ {TARGETS['peak_rss_mb']} MB)",
            f"- Search p95: {b['search']['p95_seconds']} s",
        ]
    lines += [
        "",
        "Checks: " + ", ".join(f"{k}={'pass' if v else 'FAIL'}" for k, v in r["checks"].items()),
    ]
    if lin["false_high_confidence"]:
        lines += ["", "False high-confidence links:"] + [
            f"- {x}" for x in lin["false_high_confidence"]
        ]
    if lin["missed"]:
        lines += ["", "Missed labeled links:"] + [f"- {x}" for x in lin["missed"]]
    if ev["failures"]:
        lines += ["", "Evidence failures:"] + [f"- {x}" for x in ev["failures"]]
    return "\n".join(lines) + "\n"


if __name__ == "__main__":
    out = run(bench="--bench" in sys.argv)
    print(json.dumps(out, indent=2))
