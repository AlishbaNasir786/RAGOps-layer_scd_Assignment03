# ADR 0005: Document verification pipeline (Part A1)

## Status

Implemented through S23 on 25 November 2026. Offline unit tests (15 functions in
`indexer/tests/test_verify.py`) and integration demo (`scripts/run_part_a.py`) pass on
Corpus Batch B.

---

## Context

Assignment 03 Part A1 requires that every document entering the data lake pass four
independent quality gates before it is committed to the Chroma index:

| Gate | Failure symptom |
|---|---|
| Quality | Garbled OCR, non-text binary content, alpha-ratio below threshold |
| Completeness | Missing required metadata fields; truncated body text |
| Recency | An older version already superseded in the index; stale dated document |
| Uniqueness | Exact content hash match or high TF-IDF cosine similarity to already-accepted document |

Rejecting a document at verification time is preferable to discovering a corrupt or
duplicate chunk at retrieval time, where it would degrade answer quality silently.

---

## Decision

Implement a `verify_batch(docs, settings, collection)` function in
`indexer/pipeline/verify.py` that runs all four checks in sequence and returns a list of
`VerificationResult` dataclasses.  Each check is an independent helper (`_check_quality`,
`_check_completeness`, `_check_recency`, `_check_uniqueness`) so they are individually
testable and can be extended without touching the orchestrator.

### Quality check

Compute the ratio of ASCII alpha characters to total non-whitespace characters.  Any ratio
below `0.30` is treated as garbled (the threshold catches OCR pages that contain mostly
noise symbols yet still passes short legal identifiers, table numbers and citation strings).
The check runs in O(n) time with no model calls.

### Completeness check

A document is considered complete when:
1. Its `doc_version` metadata field is populated with a non-placeholder value (not
   `"unknown"`, not empty).
2. Its body text ends with a recognisable terminal marker: a heading, punctuation
   (`[.!?]`), or at least 20 characters of prose after the last structural heading.
   This catches documents that were truncated mid-sentence during PDF extraction.

### Recency check

The check compares the document's `doc_version` string against every version that is
currently **active** (not `superseded=true`) in the same policy family in Chroma.  A
document is stale if any active version has a version string that sorts lexicographically
later (e.g. `2026-11 > 2024-06`).  When the incoming document is *newer*, the check
returns `passed=True` and records the supersede event so the incremental pipeline can mark
the older version.

Policy family is inferred from the document filename stem (see `infer_policy_family` in
`verify.py`).  The fallback when no Chroma collection is available is to pass recency
unconditionally so the pipeline can operate offline or in test environments.

### Uniqueness check

Duplicate detection uses a two-tier approach:

1. **Exact match** – SHA-256 hash of the stripped document body.  If any document that has
   already passed verification in the same batch carries the same hash, the check fails
   immediately.  This costs O(n) hash comparisons.

2. **Near-duplicate** – TF-IDF cosine similarity (scikit-learn `TfidfVectorizer` +
   `cosine_similarity`) between the incoming document body and all previously-accepted
   documents.  Any pair with cosine ≥ `near_dup_threshold` (default `0.90`, configurable
   via `IndexerSettings.near_dup_threshold` / env var `NEAR_DUP_THRESHOLD`) is quarantined.

The TF-IDF approach was chosen as the fallback because it requires no Ollama embedding
model, keeps the verifier fully offline, and is fast enough for corpus sizes up to ~10 000
documents (< 2 s at 1 000 documents on a laptop).  When a live Ollama service is present,
the pipeline can substitute real vector cosines; that upgrade is out of scope for A1.

### Disposition logic

| Outcome | Action |
|---|---|
| All 4 checks pass | Document accepted; forwarded to incremental indexer |
| Any check fails (not recency/uniqueness supersede) | Document quarantined to `QUARANTINE_DIR/YYYYMMDD_HHMMSSffffff_<source>` |
| Incoming newer version supersedes existing | Old version archived to `ARCHIVE_DIR/`; new version accepted |
| Stale incoming version (older than active) | Incoming document quarantined; active version unchanged |

The quarantine directory and archive directory are configurable (`quarantine_dir`,
`archive_dir` in `IndexerSettings`).  Both default to subdirectories of `/datalake/` in
production and are overridden with `tmp_path` fixtures in tests.

### Verification report

After every batch `verify_batch` writes a JSON report to `REPORTS_DIR/` recording the
timestamp, per-document pass/fail detail for each check, and any supersede events.  This
provides a persistent audit trail for the RAGOps team.

---

## Consequences

**Positive**

- Corrupt, duplicate and stale documents never enter the index; retrieval quality is
  protected without touching query-time logic.
- Each check is independently tested; regressions are caught at the unit level.
- TF-IDF fallback means the verifier works in CI without a running Ollama service.
- Full JSON audit trail per batch gives the operations team a reproducible record.

**Negative / trade-offs**

- TF-IDF cosine is not as semantically sensitive as embedding cosine; two documents that
  rephrase the same policy in different vocabulary could slip through.  At the current
  corpus scale (< 50 documents) this is acceptable; a future upgrade can substitute
  embedding-based similarity.
- The alpha-ratio quality threshold (0.30) is a heuristic; a document that is legitimately
  mostly numeric (e.g. a financial table) could be falsely quarantined.  The threshold
  should be tuned per corpus or made per-document-type configurable.
- Recency comparison is lexicographic on version strings (`YYYY-MM`).  Documents using a
  different versioning scheme (e.g. `v1.2.3`) require a custom comparator.

---

## Alternatives considered

| Option | Reason rejected |
|---|---|
| Single monolithic check function | Hard to unit-test individual checks; a single bug disables all gates |
| Embedding-only similarity (Ollama required) | Breaks offline CI; adds latency; Ollama unavailable in test environment |
| Re-use existing Chroma vector search for near-dup | Returns approximate nearest neighbours, not cosine threshold; requires a live Chroma instance |
| Reject on any missing metadata field | Too strict for real-world OCR; `doc_version` alone is the minimum actionable gate |
