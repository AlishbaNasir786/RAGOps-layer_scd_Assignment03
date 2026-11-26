"""POST /api/ask. The Ingress sends /api/* here unchanged, so the prefix stays."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request, Response
from redis.exceptions import RedisError
import logging
import time
from . import metrics

from ..logjson import request_id_var
from ..retrieval.index_state import IndexStateError
from ..schemas import AskRequest, AskResponse
from ..services.answer import answer_question
from ..services.cache import answer_cached
from ..services.tracing import build_trace_record, emit_query_trace

router = APIRouter(prefix="/api")


@router.post("/ask", response_model=AskResponse)
def ask(body: AskRequest, request: Request, response: Response) -> AskResponse:
    state = request.app.state
    started = time.perf_counter()
    trace: dict = {"cache": "BYPASS", "fallback": False, "tokens_in": 0, "tokens_out": 0}
    token = metrics.QUERY.set(trace)
    result: AskResponse | None = None
    status = "BYPASS"
    rewritten_query: str | None = None
    try:
        turn = state.sessions.prepare(body.question, body.session_id) if state.sessions else None
        question = turn.question if turn else body.question
        if turn and turn.question != body.question:
            rewritten_query = turn.question
        bypass = request.headers.get("X-Bypass-Cache", "").lower() == "true"
        if state.cache and not bypass:
            result, status = answer_cached(
                question, state.retriever, state.provider, state.settings, state.cache,
                follow_up=bool(turn and turn.follow_up),
            )
        else:
            trace["cache_reason"] = "requested_bypass" if bypass else "unavailable"
            result, status = answer_question(question, state.retriever, state.provider, state.settings), "BYPASS"
        response.headers["X-Cache"] = status
        response.headers["X-Cache-Reason"] = str(trace.get("cache_reason", "unavailable"))
        trace["cache"] = status
        trace.update(
            top_k=state.settings.top_k,
            chunk_ids=[r.chunk_id for r in result.retrieved],
            scores=[round(r.score, 4) for r in result.retrieved],
            abstained=not result.answered_from_context,
        )
        metrics.CACHE_OUTCOMES.labels(status=status).inc()
        if status == "HIT" and result.retrieved:
            metrics.TOP1_SIMILARITY.observe(round(float(result.retrieved[0].score), 6))
        if turn:
            state.sessions.save(turn, result.answer)
            result = result.model_copy(update={"session_id": turn.session_id})
        return result
    except IndexStateError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from None
    except (ConnectionError, RedisError):
        raise HTTPException(status_code=503, detail="Session dependency unavailable") from None
    finally:
        elapsed_s = time.perf_counter() - started
        total_ms = round(elapsed_s * 1000, 2)
        metrics.STAGE_LATENCY.labels(stage="total").observe(elapsed_s)
        logging.getLogger("rahbar.query").info("query outcome", extra={**trace, "ms": total_ms})
        if result is not None:
            record = build_trace_record(
                trace_id=request_id_var.get(),
                user_query=body.question,
                rewritten_query=rewritten_query,
                query_stats=trace,
                settings=state.settings,
                result=result,
                cache_status=status,
                total_ms=total_ms,
            )
            emit_query_trace(record, traces_dir=getattr(state.settings, "traces_dir", ""))
        metrics.QUERY.reset(token)
