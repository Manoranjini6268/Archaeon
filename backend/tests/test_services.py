from __future__ import annotations

import pytest

from archaeon.services import compare, evidence, export, graph, history, search
from archaeon.services.common import BadRequest, NotFound, resolve_revision, web_base_url


def version_of(conn, rid, rev, qname):
    hits = [
        s for s in history.list_symbols(conn, rid, rev)["symbols"] if s["qualified_name"] == qname
    ]
    assert hits, f"{qname} not found at {rev}"
    return hits[0]["version_id"]


def test_web_base_url():
    assert web_base_url("git@github.com:org/repo.git") == "https://github.com/org/repo"
    assert web_base_url("https://user:tok@github.com/org/repo.git") == "https://github.com/org/repo"
    assert web_base_url("/local/path") is None


def test_resolve_revision(indexed):
    conn, rid, (c1, c2, c3, c4) = indexed
    assert resolve_revision(conn, rid, None) == c4
    assert resolve_revision(conn, rid, "main") == c4
    assert resolve_revision(conn, rid, c2[:10]) == c2
    with pytest.raises(NotFound):
        resolve_revision(conn, rid, "nope")


def test_overview_and_commits(indexed):
    conn, rid, (c1, c2, c3, c4) = indexed
    ov = history.overview(conn, rid)
    assert ov["commits"]["indexed"] == 4
    assert ov["coverage_complete"]
    assert ov["languages"]["python"] == 3
    page = history.list_commits(conn, rid, limit=2)
    assert page["total"] == 4
    assert [c["sha"] for c in page["commits"]] == [c4, c3]
    assert page["commits"][0]["parents"] == [c3]
    scoped = history.list_commits(conn, rid, path="app/util.py")
    assert {c["sha"] for c in scoped["commits"]} == {c1, c3}


def test_tree_and_file_at_old_revision(indexed):
    conn, rid, (c1, *_rest) = indexed
    t = history.tree(conn, rid, c1)
    assert {f["path"] for f in t["files"]} == {"app/__init__.py", "app/auth.py", "app/util.py"}
    f = history.file_at(conn, rid, c1, "app/auth.py")
    assert "def validate(token):" in f["content"]
    assert {s["qualified_name"] for s in f["symbols"]} == {"app.auth.validate", "app.auth.helper"}


def test_lineage_walks_back_through_rename_and_modification(indexed):
    conn, rid, (c1, c2, c3, c4) = indexed
    vid = version_of(conn, rid, c4, "app.security.validate")
    lin = history.lineage(conn, rid, vid)
    kinds = [(e["commit"]["sha"], e["kind"]) for e in lin["edges"]]
    assert (c2, "modified") in kinds
    assert (c4, "file_renamed") in kinds
    assert [n["first_commit"] for n in lin["introduced_in"]] == [c1]
    assert not lin["truncated"]
    detail = history.symbol_detail(conn, rid, vid)
    assert "strict" in detail["source"]


def test_dependency_graph(indexed):
    conn, rid, (c1, c2, c3, c4) = indexed
    vid = version_of(conn, rid, c4, "app.security.validate")
    g = graph.neighborhood(conn, rid, c4, str(vid), depth=1)
    labels = {n["id"]: n for n in g["nodes"]}
    normalize = [n for n in g["nodes"] if n.get("qualified_name") == "app.util.normalize"]
    assert normalize, labels
    call = [e for e in g["edges"] if e["target"] == normalize[0]["id"]]
    assert call and call[0]["type"] == "calls" and call[0]["resolved"]
    assert call[0]["evidence"]["path"] == "app/security.py"
    unresolved = [e for e in g["edges"] if not e["resolved"]]
    assert any(e["target"] == "u:ValueError" for e in g["edges"]) is False  # builtins dropped
    assert all(e["reason"] for e in unresolved)
    overview = graph.neighborhood(conn, rid, c4, None)
    assert any(e["type"] == "imports" for e in overview["edges"])


