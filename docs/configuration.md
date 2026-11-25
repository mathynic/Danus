# Danus — Configuration Reference

All host- and account-specific configuration lives in gitignored `config/*.env`
files; **no path or secret is hardcoded** elsewhere. `scripts/env.sh` sources the
chain and fills defaults:

```
config/codex.env → config/pi.env → config/danus.env → runtime/runtime.env → defaults
 (legacy Codex)     (Pi roles)      (host/consult)     (machine paths)
```

Files are sourced left to right; a later explicit value overrides an earlier
one. `config/pi.env` is the canonical home for Pi role/provider assignments,
web-search selection, and the TypeSafe key. `config/codex.env` exists for the
legacy Codex execution path, not for normal workers or verification.

Only `*.env.example` templates are committed; copy them to the real names and edit.
The `bin/` wrappers source `env.sh` for you. Values below are the defaults from
`scripts/env.sh` / `config/danus.env.example`.

## Pi harness and role assignments

Pi runs the interactive main agent, worker rounds, proof verifier, and isolated
paper/report agents. Each role assignment is explicit; no service silently
inherits another role's model and no unavailable provider triggers an automatic
fallback.

| variable | default | applies to |
|---|---|---|
| `DANUS_PI_VERSION` | `1.6.1` | pinned Pi runtime installed by bootstrap |
| `PI_CODING_AGENT_DIR` | `runtime/pi-agent` | isolated Pi auth/model state (gitignored) |
| `DANUS_PI_MAIN_MODEL` / `_THINKING` | explicit | interactive main planner/orchestrator |
| `DANUS_PI_HIGH_MODEL` / `_THINKING` | explicit | high-effort workers |
| `DANUS_PI_XHIGH_MODEL` / `_THINKING` | explicit | extra-high-effort workers |
| `DANUS_PI_WORKER_<NAME>_MODEL` / `_THINKING` | optional | override a specific worker before its class assignment |
| `DANUS_PI_VERIFY_MODEL` / `_THINKING` | required | proof verifier |
| `DANUS_PI_WRITE_PAPER_MODEL` / `_THINKING` | required | offline paper writer/auditor/reviser |
| `DANUS_PI_HUMAN_SUMMARY_MODEL` / `_THINKING` | required | offline human-summary writer |
| `DANUS_PI_REFERENCE_VERIFY_MODEL` / `_THINKING` | required | networked reference verifier |
| `DANUS_PI_QWEN_ENABLED` | `0` | opt-in local Qwen provider |

`config/pi.env` defines reusable model aliases so assignments stay readable.
Because it is sourced as Bash, role settings may use `${NAME}` expansion. Run
`bash scripts/setup-pi.sh login` for Pi's OpenAI login and
`bash scripts/check-pi.sh` after changing provider or role settings. OAuth data
stays in `PI_CODING_AGENT_DIR`; BYO provider keys remain in ignored config or the
process environment.

Pi `1.2.0` is the minimum Danus compatibility baseline for the tested OpenCode
Gemini 4 Argon path. The canonical Pi model ID for that tested path is
`opencode/gemini-4-argon`; the template exposes it as `DANUS_PI_MODEL_ARGON` but
does not assign it to a role. Keep provider credentials and role assignments in
ignored `config/pi.env`; Danus does not guess or silently substitute either one.

## Required web search

All research profiles load `web_search`; `off` is rejected. The default backend
is an independent one-shot Codex CLI researcher and does not select a Pi model.

| variable | default | meaning |
|---|---|---|
| `DANUS_WEB_SEARCH_BACKEND` | `codex_cli` | `codex_cli`, `mwmbl`, `searxng`, or `brave` |
| `DANUS_CODEX_SEARCH_MODEL` | `gpt-5.6-luna` | model used only by the one-shot Codex researcher |
| `DANUS_CODEX_SEARCH_THINKING` | `low` | researcher reasoning effort |
| `DANUS_CODEX_SEARCH_BIN` | discovered | optional native Codex CLI path |
| `DANUS_CODEX_SEARCH_HOME` | native `~/.codex` | existing native Codex login home |
| `DANUS_CODEX_SEARCH_PYTHON` | native Python | bridge interpreter, explicit for WSL/Windows crossings |
| `DANUS_PI_WEB_SEARCH_EXTENSION` | bundled | optional explicit Pi web-search extension path |

See `pi-web-search.md`; validate with
`bash scripts/check-web-search.sh "diagnostic query"`. This live check consumes
the selected backend's normal allowance.

## Legacy Codex compatibility

These settings configure the retained Codex execution/rollback path. They do
not run the default main, worker, verifier, or authoring roles.

