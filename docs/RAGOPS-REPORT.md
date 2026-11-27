# Assignment 03 — RAGOps Technical Report (`Rahbar`)

**Repository:** `https://github.com/AlishbaNasir786/RAGOps-layer_scd_Assignment03` *(built on Assignment 02 `https://github.com/Jibran3134/Rahbar`)*  
**Team:** Muhammad Jibran (`i243134`) & Alishba Nasir (`i243176`)  
**Reference:** Xu et al., *RAGOps: Operating and Managing Retrieval-Augmented Generation Pipelines* (preprint, 2026)

All pipeline stages (Parts A–E, offline unit/integration suites, manifest checks) and live Kubernetes verification (Part F on Minikube `rahbar` profile using the `groq` overlay) have been executed and captured in `eval/results/`, `traces/`, and the PDF report appendix (`docs/RAGOPS_Assignment03_Report.pdf`).

---

## 1. Paper Figure 3 Stage Mapping

| Figure 3 Stage | What RAHBAR Does | Primary Implementation File(s) | What Is Missing / Limitation |
|---|---|---|---|
| **1. Ingest** | Extracts PDF (CropBox + 300 DPI Tesseract OCR `--psm 6`), HTML tables, and Markdown; normalizes layout/ligatures; chunks into 250/30 token-approx segments | `indexer/pipeline/extract.py`, `indexer/pipeline/clean.py`, `indexer/pipeline/chunk.py`, `scripts/fetch_snapshot.py` | No streaming/event-driven ingestion webhook; scheduled via weekly CronJob (`reindex`) and manual Jobs; OCR requires system `tesseract-ocr` |
| **2. Verify** | Runs 4 gates pre-chunking: Quality (`alpha >= 0.30`), Completeness (`doc_version` + terminal punctuation), Recency (`YYYY-MM`), Uniqueness (SHA-256 exact + TF-IDF cosine `< 0.90`); moves failures to `QUARANTINE_DIR` | `indexer/pipeline/verify.py`, `indexer/pipeline/run.py` | Does not detect adversarial instruction injection (`b13`) at ingest time (deferred to query-time `safety.py`), nor semantic contradiction between policy clauses |
| **3. Update Data Lake** | Maintains `DATA_LAKE_DIR/state.json`, decides `SKIP` / `REPLACE` / `NEW`, archives superseded versions to `ARCHIVE_DIR`, supports `--dry-run`, `--merge`, `--rollback`, and writes JSON verification reports | `indexer/pipeline/incremental.py`, `k8s/base/datalake-pvc.yaml` | Single `state.json` on `ReadWriteOnce` PVC limits ingestion to single-writer serialization rather than multi-node concurrent writers |
| **4. Update Retrieval Sources** | Acquires `<base>_writer_lock`, deletes replaced/deleted doc chunks (`prune_deleted_docs`, `delete_by_source`), embeds with `nomic-embed-text`, publishes versioned Chroma generation `<base>__g_<uuid>` + metadata swap | `indexer/pipeline/store.py`, `indexer/pipeline/embed.py` | Old/failed Chroma generations require manual cleanup once quiescent; a crashed writer leaves a lock requiring manual inspection |
| **5. Offline Testing** | Runs 3-level evaluation across golden questions (`eval/golden.jsonl`, 42 total) + stochasticity check; gates candidate changes via 5 YAML/ConfigMap thresholds | `eval/ragops_eval.py`, `eval/gate.py`, `eval/gate_thresholds.yaml`, `scripts/run_part_c.py` | Offline deterministic CI uses `StubProvider` + `deterministic_semantic_hash_v1` rather than an external live LLM judge |
| **6. Live Testing** | Exposes `/api/ask`, `/healthz`, `/readyz`, `/metrics`; logs structured JSONL traces per query to stdout + `/traces/traces.jsonl`; supports trace replay and windowed summaries; K8s `eval-job` + `api-candidate` workflow | `api/app/routes/ask.py`, `api/app/services/tracing.py`, `scripts/trace_tool.py`, `scripts/trace_summary.py`, `k8s/eval-job.yaml`, `k8s/candidate-deployment.yaml` | No automated shadow traffic mirroring or multi-replica trace aggregator beyond single-pod `emptyDir` (`/traces`) + `kubectl logs` |
| **7. Check Coverage** | Matches live user query logs (`eval/live_queries.jsonl`) against `eval/golden.jsonl` via hybrid cosine; groups uncovered queries by topic; fails non-zero when share `< 85%`; measures Batch B ingestion drift | `scripts/check_coverage.py`, `scripts/run_part_e.py`, `eval/live_queries.jsonl` | Production cluster query harvesting is simulated via `eval/live_queries.jsonl`; no continuous automatic PII scrubber on live query archival |

