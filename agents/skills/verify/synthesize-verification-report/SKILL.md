---
name: synthesize-verification-report
description: Aggregate all detected errors and gaps into the final verification report, apply strict accept/reject logic, and produce repair hints when rejected.
---

# Synthesize Verification Report

Produce the final verification output JSON and verdict.

## Input Contract

Aggregate all findings you produced earlier in this verification session — the
per-item records from the sequential check and the reference check, held in
context. Each issue must include `location` and `issue`.

## Procedure

1. Collect all critical errors and all gaps from previous checks.
2. Build a complete `verification_report` object with:
   - `summary`
   - `critical_errors`
   - `gaps`
3. If an operational or transcription failure (tool, search service, network,
   `unreadable_pdf`, provider, credentials, file access, or runtime) prevented
   completing verification, emit the operational no-verdict object described
   below. Do not classify that failure as a proof gap or error.
4. Otherwise apply the strict mathematical verdict rule:
   - `correct` iff `critical_errors=[]` and `gaps=[]`.
   - otherwise `wrong`.
5. If verdict is `wrong`, produce concrete non-empty `repair_hints`.
6. Self-check the JSON against its schema before emitting — do this by reasoning, not by calling a tool:
   - `verdict` is exactly `"correct"` or `"wrong"` after a completed mathematical
     review, or exactly `"error"` for an operational no-verdict,
   - `repair_hints` is non-empty **iff** `verdict == "wrong"` (empty when
     `"correct"` or operational `"error"`),
   - every entry of `critical_errors` and `gaps` has both `location` and `issue`,
   - the verdict is consistent with the rule in step 4 (any mathematical critical
     error or gap forces `"wrong"`).
   If the self-check fails, correct the object before continuing.
7. Emit the final payload as exactly one JSON object in the final response, with
   no prose or second object. Prefer raw JSON without a Markdown fence. Do not
   write an output file; the verify service extracts and validates Pi's final
   assistant response.

## Output Contract

Final output JSON:

```json
{
  "verification_report": {
    "summary": "string",
    "critical_errors": [],
    "gaps": []
  },
  "verdict": "correct",
  "repair_hints": ""
}
```

If there is any error or gap, verdict must be `"wrong"` and `repair_hints` must be non-empty.
Here “error” means a mathematical critical error in the proof. An operational
failure instead uses empty finding lists, `"verdict":"error"`, empty
`repair_hints`, and a summary naming the operational failure. The service turns
that response into a no-verdict and never returns it as a mathematical rejection.

## Tools

- None — build and self-check the report by reasoning, then return it in the final
  response. The verify service performs the persistence needed for its own log.

(The verdict is the verifier's only output — no memory is written; the worker does
all writing to global memory and the fact graph.)
