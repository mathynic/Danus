#!/usr/bin/env bash
# Non-billing Pi readiness check. Pass --live to make two bounded smoke calls.
set -uo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
. "$HERE/env.sh"
mkdir -p "$DANUS_RUNTIME/logs"
TRACE="$DANUS_RUNTIME/logs/pi-health.jsonl"
TS="$(date -u +%FT%TZ)"
LIVE=false; [ "${1:-}" = "--live" ] && LIVE=true
ok=true

VERSION="$($DANUS_ROOT/bin/pi --version 2>&1)" || ok=false
if [ "$VERSION" = "$DANUS_PI_VERSION" ]; then
  echo "ok   pinned Pi version: $VERSION"
else
  echo "FAIL expected Pi $DANUS_PI_VERSION, found: $VERSION"
  ok=false
fi

AUTH="$($DANUS_ROOT/bin/pi auth check --provider openai --json 2>/dev/null)" || true
if printf '%s' "$AUTH" | grep -q '"status":"ready"'; then
  auth_ok=true; echo "ok   OpenAI device-code credential: ready"
else
  auth_ok=false; ok=false
  echo "FAIL OpenAI credential is not ready; run: bash scripts/setup-pi.sh login"
fi

OPENAI_MODELS="$($DANUS_ROOT/bin/pi --no-extensions --list-models openai 2>/dev/null)" || true
if printf '%s\n' "$OPENAI_MODELS" | grep -q '^openai[[:space:]]'; then
  openai_models_ok=true; echo "ok   OpenAI subscription models listed"
else
  openai_models_ok=false; ok=false; echo "FAIL no OpenAI model listed"
fi

qwen_enabled=false; qwen_model_ok=false; qwen_server_ok=false
if [ "${DANUS_PI_QWEN_ENABLED:-0}" = "1" ]; then
  qwen_enabled=true
  QWEN_MODELS="$($DANUS_ROOT/bin/pi --no-extensions --list-models "$DANUS_PI_QWEN_PROVIDER" 2>/dev/null)" || true
  if printf '%s\n' "$QWEN_MODELS" | grep -q "$DANUS_PI_QWEN_MODEL"; then
    qwen_model_ok=true
    echo "ok   local model listed: $DANUS_PI_QWEN_PROVIDER/$DANUS_PI_QWEN_MODEL"
  else
    qwen_model_ok=false; ok=false
    echo "FAIL local model is not listed; run: bash scripts/setup-pi.sh configure"
  fi

  QWEN_HEALTH_URL="${DANUS_PI_QWEN_BASE_URL%/v1}/health"
  if curl -fsS --max-time 5 "$QWEN_HEALTH_URL" >/dev/null 2>&1; then
    qwen_server_ok=true; echo "ok   local Qwen server: $QWEN_HEALTH_URL"
  else
    qwen_server_ok=false; ok=false
    echo "FAIL local Qwen server unavailable: $QWEN_HEALTH_URL"
    echo "  Start the configured local model server, then retry this check."
  fi
else
  echo "note local Qwen provider disabled"
fi

live_openai="not-run"; live_qwen="not-run"
if [ "$LIVE" = true ]; then
  SMOKE_TIMEOUT="${PI_SMOKE_TIMEOUT_SECONDS:-180}"
  OPENAI_SMOKE_MODEL="${DANUS_PI_OPENAI_SMOKE_MODEL:-openai/gpt-5.4-mini}"
  if timeout "$SMOKE_TIMEOUT" "$DANUS_ROOT/bin/pi" --print --no-session --no-extensions \
      --model "$OPENAI_SMOKE_MODEL" --thinking low \
      "Reply with exactly: DANUS_PI_OPENAI_OK" 2>/dev/null | grep -q 'DANUS_PI_OPENAI_OK'; then
    live_openai=ok; echo "ok   bounded OpenAI smoke"
  else
    live_openai=fail; ok=false; echo "FAIL bounded OpenAI smoke"
  fi
  if [ "$qwen_enabled" = true ] && timeout "$SMOKE_TIMEOUT" "$DANUS_ROOT/bin/pi" --print --no-session --no-extensions \
      --model "$DANUS_PI_QWEN_PROVIDER/$DANUS_PI_QWEN_MODEL" --thinking low \
      "Reply with exactly: DANUS_PI_QWEN_OK" 2>/dev/null | grep -q 'DANUS_PI_QWEN_OK'; then
    live_qwen=ok; echo "ok   bounded local-Qwen smoke"
  elif [ "$qwen_enabled" = false ]; then
    live_qwen=disabled; echo "note local-Qwen smoke skipped (provider disabled)"
  else
    live_qwen=fail; ok=false; echo "FAIL bounded local-Qwen smoke"
  fi
fi

PI_CHECK_TS="$TS" PI_CHECK_VERSION="$VERSION" PI_CHECK_AUTH="$auth_ok" \
PI_CHECK_OPENAI_MODELS="$openai_models_ok" PI_CHECK_QWEN_ENABLED="$qwen_enabled" PI_CHECK_QWEN_MODEL="$qwen_model_ok" \
PI_CHECK_QWEN_SERVER="$qwen_server_ok" PI_CHECK_LIVE_OPENAI="$live_openai" \
PI_CHECK_LIVE_QWEN="$live_qwen" "$DANUS_PY" - "$TRACE" <<'PY'
import json
import os
import sys

record = {
    "ts": os.environ["PI_CHECK_TS"],
    "version": os.environ["PI_CHECK_VERSION"],
    "auth_ready": os.environ["PI_CHECK_AUTH"] == "true",
    "openai_models": os.environ["PI_CHECK_OPENAI_MODELS"] == "true",
    "qwen_enabled": os.environ["PI_CHECK_QWEN_ENABLED"] == "true",
    "qwen_model": os.environ["PI_CHECK_QWEN_MODEL"] == "true",
    "qwen_server": os.environ["PI_CHECK_QWEN_SERVER"] == "true",
    "live_openai": os.environ["PI_CHECK_LIVE_OPENAI"],
    "live_qwen": os.environ["PI_CHECK_LIVE_QWEN"],
}
with open(sys.argv[1], "a", encoding="utf-8") as handle:
    handle.write(json.dumps(record, separators=(",", ":")) + "\n")
PY

if [ "$ok" = true ]; then
  [ "$LIVE" = false ] && echo "note live smoke skipped (use --live to repeat the bounded provider calls)"
  exit 0
fi
exit 1
