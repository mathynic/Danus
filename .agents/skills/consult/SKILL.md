---
name: consult
description: Consult a strong reasoning model for strategy — feed it the current elaboration, take its reply as the next master_guidance, and dispatch workers from it. This is the main agent's high-intelligence step (workers prove; the consult decomposes and steers). Runs over the pi transport (your Pi login, web search only), the gpt_pro transport (a paid API, default), the claude_api transport (the Anthropic API, per-token BYO key), or the claude_code transport (your Claude subscription); if no key/login is configured it degrades to off, where the main agent reasons on its own. Use it each strategic cycle, on events (a worker finished a round / real new progress), not a blind timer.
---

# Consult for strategy

You are the **main agent**. Workers do the proving; **you do the high-level
thinking by consulting a strong reasoning model and turning its reply into
dispatch.** This is the strategic core of the loop: distil state (the
`elaboration` skill) → consult → record the reply as `master_guidance` → assign
workers from it.

The consult is the **core direction-guidance mechanism** — it is how the swarm
gets steered — and its consult spend is metered separately. Worker and verifier costs depend
on their configured Pi providers. Treat it as central, not optional.

## When to consult (events, not a timer)

The gate is **judgment about new state**, not the clock. Consult only when there
is genuinely new state to reason over:

- a worker **finished a round** and produced real new state;
- a **substantive new finding / dead end / verified fact** changed the picture;
- the swarm is **stuck** and needs a new direction.

Do **not** re-consult when nothing material has changed since the last
`master_guidance`. A sensible cadence is **at most once every ~2 hours** — a
consult itself takes minutes, and you want real state to reason over, not churn.
Drive cadence off main-agent events (a worker finished a round, real new state), never a blind timer.

**Spend discipline.** Each API consult costs money and accrues to the project's
running total. Prefer `--effort high` (the workhorse); reserve `xhigh` for genuine
forks. As project spend approaches the operator's ceiling, **surface it — that is a
load-bearing fork** (see the main-agent contract).

**Project start (no record, no direction yet):** do not launch blind. First
**discuss the problem with both the model AND the human**, get direction from both
sides, then start the workers.

## How to consult

1. **Prepare the elaboration first** (the `elaboration` skill): read global memory
   + the fact graph (never worker local memory), produce the five-section
   synthesis, and publish it with `gm_add` (kind `elaboration`). That published
   document is the consult prompt — never consult on an empty or stale prompt.

