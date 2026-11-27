# RAHBAR Kubernetes Deployment & RAGOps Guide (`k8s/`)

This directory contains all Kubernetes manifests for Assignments 02 & 03 under namespace `rahbar`.

## Manifest Layout

| Path | Purpose | Part |
|---|---|---|
| `base/` | Core Kustomize manifests: Namespace, ServiceAccounts, ConfigMaps (`rahbar-config`, `rahbar-gate-config`, `rahbar-eval-runner`), PVCs (`corpus-data`, `datalake-data`, `eval-results`), Deployments (`api`, `ui`, `redis`), StatefulSet (`chroma`), Jobs/CronJobs (`indexer`, `reindex`), HPA, Ingress, NetworkPolicies | F1–F5 |
| `overlays/dev/` | Development Minikube profile overlay | F1 |
| `overlays/groq/` | Groq hosted LLM + in-cluster Python `/api/embed` overlay (no host Ollama; `fixture-corpus`, `MAX_P95_LATENCY_MS=5000.0`) | F1 |
| `overlays/prod/` | SHA-tagged registry release overlay | F1 |
| `overlays/ci/` | Fixture CI overlay with suspended CronJob & stub generation | F1 |
| `eval-job.yaml` | Standalone evaluation + ConfigMap-gated release gate Job (`rahbar-eval`) | F2 |
| `candidate-indexer-job.yaml` | Populate isolated `rahbar_candidate` Chroma collection before `api-candidate` starts | F3 |
| `candidate-deployment.yaml` | Part C candidate `Deployment/api-candidate` + `Service/api-candidate` (`CHROMA_COLLECTION=rahbar_candidate`, `RERANKER=bm25_hybrid`) | F3 |
| `secret-placeholder.yaml` | Secret shape template (`LLM_API_KEY`); never apply over real Secret | Security |

---

## Fresh Cluster Setup (F1)

1. Start Minikube with Calico, Ingress, and Metrics Server and build/load images:
   ```powershell
   powershell -NoProfile -ExecutionPolicy Bypass -File scripts/dev.ps1 cluster
   powershell -NoProfile -ExecutionPolicy Bypass -File scripts/dev.ps1 images -Tag dev
   ```
2. Create the runtime Secret (only if using a hosted provider; omit or keep optional for `ollama-host`/`stub`):
   ```powershell
   kubectl --context rahbar -n rahbar create secret generic rahbar-secret --from-literal="LLM_API_KEY=$env:LLM_API_KEY"
   ```
3. Render and apply in dependency order (`Namespace` -> PVCs/ConfigMaps/StatefulSet/Deployments -> wait state -> `indexer` Job -> wait API/UI):
   ```powershell
   # Standard local Ollama overlay:
   python scripts/deploy.py apply --overlay dev --tag dev --context rahbar
   # Zero-Ollama Groq overlay (uses in-cluster Python /api/embed + Groq LLM + fixture-corpus):
   python scripts/deploy.py apply --overlay groq --tag dev --context rahbar
   ```
   Or using raw `kubectl`:
   ```bash
   kubectl apply -k k8s/overlays/dev
   kubectl -n rahbar rollout status statefulset/chroma --timeout=900s
   kubectl -n rahbar rollout status deployment/redis --timeout=900s
   kubectl -n rahbar wait --for=condition=complete job/indexer --timeout=1800s
   kubectl -n rahbar rollout status deployment/api deployment/ui --timeout=600s
   ```

Verify cluster inventory (`F` screenshot):
```bash
kubectl -n rahbar get all,pvc,configmap,cronjob,job
```

---

## Jobs & ConfigMap Release Gate (F2)

1. View indexer Job logs (Part A verification + incremental counts):
   ```bash
   kubectl -n rahbar logs job/indexer -c indexer
   ```
2. Trigger scheduled/manual reindex (or ingest an unseen batch in the `groq` overlay during demo):
   ```bash
   kubectl -n rahbar create job --from=cronjob/reindex manual-reindex-$(date +%s)
   # On the groq overlay (fixture-corpus ConfigMap), swap/create a ConfigMap with the unseen docs
   # and run a one-off Job mounting that ConfigMap at /corpus (`python -m pipeline.run --merge`).
   ```
