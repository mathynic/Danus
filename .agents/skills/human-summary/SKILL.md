---
name: human-summary
description: Write a human-readable mathematical progress report (compiled PDF) on a project for the operator / the mathematician who posed the problem. This is NOT `elaboration` (dense input for the strategy consult) and NOT the dashboard. Render from the fact graph's verified statements/proofs into a clean, self-contained report — precise problem statement, essential partial results with REAL proof sketches, the one major obstacle, a neutral approach timeline, and the single remaining lemma written out in full — then output a compiled PDF.
---

# Human-readable progress report

You are the main agent. This skill produces a **human-facing** math report — for
the operator, or the mathematician who posed the problem. The audience is a
mathematician fluent in standard English math terminology who knows **nothing**
about how the work was produced.

You do **not** author the prose yourself and you do **not** read the fact files.
The report is written by an **isolated report-writer Pi** behind the
`human-summary` MCP tool, which is fed ONLY the verbatim problem statement and a
**scrubbed, id-free bundle** of the project's verified results. That isolation is
the structural guarantee that no internal identifier (`fact_id`, `author`,
`predecessors`, …) or system/orchestration vocabulary can reach the report — the
author's window never contains any of it. Your job is to **call the tool, then
render and deliver the PDF.**

## Step 1 — generate the clean report.md (the tool does the writing)

Call the MCP tool (server `human-summary`):

```
summary_write(project="<project>")
# Optional args:
#   language="Chinese"        # overrides OPERATOR.md **Language:** (math terms stay English)
#   fact_ids=["<id1>", ...]   # curate specific load-bearing facts (full proofs + direct-predecessor statements)
#   focus="emphasis note"     # optional editorial focus
```

It assembles the writer prompt + `PROBLEM.md` + a scrubbed project glossary + a
scrubbed, id-free fact bundle (stripping frontmatter AND rewriting inline
`fact_id`s to neutral `Result N` labels), drives an isolated Pi in JSONL mode
(checking `stopReason == "stop"`), writes the result to
`<project>/report/report.md`, saves a diagnostic log under
`<project>/report/.runs/<utc>-summary_write/log.md`, and runs a **leak check**
on the output. On large fact graphs exceeding `DANUS_HUMAN_SUMMARY_CHAR_BUDGET`
(default `400000` chars), it automatically runs a bounded two-phase pipeline
(Phase 1 statements-only selector → Phase 2 writer) so mature projects do not
overflow the model context window. It returns a small dict:

```
{report_md_path, language, mode, status, returncode, leak_findings, stderr_tail,
 total_facts, full_proof_facts, statement_only_facts, prompt_chars, budget_chars, log_path}
```

**Honesty gate — do not proceed unless `status == "ok"`:**

- `status == "ok"` means: Pi exited 0 with `stopReason == "stop"`, produced a
  non-empty report, AND the leak check found **zero** hits
  (`leak_findings == []`). Only then does `report.md` exist as a clean artifact.
- `status != "ok"` (`error` / `timeout` / `leak` / `bad_fact_ids`): **no clean
  `report.md` is written.** On a leak, the offending output is quarantined at
  `report.leaky.md` and `leak_findings` names what leaked — report this to the
  operator, do NOT render or deliver it, and do NOT hand-fix and pass it off as
  clean. If Pi failed, inspect `log_path` / surface `stderr_tail`.

