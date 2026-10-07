---
name: initialize
description: First-run Danus deployment setup. Required when runtime/.danus-initialized is absent or the operator profile is blank. Interview the operator, configure Pi providers and independent role models, verify services, and only then mark initialized.
---

# Initialize Danus

Run from the repository root. Greet the operator briefly: Danus workers search
for proofs, the verify service alone judges correctness, and the main agent
orchestrates projects. Explain that their answers are saved in `OPERATOR.md`.
Use their recorded language, or English until they specify one.

## Read before asking

Read `OPERATOR.md` (if absent, create it by copying `OPERATOR.md.example`),
`config/pi.env.example`, and `docs/pi-main-agent.md`.
Check the initialization sentinel, current configuration (never print secrets),
`bash scripts/check-pi.sh`, and Git availability/branch. Honor already recorded
choices; do not repeat the interview for answers that are known.

## Collect the missing choices

Ask the operator for their name, language, timezone, Git working branch (when
Git exists), default worker roster, notification preferences, and consult spend
ceiling. Ask for the strategy consult transport: `gpt_pro` (paid API),
`claude_api` (paid API), `claude_code` (their subscription), or `off`.

Ask which Pi providers to configure: OpenAI `Sign in with ChatGPT`, the local
Qwen endpoint, or a custom/API provider. Explicitly record a provider/model and
thinking level for each main, high/xhigh worker, proof verifier, summary author,
paper author, and reference verifier role. Do not make the worker choice the
main-agent default. Ask only for missing assignments needed for the requested
work; leave unused roles unassigned and do not launch them. There is no automatic
fallback.

## Provision and verify

- With Git metadata, create the operator's chosen branch if on `main`. With a
  source archive, explain that no commit is possible; do not fabricate one.
- Preserve existing config. Create missing `config/pi.env` and `config/danus.env`
  from their examples, then set the chosen values. The independent Pi variables
  are documented in `config/pi.env.example`; do not use legacy Codex variables
  to select Pi models. Save consult transport in `DANUS_CONSULT_TRANSPORT`.
- Fill `OPERATOR.md` in place with their profile, role decisions, and spend
  ceiling; never put credentials there.
- Configure the local provider with `bash scripts/setup-pi.sh configure` after
  confirming endpoint/model/limits. For subscription login, run
  `bash scripts/setup-pi.sh login`, use `/login`, select OpenAI, then select
  `Sign in with ChatGPT`.
  The operator completes the displayed device-code flow. OAuth state belongs
  only in gitignored `PI_CODING_AGENT_DIR/auth.json`; other secrets belong only
  in gitignored `config/*.env`. Never print or commit either.
- Run `bash scripts/check-pi.sh` and bounded checks for the selected providers.
  The readiness script checks both initial providers; if the operator selected
  only one, distinguish an unconfigured unused provider from failure of the
  assigned provider. An unavailable assigned provider is a visible failure,
  never a reason to switch models.
- For a configured consult transport, run one bounded short consult and inspect
  its successful envelope and nonempty reply. `off` needs no external call.
- Start the required verify service only via `bash scripts/services.sh up verify`.
  Confirm its identity/health with `bash scripts/services.sh status` and
  `bash scripts/doctor.sh`. The doctor may also check legacy
  Codex dependencies: report those separately and directly verify the assigned
  Pi verifier; do not treat a failed Pi verifier as harmless legacy noise.
- Mark `runtime/.danus-initialized` only after the operator profile, required
  model assignments, provider checks, and verify service are verified. An
  incomplete setup stays uninitialized. No worker starts during this interview.
- `OPERATOR.md` is local and gitignored: never commit it. Commit only requested
  source changes locally when Git exists. Never push without authorization, and
  never commit the operator profile, runtime state, or secret config.

## Hand off

Summarize what was verified and any remaining unused-role choices. Return to
the requested problem, saving it verbatim under the selected project's
`PROBLEM.md` before dispatch. Mention that the write-paper style anchors can
use the operator's own papers. In Pi, skills are invoked with `/skill:name`;
`/skill:initialize` runs this interview. Project trust must be reviewed before
the local extension and skills load; the entry point keeps that prompt intact.