3. Run the evaluation + release gate Job (`eval-results` PVC persists `/results/eval-result.json` and `/results/gate-result.json`):
   ```bash
   kubectl delete job rahbar-eval -n rahbar --ignore-not-found
   kubectl apply -f k8s/eval-job.yaml
   kubectl -n rahbar wait --for=condition=complete job/rahbar-eval --timeout=600s
   kubectl -n rahbar logs job/rahbar-eval
   ```
4. Prove ConfigMap threshold gating without image rebuild (tighten `MAX_P95_LATENCY_MS` so gate exits `1`):
   ```bash
   kubectl -n rahbar patch configmap rahbar-gate-config --type merge -p '{"data":{"MAX_P95_LATENCY_MS":"1.0"}}'
   kubectl delete job rahbar-eval -n rahbar --ignore-not-found
   kubectl apply -f k8s/eval-job.yaml
   kubectl -n rahbar logs job/rahbar-eval   # Shows REJECT decision; Job enters Failed state
   # Restore threshold:
   kubectl -n rahbar patch configmap rahbar-gate-config --type merge -p '{"data":{"MAX_P95_LATENCY_MS":"2500.0"}}'
   ```

---

## Controlled Candidate Release & Rollback (F3)

1. Populate the isolated `rahbar_candidate` Chroma collection and deploy `api-candidate` with `RERANKER=bm25_hybrid`:
   ```bash
   kubectl apply -f k8s/candidate-indexer-job.yaml
   kubectl -n rahbar wait --for=condition=complete job/indexer-candidate --timeout=1800s
   kubectl apply -f k8s/candidate-deployment.yaml
   kubectl -n rahbar rollout status deployment/api-candidate --timeout=300s
   ```
2. Point the eval Job ConfigMap at `http://api-candidate:8000` and run the gate:
   ```bash
   kubectl -n rahbar patch configmap rahbar-gate-config --type merge -p '{"data":{"TARGET_API_URL":"http://api-candidate:8000"}}'
   kubectl delete job rahbar-eval -n rahbar --ignore-not-found
   kubectl apply -f k8s/eval-job.yaml
   kubectl -n rahbar logs job/rahbar-eval
   ```
3. If the gate fails, abort without touching live `deployment/api`. If it passes, release via zero-downtime rolling update (`maxUnavailable: 0`):
   ```bash
   kubectl -n rahbar patch configmap rahbar-config --type merge -p '{"data":{"RERANKER":"bm25_hybrid"}}'
   kubectl -n rahbar rollout restart deployment/api
   kubectl -n rahbar rollout status deployment/api --timeout=600s
   ```
4. Simulate bad release & undo rollback (`kubectl rollout undo`), then query `/api/ask` and inspect `query_trace` to verify the previous `collection_version` and `embedding_version`:
   ```bash
   kubectl -n rahbar set env deployment/api CHROMA_COLLECTION=bad_collection_tag
   kubectl -n rahbar rollout status deployment/api --timeout=30s
   kubectl -n rahbar rollout undo deployment/api
   kubectl -n rahbar rollout status deployment/api --timeout=300s
   kubectl -n rahbar logs -l app.kubernetes.io/name=api --max-log-requests=20 --tail=100 | grep query_trace | tail -n 1
   ```

---

## Observability & Resource Budgets (F4 / F5)

- **Stdout JSONL Traces:** `kubectl -n rahbar logs -l app.kubernetes.io/name=api | grep query_trace`
- **Volume Traces:** Written to `/traces/traces.jsonl` (`emptyDir`, `sizeLimit: 1Gi`) via `TRACES_DIR=/traces`. Inspect with `kubectl -n rahbar exec deploy/api -- cat /traces/traces.jsonl`.
- **Prometheus Metrics (`/metrics`):**
  ```bash
  kubectl -n rahbar port-forward svc/api 8000:8000
  curl http://127.0.0.1:8000/metrics
  ```
- **Observed Resource Sizing (`F5`):**
  - `api` Deployment: request `100m` CPU / `256Mi` memory, limit `1` CPU / `512Mi` memory (observed light/eval working set `75–196 MiB`).
  - `chroma` StatefulSet: request `50m` CPU / `768Mi` memory, limit `2` CPU / `1536Mi` memory (observed `34–573 MiB`).
  - `indexer` Job: request `250m` CPU / `384Mi` memory, limit `2` CPU / `1536Mi` memory (observed cgroup `memory.peak = 327.90 MiB`).
  - `rahbar-eval` Job: request `100m` CPU / `256Mi` memory, limit `500m` CPU / `512Mi` memory.