| variable | default | meaning |
|---|---|---|
| `CODEX_BACKEND` | `api` | `api` (BYO OpenAI-compatible key) or `chatgpt` (your ChatGPT login) |
| `CODEX_HOME` | `runtime/codex-home` | codex auth/config home (gitignored) |
| `CODEX_API_BASE_URL` | — | (api) your OpenAI-compatible Responses endpoint |
| `CODEX_API_MODEL` | `gpt-5.5` | (api) backend model |
| `DANUS_CODEX_API_KEY` | — | (api) key, **read at run time**, never stored in a file |

These live in `config/codex.env`. See `scripts/setup-codex.sh` and use
`scripts/check-codex.sh` only when exercising this compatibility path.

## Strategy consult (the system's brain)

| variable | default | meaning |
|---|---|---|
| `DANUS_CONSULT_TRANSPORT` | `gpt_pro` | `pi` \| `gpt_pro` \| `claude_api` \| `claude_code` \| `off` |
| `DANUS_CONSULT_PI_MODEL` | `DANUS_PI_VERIFY_MODEL` | (pi) model using the verifier's Pi login |
| `DANUS_CONSULT_PI_TIMEOUT` | `7200` | (pi) wall-clock limit in seconds; `0` disables it. Real consults take 20 s to 6+ min, so keep this and any caller's shell timeout at 900 s or more |
| `DANUS_CONSULT_API_KEY` | — | (gpt_pro) key for the OpenAI-compatible Responses API |
| `DANUS_CONSULT_BASE_URL` | `https://api.openai.com/v1` | (gpt_pro) endpoint |
| `DANUS_CONSULT_MODEL` | `gpt-5.5-pro` | (gpt_pro) model |
| `DANUS_CONSULT_BACKGROUND` | `1` | (gpt_pro) send `background=true`; `0` for a gateway that rejects it (per-call: `--background off`) |
| `DANUS_CONSULT_STORE` | `0` | (gpt_pro) send `store=false`; `1` for a gateway that requires stored responses (per-call: `--store on`) |
| `DANUS_CONSULT_CLAUDE_CODE_MODEL` | `claude-fable-5` | (claude_code) model via the `claude` CLI |
| `DANUS_CONSULT_CLAUDE_CODE_BIN` | `claude` | (claude_code) path to the CLI |
| `DANUS_CONSULT_CLAUDE_CODE_MAX_WALL` | `1800` | (claude_code) hard wall-clock cap per consult (s) |
| `DANUS_CONSULT_CLAUDE_CODE_PRICE_IN` | `10.0` | (claude_code) ledger estimate, USD per 1M input tokens |
| `DANUS_CONSULT_CLAUDE_CODE_PRICE_OUT` | `50.0` | (claude_code) ledger estimate, USD per 1M output tokens |
| `DANUS_CONSULT_CLAUDE_API_KEY` | — (falls back to `ANTHROPIC_API_KEY`) | (claude_api) BYO Anthropic API key |
| `DANUS_CONSULT_CLAUDE_API_BASE_URL` | Anthropic default | (claude_api) only for a proxy |
| `DANUS_CONSULT_CLAUDE_API_MODEL` | `claude-fable-5` | (claude_api) any Claude model |
| `DANUS_CONSULT_CLAUDE_API_FALLBACK` | `claude-opus-4-8` | (claude_api) refusal-fallback model; `off` disables |
| `DANUS_CONSULT_CLAUDE_API_PRICE_IN` | `10.0` | (claude_api) USD per 1M input tokens (real usage) |
| `DANUS_CONSULT_CLAUDE_API_PRICE_OUT` | `50.0` | (claude_api) USD per 1M output tokens (real usage) |

- `pi` = a Pi call (web_search only; `--tools none` for none) using the configured Pi provider login; its use
  consumes account quota, provider-reported token usage is retained, and no
  per-call dollar cost is reported.
  `gpt_pro` = a paid, per-token OpenAI-compatible model. `claude_api` = the
  Anthropic API via the native SDK (per-token, BYO key; cost from real usage).
  `claude_code` = your Claude subscription via the Claude Code CLI (`claude -p`).
  `off` = the main agent reasons on its own, no consult.
- The `claude_code` consult runs **isolated**: a throwaway cwd, no settings and no MCP
  servers loaded (`--setting-sources "" --strict-mcp-config` — needs a recent
  `claude` CLI), web-only tools, and the prompt on stdin (never argv, which is
  world-readable on a shared host). It sees the elaboration and the public web,
  nothing else.
- Consult effort is selected per call with `--effort`. Accepted values are
  `minimal`, `low`, `medium`, `high`, `xhigh`, and `max`. All transports support
  through `max`; a `gpt_pro` `max` request is never silently retried without its
  requested reasoning effort.

