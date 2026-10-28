# Danus — Operations Runbook

Day-to-day operation of a Danus deployment: the persistent services, health checks,
recovery after a restart, and unattended-operation helpers.

> In normal operation you do not run these commands yourself — you talk to the
> **main agent** (Pi), and it runs them for you. This page documents what
> happens underneath, and doubles as your fallback for the moments the main agent
> is not there to act (a fresh host restart, a session that will not start,
> debugging the stack by hand).

## The persistent services

Two services must be managed via `scripts/services.sh`, which `setsid`-detaches each
so it **survives your shell / SSH session ending** (a bare `&` would die with the
shell). Start them only this way.

```bash
bash scripts/services.sh up verify            # REQUIRED — no verify ⇒ fact_submit fails ⇒ no facts
bash scripts/services.sh up dashboard <p>     # optional read-only view of project <p>
bash scripts/services.sh status               # what's up (+ a verify /health probe)
bash scripts/services.sh logs <svc> [-f]      # tail a service log
bash scripts/services.sh down <svc> | all     # stop
```

- **verify** — `127.0.0.1:8091`. The correctness gate. Must be up before starting
  any workers.
- **dashboard** — `127.0.0.1:8099`, read-only. View it via an SSH port-forward
  (do not expose it to a network).

> **Shared-host caveat.** These ports are per-host, not per-deployment. If a second
> Danus deployment (another user/checkout) is already bound to `8091`, your
> `services.sh up verify` will **fail to bind** (`address already in use`). A bare
> health probe cannot tell your verify from the other one, so `/health` now
> **self-identifies with the serving process pid**: `doctor.sh` and `services.sh
> status`/`test` match that pid against your `runtime/run/verify.pid` and report the
> port as **`FAIL … answered by a FOREIGN process`** instead of a false `ok` when
> another deployment holds it. On a shared host, give each deployment its own
> `VERIFY_PORT` / `DASHBOARD_PORT` (`config/danus.env`).

`services.sh` keeps a pid registry under `runtime/run/` and an `autostart` manifest
of `up` invocations, so a restart can replay them (see recovery).

## Health checks

```bash
bash scripts/doctor.sh          # green / FAIL / warn across the whole stack
bash scripts/check-pi.sh        # pinned Pi + provider/model readiness
bash scripts/check-web-search.sh "diagnostic query"  # one bounded live search
```

- `doctor.sh` is read-only: config files, Python + verify dependencies, Node, the
  installed harnesses, configured Pi readiness, web-search selection, a live
  verify `/health`, and soft checks for `pdflatex` / Chrome. Run it whenever
  something looks off. A representative Pi-first run (no TeX installed):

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

  (`warn` lines are soft/optional dependencies, not worker/verifier readiness
  failures.)
- `check-pi.sh` validates Pi/provider/model readiness. `check-web-search.sh`
  performs a live search and consumes the configured backend's normal allowance.
  `check-codex.sh` remains only for the legacy Codex execution/rollback path.

The verifier health response also reports the effective `model`, `thinking` level,
and serving `pid`. `danus validate --check-services` compares that model with
`DANUS_PI_VERIFY_MODEL`, catching a stale verifier process after configuration
changes. Each request writes `runtime/verify-runs/<run-id>/log.md` with the exact
command, start/end timestamps, duration, return code, and timeout status. Restart
the verifier after changing its assignment:

```bash
bash scripts/services.sh down verify
bash scripts/services.sh up verify
curl -s http://127.0.0.1:8091/health
```

## Recovery after a host restart

```bash
bash scripts/recover.sh
```

One command: re-runs `bootstrap.sh` (rebuilds the possibly-dangling venv and
ensures the pinned Pi/runtime dependencies exist), clears stale pidfiles,
**replays the `runtime/run/autostart` manifest** (brings the services back up),
and prints harness + services health. Idempotent.

> Note: after a restart, worker loops are **not** auto-resumed by `recover.sh` — it
> restores the services. Restart workers with `danus start <project>` (they resume
> from persisted memory).

## Worker lifecycle (operational view)

```bash
danus status <project>          # per-worker liveness + round + last activity
danus start  <project>          # (re)launch the worker loop(s); resumes from memory
danus stop   <project>          # graceful: finish the round, then exit
# supervised pilot only: cap this launch without changing the global default
danus start  <project> --max-rounds 3
danus stop   <project> --force  # kill the process group now
```

- Workers run detached in their own process groups, so they outlive your session and
  a graceful stop lets an in-flight round finish (no lost verified work). `--force`
  kills a live Pi child.
- `status` shows a `stuck?` soft signal when a running round exceeds ~1.5× the hard
  timeout — investigate (often a flaky backend); decide stop/restart.
- `DANUS_MAX_ROUNDS=0` remains the normal unlimited default. Use `start --max-rounds`
  or a temporary environment override for bounded pilots; do not commit a pilot
  cap to deployment configuration.

## Unattended operation (examples, not core)

Under `examples/ops/` (parameterized; nothing in the engine depends on them):

- `main-agent-tmux.sh` — run Pi (the main agent) detached in a tmux
  session, so strategic beats continue while you are away. **The only unattended
  mode.**
- `watchdog.sh <project>` — probe verify `/health` + parse `danus status`; alarm via
  a generic `DANUS_NOTIFY` hook on a `stuck?`/`dead`/`error` worker or a down verify.

## Common issues

| symptom | check |
|---|---|
| no facts appearing | is `verify` up? `services.sh status`; `doctor.sh` |
| workers erroring in rounds | `check-pi.sh`; `check-web-search.sh "diagnostic query"`; verify `/health`; the worker's `logs/round_*.log` |
| a `paper_*` tool came back non-`ok` | read the returned `log_path` (`<project>/paper/.runs/<utc>-<tool>/log.md`) |
| dashboard blank | port-forward `:8099`; is the dashboard service up for that project? |
| after reboot, nothing runs | `recover.sh`, then `danus start <project>` |

See `configuration.md` for the variables that tune all of the above, and
`security-and-trust.md` for the trust assumptions behind approved autonomous Pi
tool execution.
