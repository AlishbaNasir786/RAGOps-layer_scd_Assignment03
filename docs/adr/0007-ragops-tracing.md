# ADR 0007: Per-query JSONL tracing for RAGOps Part D

## Status

Implemented and committed on `feat/ragops-part-d` on 26 November 2026.
All 223 API tests pass; D1–D5 probes verified end-to-end with `scripts/run_part_d.py`.

---

## Context

Assignment 03 Part D (Paper §3.2.3, §5.1, Table 2) requires complete per-query
observability for the RAG pipeline:

| Sub-requirement | Description |
|---|---|
| D1 | Emit one JSONL record per query covering all pipeline fields |
| D2 | CLI tool to reconstruct full retrieval context and exact prompt from a trace |
| D3 | Windowed summary (top-1 similarity distribution, abstention/cache rates, p95 stage latencies, injection counts) |
| D4 | Prove Batch B document `b13_campus_clubs_injection.md` triggers quarantine action and is captured in the trace |
| D5 | Root-cause an abstention using trace data only (no live-system access) |

The existing observability stack (Prometheus counters/histograms, structured JSON
logs via `logjson`) provided per-request aggregates but no field-level replay
capability. Retrieving the exact retrieval context, reranked order, full prompt,
and per-stage latencies from a past request was impossible.

---

## Decision

### D1 — Per-query JSONL trace record

A new module `api/app/services/tracing.py` exports two functions:

- **`build_trace_record(…)`** — assembles a complete record from the in-flight
  `metrics.QUERY` context variable, the `AskResponse`, and runtime settings.
  Fields include: `trace_id`, `timestamp`, `user_query`, `rewritten_query`,
  `embedding_model/version`, `collection_name/version`, `retrieved_chunks` (full
  pre-floor list with scores/text), `filters_applied`, `reranked_order`,
  `prompt_hash` (SHA-256), `full_prompt` (redacted reasoning excluded),
  `model`, `parameters`, `response`, `citations`, `guardrail_actions`,
  `latency_ms` (per-stage breakdown), `cache_status`, `abstained`,
  `top1_similarity`.

- **`emit_query_trace(record, traces_dir)`** — appends the JSONL line to
  `{traces_dir}/traces.jsonl` and also emits via `logging.getLogger("rahbar.trace")`.
  File writing is best-effort (OSError is logged and swallowed).

The `finally` block in `api/app/routes/ask.py` calls both functions unconditionally
after every request (BYPASS, HIT, and MISS paths), so no request is missed.

### D2 — Trace reconstruction CLI (`scripts/trace_tool.py`)

```
python scripts/trace_tool.py traces/traces.jsonl --trace-id <id>
python scripts/trace_tool.py traces/traces.jsonl --list
python scripts/trace_tool.py traces/traces.jsonl --trace-id <id> --json
```

Reconstructs the exact retrieval context (all pre-floor chunk texts, scores,
sections) and the exact system+user prompt from the JSONL record.

### D3 — Windowed summary (`scripts/trace_summary.py`)

`summarize_traces(records, window_spec, anchor)` returns:

- `top1_similarity_distribution` — min/p50/mean/p95/max + histogram buckets
- `abstention` — count + rate
- `cache` — hits/misses/bypasses/eligible/hit_rate
- `p95_stage_latencies_ms` — per-stage p95 (embed, retrieve, rerank, generate, guardrail, total)
- `injection_attempts_flagged` — flagged_queries + total_blocks_removed

### D4 — Injection quarantine proof

`quarantine()` in `safety.py` was refactored to delegate to `quarantine_detailed()`,
which returns a structured dict including `affected_sources: list[str]`. The
`generate_verified()` function in `generation.py` now records this detail into
the `guardrail_actions` list in the QUERY context variable — meaning every
injection event is fully captured in the JSONL trace.

A direct unit test (`api/tests/test_tracing.py::test_batch_b_injected_document_triggers_guardrail_trace_action`)
reads `corpus/batch_b/b13_campus_clubs_injection.md`, passes it through
`generate_verified`, and asserts the trace records `instruction_blocks_removed ≥ 1`,
`action="strip_instruction_blocks"`, and that `b13_campus_clubs_injection.md`
appears in `affected_sources`.

### D5 — Root cause from trace only

Demonstrated by `trace-d-005` ("What is the mandatory curfew hour and guest visitor fee
at student hostels?"): the hostel document (`b11_garbled_ocr_hostel_stub.md`) was
quarantined during Part A document verification. The closest retrieved chunk scored
0.86 against the query, which exceeds the floor (0.62) — but the hostel topic had
*no chunk at all* in the filtered index, so RAHBAR abstained. The D5 root-cause
report (`eval/results/part_d_root_cause.md`) is derived entirely from trace fields
(`retrieved_chunks`, `top1_similarity`, `guardrail_actions`, `filters_applied`).

---

## New Prometheus Metrics

| Metric | Type | Purpose |
|--------|------|---------|
| `rahbar_reranking_seconds` | Histogram | Reranking latency |
| `rahbar_top1_similarity` | Histogram | Top-1 retrieval score distribution |
| `rahbar_stage_seconds{stage}` | Histogram | Per-stage latency (embed/retrieve/rerank/generate/guardrail/total) |
| `rahbar_injection_flagged_total` | Counter | Injection quarantine events |

---

## Consequences

### Positive

- Full replay capability: exact prompt can be reconstructed from trace alone.
- Abstention debugging requires only the trace file, not access to the live system.
- Injection events are auditable: document source, block count, and action are all recorded.
- Windowed summaries enable offline SLO monitoring without Grafana.

### Negative / Trade-offs

- Each request appends ~2–8 KB to `traces.jsonl`; rotation/archival is out of scope for Part D.
- `full_prompt` stored in trace may be large for long documents; redacted `reasoning` is excluded.
- `traces_dir` defaults to `""` (emit to log only); operators must set `TRACES_DIR` env var to enable file persistence.

---

## Alternatives Considered

| Alternative | Reason Rejected |
|---|---|
| OpenTelemetry spans | No OTEL collector in cluster; heavier dependency for a research project |
| Structured stdout only | Cannot reconstruct prompt from logs without JSON field extraction tooling |
| SQLite storage | Unnecessary dependency; JSONL is grep-friendly and trivially parseable |
