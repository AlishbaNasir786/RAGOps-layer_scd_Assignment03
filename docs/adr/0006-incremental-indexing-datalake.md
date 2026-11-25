# ADR 0006: Incremental indexing with rollback (Part A2)

## Status

Implemented through S23 on 25 November 2026. Offline unit tests (11 functions in
`indexer/tests/test_incremental.py`) and integration demo (`scripts/run_part_a.py`) pass.
Kubernetes data-lake PVC provisioned in `k8s/base/datalake-pvc.yaml`.

---

## Context

Assignment 02 ran the indexer as a Kubernetes Job that always re-indexed the full corpus
from scratch.  This is correct for a first run but is wasteful when only a small subset of
documents changes between deployments:

- A 60-document corpus with 800 chunks takes ~90 s on the CI GPU runner.
- A weekly CronJob that re-indexes all 60 documents even though only 2 changed wastes ~85 s
  of compute time.
- More importantly, a full re-index destroys version history: if the new version of a
  document is later found to be corrupt, there is no way to restore the previous version
  without re-extracting from raw PDFs.

Assignment 03 Part A2 adds:

1. **Incremental indexing** – only NEW or changed (REPLACE) documents are embedded; stable
   (SKIP) documents reuse existing chunks.
2. **Orphan audit** – after any deletion, verify that no chunks in Chroma reference a
   doc_id that no longer exists in the corpus.
3. **Deletion tracking** – the pipeline records which documents were removed from the corpus
   and prunes their chunks.
4. **Version rollback** – the operator can restore a previous archived version of a
   document with a single CLI flag.

---

## Decision

### State file: `state.json`

The indexer writes a JSON state file to `DATA_LAKE_DIR/state.json` after every successful
run.  The schema is:

```json
{
  "documents": {
    "<doc_id>": {
      "source": "<filename>",
      "doc_version": "<YYYY-MM>",
      "content_hash": "<sha256-hex>",
      "superseded": false,
      "indexed_at": "<ISO-8601>"
    }
  },
  "last_run": "<ISO-8601>"
}
```

`doc_id` is derived deterministically from the filename stem (`doc_id_for` in
`verify.py`).  The state file is the single source of truth for what the indexer has
previously accepted.  It is stored on the `datalake` PersistentVolumeClaim so it survives
pod restarts.

### Decision logic: `decide_action(doc, lake_state)`

For each incoming document the indexer calls `decide_action`, which returns one of three
`Action` enum values:

| Action | Condition |
|---|---|
| `SKIP` | `doc_id` exists in state; content hash matches; version matches |
| `REPLACE` | `doc_id` exists in state; hash or version differs |
| `NEW` | `doc_id` absent from state |

`SKIP` documents do not trigger a Chroma upsert.  Their existing chunks are reused as-is
and counted in `reused_chunks`.  `REPLACE` documents first delete all chunks whose
`metadata.source` matches the old source filename before upserting the new chunks.
`NEW` documents are upserted directly.

### Orphan audit: `verify_no_orphans(collection, lake_state)`

After every incremental run the pipeline calls `verify_no_orphans`, which:

1. Retrieves every distinct `doc_id` stored in Chroma metadata.
2. Checks each against the current `lake_state["documents"]` map.
3. Returns a list of orphaned doc_ids (chunks that reference a document the lake no longer
   knows about).

If the orphan list is non-empty the run writes an error entry to the ingestion report and
optionally calls `prune_deleted_docs` to remove them.

### Deletion tracking: `prune_deleted_docs(collection, lake_state, corpus_sources)`

When `corpus_sources` (the set of files discovered on disk) is passed alongside
`lake_state`, any doc_id present in the state but absent from the corpus is considered
deleted.  The pipeline calls `delete_doc_chunks(collection, source)` for each deleted
source and removes the entry from the state file.

### Version rollback: `rollback_version(doc_id, collection, settings, lake_state)`

The `--rollback <doc_id>` CLI flag triggers `rollback_version`, which:

1. Calls `find_archived_version(doc_id, settings.archive_dir)` to locate the most recently
   archived version of the document on the data lake PVC.
2. Re-indexes the archived document as `action=NEW` (the current state entry is replaced).
3. Marks all chunks of the superseding version as `superseded=True` in Chroma metadata.
4. Updates `lake_state` to record the restored version.

The rollback is atomic at the lake-state level: `save_lake_state` is called only after all
Chroma operations succeed.  If any step fails the exception propagates and the state file
is not updated.

### CLI flags added to `run.py`

| Flag | Behaviour |
|---|---|
| `--dry-run` | Print decision table; no Chroma writes; no state update |
| `--merge` | Re-index REPLACE documents only; leave SKIP and NEW unchanged |
| `--rollback <doc_id>` | Restore most recent archived version of `<doc_id>` |

### Kubernetes changes

A new 1 Gi `ReadWriteOnce` PVC (`datalake-pvc.yaml`) is mounted at `/datalake` in both
the indexer Job and the reindex CronJob.  Five new ConfigMap entries provide the directory
paths and threshold to both containers:

```
QUARANTINE_DIR=/datalake/quarantine
ARCHIVE_DIR=/datalake/archive
REPORTS_DIR=/datalake/reports
DATA_LAKE_DIR=/datalake/state
NEAR_DUP_THRESHOLD=0.90
```

---

## Consequences

**Positive**

- Large stable corpora skip embedding entirely; CronJob wall-clock time drops from O(total
  documents) to O(changed documents).
- State file is human-readable JSON; operators can inspect and patch it without special
  tooling.
- Rollback provides a safe recovery path when a bad document version slips through
  verification.
- Orphan audit catches edge cases where a pod crash left Chroma in an inconsistent state.

**Negative / trade-offs**

- State file is a single file on a `ReadWriteOnce` PVC; concurrent indexer pods would race.
  The existing `{collection}_writer_lock` mechanism in `pipeline.store` prevents concurrent
  Chroma writes; the state file inherits this exclusion by running inside the same lock.
- `ReadWriteOnce` PVC prevents running the indexer Job on a different node than the PVC's
  attachment node.  For the current single-node cluster this is not a problem; a future
  multi-node setup should switch to `ReadWriteMany` (NFS/EFS) or move state to a
  lightweight key-value store (Redis, etcd).
- Lexicographic version comparison (the same constraint as ADR 0005 recency check) means
  semver-formatted versions would sort incorrectly without a custom comparator.

---

## Alternatives considered

| Option | Reason rejected |
|---|---|
| Re-index full corpus every run | No rollback; wastes compute; O(n) always |
| Store state in Chroma collection metadata | Chroma HTTP client does not expose collection-level key-value storage; would require a bespoke collection or a second ChromaDB collection |
| Store state in a PostgreSQL/Redis sidecar | Adds an infra dependency; unnecessary at current corpus scale |
| Use Git LFS for document versioning | Requires Git in the indexer container; version queries need a Git library; overkill for the rollback use-case |