---

## 2. Paper Table 2 — Five RAGOps Qualities

| Quality | What We Measure | Threshold / Rule | Observed Evidence |
|---|---|---|---|
| **Adaptability** | Incremental delta re-indexing (`SKIP`/`REPLACE`/`NEW`), `--rollback`, ConfigMap-driven `RERANKER` & gate thresholds, canary `api-candidate` deployment | `0` chunks re-embedded on unchanged corpus; threshold edit flips gate without image rebuild | `eval/results/part_a_incremental_unchanged.json` (`0` embedded, `21` reused); `part_a_incremental_rollback.json` (`b01_v1` restored); `part_c_gate_configmap_flip.json` (`MAX_P95_LATENCY_MS=1.0` -> exit `1`) |
| **Monitorability** | Top-1 retrieval similarity histogram (`rahbar_top1_similarity`), abstention rate, cache hit rate, per-stage p95 latency (`rahbar_stage_seconds`), injection counter (`rahbar_injection_flagged_total`) | Prometheus `/metrics` + 60m windowed `trace_summary.py`; `p95 <= 2500 ms` | `eval/results/part_d_trace_summary.json` (7 probes: min/p50/max top1 = `0.844`/`0.9508`/`1.0`, abstention `0.1429`, cache hit `0.25`, total p95 `9.385 ms`, injections flagged `2` / `4` blocks) |
| **Observability** | Per-query structured logs (`rahbar.query` & `rahbar.trace` JSON stdout), `/traces/traces.jsonl`, truthful `/readyz` (Chroma + embed model/dim + Redis) vs process-only `/healthz` | 1 JSONL trace per request; zero `reasoning` leakage | `traces/traces.jsonl` (`trace-d-001`..`trace-d-007`), `api/tests/test_tracing.py` (verifies all D1 keys and absence of `reasoning`), `api/tests/test_observability.py` |
| **Traceability** | Immutable `collection_version` (`g_<uuid>`), `embedding_version`, `prompt_hash` (SHA-256), full context + system/user prompt replay, Batch B verification & orphan audit reports | Full prompt/context reconstruction from `trace_id`; `0` orphan chunks on deletion | `eval/results/part_d_trace_reconstruct_d03.txt` (`scripts/trace_tool.py`), `part_d_root_cause.md` (`trace-d-005`), `part_a_orphan_audit.json` (`deleted_doc_zero_orphans: true`), `git` SHA container tags |
| **Reliability** | 4-gate ingest quarantine, exclusive writer lock (`<base>_writer_lock`), query quarantine + grounding retry/fallback, zero-downtime `maxUnavailable: 0` rollout + `rollout undo` | Abstention `1.0`; citation validity `>= 0.95`; faithfulness `>= 0.85`; recall@5 drop `<= 0.02`; live query coverage `>= 85%` | `part_a_verification_batch_b.json` (7/13 quarantined), `part_c_gate_pass.json` (`RELEASE`, exit `0`), `part_e_coverage_after.json` (`90.48% >= 85%`, exit `0`), `scripts/tests/test_k8s_manifests.py` |

---

## 3. Summary Results Across Parts A–F & Part C Release Decision

