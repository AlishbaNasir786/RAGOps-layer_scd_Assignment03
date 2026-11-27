"""Retrieve, gate evidence, verify bounded generation and expose public fields.

Shared sessions and semantic cache remain S12/S13 work.
"""

from __future__ import annotations

from pathlib import Path
import logging
import time

from ..config import Settings
from ..logjson import request_id_var
from ..providers.llm.base import LLMProvider
from ..retrieval.base import Retriever
from ..routes import metrics
from ..schemas import AskResponse, RetrievedRef
from .generation import generate_verified
from .relevance import abstention, usable_passages

log = logging.getLogger("rahbar.answer")


def answer_question(
    question: str, retriever: Retriever, provider: LLMProvider, settings: Settings
) -> AskResponse:
    # Sessions/semantic cache are added in S12/S13 around this verified path.
    started = time.perf_counter()
    raw_passages = retriever.retrieve(question, k=settings.top_k)
    trace = metrics.QUERY.get() or {}
    if "retrieved_chunks" not in trace:
        metrics.field(
            "retrieved_chunks",
            [
                {
                    "chunk_id": p.chunk_id,
                    "doc_id": Path(p.source).stem,
                    "source": p.source,
                    "doc_version": getattr(p, "doc_version", None),
                    "section": p.section,
                    "page": p.page,
                    "score": round(float(p.score), 6),
                    "text": p.text,
                }
                for p in raw_passages
            ],
        )
    if "reranked_order" not in trace:
        metrics.field("reranked_order", [p.chunk_id for p in raw_passages])
    top1_score = round(float(raw_passages[0].score), 6) if raw_passages else 0.0
    metrics.TOP1_SIMILARITY.observe(top1_score)

    passages = usable_passages(raw_passages, settings.relevance_floor)
    metrics.append_guardrail({
        "guardrail": "relevance_floor",
        "action": "passed" if passages else "abstained",
        "floor": settings.relevance_floor,
        "top1_score": top1_score,
        "raw_count": len(raw_passages),
        "kept_count": len(passages),
    })

    elapsed = time.perf_counter() - started + trace.get("prepare_ms", 0) / 1000
    metrics.RETRIEVAL.observe(elapsed)
    if "retrieve_ms" not in trace:
        metrics.field("retrieve_ms", round((time.perf_counter() - started) * 1000.0, 3))
    metrics.field("retrieval_ms", round(elapsed * 1000, 2))
    metrics.STAGE_LATENCY.labels(stage="retrieve").observe(
        float(trace.get("retrieve_ms", (time.perf_counter() - started) * 1000.0)) / 1000.0
    )
    if "embed_ms" in trace:
        metrics.STAGE_LATENCY.labels(stage="embed").observe(float(trace["embed_ms"]) / 1000.0)
    if "rerank_ms" in trace:
        metrics.STAGE_LATENCY.labels(stage="rerank").observe(float(trace["rerank_ms"]) / 1000.0)

    started = time.perf_counter()
    answer = generate_verified(question, passages, provider) if passages else abstention()
    elapsed = time.perf_counter() - started
    metrics.GENERATION.observe(elapsed)
    metrics.STAGE_LATENCY.labels(stage="generate").observe(elapsed)
    metrics.field("generation_ms", round(elapsed * 1000, 2))
    if "guardrail_ms" in trace:
        metrics.STAGE_LATENCY.labels(stage="guardrail").observe(float(trace["guardrail_ms"]) / 1000.0)
    if not answer.answered_from_context:
        metrics.ABSTENTIONS.inc()
    metrics.field("abstained", not answer.answered_from_context)

    log.info(
        "answered",
        extra={
            "retriever": retriever.name,
            "provider": provider.name,
            "top_k": settings.top_k,
            "chunk_ids": [p.chunk_id for p in passages],
            "scores": [round(p.score, 4) for p in passages],
            "answered_from_context": answer.answered_from_context,
        },
    )
    return AskResponse(
        request_id=request_id_var.get(),
        answer=answer.answer,
        citations=answer.citations,
        answered_from_context=answer.answered_from_context,
        confidence=answer.confidence,
        retrieved=[
            RetrievedRef(
                chunk_id=p.chunk_id, source=p.source, section=p.section, page=p.page, score=p.score
            )
            for p in passages
        ],
        provider=provider.name,
    )
