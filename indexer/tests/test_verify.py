"""Tests for indexer/pipeline/verify.py (Part A1)."""

from __future__ import annotations

import dataclasses
import json
from pathlib import Path

import pytest

from pipeline.config import IndexerSettings
from pipeline.models import Document, Page
from pipeline.verify import (
    _check_completeness,
    _check_quality,
    _check_recency,
    _check_uniqueness,
    _content_hash,
    verify_batch,
)


@pytest.fixture()
def tmp_dirs(tmp_path: Path) -> IndexerSettings:
    return IndexerSettings(
        embed_model="nomic-embed-text",
        chroma_host="chroma",
        chroma_port=8000,
        collection="rahbar",
        corpus_dir=str(tmp_path / "corpus"),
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
    source: str = "test.pdf",
    doc_version: str = "2026-01",
    text: str = "University academic policy clauses and guidelines for students. " * 5,
    page_count: int = 2,
    superseded: bool = False,
) -> Document:
    pages_per = max(1, page_count)
    return Document(
        source=source,
        doc_version=doc_version,
        superseded=superseded,
        pages=[Page(source=source, page=i + 1, text=text) for i in range(pages_per)],
    )


class TestCheckQuality:
    def test_good_doc_passes(self) -> None:
        doc = _make_doc(text="This is a valid university policy sentence about rules. " * 10)
        assert _check_quality(doc).passed

    def test_too_short_fails(self) -> None:
        doc = _make_doc(text="hi", page_count=1)
        result = _check_quality(doc)
        assert not result.passed
        assert "short" in result.reason

    def test_low_alpha_ratio_fails(self) -> None:
        doc = _make_doc(text="1234 5678 9012 3456 7890 @@@ ### $$$ " * 10)
        result = _check_quality(doc)
        assert not result.passed
        assert "alpha" in result.reason

    def test_non_printable_fails(self) -> None:
        garble = "abc " * 25 + "\x00\x01\x02\x03" * 50
        doc = _make_doc(text=garble)
        result = _check_quality(doc)
        assert not result.passed

    def test_unsupported_extension_fails(self) -> None:
        doc = _make_doc(source="file.docx", text="Valid sentence words here. " * 10)
        result = _check_quality(doc)
        assert not result.passed
        assert "extension" in result.reason


class TestCheckCompleteness:
    def test_good_doc_passes(self) -> None:
        doc = _make_doc()
        assert _check_completeness(doc, {"title": "Test Rules"}).passed

    def test_missing_source_fails(self) -> None:
        doc = _make_doc(source="   ")
        result = _check_completeness(doc, {"title": "Test"})
        assert not result.passed
        assert "source" in result.reason

    def test_unknown_version_fails(self) -> None:
        doc = _make_doc(doc_version="unknown")
        result = _check_completeness(doc, {"title": "Test"})
        assert not result.passed
        assert "doc_version" in result.reason

    def test_missing_title_for_markdown_fails(self) -> None:
        doc = _make_doc(source="policy.md")
        result = _check_completeness(doc, {"title": ""})
        assert not result.passed
        assert "title" in result.reason

    def test_no_pages_fails(self) -> None:
        doc = Document(source="test.pdf", doc_version="2026-01", superseded=False, pages=[])
        result = _check_completeness(doc, {"title": "Test"})
        assert not result.passed
        assert "page_count" in result.reason

    def test_truncated_text_fails(self) -> None:
        doc = _make_doc(text="Some policy content about academic grading " * 5 + "[TRUNCATED")
        result = _check_completeness(doc, {"title": "Test"})
        assert not result.passed
        assert "truncated" in result.reason.lower()