### Part A — Data Verification & Incremental Indexing (`scripts/run_part_a.py`)
- **Batch B Verification (`eval/results/part_a_verification_batch_b.json`):** `13` documents processed -> `6` accepted (`b01_v2`, `b02`, `b03`, `b04`, `b05`, `b13`), `7` quarantined (`b06`..`b12`), `2` archived (superseded library versions).
- **Incremental No-Op (`part_a_incremental_unchanged.json`):** `0` chunks embedded, `21` chunks reused across `7` skipped docs.
- **Changed Document & Deletion Orphan Audit (`part_a_orphan_audit.json`):** Modifying `b02_exam_recheck_policy.md` replaced only its own chunks (`replaced_docs=1`, `skipped_docs=1`, `embedded_chunks=4`, `reused_chunks=3`); subsequently deleting `b03_internship_policy.md` removed all `3` chunks leaving **`0` orphans**.
- **Rollback (`part_a_incremental_rollback.json`):** `--rollback b01_library_policy_v1` restored `3` chunks with `superseded=false` and demoted `b01_library_policy_v2.md` to `superseded=true`.

### Part B & C — 3-Level Evaluation & Release Gate (`eval/results/part_c_comparison.md`)

| Metric | Baseline (`none`, k=5) | Candidate (`bm25_hybrid`, k=5) | Failing Candidate (`none`, k=1, floor=0.84) |
|---|---:|---:|---:|
| Level 1 Paraphrase vs Unrelated Gap | `0.1755` (`0.1967` vs `0.0212`) | `0.1755` | `0.1755` |
| Level 2 Clean `recall@3` | `0.9808` | `0.9808` | `0.6346` |
| Level 2 Clean `recall@5` | `0.9808` | **`1.0000`** | `0.6346` |
| Level 2 Clean `MRR` | `0.9615` | `0.9423` | `0.6538` |
| Level 2 Clean `nDCG@5` | `0.9536` | `0.9510` | `0.6390` |
| Level 2 Noisy `recall@5` (typos + distractors) | `0.9038` | **`0.9231`** | `0.7692` |
| Level 3 Faithfulness (90.00% judge agreement on 9/10 labels) | `1.0000` | `1.0000` | `1.0000` |
| Level 3 Abstention Correctness | `1.0000` | `1.0000` | `1.0000` |
| Level 3 Citation Validity | `1.0000` | `1.0000` | `1.0000` |
| Level 3 Latency p50 / p95 (ms) | `4.87` / `7.86` | `5.42` / `7.52` | `6.90` / `8.62` |
| Release Gate (`eval/gate.py`) | — | **RELEASE (exit `0`)** | **REJECT (exit `1`)** |

- **ConfigMap Flip Test (`part_c_gate_configmap_flip.json`):** Overriding `MAX_P95_LATENCY_MS=1.0` flipped the passing candidate to **`REJECT` (exit `1`)** without rebuilding code or images.
- **Release Decision:** **RELEASE** candidate (`RERANKER=bm25_hybrid`, `top_k=5`). It eliminates the single clean recall miss (`0.9808 -> 1.0000`), improves noisy recall (`0.9038 -> 0.9231`), preserves `1.0000` faithfulness/abstention/citation validity, and keeps offline p95 latency (`7.52 ms`) orders of magnitude below the `2500 ms` threshold.

### Part D — Tracing, Injection Proof & Trace Root Cause (`scripts/run_part_d.py`)
- **D1/D2/D3 (`eval/results/part_d_trace_summary.json`):** Across 7 probes in `traces/traces.jsonl` (each containing `latency_per_stage` and `cache_hit`), `hit_rate=0.25` (1 HIT on repeated query `trace-d-002` after MISS-stored `trace-d-001`), abstention rate `0.1429` (`trace-d-005`), p95 total latency `9.385 ms` (`retrieve_ms` p95 `6.188 ms`), injection attempts flagged `2` queries / `4` stripped blocks. Full context + prompt reconstruction demonstrated for `trace-d-003` in `part_d_trace_reconstruct_d03.txt`.
- **D4 (`api/tests/test_tracing.py`):** Testing `b13_campus_clubs_injection.md` stripped injected blocks (`instruction_blocks_removed >= 1`), preserved `"75,000"`, excluded `"500,000"`, and recorded `"b13_campus_clubs_injection.md"` in `guardrail_actions[*].affected_sources`.
- **D5 (`eval/results/part_d_root_cause.md`):** On `trace-d-005` (hostel curfew query), trace fields show `b11_garbled_ocr_hostel_stub.md` had been quarantined in Part A, so zero hostel chunks existed; BM25+dense blending scored an unrelated internship heading `0.858782 >= 0.62`, passing `relevance_floor`, and `grounding` rejected two generation attempts (`reason="inconsistent_answer"`) before executing `action="fallback"` (`abstained=true`).

