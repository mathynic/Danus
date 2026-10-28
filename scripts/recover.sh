#!/usr/bin/env bash
# =============================================================================
# recover.sh — bring Danus back after a host restart, near-losslessly.
#
#   bash scripts/recover.sh
#
# All Danus-managed memory/state lives under this repo (+ runtime/): Pi auth,
# every project's fact graph + global memory, OPERATOR.md. Recovery only (1) rebuilds
# the toolchain (notably the venv, whose base interpreter can go dangling if the
# host python moved) and (2) restarts the services that were running. Idempotent;
# safe to run anytime.
# =============================================================================
set -uo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
. "$HERE/env.sh"

echo "== [1/4] rebuild toolchain (bootstrap: validates venv, Pi, extensions, and CLI tools) =="
bash "$HERE/bootstrap.sh" || { echo "recover: bootstrap failed — fix that first"; exit 1; }

echo "== [2/4] clear stale pidfiles (the processes died with the host) =="
rm -f "$DANUS_RUNTIME/run/"*.pid 2>/dev/null || true

echo "== [3/4] restart the services that were running =="
AUTO="$DANUS_RUNTIME/run/autostart"
if [ -s "$AUTO" ]; then
  while IFS= read -r line; do
    [ -n "$line" ] || continue
    echo "  -> services.sh up $line"
    bash "$HERE/services.sh" up $line || true
  done < "$AUTO"
else
  echo "  (no autostart manifest — nothing was recorded as running)"
  echo "  the verify service is required before workers can submit facts:"
  echo "     bash scripts/services.sh up verify"
fi

echo "== [4/4] health =="
bash "$HERE/check-pi.sh" 2>/dev/null | sed 's/^/  pi: /' || true
echo "  web-search backend: ${DANUS_WEB_SEARCH_BACKEND:-unset} (live check: scripts/check-web-search.sh)"
if [ -f "$DANUS_ROOT/config/codex.env" ]; then
  bash "$HERE/check-codex.sh" 2>/dev/null | sed 's/^/  legacy-codex: /' || true
fi
bash "$HERE/services.sh" status
echo "done — recovery complete."
