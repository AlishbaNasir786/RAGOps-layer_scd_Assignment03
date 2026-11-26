# Part D5 — Root Cause From Trace Only (`trace-d-005`)

1. **Trace ID:** `trace-d-005` — Query: `"What is the mandatory curfew hour and guest visitor fee at student hostels?"` (`abstained=True`, `cache_status=MISS`).
2. **Filters & Collection:** Collection `rahbar__g_partd_demo` (`g_partd_demo`) with filter `{"superseded": false}`.
3. **Retrieved Chunks:** Zero hostel documents appeared; top candidates were ['b03_internship_policy.md:Mandatory Industrial Internship and Field Experience Policy(0.858782)', 'b02_exam_recheck_policy.md:2. Prescribed Fee and Scope(0.397406)'] with `top1_similarity=0.858782`.
4. **Guardrail Cascade:** `relevance_floor` (0.62) recorded `action="passed"` on off-topic candidate (`0.858782` >= `0.62`), passing to `stub`; `grounding` rejected attempts (inconsistent_answer) because no cited passage mentions hostels, and fired `action="fallback"` (`cache_reason="generation_failure"`).
5. **Root Cause:** `b11_garbled_ocr_hostel_stub.md` (the only hostel stub) was quarantined in Part A (`alpha_ratio < 0.30`); BM25+dense blending scored an unrelated internship heading above the 0.62 floor, and grounding fallback enforced safe abstention.
