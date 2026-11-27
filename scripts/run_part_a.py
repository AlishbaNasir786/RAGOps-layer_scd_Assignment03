"""Reproducible Part A runner: executes Batch A-extra -> Batch B -> unchanged pass -> delete/orphan audit -> rollback.

Saves real outputs under eval/results/:
  - part_a_verification_batch_b.json
  - part_a_incremental_unchanged.json
  - part_a_incremental_rollback.json
  - part_a_orphan_audit.json
"""

from __future__ import annotations

import json
import sys
import tempfile
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "indexer"))

from pipeline.config import IndexerSettings  # noqa: E402
from pipeline.incremental import chunk_counts_by_doc, load_lake_state, verify_no_orphans  # noqa: E402
from pipeline.run import rollback_version, run_pipeline  # noqa: E402


class _InMemoryCollection:
    def __init__(self, client: "_InMemoryChroma", name: str, metadata: dict) -> None:
        self.client, self.name, self.metadata = client, name, metadata
        self.rows: dict[str, tuple[str, list[float], dict]] = {}

    def add(self, ids, documents, embeddings, metadatas) -> None:
        for i, d, e, m in zip(ids, documents, embeddings, metadatas):
            self.rows[i] = (d, list(e), dict(m))

    def count(self) -> int:
        return len(self.rows)

    def get(self, ids=None, where=None, include=None):
        keys = list(self.rows)
        if ids is not None:
            id_set = set(ids)
            keys = [k for k in keys if k in id_set]
        if where is not None:
            keys = [
                k for k in keys
                if all(self.rows[k][2].get(wk) == wv for wk, wv in where.items())
            ]
        return {
            "ids": keys,
            "documents": [self.rows[k][0] for k in keys],
            "embeddings": [self.rows[k][1] for k in keys],
            "metadatas": [self.rows[k][2] for k in keys],
        }

    def delete(self, ids) -> None:
        for k in ids:
            self.rows.pop(k, None)

    def modify(self, metadata) -> None:
        self.metadata = dict(metadata)


class _InMemoryChroma:
    """In-memory stand-in matching Chroma HttpClient contract for offline verification."""

    def __init__(self) -> None:
        self.collections: dict[str, _InMemoryCollection] = {}

    def create_collection(self, name, metadata=None, **kwargs):
        if name in self.collections:
            raise RuntimeError(f"Collection already exists: {name}")
        self.collections[name] = _InMemoryCollection(self, name, dict(metadata or {}))
        return self.collections[name]

    def get_collection(self, name, **kwargs):
        if name not in self.collections:
            raise KeyError(name)
        return self.collections[name]

    def delete_collection(self, name) -> None:
        del self.collections[name]


def _deterministic_embed(texts: list[str], settings: IndexerSettings) -> list[list[float]]:
    """Deterministic unit-vector embedder (no network call required for offline script run)."""
    import hashlib
    out: list[list[float]] = []
    for text in texts:
        h = hashlib.sha256(text.encode("utf-8")).digest()
        vec = [((b / 255.0) - 0.5) for b in h[:16]]
        norm = sum(v * v for v in vec) ** 0.5 or 1.0
        out.append([v / norm for v in vec])
    return out


