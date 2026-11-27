"""Structured per-query JSONL tracing for RAGOps Part D (Paper 3.2.3, 5.1, Table 2)."""

from __future__ import annotations

import hashlib
import json
import logging
import time
from pathlib import Path
from typing import Any

trace_log = logging.getLogger("rahbar.trace")


def prompt_hash(full_prompt: dict[str, Any] | str | None) -> str | None:
    if not full_prompt:
        return None
    canonical = (
        full_prompt
        if isinstance(full_prompt, str)
        else json.dumps(full_prompt, sort_keys=True, ensure_ascii=False)
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def build_trace_record(
    *,
    trace_id: str,
    user_query: str,
    rewritten_query: str | None,
    query_stats: dict[str, Any],
    settings: Any,
    result: Any,
    cache_status: str,
    total_ms: float,
) -> dict[str, Any]:
    """Build a complete D1 JSONL trace record without exposing private reasoning."""
    ts = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime()) + f".{int((time.time() % 1) * 1000):03d}Z"

    # Prefer full pre-floor chunks captured during retrieval (for D5 root cause on abstentions),
    # falling back to final RetrievedRef items on cache hits.
    raw_chunks = query_stats.get("retrieved_chunks")
    if not isinstance(raw_chunks, list):
        raw_chunks = [
            {
                "chunk_id": r.chunk_id,
                "doc_id": Path(r.source).stem,
                "source": r.source,
                "doc_version": None,
                "section": r.section,
                "page": r.page,
                "score": round(float(r.score), 6),
                "text": "",
            }
            for r in result.retrieved
        ]

    full_prompt = query_stats.get("full_prompt")
    p_hash = prompt_hash(full_prompt)

    embed_model = str(query_stats.get("embedding_model") or settings.embed_model)
    embed_ver = str(query_stats.get("embedding_version") or embed_model)
    coll_name = str(query_stats.get("collection_name") or settings.collection)
    coll_ver = str(query_stats.get("collection_version") or settings.retriever)
    model_name = str(
        query_stats.get("model")
        or ("stub" if settings.llm_provider == "stub" else settings.llm_model)
    )

    latencies = {
        "embed_ms": round(float(query_stats.get("embed_ms", 0.0)), 3),
        "retrieve_ms": round(float(query_stats.get("retrieve_ms", query_stats.get("retrieval_ms", 0.0))), 3),
        "rerank_ms": round(float(query_stats.get("rerank_ms", 0.0)), 3),
        "generate_ms": round(float(query_stats.get("generation_ms", 0.0)), 3),
        "guardrail_ms": round(float(query_stats.get("guardrail_ms", 0.0)), 3),
        "total_ms": round(float(total_ms), 3),
    }

    return {
        "trace_id": trace_id,
        "timestamp": ts,
        "user_query": user_query,
        "rewritten_query": rewritten_query,
        "embedding_model": embed_model,
        "embedding_version": embed_ver,
        "collection_name": coll_name,
        "collection_version": coll_ver,
        "retrieved_chunks": raw_chunks,
        "filters_applied": query_stats.get("filters_applied", {"superseded": False}),
        "reranked_order": query_stats.get("reranked_order", [r.chunk_id for r in result.retrieved]),
        "prompt_hash": p_hash,
        "full_prompt": full_prompt,
        "model": model_name,
        "parameters": {
            "retriever": settings.retriever,
            "llm_provider": settings.llm_provider,
            "top_k": settings.top_k,
            "temperature": settings.temperature,
            "relevance_floor": settings.relevance_floor,
            "reranker": settings.reranker,
        },
        "response": {
            "answer": result.answer,
            "answered_from_context": result.answered_from_context,
            "confidence": result.confidence,
        },
        "citations": [c.model_dump() for c in result.citations],
        "guardrail_actions": list(query_stats.get("guardrail_actions") or []),
        "latency_per_stage": latencies,
        "latency_ms": latencies,  # alias kept for backward compat
        "cache_hit": cache_status == "HIT",
        "cache_status": cache_status,
        "cache_reason": str(query_stats.get("cache_reason", "unavailable")),
        "abstained": not result.answered_from_context,
        "top1_similarity": round(float(raw_chunks[0]["score"]), 6) if raw_chunks else 0.0,
    }


def emit_query_trace(record: dict[str, Any], traces_dir: str = "", filename: str = "traces.jsonl") -> None:
    """Emit structured trace JSON line to stdout and append to TRACES_DIR/traces.jsonl."""
    trace_log.info("query_trace", extra={"trace": record})
    if not traces_dir:
        return
    try:
        out_dir = Path(traces_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        target = out_dir / filename
        line = json.dumps(record, ensure_ascii=False) + "\n"
        with target.open("a", encoding="utf-8") as handle:
            handle.write(line)
    except OSError as exc:
        trace_log.warning("failed writing trace file", extra={"error": str(exc)})
