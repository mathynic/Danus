---
name: verify-proof
description: Verify a result and, on acceptance, write it as a fact — via the fact_submit tool. Use for the full target theorem AND for every sharply-delimited intermediate result, lemma, construction, or formula you intend to build on. The verifier is the sole authority on mathematical correctness.
---

# Verify Proof

The verifier is the **canonical and sole authority on mathematical correctness**.
Mathematics requires 100% accuracy; even though this verifier is not a formal
proof assistant, it is the strongest correctness check in the system. No LLM
consultation, panel, or self-critique substitutes for it.

**You verify and write a fact through one tool: `fact_submit`.** It runs the
glossary-coverage check, calls the verifier, and writes the fact to the fact graph
**iff the verifier accepts** — there is no other way a fact enters the graph.

## When to submit

- **The full target theorem** — when you have assembled a complete proof of the
  whole problem (as a self-contained statement + proof, citing its predecessors by
  `fact_id`).
- **Every intermediate result you intend to USE downstream** — a lemma, a
  candidate construction, an arithmetic/closed-form claim, a saturation or
  local-to-global claim, any sharply-delimited step. **Adopting an unverified
  partial result as a building block is the single biggest correctness risk.** When
  in doubt, submit.

Do **not** build on an unverified finding from global memory. A `conclusion` /
`example` / `counterexample` there is awareness, not a brick — re-derive it as a
self-contained statement+proof and submit it before relying on it.

## Short computational sanity checks

When a small claim (such as an algebraic identity or a small concrete base case /
counterexample) is checkable quickly, you may run a brief exact local check
(e.g., a short Python script finishing in a few seconds, kept inside
`local_memory/scratch/`). Record the exact command or source, inputs and bound,
exit status, and relevant output in the proof or evidence. A bounded check
proves only the stated bounded case — never an unrestricted theorem — and
CPU-intensive brute-force sweeps or multi-file search campaigns are forbidden by
the worker contract. Do not rely on hand arithmetic for small concrete examples
when a brief exact check is available.

## Before you submit — write an "ugly-proof" fact

A fact in the fact graph is written in **"ugly-but-rigorous"** form (the operator
may call it an **"ugly-proof"**). The one goal of
this form is that the fact is **mechanically checkable for correctness** by a
reader with no memory and no math intuition (an agent with no recall, a human, the
verifier). It is allowed — encouraged — to be **ugly**: redundant, machine-flavored,
verbose. It is **not allowed** to be ambiguous, vague, or context-dependent.
"Ugly" is the deliberate contrast with the polished arXiv paper (a separate
pipeline); here, only mechanical correctness matters.

Concretely, before you submit:

- **Self-contained.** A reader using only this fact + its declared predecessors +
  the project glossary can decide whether the math is correct. No appeal to chart
  positions, parse status, project history, or "as we know".
- **Define every symbol.** Each symbol used in the statement/proof is defined: in
  this fact's `glossary_introduces`, in a cited predecessor's glossary, in the
  project glossary, or in the **global glossary** of universal notation (Z, Q, R,
  C, floor/ceil, gcd/lcm, intervals, Greek parameter names). Don't redefine
  universal notation — `glossary_introduces` is for project-specific symbols only.
  Reuse the project's existing symbol for the same object. `fact_submit` returns
  `undefined_symbols` if you missed one.
- **Cite every dependency by `fact_id`** — never "by the result above", never the
  problem statement as a math source.
- **Every quantifier explicit; every introduced parameter (epsilon, k, …) carries
  an explicit range.**
- **No handwave** ("obviously", "easy to see", "routine", "analogously",
  "by some classical argument") and **no chart-position references** ("as above").
- **Avoid duplicates.** Call `fact_search` (and `fact_open` on hits) — plus
  `gm_search` — to check for an existing verified fact with the same statement;
  if one exists, cite its `fact_id` instead of re-proving it.

## Submit and repair

Call `fact_submit(statement, proof, predecessors=[...], glossary_introduces={...}, external_refs=[...])`
(pass `external_refs` whenever the proof cites an external published result,
grounded via `search_arxiv_theorems` or `read_paper_source`). Read the result:

- `verdict: "correct", accepted: true` — the proof passed. Check `fact_written`;
  when it is true, **cite `fact_id`** downstream.
- `verdict: "wrong", accepted: false, proof_rejected: true` — and only this case
  is a mathematical rejection. Revise from `repair_hints` (+
  `undefined_symbols`): resolve critical errors first, then all remaining gaps;
  do not assume the fix is local—change strategy or backtrack if needed—then
  resubmit.
- `verdict: "error", accepted: null, mathematical_verdict: null,
  submission_status: "not_evaluated"` — no mathematical decision was made. Do
  not treat the statement or proof as wrong, do not revise it from this response,
  and do not report it as a rejected proof. Follow `next_action`, report the
  operational/configuration/output error, and retry the unchanged submission only
  after the issue is resolved.
- `verdict: "correct", accepted: true, write_error` — the proof passed but
  persistence had a problem. Do not re-prove because of that non-mathematical
  failure; inspect `fact_written`, `fact_id`, and `fact_write_status`, then report
  the write error.

Every completed mathematical verdict is auto-logged to global memory (kind
`verification`), so the feedback is shared—`gm_search` it to learn from genuine
rejections. A `verdict: "error"` is not logged as a rejection because no verdict
exists.

## The verifier is the only correctness authority

If your own reasoning, the main agent's `master_guidance`, or any other LLM calls
a result correct but `fact_submit` returns `verdict: "wrong"`, the verifier wins.
Always. Note the disagreement (a `dead_end` finding) and treat the "looks correct"
opinion as the unreliable signal it was. A `verdict: "error"` is not a rejection
and carries no such mathematical information. A non-verifier opinion (including
`master_guidance`) is for ideas and directions, never for correctness.

## Tools

- `fact_submit` (the only path to verify a result and write a fact; pass `external_refs` for cited external literature)
- `fact_search` and `fact_open` (check for existing verified facts before submitting; inspect predecessors verbatim)
- `gm_search` (read siblings' `verification` outcomes and shared findings)
- `read_paper_source` (verify exact external theorem statements/hypotheses before submitting `external_refs`)
