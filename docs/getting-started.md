# Danus — Getting Started

Provision a self-contained Danus deployment and bring it to a healthy, ready-to-run
state. Read `concepts.md` first for the mental model; after this, see
`operating-guide.md` to run your first project.

## Prerequisites (on the host)

- **Linux** host you are willing to let autonomous agents operate on (a dedicated
  VM / container / pod — see `security-and-trust.md`).
- `git`, `python3` (3.10+), `curl`, `tar`, `bash`. `bootstrap.sh` provisions
  everything else (Node, a venv, Pi, and the Codex CLI) into `runtime/` — no
  system-wide installs.
- Access to every provider/model selected in `config/pi.env`. Pi runs the main
  agent, worker rounds, proof verifier, and isolated authoring calls. Depending
  on the assignments, access may come from Pi's OpenAI login, a BYO provider key,
  or an explicitly configured local provider.
- A working search backend. The required default, `codex_cli`, uses an existing
  native Codex ChatGPT login for one-shot web searches; it does not run the
  workers or verifier.
- *(Only for `write-paper`)* a LaTeX engine on `PATH` (`pdflatex`, or `tectonic` via
  `scripts/install-tex.sh`). Not needed for proving.

## 1. Provision the runtime

```bash
bash scripts/bootstrap.sh
```

Idempotent. Installs into gitignored `runtime/`:
- Node 22 → `runtime/node22` (default `NODE_VERSION` `v22.23.2`),
- a Python venv → `runtime/venv` (`mcp`, `fastapi`, `uvicorn`, `pydantic`, `openai`,
  plus the `danus` package itself as an editable install — the worker MCP gateway
  and the `bin/` wrappers run `python -m danus.*` from arbitrary cwds, so the
  package must be on the venv's path; the script validates the venv actually
  imports everything and rebuilds if the base interpreter went dangling),
- the Codex CLI → `runtime/codex-npm` (`npm @openai/codex`, used by the default
  web-search bridge and retained rollback path),
- pinned Pi `1.0.4` → `runtime/pi-npm`,
- pinned Pi extension runtime dependencies,
- human-summary node deps (`markdown-it`/`katex`, soft — only for PDF rendering),
- `runtime/runtime.env` (machine paths that `scripts/env.sh` reads).

If `config/codex.env` already holds a real (non-placeholder) API key, bootstrap
also prepares the optional legacy Codex provider. That provider is not used by
the normal Pi worker/verifier path.

## 2. Configure (copy the templates; fill YOUR values)

Secrets live **only** in these gitignored files (never committed):

```bash
cp config/pi.env.example config/pi.env          # Pi roles/providers/web search
cp config/danus.env.example config/danus.env    # host/consult/runtime preferences
```

Review every explicit role assignment in `config/pi.env`: main, worker classes,
proof verifier, human-summary writer, paper writer, and reference verifier.
Danus never silently changes a role's provider or falls back to another model.
Put real provider keys only in this ignored file or the process environment.

For Pi's OpenAI provider, authenticate its isolated state and then check that the
configured models are visible:

```bash
bash scripts/setup-pi.sh login
bash scripts/check-pi.sh
```

OAuth material is written only under gitignored `runtime/pi-agent/`. BYO keys
such as `OPENCODE_API_KEY` stay in `config/pi.env`. A fresh clone intentionally
cannot run research until its operator supplies the selected providers' access.

The default required web-search backend is the independent `codex_cli` bridge.
It uses a native Codex login and model assignment, not a Pi role model:

```bash
# Native Linux: authenticate the same default home used by the search bridge.
CODEX_HOME="$HOME/.codex" bin/codex login
bash scripts/check-web-search.sh "Attention Is All You Need arxiv"
```

See `pi-web-search.md` for native/WSL path configuration and alternative HTTP
backends. On WSL, authenticate the selected native Windows CLI/home instead of
the Linux wrapper. Research profiles reject `DANUS_WEB_SEARCH_BACKEND=off`.