class TestCheckRecency:
    def test_new_doc_passes(self) -> None:
        doc = _make_doc(doc_version="2026-01")
        sup: list[dict[str, str]] = []
        result = _check_recency(doc, "test", {}, {}, sup)
        assert result.passed
        assert sup == []

    def test_newer_version_supersedes_lake_entry(self) -> None:
        lake = {
            "library_v1": {
                "source": "library_v1.md",
                "policy_family": "library-policy",
                "doc_version": "2026-01",
                "superseded": False,
                "archived": False,
            }
        }
        doc = _make_doc(source="library_v2.md", doc_version="2026-11")
        sup: list[dict[str, str]] = []
        result = _check_recency(doc, "library-policy", {}, lake, sup)
        assert result.passed
        assert len(sup) == 1
        assert sup[0]["old_version"] == "2026-01"

    def test_stale_version_fails_against_lake_and_batch(self) -> None:
        lake = {
            "library_v2": {
                "source": "library_v2.md",
                "policy_family": "library-policy",
                "doc_version": "2026-11",
                "superseded": False,
                "archived": False,
            }
        }
        doc = _make_doc(source="library_v0.md", doc_version="2024-06")
        result = _check_recency(doc, "library-policy", {}, lake, [])
        assert not result.passed
        assert "superseded" in result.reason

        # Also caught within the same batch
        batch_newest = {"library-policy": ((2026, 11), "library_v2.md")}
        result_batch = _check_recency(doc, "library-policy", batch_newest, {}, [])
        assert not result_batch.passed


class TestCheckUniqueness:
    def test_exact_and_near_duplicate_and_embedding_fn(self, tmp_dirs: IndexerSettings) -> None:
        text_a = "Undergraduate internship lasts eight weeks with 240 logged hours."
        doc_a = _make_doc(source="a.md", text=text_a)
        doc_dup = _make_doc(source="b.md", text=text_a)
        doc_near = _make_doc(
            source="c.md",
            text="Undergraduate internship requires eight weeks with 240 logged working hours.",
        )

        # Fake embedder returns identical unit vectors for doc_a and doc_near
        def fake_embed(items: list[str]) -> list[list[float]]:
            return [[1.0, 0.0] for _ in items]

        hashes: dict[str, str] = {}
        entries: list[tuple[str, str, str, list[float] | None]] = []
        assert _check_uniqueness(doc_a, "fam-a", hashes, entries, {}, tmp_dirs, fake_embed).passed
        dup_res = _check_uniqueness(doc_dup, "fam-b", hashes, entries, {}, tmp_dirs, fake_embed)
        assert not dup_res.passed and "exact duplicate" in dup_res.reason
        near_res = _check_uniqueness(doc_near, "fam-c", hashes, entries, {}, tmp_dirs, fake_embed)
        assert not near_res.passed and "near-duplicate" in near_res.reason and "embedding" in near_res.reason

    def test_cross_batch_exact_duplicate_caught_against_lake(self, tmp_dirs: IndexerSettings) -> None:
        doc = _make_doc(source="copy.md", text="Unique university tuition waiver criteria. " * 5)
        lake = {
            "original": {
                "source": "original.md",
                "content_hash": _content_hash(doc),
                "archived": False,
            }
        }
        res = _check_uniqueness(doc, "fam-copy", {}, [], lake, tmp_dirs)
        assert not res.passed and "indexed doc" in res.reason


class TestVerifyBatchIntegration:
    def test_batch_b_fixture_quarantine_and_archive(self, tmp_dirs: IndexerSettings) -> None:
        corpus = Path(tmp_dirs.corpus_dir)
        corpus.mkdir(parents=True, exist_ok=True)
        good = _make_doc("good.pdf", text="Valid FAST-NUCES academic rule clauses. " * 10)
        bad = _make_doc("bad.pdf", text="tiny")
        for d in (good, bad):
            (corpus / d.source).write_text("stub content")
        good = dataclasses.replace(good, source=str(corpus / "good.pdf"))
        bad = dataclasses.replace(bad, source=str(corpus / "bad.pdf"))

        accepted, report = verify_batch([good, bad], tmp_dirs)
        assert report.passed == 1
        assert report.quarantined == 1
        assert len(accepted) == 1
        assert len(list(Path(tmp_dirs.quarantine_dir).glob("*.quarantined"))) == 1
        reason = json.loads(next(Path(tmp_dirs.quarantine_dir).glob("*.reason.json")).read_text())
        assert reason["quality"]["passed"] is False
        assert (Path(tmp_dirs.reports_dir) / "latest_verification_report.json").exists()
