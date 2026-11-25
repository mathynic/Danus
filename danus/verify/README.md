# danus.verify — the verify service (sole write-gate)

An **informal-LLM proof verifier** behind a tiny HTTP gateway. It is the sole
authority on mathematical correctness: a worker's `fact_submit` (in `danus.gateway`)
calls it, and the candidate fact is written to the fact graph **iff** this service
returns `verdict: "correct"`.

It is **not** a formal / Lean checker — a cold Pi agent reads the
natural-language markdown proof (logic, theorem application, external-citation
checking) and returns a verdict. There is **no human in the loop by default** —
research-level target theorems still need expert review before being trusted.

## Black-box contract

```
POST /verify
  request : {"statement": <str, >=1 char>, "proof": <str, >=1 char>,
             "external_refs": [<dict>, ...], "project": <str>}       # optional fields
  200     : {"verification_report": {"summary": str,
                                      "critical_errors": [{"location": str, "issue": str}, ...],
                                      "gaps":            [{"location": str, "issue": str}, ...]},
             "verdict": "correct" | "wrong",
             "repair_hints": str}                # "" iff verdict == "correct"
  400     : vacuous input, or a P1/P3/P5/P6 pre-check match (see prechecks.py)
  422     : request-model validation (empty statement/proof)
  500     : verifier setup/process failure, unrecoverable/inconsistent final JSON, or
            audit-log persistence failure; details identify the cause and include
            the run id plus the log path when available
  502     : Pi stopped with an error/abort before completing a final response
  504     : Pi timed out (only if DANUS_VERIFY_TIMEOUT_SECONDS is set)

GET /health -> {"status": "ok", "pid": <int>}    # async; never queues behind /verify
                                                 # pid self-identifies the instance so
                                                 # doctor/services can tell OUR verify
                                                 # from a foreign one on a shared port
```

**Invariant (enforced in code as well as in the prompt):**
`verdict == "correct"` iff both finding lists are empty and `repair_hints == ""`.
A `wrong` verdict requires at least one finding and non-empty repair hints. The
launcher recovers a contract-valid verdict object from surrounding prose, code
fences, split text blocks, and harmless key-formatting differences. It fails
closed with HTTP 500 when it cannot reconstruct a complete report with a
consistent verdict and findings. Provider
`stopReason: error` / `aborted` is surfaced as a run failure (HTTP 502), not mislabeled
as malformed JSON. If Pi returns a valid verdict but its required audit log cannot
be saved, the service withholds the verdict from the fact-submission gate and says so.

## Modules
- `prechecks.py` — pure, offline-testable: vacuousness + P1/P3/P5 hard prohibitions
  (all env-toggleable, all purely additive — they can only *reject* more).
- `launcher.py` — cold-start Pi launcher (via `danus.harness`) using JSONL mode,
  `--no-session`, the explicit Danus extension, and only the `read`,
  `search_arxiv_theorems`, `read_paper_source`, and `web_search` tools. It joins
  final assistant text blocks, recovers
  the last schema-valid verdict object even when wrapped in prose or code fences,
  validates the verdict/findings invariants, and preserves the raw response in
  per-run `log.md` evidence.
- `service.py` — FastAPI app (`/verify`, `/health`).

## Run

```bash
python -m danus.verify   # 127.0.0.1:8091; default DANUS_VERIFY_TIMEOUT_SECONDS=900
```

Binds **loopback by default** (set `VERIFY_HOST=0.0.0.0` if the
gateway runs on another host). It needs Pi (`DANUS_PI_BIN`, normally the repo's
`bin/pi` wrapper), plus an explicitly configured verifier model and thinking level.
The verifier model and thinking level are explicitly configured. There is no
automatic fallback.

## Configuration (env vars)

| var | default | meaning |
| --- | --- | --- |
| `VERIFY_HOST` / `VERIFY_PORT` (or `PORT`) | `127.0.0.1` / `8091` | bind addr (`python -m danus.verify`) |
| `VERIFY_AGENT_HOME` | `<this dir>/agent` | provisioned verifier home (`AGENTS.md` + verify skills) |
| `VERIFIER_RESULTS_DIR` | `<this dir>/runs` | per-verification run dirs (`log.md`) |
| `DANUS_PI_BIN` | `<repo>/bin/pi` → `which pi` → bare `"pi"` | Pi binary |
| `DANUS_PI_VERIFY_MODEL` / `DANUS_PI_VERIFY_THINKING` | **required** | explicit verifier assignment; never inherited from a worker assignment |
| `DANUS_PI_VERIFY_FALLBACK` | empty | reserved; no automatic fallback |
| `DANUS_VERIFY_TIMEOUT_SECONDS` | `0` library / **`900`** via `python -m danus.verify` | per-verification Pi timeout |
| `DANUS_VERIFY_RETRIES` | `0` library / **`1`** via `python -m danus.verify` | bounded retries on malformed-JSON output or transient provider aborts (never retries completed mathematical verdicts) |
| `VERIFY_MIN_STATEMENT_CHARS` / `VERIFY_MIN_PROOF_CHARS` / `VERIFY_MIN_PROOF_WORDS` | 10 / 30 / 5 | vacuousness thresholds |
| `VERIFY_REJECT_PROBLEM_MD_CITATIONS` / `VERIFY_REJECT_UNPROVEN_CONDITIONALS` / `VERIFY_REJECT_VAGUE_GESTURES` / `VERIFY_REJECT_NON_SELF_CONTAINED` | `1` | toggle P1 / P3 / P5 / P6 (`0` disables) |

## How `fact_submit` reaches it
`danus.gateway`'s `fact_submit` POSTs `{statement, proof}` to `DANUS_VERIFY_URL`
(e.g. `http://127.0.0.1:8091/verify`), writes the fact **iff** `verdict ==
"correct"`, and always records the outcome to global memory (kind `verification`).
Until this service is up and `DANUS_VERIFY_URL` is set, `fact_submit` returns a
clear "verify service not wired" error.

## Trust assumptions (security)

- The verifier runs a fresh, non-session Pi invocation with the explicit Danus
  extension and a strict tool allow-list: `read,search_arxiv_theorems,read_paper_source,web_search`. The agent
  home contract and skills are trusted input; do not replace them with untrusted
  content.
- It is an **LLM judge, not a formal (Lean) checker**, with **no human in the loop
  by default**; a `correct` verdict writes a permanent fact. Research-level target
  theorems need expert human review before being trusted.
- Binds **loopback** by default; `DANUS_VERIFY_TIMEOUT_SECONDS` (900 via
  `python -m danus.verify`) bounds each Pi call.