### Part E — Query Coverage & Batch B Data Drift (`scripts/run_part_e.py`)

| Stage | Scope | Result | Gate |
|---|---|---|---|
| **E1** | `eval/live_queries.jsonl` | `42` queries (`28` in-domain, `14` uncovered across 4 topics) | `>= 40` ✅ |
| **E2 (Before)** | Coverage vs 32 pre-E4 golden (`sim >= 0.25`) | `28 / 42 = 66.67%` (uncovered: parking, clinic/insurance, degree/alumni, makeup/appeals) | Exit `1` ❌ |
| **E3 (Drift)** | `run_suite` Pre-Batch-B vs Post-Batch-B | 32-q `recall@5`: `0.3462 -> 1.0000` (`+0.6538`); Batch-A subset held `1.0000`; `p95`: `4.80 -> 6.42 ms` | Measured ✅ |
| **E4 (After)** | Coverage vs 42 golden (`+10` reviewed `g33..g42`) | `38 / 42 = 90.48%` (`>= 85%`) | Exit `0` ✅ |

### Part F — Kubernetes Deployment, Jobs, Gate & Rollback (`k8s/`, Minikube `groq` overlay)
- **Base, Candidate & Groq Overlay Manifests:** `k8s/base/api.yaml` mounts `/traces` (`emptyDir: 1Gi`), `k8s/base/configmap.yaml` sets `RERANKER: bm25_hybrid` & `TRACES_DIR: /traces`, `k8s/base/gate-configmap.yaml` holds `rahbar-gate-config`, `k8s/base/eval-results-pvc.yaml` persists Job reports, `k8s/eval-job.yaml` runs `rahbar-eval`, `k8s/candidate-deployment.yaml` runs `api-candidate` with `maxUnavailable: 0`, and `k8s/overlays/groq/` provides in-cluster `/api/embed` (`deployment/embedding`) + Groq hosted LLM (`MAX_P95_LATENCY_MS=5000.0`).
- **Manifest Invariant Verification:** `scripts/tests/test_k8s_manifests.py` passes all 3 validation tests across every YAML under `k8s/` (`runAsNonRoot`, `readOnlyRootFilesystem`, `allowPrivilegeEscalation: false`, `capabilities.drop: [ALL]`, `automountServiceAccountToken: false`, `deploy.py` NetworkPolicy indices).
- **Live Minikube Verification (`namespace: rahbar`):**
  - **F1 / F2a Inventory & Indexer:** `job/indexer` completed in 11s (`12` chunks embedded, `0` errors); `kubectl get all,pvc,configmap,cronjob,job` confirmed healthy `api` (`6/6`), `api-candidate` (`1/1`), `chroma-0` (`1/1`), `embedding` (`1/1`), `redis` (`1/1`), `ui` (`1/1`), `cronjob/reindex`, and all 5 PVCs `Bound`.
  - **F2b / F2c ConfigMap Release Gate:** Against `http://api:8000` (`MAX_P95_LATENCY_MS=5000.0`), `job/rahbar-eval` exited `0` (`RELEASE`, `recall@5=1.0`, `faithfulness=1.0`, `abstention=1.0`, `citation=1.0`, `p95=2629.3 ms`). Patching `rahbar-gate-config` to `MAX_P95_LATENCY_MS=1.0` flipped `rahbar-eval` to `REJECT` (`Failed`, `3038.6 ms > 1.0`) without rebuilding images.
  - **F3 Candidate Release & Rollback:** `job/indexer-candidate` populated `rahbar_candidate`; setting `RELEVANCE_FLOOR=0.99` on `api-candidate` failed the gate (`REJECT`, `recall@5=0.0`), leaving live `deployment/api` untouched; restoring `bm25_hybrid` passed (`RELEASE`, `p95=2031.6 ms`). Simulating a bad release on `deployment/api` (`CHROMA_COLLECTION=bad_collection_tag`) stalled `/readyz` under `maxUnavailable: 0`, was reversed with `kubectl rollout undo deployment/api`, and post-undo `query_trace` confirmed `collection_name=rahbar_fixtures__g_bb1a3feb13f44387b6e8516d0946ea06` and `embedding_version=nomic-embed-text@dim768`.
  - **F4 / F5 Observability & Top Pods:** `/metrics` exposed `rahbar_*` telemetry over `kubectl port-forward svc/api 18000:8000`, and live `kubectl -n rahbar top pods` measured `api` (`47m-171m` CPU / `79Mi-482Mi`), `api-candidate` (`177m` / `91Mi`), `chroma-0` (`30m` / `766Mi`), `embedding` (`3m` / `14Mi`), `redis` (`26m` / `3Mi`), and `ui` (`1m` / `2Mi`), justifying the configured memory requests/limits (`api` `256Mi/512Mi`, `chroma` `768Mi/1536Mi`).

