# RAGOps 3-Level Evaluation Summary (20261125T161225Z)

- **Config:** mode=offline, reranker=none, top_k=5, chunk_size=250, seed=42
- **Golden set:** 32 total (26 answerable, 6 unanswerable, 9 hard, 14 human, 12/18 synthetic reviewed)

## Level 1 — Module Level (Embedding)
| Metric | Value |
| --- | ---: |
| Backend | `deterministic_semantic_hash_v1` |
| Mean paraphrase cosine (18 pairs) | 0.1967 |
| Mean unrelated cosine (18 pairs) | 0.0212 |
| Separation gap | 0.1755 |
| Time per chunk (ms) | 0.2427 |
| Determinism max abs diff | 0.0000000000 |

## Level 2 — Component Level (Retrieval & Noise Test)
| Metric | Clean | Noisy (typos + 4 distractors) | Delta |
| --- | ---: | ---: | ---: |
| recall@3 | 0.9808 | 0.9038 | -0.0769 |
| recall@5 | 0.9808 | 0.9038 | -0.0769 |
| mrr | 0.9615 | 0.8654 | -0.0962 |
| ndcg@5 | 0.9536 | 0.8625 | -0.0911 |

## Level 3 — End-to-End Level (Answers & Latency)
| Metric | Value |
| --- | ---: |
| Faithfulness (grounding support) | 1.0000 |
| Judge vs human agreement (9/10) | 90.00% |
| Abstention correctness | 1.0000 |
| Citation validity | 1.0000 |
| Latency p50 (ms) | 4.868 |
| Latency p95 (ms) | 7.862 |

## Stochasticity Check (Run 1 vs Run 2)
- Metric deltas: `{"recall@3": 0.0, "recall@5": 0.0, "mrr": 0.0, "ndcg@5": 0.0, "faithfulness": 0.0, "abstention_correctness": 0.0, "citation_validity": 0.0, "latency_p95_ms": 0.712}`
- Explanation: Deterministic quality/retrieval/generation scores match identically (0.0 delta) across seeded runs; minor millisecond variation in wall-clock p95 latency reflects OS CPU/timer scheduling.