And your **strategy consult transport** in `config/danus.env`
(`DANUS_CONSULT_TRANSPORT`): `pi` (a stateless Pi call using the configured
provider login), `gpt_pro` (paid OpenAI-compatible, the default — fill
`DANUS_CONSULT_API_KEY` / `_BASE_URL` / `_MODEL`), `claude_api` (the Anthropic API
via the native SDK — per-token billing to your `DANUS_CONSULT_CLAUDE_API_KEY`,
cost metered from real usage), `claude_code` (your Claude
subscription via the Claude Code CLI — no separate API key: each consult is metered
into the spend ledger at the `DANUS_CONSULT_CLAUDE_CODE_PRICE_*` estimate rates), or
`off` (the main agent reasons on its own). See `configuration.md` for the full
variable list.

## 3. Confirm the execution and search paths

```bash
bash scripts/check-pi.sh
bash scripts/check-web-search.sh "OpenAI research"
```

`check-pi.sh` validates the pinned Pi version, provider login, configured model
visibility, and optional local-Qwen metadata. `check-web-search.sh` makes one
bounded live search (the default Codex bridge consumes that account's allowance)
and exits nonzero on unavailable login/model/search access.

`check-codex.sh` remains for the legacy Codex execution path only; it is not a
worker/verifier readiness check.

## 4. Bring up the verify service (REQUIRED)

```bash
bash scripts/services.sh up verify
```

**Without the verify service, `fact_submit` fails and no facts are ever produced.**
`services.sh` `setsid`-detaches it so it survives your shell. See `operations.md`.

## 5. Health check

```bash
bash scripts/doctor.sh
```

Reports green / `FAIL` / `warn` across config, Python + dependencies, Node, the
installed harnesses, a live verify `/health` probe, and soft checks for
`pdflatex` (write-paper) and Chrome/Chromium (human-summary PDF). Use the two
explicit checks in §3 for provider and live-search readiness.

A representative Pi-first run (no TeX installed — the `pdflatex` `warn` is a
soft, write-paper-only dependency):

```
== Danus doctor ==
DANUS_ROOT=/home/you/Danus
  ok   config/danus.env present
  ok   config/pi.env present
  ok   python: .../runtime/venv/bin/python
  ok   python dep: mcp
  ok   python pkg: danus (importable from any cwd)
  ok   python deps: fastapi/uvicorn/pydantic
  ok   python dep: openai (gpt_pro consult)
  ok   python dep: anthropic (claude_api consult)
  ok   node: .../runtime/node22/bin/node
  ok   pi: 1.0.4
  ok   Pi providers/models ready
  ok   web search configured: codex_cli
  ok   codex researcher/rollback CLI: codex-cli ...
  ok   verify service up :8091 (ours)
  warn no pdflatex on PATH (write-paper PDF render needs it; set TEX_ENGINE or install TeX)
  ok   chrome: /usr/bin/chromium-browser (human-summary PDF)
consult transport: gpt_pro
done.
```

## 6. Start Pi and initialize

Run `bash bin/danus-main` from the repository. On first launch, review and accept
Pi's project trust prompt; restart after trust is saved. Then invoke
`/skill:initialize`. The skill interviews you (how to address you + language,
git branch, spend ceiling, consult transport, Pi role/provider choices, and web
search), provisions `OPERATOR.md` plus missing ignored configuration, brings up
verify, and writes `runtime/.danus-initialized`.

See `pi-main-agent.md` for the launcher, trust boundary, and independent main
model assignment.

After initialize, continue with `operating-guide.md` to create and run a project.

## Troubleshooting

- Pi provider/model unavailable? `bash scripts/check-pi.sh`.
- Search unavailable? `bash scripts/check-web-search.sh "diagnostic query"`.
- Legacy Codex rollback path only: `bash scripts/check-codex.sh`.
- Host restarted? `bash scripts/recover.sh` (see `operations.md`).
- Fix Pi, web-search, verify-service, or runtime failures before starting workers;
  optional renderer dependencies may remain warnings until those renderers are used.
