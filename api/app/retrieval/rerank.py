"""Pure-Python BM25 Okapi + dense hybrid reranking for retrieved passages (Part C1)."""

from __future__ import annotations

import math
import re
import time
from typing import Any

from ..schemas import Passage

_STOPWORDS = frozenset({
    "a", "an", "and", "are", "as", "at", "be", "by", "can", "do", "does", "for", "from",
    "has", "have", "how", "if", "in", "is", "it", "its", "may", "must", "of", "on", "or",
    "per", "shall", "should", "that", "the", "this", "to", "under", "was", "were", "what",
    "when", "where", "which", "who", "why", "will", "with", "would",
})


def _terms(text: str) -> list[str]:
    return [w for w in re.findall(r"[a-z0-9]+", text.lower()) if w not in _STOPWORDS]


def _bm25_scores(query: str, passages: list[Passage], k1: float = 1.5, b: float = 0.75) -> list[float]:
    q_terms = _terms(query)
    if not passages or not q_terms:
        return [0.0] * len(passages)
    doc_tokens = [_terms(f"{p.source} {p.section} {p.text}") for p in passages]
    n_docs = len(passages)
    avgdl = sum(len(dt) for dt in doc_tokens) / max(n_docs, 1) or 1.0
    raw_nums = re.findall(r"\b\d[\d.,]*%?", query.lower())

    raw_scores: list[float] = []
    for idx, dt in enumerate(doc_tokens):
        dl = len(dt)
        freq: dict[str, int] = {}
        for tok in dt:
            freq[tok] = freq.get(tok, 0) + 1
        score = 0.0
        for term in set(q_terms):
            tf = freq.get(term, 0)
            if tf == 0:
                continue
            df = sum(1 for row in doc_tokens if term in row)
            idf = math.log(1.0 + (n_docs - df + 0.5) / (df + 0.5))
            denom = tf + k1 * (1.0 - b + b * dl / avgdl)
            score += idf * (tf * (k1 + 1.0)) / denom
        low_text = f"{passages[idx].section} {passages[idx].text}".lower()
        for num in raw_nums:
            if num in low_text:
                score += 1.5
        raw_scores.append(score)

    peak = max(raw_scores) if raw_scores else 0.0
    return [s / peak if peak > 0.0 else 0.0 for s in raw_scores]


def rerank_passages(
    question: str,
    passages: list[Passage],
    *,
    method: str = "none",
    dense_weight: float = 0.70,
) -> tuple[list[Passage], dict[str, Any]]:
    """Reorder candidate passages using `none` or `bm25_hybrid`, returning (passages, telemetry)."""
    started = time.perf_counter()
    if method == "none" or len(passages) <= 1:
        elapsed = (time.perf_counter() - started) * 1000.0
        return passages, {
            "reranker": method,
            "reranked_order": [p.chunk_id for p in passages],
            "rerank_ms": round(elapsed, 3),
        }

    bm25_norm = _bm25_scores(question, passages)
    lexical_weight = 1.0 - dense_weight
    scored: list[tuple[float, Passage]] = []
    for passage, b_score in zip(passages, bm25_norm, strict=True):
        # Preserve negative or near-zero scores for completely unmatched pools so
        # relevance-floor abstentions are never broken by minor term overlap.
        blended = dense_weight * passage.score + lexical_weight * b_score
        clamped = max(-1.0, min(1.0, round(blended, 6)))
        scored.append((clamped, passage))

    scored.sort(key=lambda item: item[0], reverse=True)
    reordered = [p.model_copy(update={"score": score}) for score, p in scored]
    elapsed = (time.perf_counter() - started) * 1000.0
    return reordered, {
        "reranker": method,
        "reranked_order": [p.chunk_id for p in reordered],
        "rerank_ms": round(elapsed, 3),
    }