You never read the fact graph and never write the report prose; the tool owns
both. Pass `language="<lang>"` to override the narrative language per call
(otherwise `OPERATOR.md`'s `**Language:**` is used, defaulting to English); the
register rule (narrative in the operator's language, **all standard math
terminology in English**) and the five-section structure live in
`agents/skills/human-summary/REPORT_WRITER_PROMPT.md` (operator-editable).

## Step 2 — render the PDF and deliver

Once you have a clean `report.md`, render it to a self-contained PDF:

```bash
bash .agents/skills/human-summary/render_pdf.sh <report.md> <out.pdf> "Title"
```

This server-renders markdown + KaTeX into self-contained HTML and prints it to
PDF via **headless Chrome** — so the math + fonts are handled without any LaTeX
engine. `render_pdf.sh` verifies that the output is a non-empty `%PDF-` file
and exits nonzero on Chrome failure. **Deliver the PDF path** to the operator —
never paste raw `$...$`/`\boxed{}` into chat; it shows as tex garbage and is
unreadable.

## Step 3 — backstop self-check (documented, kept as defence-in-depth)

The tool's leak check is the primary guard, and the scrub makes a leak
structurally impossible. As a belt-and-braces backstop before you deliver, you
may still run the same scanner over the rendered source:

```bash
bash -c '. scripts/env.sh && "$DANUS_PY" -c "from pathlib import Path; from danus.human_summary.server import leak_findings; import sys; hits = leak_findings(Path(sys.argv[1]).read_text()); print(hits); sys.exit(bool(hits))" "$1"' _ <report.md>
```

This uses the same scanner as the tool: bare decimal mathematical values are
not identifier leaks merely because they contain 16 digits. If it reports any
findings (or the tool's `leak_findings` does), treat the report as compromised:
do not deliver it, and report the finding.

## What the report is (locked spec, enforced in the writer prompt)

For reference — you do not enforce these, the isolated writer does:

1. **Register / language.** Narrative in the operator's language; **ALL standard
   math terminology stays in English** (`reduction`, `coboundary`, `full-rank`,
   `saturation`, `negative twist`, `Green–Griffiths`, …). Math is identical across
   language versions; only the prose language changes.
2. **No identifiers / hashes** anywhere — results are rendered as statements, not
   pointed at by id.
3. **Content focus:** the essential partial results (each with a REAL, detailed
   proof sketch) + the one major obstacle; omit resolved-worry episodes.
4. **Fully self-contained statements** — every object introduced, every hypothesis
   quantified, every symbol defined.
5. **Five sections:** precise problem statement · main mathematical progress
   (proven / conditional) · main obstacle · neutral approach timeline · current
   status & the single remaining lemma written out in full (boxed).
6. **No numerical examples**; honest proven / conditional / conjecture marking.
7. **No system / operational info** — reads as a clean standalone research report;
   no fact counts, no consult/`master_guidance`, no swarm/worker/verifier
   vocabulary, blank author, no run timestamps.

## How this differs from `elaboration`

| | `elaboration` | `human-summary` |
|---|---|---|
| audience | the strategy consult (a machine) | a human mathematician |
| density | maximal, terse, status tables | readable prose + detailed proof sketches |
| ids | cites `fact_id`s | **none** |
| length | tight | as long as the math needs (multi-page is normal) |
| output | a global-memory entry (kind `elaboration`) | a compiled **PDF** |

Run `human-summary` **on demand** (the operator asks for a report) or periodically
as an operator update — it is separate from the strategy-consult cadence, and it
never feeds the consult nor reads/writes global memory as truth. It is also **NOT
`write-paper`**: no bibliography, no `external_refs`, no house style — a private
progress report, not a publication artifact.

## Prerequisites for the render (declare them; the ops layer provisions them)

- A **headless Chrome / Chromium** binary — resolved via `DANUS_CHROME_BIN` (from
  `scripts/env.sh`), Chrome/Chromium on PATH, or `runtime/bin/chrome-report-wsl`.
  This is a local PDF-render binary only; it is unrelated to any browser
  transport. Confirm with `bash .agents/skills/human-summary/doctor.sh`.
- **node** (provisioned by `scripts/bootstrap.sh`) + the pinned node deps
  (`markdown-it`, `katex`) in `package.json`. `render_pdf.sh` installs them once if
  absent; the KaTeX CSS is then vendored from the local install, so subsequent
  renders need **no network**.

A tiny 3-fact example under `examples/` exercises the render pipeline end to end.
