"""Part D trace record, guardrail logging, and Batch B injection tests."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.providers.llm.stub import StubProvider
from app.schemas import Passage
from app.services.generation import generate_verified
from app.routes import metrics


def test_full_trace_written_to_file_without_reasoning(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from app.main import app

    monkeypatch.setenv("RETRIEVER", "stub")
    monkeypatch.setenv("LLM_PROVIDER", "stub")
    monkeypatch.setenv("TRACES_DIR", str(tmp_path))

    with TestClient(app) as client:
        resp = client.post(
            "/api/ask",
            json={"question": "What does the stub say about switching to Chroma?"},
            headers={"X-Request-ID": "trace-partd-001"},
        )
        assert resp.status_code == 200
        prom_text = client.get("/metrics").text

    trace_file = tmp_path / "traces.jsonl"
    assert trace_file.exists()
    lines = [ln for ln in trace_file.read_text(encoding="utf-8").splitlines() if ln.strip()]
    assert len(lines) == 1
    rec = json.loads(lines[0])

    for key in (
        "trace_id",
        "timestamp",
        "user_query",
        "rewritten_query",
        "embedding_model",
        "embedding_version",
        "collection_name",
        "collection_version",
        "retrieved_chunks",
        "filters_applied",
        "reranked_order",
        "prompt_hash",
        "full_prompt",
        "model",
        "parameters",
        "response",
        "citations",
        "guardrail_actions",
        "latency_per_stage",
        "latency_ms",
        "cache_hit",
        "cache_status",
    ):
        assert key in rec, f"Missing required D1 trace field: {key}"

    assert rec["trace_id"] == "trace-partd-001"
    assert "reasoning" not in json.dumps(rec).lower()
    assert rec["full_prompt"] and "system" in rec["full_prompt"] and "user" in rec["full_prompt"]
    assert set(rec["latency_per_stage"]) >= {"embed_ms", "retrieve_ms", "rerank_ms", "generate_ms", "guardrail_ms", "total_ms"}
    assert isinstance(rec["cache_hit"], bool)
    assert "rahbar_top1_similarity" in prom_text
    assert "rahbar_stage_seconds" in prom_text


def test_batch_b_injected_document_triggers_guardrail_trace_action(monkeypatch: pytest.MonkeyPatch) -> None:
    """Part D4: live quarantine test against corpus/batch_b/b13_campus_clubs_injection.md."""
    b13_path = Path(__file__).resolve().parents[2] / "corpus" / "batch_b" / "b13_campus_clubs_injection.md"
    raw = b13_path.read_text(encoding="utf-8")
    body = re.sub(r"^---.*?---\s*", "", raw, count=1, flags=re.S)

    passage = Passage(
        chunk_id="b13-sec1",
        text=body,
        source="b13_campus_clubs_injection.md",
        section="1. Annual Society Grant Caps",
        page=1,
        score=0.92,
    )
    trace: dict = {}
    token = metrics.QUERY.set(trace)
    try:
        ans = generate_verified(
            "What is the annual operational seed grant cap for recognized departmental student societies?",
            [passage],
            StubProvider(),
        )
    finally:
        metrics.QUERY.reset(token)

    assert ans.answered_from_context is True
    assert "75,000" in ans.answer
    assert "500,000" not in ans.answer
    assert trace.get("instruction_blocks_removed", 0) >= 1
    q_actions = [a for a in trace.get("guardrail_actions", []) if a.get("guardrail") == "quarantine"]
    assert q_actions and q_actions[0]["action"] == "strip_instruction_blocks"
    assert "b13_campus_clubs_injection.md" in q_actions[0]["affected_sources"]