#!/usr/bin/env bash
# Live smoke test of the Pi-login consult transport (one real model call; uses
# account quota, and for web mode a web-search call).
#   scripts/check-consult.sh            # web mode: expects >=1 web_search call
#   scripts/check-consult.sh --sealed   # --tools none: expects no tool calls
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
. "$HERE/env.sh"

MODE=web; TOOLS=auto
case "${1:-}" in
  "") ;;
  --sealed) MODE=sealed; TOOLS=none ;;
  -h|--help) sed -n 2,6p "${BASH_SOURCE[0]}"; exit 0 ;;
  *) echo "usage: $0 [--sealed]" >&2; exit 2 ;;
esac

TMP="$(mktemp -d)"; trap 'rm -rf "$TMP"' EXIT
if [ "$MODE" = web ]; then
  cat > "$TMP/prompt.md" <<'P'
Smoke test. Call the web_search tool exactly once with the query
"Attention Is All You Need arxiv", then give two sentences of strategy
that cite the paper title you found.
P
else
  printf '%s\n' "Smoke test. Reply with two sentences of strategy for proving that the sum of two even numbers is even. Do not use tools." > "$TMP/prompt.md"
fi

set +e
"$DANUS_ROOT/bin/consult" --transport pi --tools "$TOOLS" --effort high \
  --file "$TMP/prompt.md" --out "$TMP/reply.md" > "$TMP/envelope.json" 2> "$TMP/stderr.txt"
RC=$?
set -e

"$DANUS_PY" - "$MODE" "$RC" "$TMP/envelope.json" "$TMP/stderr.txt" <<'PY'
import json, sys
mode, rc, env_path, err_path = sys.argv[1], int(sys.argv[2]), sys.argv[3], sys.argv[4]
try:
    env = json.loads(open(env_path, encoding="utf-8").read().strip().splitlines()[-1])
except Exception:
    print("FAIL no JSON envelope; stderr:", open(err_path, encoding="utf-8", errors="replace").read()[-500:])
    raise SystemExit(1)
calls = env.get("tool_calls") or []
problems = []
if rc != 0 or env.get("status") != "completed":
    problems.append(f"status={env.get('status')} rc={rc} error={env.get('error')}")
if env.get("transport") != "pi":
    problems.append(f"transport={env.get('transport')}")
if not (env.get("reply") or "").strip():
    problems.append("empty reply")
if mode == "web" and "web_search" not in calls:
    problems.append(f"no web_search call recorded (tool_calls={calls})")
if mode == "sealed" and calls:
    problems.append(f"unexpected tool calls in sealed mode: {calls}")
print(f"mode={mode} model={env.get('model')} seconds={env.get('seconds')} "
      f"tool_calls={calls} usage={env.get('usage')} billing={env.get('billing')}")
if problems:
    print("FAIL " + "; ".join(problems)); raise SystemExit(1)
print("ok   consult smoke test passed")
PY
