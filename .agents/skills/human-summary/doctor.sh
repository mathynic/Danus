#!/usr/bin/env bash
# doctor.sh — soft health check for the human-summary render pipeline.
# Read-only; never fails hard. Reports whether the PDF-render prerequisites are
# present: node, a headless Chrome/Chromium binary, and the vendored KaTeX CSS.
#
#   bash doctor.sh
set -u
HERE="$(cd "$(dirname "$0")" && pwd)"
. "$HERE/../../../scripts/env.sh" >/dev/null 2>&1 || true
ok()   { printf '  [ok]   %s\n' "$1"; }
warn() { printf '  [WARN] %s\n' "$1"; }

echo "human-summary render prerequisites:"

if command -v node >/dev/null 2>&1; then ok "node: $(node --version 2>/dev/null)"
else warn "node not found — run scripts/bootstrap.sh"; fi

CHROME="${DANUS_CHROME_BIN:-}"
if [ -z "$CHROME" ]; then
  CHROME="$(command -v google-chrome chromium chromium-browser google-chrome-stable 2>/dev/null | head -1 || true)"
fi
if [ -z "$CHROME" ] && [ -n "${DANUS_ROOT:-}" ] && [ -x "$DANUS_ROOT/runtime/bin/chrome-report-wsl" ]; then
  CHROME="$DANUS_ROOT/runtime/bin/chrome-report-wsl"
fi
if [ -z "$CHROME" ] && grep -qi microsoft /proc/version 2>/dev/null; then
  for cand in \
    "/mnt/c/Program Files/Google/Chrome/Application/chrome.exe" \
    "/mnt/c/Program Files (x86)/Google/Chrome/Application/chrome.exe" \
    "/mnt/c/Program Files/Microsoft/Edge/Application/msedge.exe" \
    "/mnt/c/Program Files (x86)/Microsoft/Edge/Application/msedge.exe"
  do
    if [ -x "$cand" ]; then
      CHROME="$cand"
      break
    fi
  done
fi
if [ -n "$CHROME" ] && { [ -x "$CHROME" ] || command -v "$CHROME" >/dev/null 2>&1; }; then ok "chrome: $CHROME"
else warn "no Chrome binary ('${CHROME:-unset}') — set DANUS_CHROME_BIN or install Chrome/Chromium (PDF render needs it)"; fi

if [ -d "$HERE/node_modules/katex" ]; then ok "katex node module present (offline CSS)"
else warn "katex not installed yet — render_pdf.sh installs it on first run (needs one-time network)"; fi

exit 0
