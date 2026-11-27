"""Reproducible Part C Change Experiment + Release Gate Demo.

Compares across all 3 levels:
  1. Baseline (`reranker=none`, `top_k=5`)
  2. Passing candidate (`reranker=bm25_hybrid`, `top_k=5`)
  3. Failing candidate (`reranker=none`, `top_k=1`, `relevance_floor=0.84`)

Also proves ConfigMap threshold override (`MAX_P95_LATENCY_MS`) flips gate decision
from PASS (exit 0) to FAIL (exit 1) without rebuilding code or container images.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "eval"))

from ragops_eval import run_suite  # noqa: E402


def _run_gate_cli(cand: Path, base: Path, out: Path, extra_env: dict[str, str] | None = None) -> tuple[int, str]:
    env = dict(os.environ)
    if extra_env:
        env.update(extra_env)
    proc = subprocess.run(
        [sys.executable, str(ROOT / "eval" / "gate.py"),
         "--candidate", str(cand), "--baseline", str(base), "--out", str(out)],
        capture_output=True, text=True, encoding="utf-8", env=env,
    )
    return proc.returncode, proc.stdout + proc.stderr


def main() -> int:
    results = ROOT / "eval" / "results"
    results.mkdir(parents=True, exist_ok=True)

    base_path = results / "part_b_baseline.json"
    if not base_path.exists():
        base_report = run_suite(reranker="none", top_k=5, relevance_floor=0.62, seed=42)
        base_path.write_text(json.dumps(base_report, indent=2), encoding="utf-8")
    else:
        base_report = json.loads(base_path.read_text(encoding="utf-8"))

    # Passing candidate: hybrid BM25 + dense reranker
    pass_cand = run_suite(reranker="bm25_hybrid", top_k=5, relevance_floor=0.62, seed=42)
    pass_cand_path = results / "part_c_candidate_pass.json"
    pass_cand_path.write_text(json.dumps(pass_cand, indent=2), encoding="utf-8")

    # Failing candidate: aggressive top_k=1 & over-strict floor drops recall@5 sharply
    fail_cand = run_suite(reranker="none", top_k=1, relevance_floor=0.84, seed=42)
    fail_cand_path = results / "part_c_candidate_fail.json"
    fail_cand_path.write_text(json.dumps(fail_cand, indent=2), encoding="utf-8")

    rc_pass, out_pass = _run_gate_cli(pass_cand_path, base_path, results / "part_c_gate_pass.json")
    rc_fail, out_fail = _run_gate_cli(fail_cand_path, base_path, results / "part_c_gate_fail.json")
    # Demonstrate ConfigMap threshold edit flipping passing candidate to FAIL without image rebuild
    rc_flip, out_flip = _run_gate_cli(
        pass_cand_path, base_path, results / "part_c_gate_configmap_flip.json",
        extra_env={"MAX_P95_LATENCY_MS": "1.0"},
    )

    assert rc_pass == 0, f"Expected PASS candidate gate to exit 0, got {rc_pass}\n{out_pass}"
    assert rc_fail == 1, f"Expected FAIL candidate gate to exit 1, got {rc_fail}\n{out_fail}"
    assert rc_flip == 1, f"Expected tight MAX_P95_LATENCY_MS=1.0 gate flip to exit 1, got {rc_flip}\n{out_flip}"

    comparison = {
        "change_description": "Enable pure-Python BM25+dense hybrid reranker (`RERANKER=bm25_hybrid`)",
        "baseline": _extract_summary(base_report),
        "passing_candidate": _extract_summary(pass_cand),
        "failing_candidate": _extract_summary(fail_cand),
        "gates": {
            "passing_candidate_exit": rc_pass,
            "failing_candidate_exit": rc_fail,
            "configmap_tightened_exit": rc_flip,
        },
        "release_decision": "RELEASE passing candidate (RERANKER=bm25_hybrid) and REJECT degraded top_k=1/floor=0.84",
    }
    (results / "part_c_comparison.json").write_text(json.dumps(comparison, indent=2), encoding="utf-8")

    md = _render_comparison_md(comparison)
    (results / "part_c_comparison.md").write_text(md, encoding="utf-8")
    print(md)
    print("\n--- PASSING GATE STDOUT ---\n" + out_pass)
    print("\n--- FAILING GATE STDOUT ---\n" + out_fail)
    print("\n--- CONFIGMAP FLIP STDOUT ---\n" + out_flip)
    return 0


def _extract_summary(r: dict) -> dict:
    l1 = r["level1_embedding"]
    l2c = r["level2_retrieval"]["clean"]
    l2n = r["level2_retrieval"]["noisy"]
    l3 = r["level3_answers"]
    return {
        "config": r["config"],
        "l1_separation_gap": l1["separation_gap"],
        "clean_recall@3": l2c["recall@3"],
        "clean_recall@5": l2c["recall@5"],
        "clean_mrr": l2c["mrr"],
        "clean_ndcg@5": l2c["ndcg@5"],
        "noisy_recall@5": l2n["recall@5"],
        "noisy_mrr": l2n["mrr"],
        "noisy_ndcg@5": l2n["ndcg@5"],
        "faithfulness": l3["faithfulness"],
        "abstention_correctness": l3["abstention_correctness"],
        "citation_validity": l3["citation_validity"],
        "latency_p50_ms": l3["latency_p50_ms"],
        "latency_p95_ms": l3["latency_p95_ms"],
    }


def _render_comparison_md(comp: dict) -> str:
    b = comp["baseline"]
    p = comp["passing_candidate"]
    f = comp["failing_candidate"]
    rows = [
        ("Level 1 separation gap", f"{b['l1_separation_gap']:.4f}", f"{p['l1_separation_gap']:.4f}", f"{f['l1_separation_gap']:.4f}"),
        ("Level 2 recall@3 (clean)", f"{b['clean_recall@3']:.4f}", f"{p['clean_recall@3']:.4f}", f"{f['clean_recall@3']:.4f}"),
        ("Level 2 recall@5 (clean)", f"{b['clean_recall@5']:.4f}", f"{p['clean_recall@5']:.4f}", f"{f['clean_recall@5']:.4f}"),
        ("Level 2 MRR (clean)", f"{b['clean_mrr']:.4f}", f"{p['clean_mrr']:.4f}", f"{f['clean_mrr']:.4f}"),
        ("Level 2 nDCG@5 (clean)", f"{b['clean_ndcg@5']:.4f}", f"{p['clean_ndcg@5']:.4f}", f"{f['clean_ndcg@5']:.4f}"),
        ("Level 2 recall@5 (noisy)", f"{b['noisy_recall@5']:.4f}", f"{p['noisy_recall@5']:.4f}", f"{f['noisy_recall@5']:.4f}"),
        ("Level 2 MRR (noisy)", f"{b['noisy_mrr']:.4f}", f"{p['noisy_mrr']:.4f}", f"{f['noisy_mrr']:.4f}"),
        ("Level 3 faithfulness", f"{b['faithfulness']:.4f}", f"{p['faithfulness']:.4f}", f"{f['faithfulness']:.4f}"),
        ("Level 3 abstention", f"{b['abstention_correctness']:.4f}", f"{p['abstention_correctness']:.4f}", f"{f['abstention_correctness']:.4f}"),
        ("Level 3 citation validity", f"{b['citation_validity']:.4f}", f"{p['citation_validity']:.4f}", f"{f['citation_validity']:.4f}"),
        ("Level 3 latency p50 (ms)", f"{b['latency_p50_ms']:.2f}", f"{p['latency_p50_ms']:.2f}", f"{f['latency_p50_ms']:.2f}"),
        ("Level 3 latency p95 (ms)", f"{b['latency_p95_ms']:.2f}", f"{p['latency_p95_ms']:.2f}", f"{f['latency_p95_ms']:.2f}"),
    ]
    lines = [
        "# Part C1/C2 — 3-Level Change Experiment & Release Gate Comparison",
        "",
        "| Metric | Baseline (`none`, k=5) | Passing (`bm25_hybrid`, k=5) | Failing (`none`, k=1, floor=0.84) |",
        "| --- | ---: | ---: | ---: |",
    ]
    for label, bv, pv, fv in rows:
        lines.append(f"| {label} | {bv} | {pv} | {fv} |")
    lines.extend([
        "",
        f"- Passing candidate gate exit code: `{comp['gates']['passing_candidate_exit']}`",
        f"- Failing candidate gate exit code: `{comp['gates']['failing_candidate_exit']}`",
        f"- ConfigMap tightened (`MAX_P95_LATENCY_MS=1.0`) exit code: `{comp['gates']['configmap_tightened_exit']}`",
        f"- Decision: **{comp['release_decision']}**",
        "",
    ])
    return "\n".join(lines)


if __name__ == "__main__":
    sys.exit(main())
