#!/usr/bin/env python3
"""Part C2 ConfigMap-driven Release Gate for 3-level RAGOps Evaluation.

Usage:
    python eval/gate.py --candidate eval/results/cand.json --baseline eval/results/base.json
    MAX_P95_LATENCY_MS=1.0 python eval/gate.py --candidate ... --baseline ...

Exits 0 on PASS, 1 on FAIL.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
from pathlib import Path
from typing import Any

try:
    import yaml
except ImportError:  # pragma: no cover - slim runtime containers without PyYAML
    yaml = None  # type: ignore[assignment]

HERE = Path(__file__).resolve().parent


def _parse_simple_yaml(raw_text: str) -> dict[str, Any]:
    parsed: dict[str, Any] = {}
    for line in raw_text.splitlines():
        clean = line.split("#", 1)[0].strip()
        if not clean or ":" not in clean:
            continue
        k, v = clean.split(":", 1)
        parsed[k.strip()] = v.strip().strip("\"'")
    return parsed


def load_thresholds(path: Path) -> dict[str, float]:
    raw_text = path.read_text(encoding="utf-8") if path.exists() else ""
    if yaml is not None and raw_text:
        data = yaml.safe_load(raw_text) or {}
    else:
        data = _parse_simple_yaml(raw_text)
    env_map = {
        "max_recall5_drop": "MAX_RECALL5_DROP",
        "min_faithfulness": "MIN_FAITHFULNESS",
        "max_p95_latency_ms": "MAX_P95_LATENCY_MS",
        "min_abstention_correctness": "MIN_ABSTENTION_CORRECTNESS",
        "min_citation_validity": "MIN_CITATION_VALIDITY",
    }
    thresholds: dict[str, float] = {}
    for key, env_key in env_map.items():
        raw = os.environ.get(env_key, data.get(key))
        if raw is None:
            raise ValueError(f"Missing release gate threshold: {key} ({env_key})")
        val = float(raw)
        if not math.isfinite(val):
            raise ValueError(f"Non-finite threshold {key}: {raw}")
        thresholds[key] = val
    return thresholds


def _finite(val: Any) -> bool:
    return isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(val)


def evaluate_release_gate(
    candidate: dict[str, Any],
    baseline: dict[str, Any],
    thresholds: dict[str, float],
) -> dict[str, Any]:
    """Apply all Part C2 release gate checks and return structured decision report."""
    failures: list[str] = []
    checks: list[dict[str, Any]] = []

    def record(name: str, cand_val: Any, base_val: Any, rule: str, passed: bool, detail: str) -> None:
        checks.append({
            "check": name,
            "baseline": base_val,
            "candidate": cand_val,
            "rule": rule,
            "passed": passed,
            "detail": detail,
        })
        if not passed:
            failures.append(detail)

    for metric in ("recall@5", "faithfulness", "abstention_correctness", "citation_validity", "p95_latency_ms"):
        if not _finite(candidate.get(metric)):
            record(metric, candidate.get(metric), baseline.get(metric), "finite numeric", False,
                   f"Missing or non-finite candidate metric: {metric}")
            return {"passed": False, "decision": "REJECT", "failures": failures, "checks": checks, "thresholds": thresholds}

    # 1. recall@5 regression vs baseline
    base_r5 = float(baseline["recall@5"])
    cand_r5 = float(candidate["recall@5"])
    max_drop = thresholds["max_recall5_drop"]
    drop = base_r5 - cand_r5
    r5_ok = drop <= max_drop + 1e-12
    record(
        "recall@5", round(cand_r5, 6), round(base_r5, 6),
        f"drop <= {max_drop:.4f}",
        r5_ok,
        f"recall@5 drop {drop:+.4f} exceeds max allowed {max_drop:.4f} ({cand_r5:.4f} vs {base_r5:.4f})"
        if not r5_ok else f"drop {drop:+.4f} <= {max_drop:.4f}",
    )

    # 2. Faithfulness >= min_faithfulness
    cand_faith = float(candidate["faithfulness"])
    min_faith = thresholds["min_faithfulness"]
    faith_ok = cand_faith + 1e-12 >= min_faith
    record(
        "faithfulness", round(cand_faith, 6), round(float(baseline.get("faithfulness", 0.0)), 6),
        f">= {min_faith:.4f}",
        faith_ok,
        f"faithfulness {cand_faith:.4f} < minimum {min_faith:.4f}"
        if not faith_ok else f"{cand_faith:.4f} >= {min_faith:.4f}",
    )

    # 3. p95 latency <= max_p95_latency_ms
    cand_lat = float(candidate["p95_latency_ms"])
    max_lat = thresholds["max_p95_latency_ms"]
    lat_ok = cand_lat <= max_lat + 1e-12
    record(
        "p95_latency_ms", round(cand_lat, 3), round(float(baseline.get("p95_latency_ms", 0.0)), 3),
        f"<= {max_lat:.1f} ms",
        lat_ok,
        f"p95 latency {cand_lat:.2f}ms exceeds ceiling {max_lat:.1f}ms"
        if not lat_ok else f"{cand_lat:.2f}ms <= {max_lat:.1f}ms",
    )

    # 4. Abstention correctness >= max(threshold, baseline)
    base_abs = float(baseline["abstention_correctness"])
    cand_abs = float(candidate["abstention_correctness"])
    req_abs = max(thresholds["min_abstention_correctness"], base_abs)
    abs_ok = cand_abs + 1e-12 >= req_abs
    record(
        "abstention_correctness", round(cand_abs, 6), round(base_abs, 6),
        f">= {req_abs:.4f}",
        abs_ok,
        f"abstention correctness {cand_abs:.4f} < required {req_abs:.4f}"
        if not abs_ok else f"{cand_abs:.4f} >= {req_abs:.4f}",
    )

    # 5. Citation validity >= min_citation_validity
    cand_cit = float(candidate["citation_validity"])
    min_cit = thresholds["min_citation_validity"]
    cit_ok = cand_cit + 1e-12 >= min_cit
    record(
        "citation_validity", round(cand_cit, 6), round(float(baseline.get("citation_validity", 0.0)), 6),
        f">= {min_cit:.4f}",
        cit_ok,
        f"citation validity {cand_cit:.4f} < minimum {min_cit:.4f}"
        if not cit_ok else f"{cand_cit:.4f} >= {min_cit:.4f}",
    )

    passed = len(failures) == 0
    return {
        "passed": passed,
        "decision": "RELEASE" if passed else "REJECT",
        "failures": failures,
        "checks": checks,
        "thresholds": thresholds,
        "candidate_config": candidate.get("config", {}),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Apply ConfigMap-driven RAGOps release gate.")
    parser.add_argument("--candidate", type=Path, required=True)
    parser.add_argument("--baseline", type=Path, required=True)
    parser.add_argument("--thresholds", type=Path, default=HERE / "gate_thresholds.yaml")
    parser.add_argument("--out", type=Path, default=None)
    args = parser.parse_args()

    candidate = json.loads(args.candidate.read_text(encoding="utf-8"))
    baseline = json.loads(args.baseline.read_text(encoding="utf-8"))
    thresholds = load_thresholds(args.thresholds)
    result = evaluate_release_gate(candidate, baseline, thresholds)

    print(f"RELEASE GATE DECISION: {result['decision']}")
    print(f"{'Metric':<25} {'Baseline':>10} {'Candidate':>10} {'Rule':<18} {'Status'}")
    print("-" * 78)
    for chk in result["checks"]:
        b_str = str(chk["baseline"]) if chk["baseline"] is not None else "-"
        c_str = str(chk["candidate"])
        st = "PASS" if chk["passed"] else "FAIL"
        print(f"{chk['check']:<25} {b_str:>10} {c_str:>10} {chk['rule']:<18} {st}")
    if result["failures"]:
        print("\nGate Failures:")
        for msg in result["failures"]:
            print(f"  - {msg}")

    if args.out is not None:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(result, indent=2), encoding="utf-8")

    return 0 if result["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
