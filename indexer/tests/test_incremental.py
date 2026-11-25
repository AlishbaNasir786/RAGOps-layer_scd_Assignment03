"""Tests for indexer/pipeline/incremental.py and run_pipeline Part A2."""

from __future__ import annotations

from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

from pipeline.config import IndexerSettings
from pipeline.incremental import (
    Action,
    chunk_counts_by_doc,
    decide_action,
    delete_doc_chunks,
    load_lake_state,
    prune_deleted_docs,
    save_lake_state,
    update_lake_state,
    verify_no_orphans,
)
from pipeline.models import Document, Page
from pipeline.run import rollback_version, run_pipeline
from pipeline.verify import _content_hash


class _FakeCol:
    def __init__(self, client: Any, name: str, metadata: dict[str, Any]) -> None:
        self.client, self.name, self.metadata = client, name, metadata
        self.rows: dict[str, tuple[str, list[float], dict[str, Any]]] = {}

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


class _FakeClient:
    def __init__(self) -> None:
        self.collections: dict[str, _FakeCol] = {}

    def create_collection(self, name, metadata=None, **kwargs):
        if name in self.collections:
            raise RuntimeError("exists")
        self.collections[name] = _FakeCol(self, name, dict(metadata or {}))
        return self.collections[name]

    def get_collection(self, name, **kwargs):
        if name not in self.collections:
            raise KeyError(name)
        return self.collections[name]

    def delete_collection(self, name) -> None:
        del self.collections[name]


def _make_settings(tmp_path: Path) -> IndexerSettings:
    corpus = tmp_path / "corpus"
    corpus.mkdir(parents=True, exist_ok=True)
    return IndexerSettings(
        embed_model="nomic-embed-text",
        chroma_host="chroma",
        chroma_port=8000,
        collection="rahbar",
        corpus_dir=str(corpus),
        chunk_size=250,
        chunk_overlap=30,
        ollama_url="http://localhost:11434",
        quarantine_dir=str(tmp_path / "quarantine"),
        archive_dir=str(tmp_path / "archive"),
        reports_dir=str(tmp_path / "reports"),
        data_lake_dir=str(tmp_path / "lake"),
        near_dup_threshold=0.90,
    )


def _make_doc(
    source: str = "test.md",
    doc_version: str = "2026-01",
    text: str = "Policy content about university academic rules. " * 10,
) -> Document:
    return Document(
        source=source,
        doc_version=doc_version,
        superseded=False,
        pages=[Page(source=source, page=1, text=text)],
    )


def _lake_entry(doc: Document, settings: IndexerSettings) -> dict[str, Any]:
    return {
        "source": doc.source,
        "doc_version": doc.doc_version,
        "content_hash": _content_hash(doc),
        "superseded": doc.superseded,
        "archived": False,
        "chunk_ids": ["c1"],
        "chunk_count": 1,
        "embed_model": settings.embed_model,
        "chunk_size": settings.chunk_size,
        "chunk_overlap": settings.chunk_overlap,
        "indexed_at": "2026-01-01T00:00:00Z",
    }


class TestLakeStateAndDecisions:
    def test_state_roundtrip_and_actions(self, tmp_path: Path) -> None:
        s = _make_settings(tmp_path)
        assert load_lake_state(s) == {}
        doc = _make_doc()
        assert decide_action(doc, s, {}) == Action.NEW

        state = {"test": _lake_entry(doc, s)}
        save_lake_state(state, s)
        loaded = load_lake_state(s)
        assert decide_action(doc, s, loaded) == Action.SKIP

        doc_changed = _make_doc(text="Different updated policy clause content here. " * 10)
        assert decide_action(doc_changed, s, loaded) == Action.REPLACE

        update_lake_state(doc_changed, ["new1", "new2"], s, loaded)
        assert loaded["test"]["chunk_ids"] == ["new1", "new2"]


