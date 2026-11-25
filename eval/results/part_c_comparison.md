# Part C1/C2 — 3-Level Change Experiment & Release Gate Comparison

| Metric | Baseline (`none`, k=5) | Passing (`bm25_hybrid`, k=5) | Failing (`none`, k=1, floor=0.84) |
| --- | ---: | ---: | ---: |
| Level 1 separation gap | 0.1755 | 0.1755 | 0.1755 |
| Level 2 recall@3 (clean) | 0.9808 | 0.9808 | 0.6346 |
| Level 2 recall@5 (clean) | 0.9808 | 1.0000 | 0.6346 |
| Level 2 MRR (clean) | 0.9615 | 0.9423 | 0.6538 |
| Level 2 nDCG@5 (clean) | 0.9536 | 0.9510 | 0.6390 |
| Level 2 recall@5 (noisy) | 0.9038 | 0.9231 | 0.7692 |
| Level 2 MRR (noisy) | 0.8654 | 0.8846 | 0.8077 |
| Level 3 faithfulness | 1.0000 | 1.0000 | 1.0000 |
| Level 3 abstention | 1.0000 | 1.0000 | 1.0000 |
| Level 3 citation validity | 1.0000 | 1.0000 | 1.0000 |
| Level 3 latency p50 (ms) | 4.87 | 6.23 | 5.32 |
| Level 3 latency p95 (ms) | 7.86 | 10.77 | 12.77 |

- Passing candidate gate exit code: `0`
- Failing candidate gate exit code: `1`
- ConfigMap tightened (`MAX_P95_LATENCY_MS=1.0`) exit code: `1`
- Decision: **RELEASE passing candidate (RERANKER=bm25_hybrid) and REJECT degraded top_k=1/floor=0.84**
