"""One validation retry; transport failures immediately return a safe fallback."""
import logging
import time

from ..providers.llm.base import MAX_GENERATION_ATTEMPTS, LLMProvider, ProviderError, ProviderFailureKind
from ..routes import metrics
from ..schemas import Answer, Passage
from .grounding import validate_grounding
from .relevance import abstention
from .safety import quarantine_detailed

log = logging.getLogger("rahbar.generation")


def generate_verified(question: str, passages: list[Passage], provider: LLMProvider) -> Answer:
    g_started = time.perf_counter()
    safe_question, safe_passages, details = quarantine_detailed(question, passages)
    removed = int(details["removed_blocks"])
    guardrail_elapsed = time.perf_counter() - g_started
    if removed:
        log.warning("instruction blocks quarantined", extra={"removed_blocks": removed})
        metrics.field("instruction_blocks_removed", removed)
        metrics.INJECTION_FLAGGED.inc(removed)
        metrics.append_guardrail({"guardrail": "quarantine", "action": "strip_instruction_blocks", **details})
    if not safe_question or not safe_passages:
        metrics.field("guardrail_ms", round(guardrail_elapsed * 1000.0, 3))
        metrics.append_guardrail({"guardrail": "quarantine", "action": "empty_after_strip_abstain"})
        return abstention()
    feedback: str | None = None
    for attempt in range(MAX_GENERATION_ATTEMPTS):
        try:
            if attempt:
                log.info("retry generation after validation failure", extra={"attempt": attempt + 1, "provider": provider.name})
            output = (
                provider.generate(safe_question, safe_passages)
                if attempt == 0
                else provider.generate(safe_question, safe_passages, feedback=feedback)
            )
            if provider.name != "ollama":
                metrics.tokens(
                    (len(question) + sum(len(p.text) for p in passages) + 3) // 4,
                    (len(str(output)) + 3) // 4,
                    "estimated",
                )
            v_started = time.perf_counter()
            verified = validate_grounding(output, passages, question=safe_question)
            guardrail_elapsed += time.perf_counter() - v_started
            metrics.field("guardrail_ms", round(guardrail_elapsed * 1000.0, 3))
            metrics.append_guardrail({
                "guardrail": "grounding",
                "action": "validated",
                "attempt": attempt + 1,
                "citations_count": len(verified.citations),
                "answered_from_context": verified.answered_from_context,
            })
            return verified
        except ProviderError as exc:
            metrics.field("generation_failure", exc.kind.value)
            metrics.append_guardrail({
                "guardrail": "grounding",
                "action": "rejected_attempt",
                "attempt": attempt + 1,
                "reason": exc.kind.value,
            })
            log.warning(
                "generation validation/failure",
                extra={"failure_kind": exc.kind.value, "attempt": attempt + 1, "provider": provider.name},
            )
            if exc.kind in {ProviderFailureKind.TIMEOUT, ProviderFailureKind.TRANSPORT}:
                break
            if exc.kind == ProviderFailureKind.INCONSISTENT_ANSWER:
                feedback = (
                    "inconsistent_answer: Apply the documented rule to the user's facts. "
                    "Supported conditional: answered_from_context=true + exact citations. "
                    "Missing rule: false + confidence=low + citations=[]."
                )
                continue
            label = f"[{passages[0].source} / {passages[0].section}]" if passages else "[source / section]"
            feedback = (
                f"{exc.kind.value}: Every factual sentence needs an exact filename citation, "
                f"e.g. {label}. Never use evidence numbers. Match citation object pages."
            )
    metrics.field("guardrail_ms", round(guardrail_elapsed * 1000.0, 3))
    metrics.append_guardrail({"guardrail": "grounding", "action": "fallback"})
    log.warning("generation fallback", extra={"fallback": True, "provider": provider.name})
    metrics.FALLBACKS.inc()
    metrics.field("fallback", True)
    return Answer(
        reasoning="Generation could not be verified within the attempt limit.",
        answer="I could not produce a verified answer from the supplied documents. "
               "Please check the original policy documents.",
        citations=[],
        answered_from_context=False,
        confidence="low",
    )