## Fact search (hybrid retrieval)

`fact_search` is **hybrid by default**: BM25 candidates are re-ranked by a
TypeSafe relevance judgment, with every candidate still reachable through the
signed `next_cursor`. A project needs no configuration; the scaffold also writes
`<project>/.danus-recall.json` (`{"version": "progressive-hybrid-v2", "enabled": true}`).

| Variable / file | Default | Meaning |
| --- | --- | --- |
| `TYPESAFE_API_KEY` | unset | TypeSafe key, read from the environment, else from `config/pi.env`. Never put it in a committed file. |
| `<project>/.danus-recall.json` | enabled | set `"enabled": false` to use plain BM25 for that project; tuning keys are validated (see `danus/gateway/hybrid_retrieval.py`) |

Without a key, or when TypeSafe times out or errors, results fall back to the
classical BM25 ranking and the reason (for example `missing_api_key`) is reported
in the response's `retrieval` field. Pagination cursors are valid only for the
gateway process that issued them.

## Legacy execution defaults

The neutral Codex variables remain only for rollback and execution paths not yet
migrated. Pi assignments are defined in the first section above.

| variable | default | applies to |
|---|---|---|
| `DANUS_CODEX_BIN` | `<repo>/bin/codex`, else `codex` on PATH | legacy Codex calls |
| `DANUS_CODEX_MODEL` | `gpt-5.5` | neutral compatibility default |
| `DANUS_CODEX_EFFORT` | `xhigh` | compatibility-path effort |

## Ports (all loopback)

| variable | default | service |
|---|---|---|
| `VERIFY_PORT` | `8091` | verify service (`127.0.0.1`) |
| `DASHBOARD_PORT` | `8099` | read-only dashboard (`127.0.0.1`) |
| `DANUS_VERIFY_URL` | `http://127.0.0.1:8091/verify` | where `fact_submit` posts |
| `VERIFY_HOST` | `127.0.0.1` | verify bind host (keep loopback — see security doc) |

## Runtime data locations (gitignored, under `runtime/`)

| variable | default | holds |
|---|---|---|
| `DANUS_RUNTIME` | `<repo>/runtime` | the whole self-contained runtime |
| `DANUS_AGENTS_ROOT` | `runtime/projects` | where `danus new` puts projects |
| `VERIFIER_RESULTS_DIR` | `runtime/verify-runs` | per-verification run logs |
| `DANUS_PY` | `runtime/venv/bin/python` (else system `python3`) | the engine's Python |

## Worker loop pacing (optional; engine defaults are sane)

| variable | default | meaning |
|---|---|---|
| `DANUS_ROUND_HARD_TIMEOUT` | `14400` (4h) | per-round wall-clock cap |
| `DANUS_MAX_ROUNDS` | `0` (unlimited) | round backstop |
| `DANUS_MAX_CONSEC_FAILURES` | `5` | bail after N consecutive failed rounds |
| `DANUS_ROUND_BEAT` | `5` | seconds between rounds |

## Rendering & misc

| variable | default | meaning |
|---|---|---|
| `DANUS_CHROME_BIN` | (auto-detect) | headless Chrome/Chromium for human-summary PDF |
| `DANUS_HUMAN_SUMMARY_CHAR_BUDGET` | `400000` | char budget for single-pass `summary_write`; over it, automatically runs two-phase statements selector → bounded writer |
| `DANUS_HUMAN_SUMMARY_RUN_LOG` | on | per-call `summary_write` diagnostic logs (`0` disables) |
| `TEX_ENGINE` | `pdflatex` | write-paper LaTeX engine (`xelatex`/`lualatex`/`tectonic`) |
| `DANUS_WRITE_PAPER_RUN_LOG` | on | per-call write-paper diagnostic logs (`0` disables) |
| `DANUS_PAPER_VERIFY_WHOLE_DOC_CAP` | `700000` | char budget for one whole-paper math-verify call; over it the tool reports `too_large` (the main agent decomposes — the tool never auto-splits) |

## LaTeX-git push (write-paper deliver, optional)

In `config/latex-git.env` (gitignored): `LATEX_GIT_URL`, `LATEX_GIT_TOKEN`, and
optional `LATEX_GIT_AUTHOR_NAME` / `_EMAIL`. Pushing outward is an operator-gated
action.

---

Ports and the verify HTTP contract are **pinned** cross-module interfaces
(`../ARCHITECTURE.md` §4) — do not renumber `8091`/`8099` without changing both
ends. See `operations.md` to run the services and `cli-and-tools.md` for the
commands that use these.
