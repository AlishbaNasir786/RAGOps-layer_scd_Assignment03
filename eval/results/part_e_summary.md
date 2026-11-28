# Part E — Live Query Coverage, Batch B Data Drift & Gap Closure

## E1 / E2 / E4 — Query Coverage Before vs After Closing the Gap
| Stage | Golden Size | Covered / Live | Coverage Share | Gate (>=85%, sim>=0.25) | Exit Code |
|---|---:|---:|---:|:---:|---:|
| Before (Pre-E4) | 32 | 28 / 42 | 66.67% | FAIL | `1` |
| After (+10 questions) | 42 | 38 / 42 | 90.48% | PASS | `0` |

### Uncovered Topics Identified in E2
- **`campus_parking`** (4 queries): What is the annual motorcycle and car parking sticker cost at Campus Gates?; Where do visiting parents obtain a temporary vehicle parking permit at the main gate?; Is overnight student vehicle parking permitted inside the university lot and what towing fine applies?; What speed limit and wheel-clamp penalty apply in the faculty parking zone?
- **`degree_clearance_alumni`** (4 queries): How do graduates obtain Registrar and finance no-dues degree clearance stamps?; What urgent fee applies for sealed HEC degree envelope attestation and apostille verification?; How much does replacing a lost original parchment degree certificate cost via police FIR?; How do graduates renew an expired alumni lifetime campus entry card?
- **`health_clinic_insurance`** (4 queries): What are the weekday operating hours of the on-campus medical clinic and nurse dispensary?; What is the accidental hospitalization reimbursement ceiling under the student health insurance plan?; Within how many days must emergency ambulance bills be submitted to the student wellness desk?; Which mandatory vaccination and TB immunization certificates are checked during first-semester medical clearance?
- **`makeup_exam_appeals`** (2 queries): What medical documentation fee is charged to sit a deferred mid-term make-up examination?; How many days does the Academic Appeals Tribunal take to decide a contested final letter grade?

## E3 — Data Drift (Pre-Batch-B vs Post-Batch-B Ingestion, `bm25_hybrid`)
| Metric | Pre-Batch-B (Batch A only) | Post-Batch-B (+6 verified Batch B docs) | Delta |
|---|---:|---:|---:|
| recall@3 | 0.3269 | 0.9808 | +0.6538 |
| recall@5 | 0.3462 | 1.0000 | +0.6538 |
| mrr | 0.3077 | 0.9423 | +0.6346 |
| ndcg@5 | 0.3154 | 0.9510 | +0.6355 |
| faithfulness | 1.0000 | 1.0000 | +0.0000 |
| abstention_correctness | 1.0000 | 1.0000 | +0.0000 |
| citation_validity | 1.0000 | 1.0000 | +0.0000 |
| latency_p95_ms | 5.1660 | 14.5790 | +9.4130 |

**Drift Analysis:** Ingesting Corpus Batch B added 6 verified policy documents (while Part A quarantined 7 defective files and archived 2 superseded library editions). Across the 32-question golden suite, overall recall@5 rose from 0.3462 to 1.0000 (+0.6538) as the 18 Batch B golden questions gained grounded source coverage; on the pre-existing Batch A subset alone, recall@5 held steady at 1.0000 because new Batch B chunks slightly expanded the retrieval candidate pool without breaking abstention or citation validity (1.0000).
