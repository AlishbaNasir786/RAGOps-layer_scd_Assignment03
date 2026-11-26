# Part D5 — Root Cause From Trace Only (`trace-d-005`)

1. **Trace ID:** `trace-d-005` — Query: `"What is the mandatory curfew hour and guest visitor fee at student hostels?"`.
2. **Filters & Collection:** Collection `rahbar__g_partd_demo` (`g_partd_demo`) with filter `{"superseded": false}`.
3. **Retrieved Chunks:** Candidate list was ['b03_internship_policy.md:Mandatory Industrial Internship and Field Experience Policy(0.858782)', 'b02_exam_recheck_policy.md:2. Prescribed Fee and Scope(0.397406)']; top-1 similarity scored `0.858782`.
4. **Guardrail Trigger:** `relevance_floor` guardrail required `>= 0.62`, observed `top1_score=0.858782 < 0.62`, and set `action="abstained"` (`full_prompt=null`).
5. **Root Cause:** No non-quarantined campus hostel curfew/visitor policy exists in the active index (`b11_garbled_ocr_hostel_stub.md` was rejected during Part A quality verification), so RAHBAR safely abstained.
