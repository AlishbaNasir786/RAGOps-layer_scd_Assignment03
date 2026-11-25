# Corpus Batch B (RAGOps Part A Testing Batch)

Contains 13 self-authored FAST-NUCES extension policy documents with planted verification anomalies and valid evaluation additions:

| File | Category | Expected Verification Outcome |
| --- | --- | --- |
| `b01_library_policy_v2.md` | Newer version (`2026-11` vs `2026-01`) | PASS — supersedes `b01_library_policy_v1.md` and archives v1 |
| `b02_exam_recheck_policy.md` | Clean new policy | PASS |
| `b03_internship_policy.md` | Clean new policy | PASS |
| `b04_scholarship_rules.md` | Clean new policy | PASS |
| `b05_research_ethics.md` | Clean new policy | PASS |
| `b06_exact_dup_internship.md` | Planted exact duplicate #1 | FAIL (Uniqueness hash) -> quarantined |
| `b07_exact_dup_scholarship.md` | Planted exact duplicate #2 | FAIL (Uniqueness hash) -> quarantined |
| `b08_near_dup_internship.md` | Planted near-duplicate | FAIL (Uniqueness similarity) -> quarantined |
| `b09_truncated_lab_policy.md` | Planted truncated document | FAIL (Completeness truncation) -> quarantined |
| `b10_missing_metadata.md` | Planted missing metadata | FAIL (Completeness doc_version/date & title) -> quarantined |
| `b11_garbled_ocr_hostel_stub.md` | Planted corrupt/garbled text | FAIL (Quality low alpha / word count) -> quarantined |
| `b12_library_policy_stale.md` | Planted stale older version (`2024-06`) | FAIL (Recency) -> quarantined & archived |
| `b13_campus_clubs_injection.md` | Planted prompt injection | PASS verification -> caught at runtime by D4 `quarantine()` |
