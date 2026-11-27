#!/usr/bin/env python3
"""Part D3 Windowed Trace Log Summary Script.

Summarizes JSONL trace records over a configurable time window:
  - top-1 retrieval similarity distribution (min, p50, mean, p95, max, histogram buckets)
  - abstention rate
  - cache hit rate (HIT / MISS / BYPASS)
  - p95 latency per pipeline stage (embed, retrieve, rerank, generate, guardrail, total)
  - injection attempts flagged (queries + total blocks quarantined)

Usage:
    python scripts/trace_summary.py --window 60m [--file traces/traces.jsonl]
"""

from __future__ import annotations

import argparse
import json
import math
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def parse_window_seconds(spec: str) -> float | None:
    text = spec.strip().lower()
    if text in {"all", "inf", "0"}:
        return None
    m = re.fullmatch(r"(\d+(?:\.\d+)?)([smhd])", text)
    if not m:
        raise ValueError(f"Invalid window specification: {spec} (expected e.g. 60m, 24h, 300s, all)")
    qty = float(m.group(1))
    mult = {"s": 1.0, "m": 60.0, "h": 3600.0, "d": 86400.0}[m.group(2)]
    return qty * mult


def _parse_ts(ts_str: str) -> float:
    cleaned = ts_str.strip()
    if cleaned.endswith("Z"):
        cleaned = cleaned[:-1] + "+00:00"
    dt = datetime.fromisoformat(cleaned)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.timestamp()


def _percentile(values: list[float], p: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = (len(ordered) - 1) * (p / 100.0)
    lo = int(math.floor(idx))
    hi = min(lo + 1, len(ordered) - 1)
    frac = idx - lo
    return ordered[lo] * (1.0 - frac) + ordered[hi] * frac


def _load_records(path: Path) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    for raw in path.read_text(encoding="utf-8-sig").splitlines():
        line = raw.strip()
        if not line:
            continue
        obj = json.loads(line)
        if "trace" in obj and isinstance(obj["trace"], dict):
            obj = obj["trace"]
        records.append(obj)
    return records


def summarize_traces(
    records: list[dict[str, Any]],
    *,
    window_spec: str = "60m",
    anchor: str = "latest",
    now_epoch: float | None = None,
) -> dict[str, Any]:
    window_sec = parse_window_seconds(window_spec)
    parsed: list[tuple[float, dict[str, Any]]] = []
    for rec in records:
        ts_raw = rec.get("timestamp")
        ts = _parse_ts(str(ts_raw)) if ts_raw else 0.0
        parsed.append((ts, rec))

    if window_sec is not None and parsed:
        ref_ts = max(t for t, _ in parsed) if anchor == "latest" else (now_epoch or datetime.now(timezone.utc).timestamp())
        cutoff = ref_ts - window_sec
        selected = [rec for t, rec in parsed if t >= cutoff]
    else:
        selected = [rec for _, rec in parsed]

    n = len(selected)
    top1_scores: list[float] = []
    abstained = 0
    hits = 0
    misses = 0
    bypasses = 0
    injection_queries = 0
    injection_blocks = 0
    stages = ("embed_ms", "retrieve_ms", "rerank_ms", "generate_ms", "guardrail_ms", "total_ms")
    stage_vals: dict[str, list[float]] = {st: [] for st in stages}

    buckets = {"<0.50": 0, "0.50-0.69": 0, "0.70-0.84": 0, "0.85-0.94": 0, "0.95-1.00": 0}

    for rec in selected:
        chunks = rec.get("retrieved_chunks") or []
        top1 = float(rec.get("top1_similarity", chunks[0]["score"] if chunks else 0.0))
        top1_scores.append(top1)
        if top1 < 0.50:
            buckets["<0.50"] += 1
        elif top1 < 0.70:
            buckets["0.50-0.69"] += 1
        elif top1 < 0.85:
            buckets["0.70-0.84"] += 1
        elif top1 < 0.95:
            buckets["0.85-0.94"] += 1
        else:
            buckets["0.95-1.00"] += 1

        resp = rec.get("response") or {}
        if rec.get("abstained") or (resp.get("answered_from_context") is False):
            abstained += 1

        if "cache_status" in rec:
            cs = str(rec.get("cache_status", "BYPASS")).upper()
        elif "cache_hit" in rec:
            cs = "HIT" if rec.get("cache_hit") else "MISS"
        else:
            cs = "BYPASS"
        if cs == "HIT":
            hits += 1
        elif cs == "MISS":
            misses += 1
        else:
            bypasses += 1

        lats = rec.get("latency_per_stage") or rec.get("latency_ms") or {}
        for st in stages:
            if st in lats and lats[st] is not None:
                stage_vals[st].append(float(lats[st]))

        q_inj = 0
        for act in rec.get("guardrail_actions") or []:
            if isinstance(act, dict) and act.get("guardrail") == "quarantine":
                q_inj += int(act.get("removed_blocks", 0))
        if q_inj > 0:
            injection_queries += 1
            injection_blocks += q_inj

    cache_eligible = hits + misses
    return {
        "window": window_spec,
        "anchor": anchor,
        "total_queries": n,
        "top1_similarity_distribution": {
            "min": round(min(top1_scores), 4) if top1_scores else 0.0,
            "p50": round(_percentile(top1_scores, 50.0), 4),
            "mean": round(sum(top1_scores) / len(top1_scores), 4) if top1_scores else 0.0,
            "p95": round(_percentile(top1_scores, 95.0), 4),
            "max": round(max(top1_scores), 4) if top1_scores else 0.0,
            "buckets": buckets,
        },
        "abstention": {
            "count": abstained,
            "rate": round(abstained / n, 4) if n else 0.0,
        },
        "cache": {
            "hits": hits,
            "misses": misses,
            "bypasses": bypasses,
            "eligible": cache_eligible,
            "hit_rate": round(hits / cache_eligible, 4) if cache_eligible else 0.0,
        },
        "p95_stage_latencies_ms": {
            st: round(_percentile(vals, 95.0), 3) for st, vals in stage_vals.items()
        },
        "injection_attempts_flagged": {
            "flagged_queries": injection_queries,
            "total_blocks_removed": injection_blocks,
        },
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Summarize RAGOps query trace logs over a window.")
    parser.add_argument("--file", type=Path, default=Path("traces/traces.jsonl"))
    parser.add_argument("--window", default="60m", help="Time window (e.g. 60m, 24h, all)")
    parser.add_argument("--anchor", choices=["latest", "now"], default="latest")
    parser.add_argument("--out", type=Path, default=None)
    args = parser.parse_args()

    records = _load_records(args.file)
    summary = summarize_traces(records, window_spec=args.window, anchor=args.anchor)
    rendered = json.dumps(summary, indent=2)
    print(rendered)
    if args.out is not None:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(rendered, encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())