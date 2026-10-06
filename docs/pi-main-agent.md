# Pi main agent

Run `bash bin/danus-main` from the repository, or invoke that script by absolute
path from anywhere. It changes to the repository root and sets the main role
and profile before launching the pinned `bin/pi` runtime.

On first startup, review and accept Pi's project trust prompt. Trust permits
`.pi/extensions/danus-tools/index.ts` to execute its three role-gated MCP servers.
The launcher does not grant trust automatically. Pi's `/trust` saves the decision
in the isolated agent directory; restart afterward. The Codex configuration is
retained for rollback and is not loaded by Pi.

The startup header should list `AGENTS.md`, the Danus extension, and five skills:
`initialize`, `consult`, `elaboration`, `human-summary`, and `write-paper`.
Invoke one with `/skill:initialize`, for example. `.agents/skills` is the canonical
portable directory.

An absent `runtime/.danus-initialized` still requires the initialization interview.
Starting the main agent does not initialize a deployment or start workers.

## Change the main model

Edit these independent assignments in `config/pi.env`, then restart the main
session (including an existing tmux session):

```bash
DANUS_PI_MAIN_MODEL=openai/gpt-6.1-sol
DANUS_PI_MAIN_THINKING=high
```

`config/danus.env`, if it defines the same names, takes precedence. No worker,
verifier, authoring, or global model setting supplies a fallback. Register a
custom provider with Pi or use `bash scripts/setup-pi.sh login` for the
OpenAI provider's `Sign in with ChatGPT` flow before selecting it. A missing assignment
fails before launch; an unavailable provider fails visibly without switching.

For a persistent terminal, run `bash examples/ops/main-agent-tmux.sh`, then
`tmux attach -t danus-main`. Attach to answer the trust prompt on first use.
Configured web search is available to main, worker, and verifier research profiles.
See `docs/pi-web-search.md` for configuration and evidence limitations.
