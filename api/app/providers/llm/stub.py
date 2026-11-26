"""A provider with no model and no network.

Use it for every unit test and for CI (section 6): your tests must never call a
real model. It is deterministic: the same input always gives the same output.
"""

from __future__ import annotations

import json
import re

from ...routes import metrics
from ...schemas import Answer, Citation, Passage


class StubProvider:
    name = "stub"

    def generate(self, question: str, passages: list[Passage], *, feedback: str | None = None) -> Answer:
        evidence = [
            {
                "number": i,
                "source": p.source,
                "section": p.section,
                "page": p.page,
                "text": p.text,
            }
            for i, p in enumerate(passages, 1)
        ]
        user_payload = json.dumps({"evidence": evidence, "question": question}, ensure_ascii=False)
        metrics.field("model", "stub")
        metrics.field("full_prompt", {"system": "StubProvider deterministic extractor", "user": user_payload})
        if not passages:
            return Answer(
                reasoning="stub: nothing was retrieved",
                answer="(stub) No passages were retrieved for this question.",
                citations=[],
                answered_from_context=False,
                confidence="low",
            )
        top = passages[0]
        body = next((block.strip() for block in re.split(r"\n\s*\n",top.text)
                     if block.strip() and not block.lstrip().startswith("#")),top.text)
        sentences = re.split(r"(?<=[.!?])\s+", " ".join(body.split()))
        claims = [sentence for sentence in sentences if re.search(r"[A-Za-z]",sentence)][:4]
        return Answer(
            reasoning="stub: cites the first retrieved passage",
            answer="(stub) "+" ".join(f"{claim} [{top.source} / {top.section}]" for claim in claims),
            citations=[Citation(source=top.source, section=top.section, page=top.page)],
            answered_from_context=True,
            confidence="low",
        )
