"""Unit tests for RERANKER setting validation and pure-Python BM25 hybrid reranking."""

from __future__ import annotations

import pytest

from app.config import Settings, get_settings
from app.retrieval.rerank import rerank_passages
from app.schemas import Passage


def test_reranker_setting_validation(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RERANKER", "bm25_hybrid")
    assert get_settings().reranker == "bm25_hybrid"

    monkeypatch.setenv("RERANKER", "invalid_reranker")
    with pytest.raises(ValueError, match="RERANKER"):
        get_settings()

    with pytest.raises(ValueError, match="RERANKER"):
        Settings(reranker="cross_encoder")


def test_none_reranker_preserves_input_order() -> None:
    p1 = Passage(chunk_id="c1", text="Generic intro.", source="a.md", section="1", page=1, score=0.90)
    p2 = Passage(chunk_id="c2", text="Exact clause 1.21 attendance 20% rule.", source="a.md", section="1.21", page=1, score=0.82)
    out, meta = rerank_passages("clause 1.21 attendance 20%", [p1, p2], method="none")
    assert [p.chunk_id for p in out] == ["c1", "c2"]
    assert meta["reranker"] == "none"


def test_bm25_hybrid_promotes_exact_lexical_and_numeric_match() -> None:
    p_vague = Passage(
        chunk_id="c_vague",
        text="Students must comply with campus academic standards in courses.",
        source="b05.md",
        section="Intro",
        page=1,
        score=0.81,
    )
    p_exact = Passage(
        chunk_id="c_exact",
        text="Undergraduate Turnitin similarity index must not exceed 19% overall and 5% single source.",
        source="b05.md",
        section="1. Similarity",
        page=1,
        score=0.79,
    )
    out, meta = rerank_passages(
        "What is the maximum 19% Turnitin similarity index?",
        [p_vague, p_exact],
        method="bm25_hybrid",
    )
    assert out[0].chunk_id == "c_exact"
    assert meta["reranker"] == "bm25_hybrid"
    assert meta["reranked_order"] == ["c_exact", "c_vague"]
