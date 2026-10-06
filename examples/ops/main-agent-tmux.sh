#!/usr/bin/env bash
# Optional persistent Pi main session. Attach to answer initial project trust.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
. "$HERE/../../scripts/env.sh"
SESSION="${DANUS_MAIN_TMUX:-danus-main}"
command -v tmux >/dev/null 2>&1 || { echo "need tmux on PATH" >&2; exit 1; }
: "${DANUS_PI_MAIN_MODEL:?Set DANUS_PI_MAIN_MODEL in config/pi.env}"
: "${DANUS_PI_MAIN_THINKING:?Set DANUS_PI_MAIN_THINKING in config/pi.env}"
if tmux has-session -t "$SESSION" 2>/dev/null; then
  echo "[$SESSION] already running — attach with: tmux attach -t $SESSION"
  exit 0
fi
# Multiple arguments avoid shell-string interpolation of the repository path.
tmux new-session -d -s "$SESSION" -c "$DANUS_ROOT" bash "$DANUS_ROOT/bin/danus-main"
echo "[$SESSION] started — attach with: tmux attach -t $SESSION"
echo "Review Pi's project trust prompt on first launch; initialization remains required."
