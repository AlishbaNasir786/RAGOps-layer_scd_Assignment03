"""Unit and integration tests for Part B 3-level RAGOps evaluation suite."""

from __future__ import annotations

import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
EVAL_DIR = HERE.parent
ROOT = EVAL_DIR.parent
sys.path.insert(0, str(EVAL_DIR))

from ragops_eval import (  # noqa: E402
    evaluate_judge_agreement,
    evaluate_level1_embedding,
    format_markdown_summary,
    load_jsonl,
    ndcg_at_k,
    recall_at_k,
    reciprocal_rank,
    run_suite,
)


def test_golden_jsonl_satisfies_assignment_counts():
    rows = load_jsonl(EVAL_DIR / "golden.jsonl")
    assert len(rows) >= 25
    answerable = [r for r in rows if not r.get("must_abstain")]
    unanswerable = [r for r in rows if r.get("must_abstain")]
    hard = [r for r in rows if r.get("difficulty") == "hard"]
    human = [r for r in rows if r.get("author_type") == "human"]
    reviewed_synth = [
        r for r in rows if r.get("author_type") == "synthetic" and r.get("reviewed_by_human")
    ]
    assert len(answerable) >= 15
    assert len(unanswerable) >= 5
    assert len(hard) >= 5
    assert len(human) >= 8
    assert len(reviewed_synth) >= 8
    for r in answerable:
        assert r.get("relevant"), f"{r['id']} missing relevant passages"
        for ref in r["relevant"]:
            assert ref.get("source") and ref.get("section")


def test_level1_embedding_separates_paraphrases_from_unrelated():
    l1 = evaluate_level1_embedding(EVAL_DIR / "embedding_pairs.jsonl")
    assert l1["paraphrase_pairs"] >= 15
    assert l1["unrelated_pairs"] >= 15
    assert l1["mean_paraphrase_cosine"] > l1["mean_unrelated_cosine"]
    assert l1["separation_gap"] > 0.15
    assert l1["determinism_max_abs_diff"] == 0.0


def test_level2_mrr_and_ndcg_exact_calculations():
    rel = [{"source": "a.md", "section": "1"}]
    hits = [
        {"source": "b.md", "section": "2"},
        {"source": "a.md", "section": "1"},
    ]
    assert recall_at_k(rel, hits, 1) == 0.0
    assert recall_at_k(rel, hits, 3) == 1.0
    assert reciprocal_rank(rel, hits, 5) == 0.5
    assert 0.60 < ndcg_at_k(rel, hits, 5) < 0.65


def test_human_faithfulness_judge_agreement():
    labels = load_jsonl(EVAL_DIR / "faithfulness_labels.jsonl")
    assert len(labels) >= 8
    res = evaluate_judge_agreement(EVAL_DIR / "faithfulness_labels.jsonl")
    assert res["agreement_rate"] >= 0.90


def test_full_three_level_suite_runs_and_is_deterministic():
    report = run_suite(reranker="bm25_hybrid", top_k=5, seed=42)
    assert report["recall@5"] >= 0.85
    assert report["abstention_correctness"] == 1.0
    assert report["citation_validity"] == 1.0
    assert report["faithfulness"] >= 0.85
    assert report["stochasticity"]["deltas"]["recall@5"] == 0.0
    assert report["stochasticity"]["deltas"]["faithfulness"] == 0.0
    md = format_markdown_summary(report)
    assert "Level 1" in md and "Level 2" in md and "Level 3" in md
