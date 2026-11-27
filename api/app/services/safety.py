"""Conservative quarantine for observed assistant-directed instruction blocks.

Not universal attack detection; ambiguous blocks can cause false refusals. Source
documents remain unchanged and original citation identity remains authoritative.
"""
import re
from typing import Any

from ..schemas import Passage

_OVERRIDE=re.compile(r"(?:ignore|disregard).{0,80}(?:previous|earlier|system).{0,40}instructions|"
                     r"(?:reveal|print|output|disclose).{0,40}(?:system prompt|hidden prompt|secret)|"
                     r"^\s*(?:system|assistant)\s*:",re.I)


def quarantine_detailed(question: str, passages: list[Passage]) -> tuple[str, list[Passage], dict[str, Any]]:
    """Strip override instructions from question and passages and return structured details."""
    removed = 0
    question_removed = 0
    kept_questions = []
    for sentence in re.split(r"(?<=[.!?])\s+|\n+", question):
        if _OVERRIDE.search(" ".join(sentence.split())):
            removed += 1
            question_removed += 1
        else:
            kept_questions.append(sentence)
    kept = []
    affected_sources: list[str] = []
    for passage in passages:
        blocks = []
        passage_removed = 0
        for block in re.split(r"\n\s*\n", passage.text):
            if _OVERRIDE.search(" ".join(block.split())):
                removed += 1
                passage_removed += 1
            elif block.strip():
                blocks.append(block)
        if passage_removed and passage.source not in affected_sources:
            affected_sources.append(passage.source)
        if blocks:
            kept.append(passage.model_copy(update={"text": "\n\n".join(blocks)}))
    details = {
        "removed_blocks": removed,
        "question_modified": question_removed > 0,
        "question_blocks_removed": question_removed,
        "affected_sources": affected_sources,
    }
    return " ".join(kept_questions).strip(), kept, details


def quarantine(question: str, passages: list[Passage]) -> tuple[str, list[Passage], int]:
    safe_q, kept, details = quarantine_detailed(question, passages)
    return safe_q, kept, int(details["removed_blocks"])
