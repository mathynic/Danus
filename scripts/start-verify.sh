#!/usr/bin/env bash
# Start the Danus verify service (resident HTTP gateway on 127.0.0.1:$VERIFY_PORT;
# each POST /verify spawns a fresh Pi verify agent). Run via services.sh so it
# outlives the launching shell:  bash scripts/services.sh up verify
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
. "$HERE/../scripts/env.sh"
mkdir -p "$DANUS_RUNTIME/logs" "$VERIFIER_RESULTS_DIR"
export DANUS_PI_BIN="${DANUS_PI_BIN:-$DANUS_ROOT/bin/pi}"
export DANUS_VERIFY_TIMEOUT_SECONDS="${DANUS_VERIFY_TIMEOUT_SECONDS:-900}"
export VERIFY_HOST="${VERIFY_HOST:-127.0.0.1}" VERIFY_PORT
echo "[start-verify] harness=pi port=$VERIFY_PORT model=${DANUS_PI_VERIFY_MODEL:?set DANUS_PI_VERIFY_MODEL}/${DANUS_PI_VERIFY_THINKING:?set DANUS_PI_VERIFY_THINKING}"
exec "$DANUS_PY" -m danus.verify
