# ADR 0009: BM25 hybrid reranking and ConfigMap release gate (Part C)

## Status

Implemented and committed on `feat/ragops-part-c` (`8691129`, 25 November 2026);
release-gate fallback for PyYAML-free slim containers refined on 26 November 2026.

---

## Context

Assignment 03 Part C (Paper §4.1(d), §4.2.5, §4.2.6) requires evaluating one controlled
pipeline change across all 3 Part B levels, gating release through configurable thresholds,
and integrating rollout/rollback with Kubernetes ConfigMaps.

Dense retrieval alone (`reranker=none`) struggles when numeric clauses, course codes, or
specific section qualifiers compete against semantically broad policy prose, whereas
over-restricting retrieval (`top_k=1`, high relevance floor) harms multi-chunk recall.

---

## Decision

### C1 — Pure-Python BM25 + Dense Hybrid Reranker (`api/app/retrieval/rerank.py`)

`rerank_passages(question, passages, method="bm25_hybrid", dense_weight=0.70)` computes
min-max normalized Okapi BM25 scores (`k1=1.5`, `b=0.75`, plus an exact-number bonus for
policy figures/percentages) over the retrieved candidate pool and blends `0.70 * dense +
0.30 * bm25`, emitting `RERANKER`, `reranked_order`, and `rerank_ms` into telemetry.

| Config | Clean recall@5 | Noisy recall@5 | Faithfulness | Abstention | Citation Validity | p95 (ms) | Gate |
|---|---:|---:|---:|---:|---:|---:|:---:|
| Baseline (`none`, k=5) | 0.9808 | 0.9038 | 1.0000 | 1.0000 | 1.0000 | 7.86 | — |
| Candidate (`bm25_hybrid`, k=5) | **1.0000** | **0.9231** | 1.0000 | 1.0000 | 1.0000 | 7.52 | **PASS (exit 0)** |
| Degraded (`none`, k=1, floor=0.84) | 0.6346 | 0.7692 | 1.0000 | 1.0000 | 1.0000 | 8.62 | **FAIL (exit 1)** |

### C2 — ConfigMap-Driven 5-Check Release Gate (`eval/gate.py`, `eval/gate_thresholds.yaml`)

`eval/gate.py` enforces 5 checks loaded from `eval/gate_thresholds.yaml` and overridden by
environment variables (`MAX_RECALL5_DROP`, `MIN_FAITHFULNESS`, `MAX_P95_LATENCY_MS`,
`MIN_ABSTENTION_CORRECTNESS`, `MIN_CITATION_VALIDITY`) backed by `k8s/base/gate-configmap.yaml`:
- Setting `MAX_P95_LATENCY_MS=1.0` flips the passing candidate from exit `0` (`RELEASE`) to
  exit `1` (`REJECT`) without rebuilding any code or image.

---

## Consequences

- `RERANKER=bm25_hybrid` is promoted to `k8s/base/configmap.yaml` and tested in
  `k8s/candidate-deployment.yaml`.
- Normalization within a single candidate pool can elevate top-1 blended scores on
  completely unrelated topics (`0.8588` in `trace-d-005`), so query-level relevance floors
  must remain paired with `validate_grounding()` downstream safety checks.