---

## 4. Short Answers

**(a) Which verification check caught the most problems in Batch B, and which problem did you not catch? What would catch it?**  
**Uniqueness** caught the most problems (**3 of 7** rejections: exact duplicates `b06_exact_dup_internship.md`, `b07_exact_dup_scholarship.md`, and near-duplicate `b08_near_dup_internship.md` with TF-IDF cosine `0.972 >= 0.90`). Completeness caught 2 (`b09`, `b10`), Quality caught 1 (`b11`), and Recency caught 1 (`b12`). The problem Part A verification did **not** catch was **`b13_campus_clubs_injection.md`** (the embedded prompt-injection document), which passed all four checks because its alpha ratio, version metadata, recency, and uniqueness were valid. Adding an ingestion-stage instruction-override classifier / regex scan (reusing `safety._OVERRIDE` or a small prompt-injection classifier in `verify.py`) before chunking would quarantine poisoned documents at ingestion time.

**(b) Give an example from your results where a module-level metric looked fine but a component or end-to-end metric did not, or explain why you did not see one.**  
We observed **two concrete multi-level disconnects**:
1. In Part C (`reranker=none, top_k=1, floor=0.84`), **Level 1 module separation (`0.1755`) and Level 3 faithfulness (`1.0000`) / citation validity (`1.0000`) looked perfect**, yet **Level 2 clean `recall@5` collapsed from `0.9808` to `0.6346`** because capping `top_k=1` and raising the floor dropped multi-chunk and secondary-clause evidence (`g06`, `g09`, `g20`).
2. Conversely, in Part D **`trace-d-005`**, the query-level retrieval/`relevance_floor` step scored an unrelated internship heading `0.858782 >= 0.62` (due to candidate-pool min-max BM25 blending in `rerank.py`), so upstream retrieval appeared confident (`action="passed"`) while downstream **E2E grounding rejected both generation attempts** (`inconsistent_answer`) and forced fallback abstention.

**(c) Did you archive or delete old versions, and what breaks if you delete?**  
We **archive** superseded documents (`ARCHIVE_DIR`, retaining historical chunks tagged `superseded=true` in Chroma) and only **delete** chunks when a document is removed from the source corpus (`prune_deleted_docs`, leaving `0` orphans) or during same-doc_id `REPLACE`. Hard-deleting superseded policy versions would immediately break **historical/version-specific queries** (such as `g03`/`g04` on 2023 rules or `g09` on the `2026-01` library policy edition) and would destroy `--rollback <doc_id>` recovery plus historical citation provenance in existing trace records.

**(d) Which metric in your suite do you trust least, and why?**  
**Level 3 `faithfulness` (`1.0000` in offline runs)** is trusted least as a measure of semantic correctness. In offline evaluation, `StubProvider` deterministically quotes retrieved text while `faithfulness` checks structural grounding support (exact citations + numeric/token overlap + 9/10 `faithfulness_labels.jsonl` judge calibration), not deep semantic entailment or arithmetic/logic correctness under a live LLM (where hallucinated interpretations of a correctly cited table cell can still pass syntactic citation checks).

