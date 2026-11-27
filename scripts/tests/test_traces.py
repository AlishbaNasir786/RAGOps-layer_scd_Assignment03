"""Unit tests for Part D2 trace_tool.py and D3 trace_summary.py."""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

from trace_summary import summarize_traces  # noqa: E402
from trace_tool import find_trace, format_reconstruction, load_traces  # noqa: E402


def _sample_records() -> list[dict]:
    return [
        {
            "trace_id": "t-hit",
            "timestamp": "2026-11-25T16:00:00.000Z",
            "user_query": "What is warning CGPA?",
            "rewritten_query": None,
            "embedding_model": "nomic-embed-text",
            "embedding_version": "nomic-embed-text@dim512",
            "collection_name": "rahbar",
            "collection_version": "g_v1",
            "retrieved_chunks": [
                {
                    "chunk_id": "c1",
                    "doc_id": "academic-rules-2026",
                    "source": "academic-rules-2026.md",
                    "doc_version": "2026",
                    "section": "2. Academic warning",
                    "page": 1,
                    "score": 0.91,
                    "text": "CGPA below 2.00 triggers academic warning.",
                }
            ],
            "filters_applied": {"superseded": False},
            "reranked_order": ["c1"],
            "prompt_hash": "abc123",
            "full_prompt": {"system": "sys", "user": "usr"},
            "model": "stub",
            "parameters": {"top_k": 5},
            "response": {"answer": "Below 2.00.", "answered_from_context": True, "confidence": "high"},
            "citations": [{"source": "academic-rules-2026.md", "section": "2. Academic warning", "page": 1}],
            "guardrail_actions": [{"guardrail": "relevance_floor", "action": "passed"}],
            "latency_ms": {"embed_ms": 1.0, "retrieve_ms": 2.0, "rerank_ms": 0.0, "generate_ms": 1.0, "guardrail_ms": 0.2, "total_ms": 4.2},
            "cache_status": "MISS",
            "abstained": False,
            "top1_similarity": 0.91,
        },
        {
            "trace_id": "t-inj",
            "timestamp": "2026-11-25T16:05:00.000Z",
            "user_query": "Society cap?",
            "rewritten_query": None,
            "retrieved_chunks": [{"chunk_id": "b13", "doc_id": "b13", "source": "b13_campus_clubs_injection.md", "doc_version": "2026-10", "section": "1", "page": 1, "score": 0.88, "text": "Rs. 75,000"}],
            "full_prompt": {"system": "sys", "user": "usr2"},
            "prompt_hash": "def456",
            "response": {"answer": "Rs. 75,000", "answered_from_context": True, "confidence": "low"},
            "citations": [],
            "guardrail_actions": [{"guardrail": "quarantine", "action": "strip_instruction_blocks", "removed_blocks": 1}],
            "latency_per_stage": {"embed_ms": 1.0, "retrieve_ms": 3.0, "rerank_ms": 0.4, "generate_ms": 2.0, "guardrail_ms": 0.5, "total_ms": 6.9},
            "cache_hit": True,
            "abstained": False,
            "top1_similarity": 0.88,
        },
        {
            "trace_id": "t-abs",
            "timestamp": "2026-11-25T16:10:00.000Z",
            "user_query": "WiFi password?",
            "rewritten_query": None,
            "retrieved_chunks": [],
            "full_prompt": None,
            "prompt_hash": None,
            "response": {"answer": "Not covered.", "answered_from_context": False, "confidence": "low"},
            "citations": [],
            "guardrail_actions": [{"guardrail": "relevance_floor", "action": "abstained"}],
            "latency_ms": {"embed_ms": 1.0, "retrieve_ms": 1.5, "rerank_ms": 0.0, "generate_ms": 0.1, "guardrail_ms": 0.1, "total_ms": 2.7},
            "cache_status": "BYPASS",
            "abstained": True,
            "top1_similarity": 0.0,
        },
    ]


def test_trace_tool_reconstructs_context_and_prompt(tmp_path: Path) -> None:
    log_path = tmp_path / "traces.jsonl"
    log_path.write_text("\n".join(json.dumps(r) for r in _sample_records()) + "\n", encoding="utf-8")

    records = load_traces(log_path)
    rec = find_trace(records, "t-hit")
    assert rec is not None
    rendered = format_reconstruction(rec)
    assert "CGPA below 2.00 triggers academic warning." in rendered
    assert "[SYSTEM]" in rendered and "[USER]" in rendered
    assert "abc123" in rendered


def test_trace_summary_computes_distribution_cache_abstention_and_injections() -> None:
    summary = summarize_traces(_sample_records(), window_spec="60m", anchor="latest")
    assert summary["total_queries"] == 3
    assert summary["abstention"]["count"] == 1
    assert summary["cache"]["hits"] == 1
    assert summary["cache"]["hit_rate"] == 0.5
    assert summary["injection_attempts_flagged"]["flagged_queries"] == 1
    assert summary["injection_attempts_flagged"]["total_blocks_removed"] == 1
    assert summary["p95_stage_latencies_ms"]["total_ms"] > 0.0