2. **Call the consult CLI** with the elaboration as input:

   ```bash
   consult --file <elaboration.md> --project <project_dir> --out <reply.md>
   ```

   - `consult` is the wrapper on PATH — it sources the deployment env and execs
     the strategy consult CLI (in `danus/strategy`) with the right Python.
   - **Transport** comes from config (`DANUS_CONSULT_TRANSPORT`, default `gpt_pro`); a
     per-call override is `--transport pi|gpt_pro|claude_api|claude_code|off`. `pi`
     runs one stateless Pi call through the Pi login (see "The `pi` transport" below);
     `gpt_pro` runs the paid OpenAI-compatible endpoint; `claude_api` runs the native Anthropic
     API (per-token, BYO key); `claude_code` runs the consult through the Claude Code
     CLI (`claude -p`); `off` short-circuits (see the `off` path below).
   - **Effort** (`--effort high|xhigh|max`, default `high`): `high` is the
     workhorse; reserve stronger levels for the hardest forks. All transports
     support through `max`; on `gpt_pro`, `max` fails rather than silently running
     without the requested reasoning effort when an endpoint rejects it.
   - `--project` records the spend: one line per call appended to
     `<project_dir>/spend/consult.jsonl`, and the CLI returns the running
     `project_total_usd`. **Always pass `--project`.**
   - It prints a one-line JSON envelope (`transport`, `reply`, `usage.input` /
     `usage.output` / `usage.reasoning`, `cost_usd`, `seconds`, `project_total_usd`)
     and, with `--out`, writes the full reply as markdown. Field shapes and pricing
     are owned by `danus/strategy` — read them there; do not re-derive them here.
   - It is a **stateless gateway**: prompt in, reply out. It does **not** write the
     stores — you do, in the next step.
   - **Allow it time.** A real consult takes from under a minute to several minutes
     (observed 20 s to over 6 min at `--effort high`). Give the shell call a timeout
     of **at least 900 s** (or run it in the background and poll the `--out` file),
     and do not set `DANUS_CONSULT_PI_TIMEOUT` below ~900. A shell or transport
     timeout produces an empty envelope and wastes the call; a retry with a shorter
     limit or with `--tools none` to "speed it up" is the wrong response.
   - **A failed `pi` consult may still carry a reply.** If `status="failed"` but the
     `--out` file has a **partial reply** section, that text is UNVERIFIED and may be
     truncated: never record it as `master_guidance` as-is. Read the `error`
     (it names the stop reason / provider error), the `diagnostics`, and the saved
     `raw_output` under `<project>/spend/consult-failed-*`. Retry once with the same
     settings; if you use any of the partial text, say so and record it only as your
     own judgment, not as the consult's guidance. Pi retries transient provider errors
     itself, so a failure here is a genuine one.
   - **If the consult could not run**, the envelope comes back `status="failed"`
     with an `error` and an empty `reply` (exit non-zero) — e.g. the endpoint
     rejected the requested effort. There is nothing to record: do **not** publish
     an empty `master_guidance` and do **not** invent direction. Report the `error`
     to the operator, then either retry at a level the endpoint accepts or reason
     on your own for this cycle — and say which you did. **If the `error` names a
     parameter the endpoint refuses, re-run the call with that parameter changed** —
     the error tells you which: `background` → add `--background off`; `store` →
     `--store on`; `max_output_tokens` → `--max-output-tokens 0` (omits it entirely,
     for an endpoint that rejects the parameter rather than the value); the
     reasoning effort → a level it accepts. Nothing to edit, just
     the next invocation. If the same override keeps being needed on this
     deployment, tell the operator to pin it in `config/danus.env`
     (`DANUS_CONSULT_BACKGROUND` / `DANUS_CONSULT_STORE`) so you stop passing it.

3. **Record the reply as `master_guidance`, VERBATIM.** Take the reply as the
   direction and publish it unedited:

   ```
   gm_add(kind="master_guidance", claim=<one-line gist of the direction>,
          evidence=<the full, unedited reply>,
          links={"elaboration_id": <the gm_add id from step 1>},
          input_tokens=<usage.input>, output_tokens=<usage.output>, cost_usd=<cost_usd>)
   ```

   The call's `input_tokens` / `output_tokens` / `cost_usd` from the envelope ride
   as extra fields, so each consult's cost sits next to what it bought. The
   `master_guidance` schema (field names, `verifiable=false`) is owned by
   `danus/core` (`DATA_MODEL.md`) — honor it, don't re-specify it.

   `master_guidance` is **strategy, not truth**: it is `verifiable=false`. Workers
   heed it each round for awareness, but it is **never a correctness source** — only
   the fact graph is. Do not edit the reply into your own opinion; **dispatch is
   where your judgment enters.** Wrong guidance is simply superseded by the next
   consult — **never `fact_revoke` it** (revoke cascades on *facts* only).

