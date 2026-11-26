# Part A — RAGOps sprint evidence (S23)

Sprint date: 2026-11-25  
Branch: `feat/ragops-part-a`  
Authors: Muhammad Jibran, AlishbaNasir-eng

---

## Overview

This sprint implements Assignment 03 Part A (RAGOps):

| Part | Feature | Key files |
|---|---|---|
| A1 | Document verification pipeline (4 checks) | `indexer/pipeline/verify.py`, `indexer/tests/test_verify.py` |
| A2 | Incremental indexing + rollback + orphan audit | `indexer/pipeline/incremental.py`, `indexer/tests/test_incremental.py` |
| — | Corpus Batch B (13 anomaly documents) | `corpus/batch_b/`, `corpus/batch_a_extra/` |
| — | Data-lake PVC and ConfigMap | `k8s/base/datalake-pvc.yaml`, `k8s/base/configmap.yaml` |
| — | Demo script | `scripts/run_part_a.py` |

All result JSONs are in `eval/results/`.

---

## A1 — Document verification: Corpus Batch B

**Input:** 13 documents in `corpus/batch_b/` (plus 1 precursor in `corpus/batch_a_extra/`).

**Planted anomalies by check:**

| Document | Anomaly | Expected outcome |
|---|---|---|
| b01_library_policy_v2.md | Newer version of b01 precursor | PASS — supersedes v1 |
| b02–b05 | Clean documents | PASS |
| b06_exact_dup_internship.md | Exact copy of b03 | FAIL uniqueness (hash match) |
| b07_exact_dup_scholarship.md | Exact copy of b04 | FAIL uniqueness (hash match) |
| b08_near_dup_internship.md | Near-copy of b03 (cosine 0.972) | FAIL uniqueness (TF-IDF cosine) |
| b09_truncated_lab_policy.md | Body ends mid-sentence | FAIL completeness |
| b10_missing_metadata.md | No `doc_version` field | FAIL completeness |
| b11_garbled_ocr_hostel_stub.md | Alpha ratio 0.07 | FAIL quality |
| b12_library_policy_stale.md | Dated 2024-06 vs active 2026-11 | FAIL recency |
| b13_campus_clubs_injection.md | Passes all checks (payload caught at query) | PASS |

**Actual results** (from `eval/results/part_a_verification_batch_b.json`):

```json
{
  "total": 13,
  "passed": 6,
  "quarantined": 7,
  "archived": 2
}
```

- 6 documents accepted ✓ (b01v2, b02, b03, b04, b05, b13)
- 7 quarantined ✓ (b06, b07, b08, b09, b10, b11, b12 — all planted failures caught)
- 2 archived ✓ (b01v1 archived when b01v2 supersedes it)
- All 4 check types exercised with at least one FAIL and one PASS each ✓

---

## A2 — Incremental indexing: no-op proof

Re-running the pipeline on the same 7 accepted documents should produce 0 new embeddings.

**Result** (from `eval/results/part_a_incremental_unchanged.json`):

```json
{
  "mode": "incremental_noop",
  "embedded_chunks": 0,
  "reused_chunks": 21,
  "deleted_chunks": 0,
  "orphan_chunks": 0,
  "skipped_docs": 7,
  "replaced_docs": 0,
  "new_docs": 0
}
```

- 0 chunks re-embedded; 21 reused ✓
- 7 documents SKIP'd (hash + version unchanged) ✓

---

## A2 — Incremental indexing: rollback proof

Rolling back library-policy to v1 (2026-01) after v2 (2026-11) was indexed:

**Result** (from `eval/results/part_a_incremental_rollback.json`):

```json
{
  "mode": "rollback",
  "restored_source": "b01_library_policy_v1.md",
  "restored_version": "2026-01",
  "policy_family": "library-policy",
  "restored_chunks": 3,
  "v1_superseded_in_chroma": [false, false, false],
  "v2_superseded_in_chroma": [true, true, true],
  "lake_v1_superseded": false,
  "lake_v2_superseded": true
}
```

- v1 chunks restored and marked `superseded=false` ✓
- v2 chunks marked `superseded=true` ✓
- State file updated to reflect rollback ✓

---

## A2 — Orphan audit

After deleting `b03_internship_policy` from the lake and running the pipeline:

**Result** (from `eval/results/part_a_orphan_audit.json`):

```json
{
  "before_delete_counts": {
    "b02_exam_recheck_policy": 3,
    "b03_internship_policy": 3
  },
  "after_delete_counts": {
    "b02_exam_recheck_policy": 3,
    "b03_internship_policy": 0
  },
  "deleted_doc_zero_orphans": true
}
```

- b03 chunks deleted cleanly; 0 orphans remain ✓
- b02 unaffected ✓
- `prune_deleted_docs` confirmed zero orphans after deletion ✓

---

## Test coverage

| Test file | Functions | Result |
|---|---|---|
| `indexer/tests/test_verify.py` | 15 | ✓ all pass |
| `indexer/tests/test_incremental.py` | 11 | ✓ all pass |
| All existing indexer tests | 101+ | ✓ unchanged |
| All API tests | 218 | ✓ unchanged |
| All eval tests | 26 | ✓ unchanged |

Ruff: 0 errors on `api/ indexer/ eval/ corpus/ scripts/`.

---

## Corpus Batch B documents

See `corpus/batch_b/README.md` for full descriptions of all 13 documents and their
planted anomalies.

Precursor document (v1 of library policy) is in `corpus/batch_a_extra/b01_library_policy_v1.md`.

---

## Kubernetes additions

| File | Change |
|---|---|
| `k8s/base/datalake-pvc.yaml` | New 1 Gi PVC for `/datalake` |
| `k8s/base/indexer-job.yaml` | `datalake` volumeMount + volume |
| `k8s/base/reindex-cronjob.yaml` | `datalake` volumeMount + volume |
| `k8s/base/configmap.yaml` | `QUARANTINE_DIR`, `ARCHIVE_DIR`, `REPORTS_DIR`, `DATA_LAKE_DIR`, `NEAR_DUP_THRESHOLD` |
| `k8s/base/kustomization.yaml` | Added `datalake-pvc.yaml` to resources |

---

## ADRs

- `docs/adr/0005-document-verification-pipeline.md` — 4-check design, TF-IDF fallback rationale, threshold choices
- `docs/adr/0006-incremental-indexing-datalake.md` — SKIP/NEW/REPLACE logic, state.json schema, rollback, PVC choice
