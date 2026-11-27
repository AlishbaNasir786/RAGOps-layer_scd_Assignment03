# ADR 0008: Live query coverage checking and Batch B data drift (Part E)

## Status

Implemented on 26 November 2026 (`eval/live_queries.jsonl`, `eval/golden.jsonl`,
`scripts/check_coverage.py`, `scripts/run_part_e.py`, `eval/tests/test_part_e_coverage.py`).

---

## Context

Assignment 03 Part E (Paper §4.2.7) verifies whether the offline golden evaluation
set still matches real user query distributions and measures pipeline drift when
evolving corpus data (Corpus Batch B) is ingested:

| Sub-requirement | Goal |
|---|---|
| E1 | Build a ≥40-query simulated live query log (~28 in-domain, ≥12 uncovered) |
| E2 | Match each live query to its nearest golden question; report share ≥ threshold and list uncovered queries by topic |
| E3 | Ingest Batch B, re-run the Part B evaluation suite, and report metric changes and causes |
| E4 | Add ≥6 golden questions for uncovered topics, re-run, verify coverage rises, and exit non-zero below threshold |

---

## Decision

### E1/E2/E4 — Query Coverage Gate (`scripts/check_coverage.py`)

`eval/live_queries.jsonl` contains **42 simulated user queries**:
- **28 in-domain queries** spanning academic rules, attendance, fees, library, rechecking,
  internship, scholarships, ethics, societies, and known abstention topics.
- **14 uncovered queries** across 4 absent institutional topics:
  `campus_parking` (4), `health_clinic_insurance` (4), `degree_clearance_alumni` (4), and
  `makeup_exam_appeals` (2).

`evaluate_coverage()` represents each query using a hybrid cosine blend (`0.60` TF-IDF
unigram/bigram with light domain-synonym normalization + `0.40` 512-dim deterministic
semantic hash projection).

- **Similarity threshold (`0.25`) justification:** Empirically separates genuine in-domain
  paraphrases (`>= 0.25`) from out-of-coverage queries sharing only question scaffolding
  (`0.0385`–`0.2060`).
- **Coverage share target (`0.85`):** Follows RAGOps Paper §4.2.7 (flag gap below 85%).
- **Before gap closure (`eval/golden_pre_e4.jsonl`, 32 questions):**
  `28 / 42 = 66.67%` (`FAIL`, CLI exit code `1`).
- **After adding 10 reviewed golden questions (`g33–g42` -> `eval/golden.jsonl`, 42 questions):**
  `38 / 42 = 90.48%` (`PASS`, CLI exit code `0`).

### E3 — Batch B Data Drift (`scripts/run_part_e.py`)

Running the Part B `ragops_eval.run_suite()` (`bm25_hybrid`, `k=5`, `floor=0.62`, `seed=42`)
on `eval/fixtures + corpus/batch_a_extra` before Batch B vs after ingesting `corpus/batch_b`
captures exact corpus evolution drift:
- Overall 32-question `recall@5` rose from `0.3462` to `1.0000` (`+0.6538`) because 18 Batch B
  questions gained verified source documents (`b01`–`b05`, `b13`), while Part A verification
  quarantined 7 defective files (`b06`–`b12`) and archived 2 superseded library versions.
- Faithfulness, abstention correctness, and citation validity remained `1.0000`.
- Separate CI `pytest-cov` code coverage check (`api/app`: `92%`, `indexer/pipeline`: `76%`)
  also passes the CI `>= 60%` requirement cleanly.

---

## Consequences

- `scripts/check_coverage.py` acts as a machine-checkable CI/scheduled gate returning exit
  code `1` whenever live query coverage drops below 85%.
- Future additions to uncovered policy domains (parking, clinic, alumni clearance, make-up
  exams) already have regression questions `g33–g42` in `eval/golden.jsonl` ready to flip
  from `must_abstain=true` to answerable once authoritative documents enter the corpus.
