"""Unit and integration tests for Part E query coverage and gap closure."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
EVAL_DIR = ROOT / "eval"
sys.path.insert(0, str(EVAL_DIR))
sys.path.insert(0, str(ROOT / "scripts"))

from check_coverage import evaluate_coverage, format_coverage_report, load_jsonl  # noqa: E402


def test_live_queries_meet_e1_counts() -> None:
    queries = load_jsonl(EVAL_DIR / "live_queries.jsonl")
    assert len(queries) >= 40
    in_dom = [q for q in queries if q.get("domain") == "in_domain"]
    uncovered = [q for q in queries if q.get("domain") == "uncovered"]
    assert len(in_dom) >= 25
    assert len(uncovered) >= 12


def test_pre_e4_fails_threshold_and_post_e4_passes_gate() -> None:
    queries = load_jsonl(EVAL_DIR / "live_queries.jsonl")
    pre_golden = load_jsonl(EVAL_DIR / "golden_pre_e4.jsonl")
    post_golden = load_jsonl(EVAL_DIR / "golden.jsonl")

    before = evaluate_coverage(queries, pre_golden, sim_threshold=0.25, min_coverage=0.85)
    after = evaluate_coverage(queries, post_golden, sim_threshold=0.25, min_coverage=0.85)

    assert before["passed"] is False
    assert before["coverage_share"] < 0.85
    assert set(before["uncovered_by_topic"]) >= {
        "campus_parking",
        "health_clinic_insurance",
        "degree_clearance_alumni",
        "makeup_exam_appeals",
    }

    assert len(post_golden) - len(pre_golden) >= 6
    assert after["passed"] is True
    assert after["coverage_share"] >= 0.85
    assert after["coverage_share"] > before["coverage_share"]
    assert "PASS" in format_coverage_report(after)


def test_check_coverage_cli_exits_nonzero_below_threshold() -> None:
    proc = subprocess.run(
        [
            sys.executable,
            str(ROOT / "scripts" / "check_coverage.py"),
            "--golden", str(EVAL_DIR / "golden_pre_e4.jsonl"),
            "--queries", str(EVAL_DIR / "live_queries.jsonl"),
            "--sim-threshold", "0.25",
            "--min-coverage", "0.85",
        ],
        capture_output=True,
        text=True,
        cwd=str(ROOT),
    )
    assert proc.returncode == 1
    assert "Uncovered Queries Grouped by Topic" in proc.stdout
