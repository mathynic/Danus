#!/usr/bin/env bash
# Configure Pi's isolated state and perform its interactive OpenAI login.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
. "$HERE/env.sh"

usage(){
  cat <<'EOF'
usage: scripts/setup-pi.sh [configure|login|status]
  configure  create/validate the keyless local-Qwen models.json (default)
  login      open Pi; enter /login and choose OpenAI, then use Sign in with ChatGPT
  status     show the pinned version and credential/model readiness
EOF
}

configure(){
  if [ "${DANUS_PI_QWEN_ENABLED:-0}" != "1" ]; then
    echo "local Qwen provider disabled (set DANUS_PI_QWEN_ENABLED=1 to configure it)"
    return 0
  fi
  mkdir -p "$PI_CODING_AGENT_DIR"
  DANUS_PI_QWEN_NAME="${DANUS_PI_QWEN_NAME:-Qwen3.8 27B UD-Q4_K_XL (Local)}" \
  DANUS_PI_QWEN_CONTEXT_WINDOW="${DANUS_PI_QWEN_CONTEXT_WINDOW:-262144}" \
  DANUS_PI_QWEN_MAX_TOKENS="${DANUS_PI_QWEN_MAX_TOKENS:-32768}" \
  "$DANUS_PY" - "$PI_CODING_AGENT_DIR/models.json" <<'PY'
import json
import os
import pathlib
import sys

path = pathlib.Path(sys.argv[1])
provider_id = os.environ["DANUS_PI_QWEN_PROVIDER"]
model_id = os.environ["DANUS_PI_QWEN_MODEL"]
data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
providers = data.setdefault("providers", {})
expected = {
    "baseUrl": os.environ["DANUS_PI_QWEN_BASE_URL"],
    "api": "openai-completions",
    # Pi requires an auth value; this is a non-secret marker for a local server.
    "apiKey": "local",
    "compat": {
        "supportsDeveloperRole": True,
        "supportsReasoningEffort": True,
        "supportsUsageInStreaming": True,
        "maxTokensField": "max_tokens",
        "thinkingFormat": "qwen-chat-template",
    },
    "models": [{
        "id": model_id,
        "name": os.environ["DANUS_PI_QWEN_NAME"],
        "reasoning": True,
        "input": ["text"],
        "contextWindow": int(os.environ["DANUS_PI_QWEN_CONTEXT_WINDOW"]),
        "maxTokens": int(os.environ["DANUS_PI_QWEN_MAX_TOKENS"]),
        "cost": {"input": 0, "output": 0, "cacheRead": 0, "cacheWrite": 0},
    }],
}
if providers.get(provider_id) == expected:
    print(f"local model present: {provider_id}/{model_id}")
    raise SystemExit(0)
providers[provider_id] = expected
tmp = path.with_suffix(".json.tmp")
tmp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
tmp.replace(path)
print(f"wrote keyless local model: {provider_id}/{model_id} at {expected['baseUrl']}")
PY
}

case "${1:-configure}" in
  configure) configure ;;
  login)
    configure
    printf '%s\n' \
      "Pi will open with isolated state at $PI_CODING_AGENT_DIR." \
      "Enter /login, choose OpenAI, select Sign in with ChatGPT, and complete the displayed flow."
    exec "$DANUS_ROOT/bin/pi" --no-extensions
    ;;
  status)
    "$DANUS_ROOT/bin/pi" --version
    "$DANUS_ROOT/bin/pi" auth check --provider openai --json
    if [ "${DANUS_PI_QWEN_ENABLED:-0}" = "1" ]; then
      "$DANUS_ROOT/bin/pi" --no-extensions --list-models "$DANUS_PI_QWEN_PROVIDER"
    else
      echo "local Qwen provider disabled"
    fi
    ;;
  -h|--help|help) usage ;;
  *) usage >&2; exit 2 ;;
esac
