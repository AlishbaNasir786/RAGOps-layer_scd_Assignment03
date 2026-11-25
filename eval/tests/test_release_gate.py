"""Unit tests for Part C2 ConfigMap-driven release gate."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

EVAL_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(EVAL_DIR))

from gate import evaluate_release_gate, load_thresholds  # noqa: E402


def _sample_metrics(**overrides):
    base = {
        "recall@5": 0.96,
        "faithfulness": 0.95,
        "p95_latency_ms": 12.0,
        "abstention_correctness": 1.0,
        "citation_validity": 1.0,
    }
    base.update(overrides)
    return base


def test_release_gate_passes_improving_candidate():
    thresholds = load_thresholds(EVAL_DIR / "gate_thresholds.yaml")
    res = evaluate_release_gate(
        _sample_metrics(**{"recall@5": 0.98, "p95_latency_ms": 14.0}),
        _sample_metrics(),
        thresholds,
    )
    assert res["passed"] is True
    assert res["decision"] == "RELEASE"


def test_release_gate_rejects_recall_drop_beyond_2_points():
    thresholds = load_thresholds(EVAL_DIR / "gate_thresholds.yaml")
    res = evaluate_release_gate(
        _sample_metrics(**{"recall@5": 0.93}),
        _sample_metrics(**{"recall@5": 0.96}),
        thresholds,
    )
    assert res["passed"] is False
    assert res["decision"] == "REJECT"
    assert any("recall@5" in f for f in res["failures"])


def test_release_gate_env_override_flips_decision_without_code_change(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("MAX_P95_LATENCY_MS", "5.0")
    thresholds = load_thresholds(EVAL_DIR / "gate_thresholds.yaml")
    res = evaluate_release_gate(
        _sample_metrics(p95_latency_ms=10.0),
        _sample_metrics(),
        thresholds,
    )
    assert res["passed"] is False
    assert any("latency" in f for f in res["failures"])


def test_release_gate_rejects_lower_abstention_and_missing_metric():
    thresholds = load_thresholds(EVAL_DIR / "gate_thresholds.yaml")
    bad_abs = evaluate_release_gate(
        _sample_metrics(abstention_correctness=0.83),
        _sample_metrics(abstention_correctness=1.0),
        thresholds,
    )
    assert not bad_abs["passed"]
    missing = evaluate_release_gate(
        {"recall@5": 0.96},
        _sample_metrics(),
        thresholds,
    )
    assert not missing["passed"]