def main() -> int:
    results_dir = ROOT / "eval" / "results"
    results_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="rahbar_part_a_") as tmp_str:
        tmp = Path(tmp_str)
        chroma = _InMemoryChroma()
        base = IndexerSettings(
            embed_model="nomic-embed-text",
            chroma_host="chroma",
            chroma_port=8000,
            collection="rahbar",
            corpus_dir=str(ROOT / "corpus" / "batch_a_extra"),
            chunk_size=250,
            chunk_overlap=30,
            ollama_url="http://localhost:11434",
            quarantine_dir=str(tmp / "quarantine"),
            archive_dir=str(tmp / "archive"),
            reports_dir=str(tmp / "reports"),
            data_lake_dir=str(tmp / "lake"),
            near_dup_threshold=0.90,
        )
        with patch("pipeline.embed.embed", side_effect=_deterministic_embed):
            # Step 1: Ingest Batch A-extra (v1)
            run_pipeline(base, client=chroma)

            # Step 2: Merge Batch B (with 7 planted anomalies + 6 accepted docs)
            s_b = replace(base, corpus_dir=str(ROOT / "corpus" / "batch_b"))
            run_pipeline(s_b, client=chroma, merge_existing=True)
            v_report = json.loads((tmp / "reports" / "latest_verification_report.json").read_text())
            i_batch_b = json.loads((tmp / "reports" / "latest_ingestion_report.json").read_text())
            (results_dir / "part_a_verification_batch_b.json").write_text(
                json.dumps(v_report, indent=2), encoding="utf-8"
            )

            # Step 3: Re-run unchanged corpus -> 0 embedded chunks
            run_pipeline(s_b, client=chroma, merge_existing=True)
            i_unchanged = json.loads((tmp / "reports" / "latest_ingestion_report.json").read_text())
            (results_dir / "part_a_incremental_unchanged.json").write_text(
                json.dumps(i_unchanged, indent=2), encoding="utf-8"
            )

            # Step 4: Rollback library-policy to 2026-01
            rollback_version("library-policy", "2026-01", s_b, client=chroma)
            i_rollback = json.loads((tmp / "reports" / "latest_ingestion_report.json").read_text())
            state_after = load_lake_state(s_b)
            active_name = chroma.get_collection("rahbar_active").metadata["collection"]
            active_col = chroma.get_collection(active_name)
            v1_rows = active_col.get(where={"source": "b01_library_policy_v1.md"}, include=["metadatas"])
            v2_rows = active_col.get(where={"source": "b01_library_policy_v2.md"}, include=["metadatas"])
            i_rollback["v1_superseded_in_chroma"] = [m["superseded"] for m in v1_rows["metadatas"]]
            i_rollback["v2_superseded_in_chroma"] = [m["superseded"] for m in v2_rows["metadatas"]]
            i_rollback["lake_v1_superseded"] = state_after["b01_library_policy_v1"]["superseded"]
            i_rollback["lake_v2_superseded"] = state_after["b01_library_policy_v2"]["superseded"]
            (results_dir / "part_a_incremental_rollback.json").write_text(
                json.dumps(i_rollback, indent=2), encoding="utf-8"
            )

            # Step 5: Change one document only (proves changed doc replaces ONLY its own chunks)
            stage = tmp / "prune_stage"
            stage.mkdir()
            for fname in ("b02_exam_recheck_policy.md", "b03_internship_policy.md"):
                (stage / fname).write_text((ROOT / "corpus" / "batch_b" / fname).read_text(encoding="utf-8"),
                                            encoding="utf-8")
            s_prune = replace(base, corpus_dir=str(stage), collection="rahbar_prune",
                              data_lake_dir=str(tmp / "prune_lake"),
                              reports_dir=str(tmp / "prune_rep"),
                              quarantine_dir=str(tmp / "prune_q"),
                              archive_dir=str(tmp / "prune_arc"))
            run_pipeline(s_prune, client=chroma)
            col_init_name = chroma.get_collection("rahbar_prune_active").metadata["collection"]
            counts_initial = chunk_counts_by_doc(
                chroma.get_collection(col_init_name),
                ["b02_exam_recheck_policy.md", "b03_internship_policy.md"],
            )
            orig_b02 = (stage / "b02_exam_recheck_policy.md").read_text(encoding="utf-8")
            (stage / "b02_exam_recheck_policy.md").write_text(
                orig_b02 + "\n\n## 3. Amended Processing Window\n\n3.1 Rechecking results issue within 7 working days.\n",
                encoding="utf-8",
            )
            run_pipeline(s_prune, client=chroma)
            i_changed = json.loads((tmp / "prune_rep" / "latest_ingestion_report.json").read_text())
            col_before_name = chroma.get_collection("rahbar_prune_active").metadata["collection"]
            counts_before = chunk_counts_by_doc(
                chroma.get_collection(col_before_name),
                ["b02_exam_recheck_policy.md", "b03_internship_policy.md"],
            )

            # Step 6: Delete one document cleanly & prove 0 orphans by doc_id
            (stage / "b03_internship_policy.md").unlink()
            run_pipeline(s_prune, client=chroma)
            i_prune = json.loads((tmp / "prune_rep" / "latest_ingestion_report.json").read_text())
            col_after_name = chroma.get_collection("rahbar_prune_active").metadata["collection"]
            col_after = chroma.get_collection(col_after_name)
            orphan_free = verify_no_orphans("b03_internship_policy.md", col_after)
            counts_after = chunk_counts_by_doc(
                col_after,
                ["b02_exam_recheck_policy.md", "b03_internship_policy.md"],
            )
            (results_dir / "part_a_orphan_audit.json").write_text(
                json.dumps({
                    "batch_b_ingestion": i_batch_b,
                    "changed_doc_initial_counts": counts_initial,
                    "changed_doc_report": i_changed,
                    "before_delete_counts": counts_before,
                    "after_delete_counts": counts_after,
                    "deleted_doc_zero_orphans": orphan_free,
                    "prune_report": i_prune,
                }, indent=2),
                encoding="utf-8",
            )

        print("PART A VERIFICATION SUMMARY:", json.dumps({
            "total": v_report["total"],
            "passed": v_report["passed"],
            "quarantined": v_report["quarantined"],
            "archived": v_report["archived"],
            "unchanged_embedded_chunks": i_unchanged["embedded_chunks"],
            "unchanged_reused_chunks": i_unchanged["reused_chunks"],
            "changed_replaced_docs": i_changed["replaced_docs"],
            "changed_skipped_docs": i_changed["skipped_docs"],
            "changed_embedded_chunks": i_changed["embedded_chunks"],
            "changed_reused_chunks": i_changed["reused_chunks"],
            "rollback_v1_superseded": i_rollback["v1_superseded_in_chroma"],
            "rollback_v2_superseded": i_rollback["v2_superseded_in_chroma"],
            "deleted_doc_zero_orphans": orphan_free,
        }, indent=2))
        print("\nBATCH B PER-DOCUMENT VERIFICATION:")
        for item in v_report["results"]:
            status = "PASS" if item["passed"] else "QUARANTINE"
            reasons = [
                f"{label}={'ok' if item[key]['passed'] else 'FAIL:' + item[key]['reason']}"
                for label, key in (("Q", "quality"), ("C", "completeness"), ("R", "recency"), ("U", "uniqueness"))
            ]
            print(f"  {item['source']:32s} [{status:10s}] | " + " | ".join(reasons))
    return 0


if __name__ == "__main__":
    sys.exit(main())