4. **Dispatch from it** (see the main-agent contract's command surface). If the
   reply names **distinct branches/directions**, put **different workers on
   different directions** by writing each a `TASK.md` with `danus assign`; if there
   are **fewer branches than workers**, multiple workers on one subgoal is fine.

5. **Keep the human informed** at the right severity (the elaboration + the
   consulted direction is what you summarize up, in the operator's language per
   `OPERATOR.md`). Surface the load-bearing forks (finalizing a result,
   cascade-revoke, posting outward, over-ceiling spend).

## The `off` path (no-key degrade — not the norm)

The strong-model consult is core. When `DANUS_CONSULT_TRANSPORT=off` (e.g. no key is
configured, or the operator disabled it), the consult short-circuits and this skill
degrades: **the main agent reasons on its own** from the elaboration, then records
that reasoning as `master_guidance` (step 3) with `cost_usd=0` and **explicitly
flagged as self-authored** — never fabricated from thin air. Everything else
(events-not-timer, verbatim recording of what you decided, dispatch, human
updates) is unchanged. This is a real fallback mode, not the default.

## The `pi` transport

`--transport pi` (or `DANUS_CONSULT_TRANSPORT=pi`) runs one stateless, isolated Pi
call: no session, skills, context files, project directory, or other extensions.

- **Model:** `DANUS_CONSULT_PI_MODEL`, defaulting to `DANUS_PI_VERIFY_MODEL`.
- **Web search:** the only tool is `web_search` (the bundled web-search extension,
  backend `DANUS_WEB_SEARCH_BACKEND`, default `codex_cli`). It is on by default and
  `--tools none` seals the call with no tools. There is **no code interpreter**, so
  `--tools auto` means web search only here. Search results are untrusted source
  data; the reply is still recorded verbatim, so treat cited claims as unverified.
  A misconfigured search backend makes the call fail (`status="failed"`) instead of
  silently running without search. Each search spends the search backend's quota.
- **Envelope:** `tool_calls` lists each `web_search` made; `cost_usd` is `null` and
  `billing` is `pi_account_quota` (account quota, not a dollar price).
- **Readiness check:** `bash scripts/check-consult.sh` (one live call; add
  `--sealed` to test the no-tools mode).

## Totaling spend

The consult meters its own spend; Pi workers and the verify service run
separately on the operator's own Pi backend. **Every** transport meters it:
`gpt_pro`, `claude_api`, and `claude_code` each compute `cost_usd = input/output
tokens × per-1M rate` (`gpt_pro`: `DANUS_CONSULT_PRICE_IN`/`_OUT`; `claude_api`:
`DANUS_CONSULT_CLAUDE_API_PRICE_IN`/`_OUT`, from the response's REAL usage; `claude_code`:
`DANUS_CONSULT_CLAUDE_CODE_PRICE_IN`/`_OUT`
— set these to your real model/plan rate; `off` is the only $0 transport). The `pi`
transport reports `cost_usd: null` (Pi account quota), so it adds nothing to the dollar
total; track its token counts from the envelope instead. So
**project spend = the sum of `cost_usd` over consult calls**, recorded in two places:

- the **spend ledger** `<project>/spend/consult.jsonl` — one line per call
  (model / effort / transport-attempt / tokens / `cost_usd`), written by
  `--project`; the CLI also returns the running `project_total_usd`.
- the **`master_guidance` entries** in global memory — each carries its call's
  `input_tokens` / `output_tokens` / `cost_usd`.

**How you (main agent) check spend:** read `project_total_usd` from each consult's
envelope (or sum `cost_usd` over `<project>/spend/consult.jsonl`). Report the
running total in your `spend` summary and warn the operator as it approaches their
ceiling. The rates live in config (a rate change touches one env pair, not code).

## Discipline

The load-bearing rules are stated where they apply above (verbatim recording,
events-not-a-timer, cost on every call, guidance-is-never-truth). Two more that
belong nowhere else:

- **One main agent at a time** owns `master_guidance` — do not race two.
- **Setup:** the `pi` transport needs a signed-in Pi login for the consult model's
  provider (`bash scripts/setup-pi.sh login`) and, for web search, the configured search
  backend (`codex_cli` needs the Codex CLI login). The `gpt_pro` transport needs an OpenAI-compatible endpoint + key, and
  `claude_api` an Anthropic key (both BYO, in `config/danus.env` via the
  `DANUS_CONSULT_*` vars); `off` is a no-key degrade. If the
  key/quota is exhausted, that is an operator fork, not something to work around.