def test_compare_reports_moves_and_edges(indexed):
    conn, rid, (c1, c2, c3, c4) = indexed
    result = compare.compare(conn, rid, c1, c4)
    statuses = {
        (c["base"]["qualified_name"], c["head"]["qualified_name"], c["status"])
        for c in result["changed"]
    }
    assert ("app.auth.helper", "app.util.helper", "moved") in statuses
    # The file changed too much for git rename detection, so this is a cross-file move.
    assert ("app.auth.validate", "app.security.validate", "moved_modified") in statuses
    assert result["relation"] == "ancestor"
    assert result["commits_between"] == 3
    added_edges = {(e["source"], e["target"]) for e in result["edges_added"]}
    assert ("app.security.validate", "app.util.normalize") in added_edges
    modified = next(c for c in result["changed"] if c["status"] == "moved_modified")
    assert "+    if strict" in modified["diff"]


def test_search_is_constrained_to_ancestry(indexed):
    conn, rid, (c1, c2, c3, c4) = indexed
    res = search.search(conn, rid, "cache poisoning", revision=c4)
    assert res["results"][0]["commit_sha"] == c2
    old = search.search(conn, rid, "cache poisoning", revision=c1)
    assert all(r["commit_sha"] != c2 for r in old["results"])
    sym = search.search(conn, rid, "validate", kinds=("symbol",))
    assert sym["results"][0]["title"] == "app.security.validate"


def test_question_with_documented_reason(indexed):
    conn, rid, (c1, c2, c3, c4) = indexed
    ans = evidence.answer_question(conn, rid, "Why was strict validation added to validate?")
    assert ans["status"] == "documented"
    assert ans["subject"]["qualified_name"] == "app.security.validate"
    labels = {e["label"]: e for e in ans["evidence"]}
    documented = [
        c for c in ans["claims"] if c["kind"] == "documented" and c.get("scope") != "context"
    ]
    assert documented
    assert all(labels[label]["commit_sha"] == c2 for c in documented for label in c["evidence"])
    assert "prevent cache poisoning" in " ".join(c["text"] for c in documented)
    assert all(len(e["text_hash"]) == 64 for e in ans["evidence"])


def test_question_without_reason_abstains(indexed):
    conn, rid, (c1, c2, c3, c4) = indexed
    vid = version_of(conn, rid, c4, "app.util.helper")
    ans = evidence.answer_question(conn, rid, "Why does helper exist?", version_id=vid)
    assert ans["status"] == "undocumented"
    assert "undocumented" in ans["answer"]
    assert not [c for c in ans["claims"] if c["kind"] == "documented"]


def test_claim_validation_rejects_unknown_citations(indexed):
    conn, rid, _ = indexed
    gathered = evidence.gather(conn, rid, "Why was strict validation added to validate?")
    claims = [
        {"text": "made up", "evidence": ["E99"], "kind": "documented"},
        {"text": "uncited", "evidence": [], "kind": "inferred"},
        {"text": "real", "evidence": ["E1"], "kind": "observed"},
    ]
    kept, problems = evidence.validate_claims(claims, gathered["evidence"])
    assert [c["text"] for c in kept] == ["real"]
    assert len(problems) == 2


def test_remote_model_requires_approval(indexed):
    conn, rid, _ = indexed
    ans = evidence.answer_question(
        conn,
        rid,
        "Why was strict validation added?",
        model={"enabled": True, "provider": "anthropic"},
    )
    assert ans["synthesizer"]["type"] == "deterministic"
    assert "allow_remote" in ans["synthesizer"]["fallback_reason"]


def test_exports(indexed):
    conn, rid, (c1, c2, c3, c4) = indexed
    d = export.build_dossier(
        conn, rid, {"kind": "question", "question": "Why was strict validation added to validate?"}
    )
    assert d["schema"] == "archaeon.dossier/v1"
    assert d["repository"]["fingerprint"]
    md = export.to_markdown(d)
    assert "SHA-256 of exact text" in md and c2[:12] in md
    vid = version_of(conn, rid, c4, "app.security.validate")
    sym = export.to_markdown(export.build_dossier(conn, rid, {"kind": "symbol", "version_id": vid}))
    assert "file_renamed" in sym
    cmp_md = export.to_markdown(
        export.build_dossier(conn, rid, {"kind": "compare", "base": c1, "head": c4})
    )
    assert "moved" in cmp_md
    with pytest.raises(BadRequest):
        export.build_dossier(conn, rid, {"kind": "bogus"})
