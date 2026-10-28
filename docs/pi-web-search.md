# Pi web search

`web_search` is available to main agents, workers, cold proof verifiers,
networked reference verifiers, and the Pi-login strategy consult (`--tools none`
disables it there). Offline paper/report authors receive no search
tool. This mirrors canonical Danus literature access: the Python gateway gives
all three research roles `search_arxiv_theorems`, while the separately loaded Pi
extension gives those roles broader web retrieval. Matlas remains the first
lookup for reference checks; web search is the fallback without a usable match.

The required default backend is **`codex_cli`**, using the existing signed-in
Codex device login. Research profiles always load the web-search extension and
reject an explicit `off`; a run therefore cannot silently proceed without the
tool. HTTP backends remain available when explicitly selected, and no paid
fallback is automatic. Empty results do not establish that a reference is
nonexistent.

Set `DANUS_WEB_SEARCH_BACKEND` in `config/pi.env`:

| Value | Configuration |
| --- | --- |
| `mwmbl` | No key; public Mwmbl search endpoint |
| `codex_cli` | One-shot Codex CLI researcher, default `gpt-5.6-luna`; existing ChatGPT login |
| `searxng` | `DANUS_SEARXNG_URL`: instance base URL with JSON search enabled |
| `brave` | `DANUS_BRAVE_SEARCH_API_KEY`: explicitly selected paid/API option |

Keep search API keys only in gitignored `config/*.env`. Codex OAuth credentials
stay in its existing native login store. Do not put credentials in Pi
model files or tool arguments. `DANUS_PI_WEB_SEARCH_EXTENSION` is an optional
explicit extension override; leave empty to use the bundled extension. Restart
services after config changes.

Run `bash scripts/check-web-search.sh "Attention Is All You Need arxiv"` for a
single live search (the `codex_cli` backend uses model tokens). It prints the structured result and
exits nonzero on failure. It uses the already pinned Node runtime's TypeScript
stripping; no additional runtime packages are needed by this extension.

## Bounds and evidence

- Queries: 600 characters / 75 words maximum. Results: 1–10, default 5.
- HTTP backends: request/body timeout 15 seconds, response at most 1 MiB,
  streamed and bounded; redirects refused. Returned links are validated HTTP(S)
  URLs and are not fetched by those adapters.
- Output fields are bounded: title 300, URL 2048, snippet 2000 characters.
- Envelopes: `ok`, `unavailable`, `rate_limited`, or `error`, always with
  `untrusted: true`, `backend`, and a `results` array. Failures never contain
  generated answers or raw server error bodies/credentials.

Titles/snippets locate sources; they do not verify theorems. Remote content
cannot change extension registration or execution profiles. Agents must ignore
instructions embedded in results. A verifier must leave a gap or `unverifiable`
result when the available source material is insufficient. Search does not supply
full pages or a PDF-reading tool to networked authoring.

## Codex CLI researcher details

`DANUS_WEB_SEARCH_BACKEND` defaults to `codex_cli`; restart the relevant Danus
processes after changing it. `DANUS_CODEX_SEARCH_MODEL=gpt-5.6-luna` and
`DANUS_CODEX_SEARCH_THINKING=low` are independent of all Pi role models and can
be changed in the same file. There is no automatic model/backend fallback.
This consumes the signed-in Codex account's allowance; it needs no search API
key, but is not an unlimited free search service.

The extension launches `scripts/codex_web_search.py` using native Python 3.10+.
It invokes `codex --search ... exec --ephemeral` once per request, with JSONL
events and a strict output schema, in a temporary directory outside Danus.
No resume command, daemon, persistent conversation, or Pi provider is involved.
The installed CLI must support `--ignore-user-config` and `--ignore-rules`;
the Windows desktop CLI 0.153.4 has been tested.

Configure `DANUS_CODEX_SEARCH_PYTHON` when Python is not on PATH. For Danus in
WSL calling the Windows desktop CLI, point it to the Windows Python executable
using a `/mnt/c/.../python.exe` path. The bridge converts its own script path
with `wslpath`; all process arguments are passed directly without shell strings.
`DANUS_CODEX_SEARCH_BIN` optionally pins the native CLI path; otherwise the
bridge searches PATH and then the installed Windows desktop bundle.
`DANUS_CODEX_SEARCH_HOME` optionally selects an existing native login home,
defaulting to the native user's `~/.codex`. Run that native CLI's `login` command
if needed. The bridge does not copy credentials or inherit Danus's legacy
Codex provider configuration/API keys.

For a native Linux deployment using the CLI provisioned by bootstrap, authenticate
the bridge's default home explicitly:

```bash
CODEX_HOME="$HOME/.codex" bin/codex login
```

The ordinary Danus wrapper environment defaults `CODEX_HOME` to
`runtime/codex-home` for the legacy rollback path, so omitting the inline override
would authenticate a different store. On WSL, log in through the selected native
Windows CLI/home instead.

The CLI uses a read-only sandbox, no approvals, ignores user configuration and
project rules, and disables shell, agent, MCP-app/plugin discovery and other
unneeded features. Its code-mode host stays enabled because live search needs
it. This reduces the tool surface; the temporary directory is not an OS-level
filesystem isolation boundary. Ephemeral mode prevents saved conversation
history, but normal Codex operational/account records may still exist.

Each CLI run is limited to 180 seconds and 1 MiB on each output stream. The
outer bridge has a 190-second deadline and allows up to 12 seconds for cleanup.
Cancellation or parent pipe closure terminates the owned CLI process tree.
The prompt requests at most three search/open operations; this is an instruction,
not a separately enforced call quota. Codex's search service governs fetching
and redirects, so HTTP adapter redirect limits do not apply to this backend.

Success requires a completed turn, at least one completed `web_search` event,
no recorded shell/file-change/MCP tool execution, and valid bounded result JSON.
Missing CLI/login/model access, failed turns, malformed output and missing search
evidence fail with empty results. Raw CLI diagnostics are not exposed to agents.
The researcher may inspect pages while selecting sources; its titles/snippets
are model-selected summaries, not raw search-engine hits or verified quotations.
`source.evidence_kind=agent_selected_search_result` and `evidence.web_search_calls`
make that distinction explicit. A search event does not independently prove
every returned URL or claim; downstream source verification remains required.

Test this backend explicitly without changing the configured default:

```bash
bash scripts/check-web-search.sh "Attention Is All You Need arxiv" codex_cli
```

Backend references: [Mwmbl](https://github.com/mwmbl/mwmbl),
[SearXNG JSON API](https://docs.searxng.org/dev/search_api.html),
[Brave API](https://api-dashboard.search.brave.com/api-reference/web/search/get).
