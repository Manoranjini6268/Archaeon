from __future__ import annotations

import json

from archaeon import evaluation
from archaeon.fixtures.synth import generate


def test_fixture_has_required_coverage(tmp_path):
    truth = generate(tmp_path / "fx")
    kinds = {lab["kind"] for lab in truth["labels"]}
    assert {
        "modified",
        "renamed",
        "moved",
        "file_renamed",
        "split",
        "merged",
        "deleted",
        "ambiguous",
    } <= kinds
    assert len([lab for lab in truth["labels"] if lab["from"] and lab["to"]]) >= 40
    assert len(truth["questions"]) >= 30
    assert (tmp_path / "fx.labels.json").exists()
    json.loads((tmp_path / "fx.labels.json").read_text(encoding="utf-8"))


def test_evaluation_meets_targets(tmp_path):
    report = evaluation.run(tmp_path)
    assert report["lineage"]["high_confidence_precision"] >= 0.95
    assert report["lineage"]["recall_any_confidence"] >= 0.9
    assert (
        report["lineage"]["recall_any_confidence"]
        > report["lineage"]["baseline_qualified_name_recall"]
    )
    assert report["dependencies"]["precision"] == 1.0
    assert report["evidence"]["recall_at_5"] >= 0.8
    assert report["evidence"]["documented_vs_undocumented_accuracy"] >= 0.9
    assert all(report["checks"].values())
    assert "Archaeon evaluation" in evaluation.to_markdown(report)