class TestOrphanAuditAndPrune:
    def test_delete_and_zero_orphans(self) -> None:
        col = MagicMock()
        col.get.side_effect = [
            {"ids": ["c1", "c2"], "metadatas": [{}, {}]},
            {"ids": []},
            {"ids": []},
        ]
        assert delete_doc_chunks("test.pdf", col) == 2
        assert verify_no_orphans("test.pdf", col) is True
        counts = chunk_counts_by_doc(col, ["test.pdf"])
        assert counts["test"] == 0

    def test_prune_deleted_docs(self) -> None:
        col = MagicMock()
        col.get.return_value = {"ids": ["c1"], "metadatas": [{}]}
        state = {"old_doc": {"source": "old_doc.pdf", "chunk_ids": ["c1"], "archived": False}}
        deleted, sources = prune_deleted_docs({"current.pdf"}, state, col)
        assert deleted == 1
        assert sources == ["old_doc.pdf"]
        assert state["old_doc"]["archived"] is True


class TestEndToEndIncrementalAndRollback:
    def test_unchanged_embeds_zero_changed_replaces_deleted_no_orphans_and_rollback(
        self, tmp_path: Path,
    ) -> None:
        s = _make_settings(tmp_path)
        corpus = Path(s.corpus_dir)
        client = _FakeClient()

        v1_text = (
            "---\nsource: lib_v1.md\ntitle: Library Policy v1\ndoc_version: \"2026-01\"\n"
            "policy_family: library-policy\nsuperseded: false\n---\n"
            "# Library Policy v1\n\n## 1. Borrowing\n\n1.1 Undergraduate students may borrow four books for fourteen days.\n"
        )
        other_text = (
            "---\nsource: grading.md\ntitle: Grading Policy\ndoc_version: \"2026-06\"\n"
            "policy_family: grading\nsuperseded: false\n---\n"
            "# Grading Policy\n\n## 1. Grades\n\n1.1 The minimum passing CGPA for undergraduate graduation is 2.00.\n"
        )
        (corpus / "lib_v1.md").write_text(v1_text, encoding="utf-8")
        (corpus / "grading.md").write_text(other_text, encoding="utf-8")

        embed_calls: list[int] = []

        def fake_embed(texts: list[str], settings: IndexerSettings) -> list[list[float]]:
            embed_calls.append(len(texts))
            return [[0.5, 0.5] for _ in texts]

        with patch("pipeline.embed.embed", side_effect=fake_embed):
            # Run 1: initial build embeds both documents
            first = run_pipeline(s, client=client)
            assert first >= 2
            assert len(embed_calls) == 1

            # Run 2: unchanged corpus -> embeds 0 chunks!
            second = run_pipeline(s, client=client)
            assert second == 0
            assert len(embed_calls) == 1  # embed NOT called!

            # Run 3: delete grading.md, add lib_v2.md superseding lib_v1.md
            (corpus / "grading.md").unlink()
            (corpus / "lib_v1.md").unlink()
            v2_text = (
                "---\nsource: lib_v2.md\ntitle: Library Policy v2\ndoc_version: \"2026-11\"\n"
                "policy_family: library-policy\nsuperseded: false\n---\n"
                "# Library Policy v2\n\n## 1. Borrowing\n\n1.1 Undergraduate students may borrow six books for twenty-one days.\n"
            )
            (corpus / "lib_v2.md").write_text(v2_text, encoding="utf-8")
            third = run_pipeline(s, client=client)
            assert third >= 1
            active_col_name = client.get_collection("rahbar_active").metadata["collection"]
            active_col = client.get_collection(active_col_name)
            # Deleted grading.md has 0 orphan chunks!
            assert verify_no_orphans("grading.md", active_col) is True
            # Archive holds v1 copy
            archived = list((Path(s.archive_dir) / "library-policy" / "2026-01").glob("*"))
            assert len(archived) == 1

            # Run 4: Rollback to 2026-01 restores lib_v1.md active and marks lib_v2.md superseded
            restored = rollback_version("library-policy", "2026-01", s, client=client)
            assert restored >= 1
            state_after = load_lake_state(s)
            assert state_after["lib_v1"]["superseded"] is False
            assert state_after["lib_v2"]["superseded"] is True
