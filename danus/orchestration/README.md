# danus/orchestration — the `danus` CLI verbs

The operator's lifecycle commands. **Verbs/UX only** — the on-disk layout, the
round loop, and scaffolding live in `danus/execution`; this module parses arguments
and calls into it. Run via `bin/danus`.

```
danus/orchestration/
  cli.py        the verbs: list / new / assign / finalize / start / validate / status / stop
  __main__.py   `python -m danus.orchestration` (what bin/danus execs)
  tests/{test_cli_verbs.py, test_orchestration.py}
```

## Verbs

| verb | does |
|---|---|
| `list [--json]` | projects + live worker counts + model |
| `new <p> [--roles high:3] [--model M]` | → `execution.scaffold.do_new` (omit `--model`, or use `per-role`, for configured role models) |
| `assign <p>/<w> (--task/--file/--stdin)` | overwrite that worker's `TASK.md` |
| `finalize <p> [<fact_id>…]` | record target(s) in `TARGET.md` (no id ⇒ suggest terminal facts); records only, does not stop workers |
| `start <p>[/<w>] [--max-rounds N]` | → `execution.scaffold.spawn_loop` (optional per-launch pilot cap; idempotent via `.pid.lock`) |
| `validate <p> [--check-services]` | read-only supervised-run preflight |
| `status <p>[/<w>] [--json]` | per-worker liveness + round + `stuck?` soft signal |
| `stop <p>[/<w>] [--force]` | graceful `.stop` / `--force` `killpg` |

## Notes

- Liveness is **zombie-aware** (`os.kill(pid,0)` + a `/proc/<pid>/stat` Z-state
  check), so `status`/`list` don't lie and `start` can restart a crashed worker.
- No `assign`-all, no pause/resume — restart = `stop` then `start`.
- Touches core only indirectly: `new` creates the empty `global_memory/`/`fact_graph/`
  dirs (populated lazily by core on first write); it never writes the truth stores.

## Tests

`python -m pytest danus/orchestration/` (offline; fake codex + stub project).
