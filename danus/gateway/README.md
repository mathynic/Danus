# danus/gateway — role-gated MCP server (the permission gate)

The **only sanctioned door to the truth stores.** A stdio MCP server (`danus-core`)
whose exposed tools depend on the caller's role — permission is enforced by *which
tools a role can even see*, not by prompt convention.

```
danus/gateway/
  server.py            the 8 MCP tools + the fact_submit write-gate; build_app(role)
  roles.py             ROLE_TOOLS — the role→tools table (the security surface)
  __main__.py          `python -m danus.gateway` → build_app().run() (role from DANUS_ROLE)
  tests/test_gateway.py
```

## The role table (`roles.py`)

| role | tools |
|---|---|
| worker | `gm_add gm_search fact_submit fact_search fact_open search_arxiv_theorems read_paper_source` |
| main | `gm_add gm_search fact_search fact_open fact_revoke search_arxiv_theorems read_paper_source` (**no `fact_submit`**) |
| verifier | `search_arxiv_theorems read_paper_source` only (read-only) |

Ungated tools are **physically absent** from the surface. Unknown, mis-typed, or
*unset* role → **fail-closed** to the verifier set; the full dev set requires the
explicit `DANUS_ROLE=all`.

## The write-gate (`fact_submit`, in `server.py`)

The single path a fact enters truth: (1) call the verify service
(`DANUS_VERIFY_URL`); (2) **write the fact iff `verdict == "correct"`**; (3) **always**
attempt to trace the verdict to global memory. Service unreachable / non-dict body → clean error,
nothing written. The gate validates the complete response shape and verdict
consistency before writing; an unknown verdict or malformed 200 response is a
`verifier_response_error`, not a proof rejection.

If verification fails before returning a verdict, `fact_submit` returns
`verdict: "error"`, `accepted: null`, `mathematical_verdict: null`,
`submission_status: "not_evaluated"`, `proof_rejected: false`, `no_verdict: true`, and a `next_action` telling the
worker not to rewrite the claim based on a service failure. `accepted: false`
is reserved for a completed `wrong` mathematical verdict. HTTP errors preserve the
verifier's bounded response detail and status; when a verifier log path is
available, the result also includes its `verification_run_id` for the main agent
to diagnose. A normally exited verifier whose final text violates the JSON
contract is labeled `verifier_output_error`; workers are told this is not a proof
rejection and should not rewrite the submission. No fact is written in this case.
Provider failures, Pi termination/abort, setup errors, and JSON-contract failures
are reported as distinct service/response errors. After a valid verdict, failures
while writing the fact, verification trace, or optional retrieval telemetry are
returned as explicit diagnostics. The response preserves the fact ID if the fact
file was committed before a later glossary or trace write failed, so the worker can
check the graph instead of blindly rewriting or resubmitting.

## Launched by

The Pi `danus-tools` extension starts the gateway with the role and environment
selected for the interactive main agent, worker round, or verifier call. The
verify launcher supplies the verifier profile so the judge receives only its
read-only literature surface. `bin/danus-mcp` and `.codex/config.toml` remain as
the legacy Codex compatibility path. Config (`DANUS_PROJECT_DIR`,
`DANUS_AGENTS_ROOT`, `DANUS_VERIFY_URL`, role, author) is read at **call time**.

## Pinned interfaces (ARCHITECTURE §4 — change both ends together)

The 8-tool union + role table; `python -m danus.gateway` launch; the verify HTTP seam.

## Tests

`python -m pytest danus/gateway/` (offline; the verify call is stubbed).