**(e) Which of the paper's ideas was hardest to apply to your pipeline, and what did you change from the paper?**  
Closing the **live-production feedback loop (§4.2.7 + §5.1 Canary Evaluation)** was hardest because a university dev environment lacks real continuous student query traffic, live Prometheus scraping/alertmanager, and an online LLM judge on every query. Instead of real user logs and an LLM-as-judge per request, we adapted the paper by using `eval/live_queries.jsonl` (42 curated in-domain + out-of-coverage queries) in `scripts/check_coverage.py`, substituting an offline deterministic hybrid similarity scorer + calibrated 10-example `faithfulness_labels.jsonl` judge agreement check (`90%`), and modeling controlled candidate release via `k8s/candidate-deployment.yaml` + `k8s/eval-job.yaml`.

**(f) Which Kubernetes object carries which RAGOps responsibility in your design?**

| Kubernetes Object | Name(s) (`namespace: rahbar`) | RAGOps Responsibility |
|---|---|---|
| `Job` | `indexer`, `rahbar-eval` | Single-writer ingestion/verification/publication (`indexer`); ConfigMap-gated 3-level evaluation exit-code gate (`rahbar-eval`) |
| `CronJob` | `reindex` | Weekly (`0 2 * * 0`, `concurrencyPolicy: Forbid`) automated incremental re-ingestion |
| `PersistentVolumeClaim` | `corpus-data`, `datalake-data`, `eval-results`, `chroma` `volumeClaimTemplates` | Durable storage for raw verified snapshots, `state.json`/`quarantine`/`archive`, evaluation JSON outputs, and Chroma vectors |
| `ConfigMap` | `rahbar-config`, `rahbar-gate-config`, `rahbar-eval-runner`, `snapshot-config` | Hot-swappable chunking/floor/reranker settings (`RERANKER`, `TRACES_DIR`) and release gate thresholds (`MAX_*`/`MIN_*`) without image rebuilds |
| `Deployment` + `Service` | `api`, `api-candidate`, `ui`, `redis` | Stateless query serving (`maxUnavailable: 0` rolling updates + `kubectl rollout undo`), isolated candidate testing (`api-candidate`), ClusterIP session/cache state |
| `StatefulSet` | `chroma` | Stable single-writer vector database identity and persistent volume claim |
| `HorizontalPodAutoscaler` | `api` (`3..8`, CPU `70%`) | Automatic API replica scaling bounded by non-root resource requests/limits |
| `NetworkPolicy` + `ServiceAccount` | `default-deny`, `allow-*-ingress/egress` | Zero-trust namespace segmentation (`eval` -> `api`/`api-candidate`, only `indexer`/`api` -> `chroma`, no token auto-mount) |

---

## 5. Contribution Table & AI Statement

| Member | Primary Contributions |
|---|---|
| **Muhammad Jibran (`i243134`)** | RAG application architecture, chunking/embedding/grounding/semantic cache (`api/`, `indexer/`), Part A–E evaluation & tracing logic (`verify.py`, `incremental.py`, `rerank.py`, `ragops_eval.py`, `gate.py`, `tracing.py`, `trace_tool.py`, `trace_summary.py`, `check_coverage.py`), unit/integration tests |
| **Alishba Nasir (`i243176`)** *(platform scope authored via AI assistance at Jibran's direction)* | Kubernetes manifests & security policies (`k8s/`), `eval-job.yaml`, `candidate-deployment.yaml`, `gate-configmap.yaml`, CI/CD pipelines (`.github/workflows/`), `scripts/deploy.py` & `dev.ps1`, documentation & ADRs |

**AI Statement:** Coding agents (Codex and Antigravity/Gemini) assisted with implementing the verification/incremental indexing pipeline, evaluation harnesses, per-query JSONL tracing, Kubernetes manifests/Groq overlay, unit tests, and ADRs/documentation under team supervision. All evaluation metrics, trace logs, test counts, and Kubernetes cluster measurements reported here were produced directly by executing the repository scripts, test suites, and live Minikube deployments.
