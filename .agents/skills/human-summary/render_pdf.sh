#!/usr/bin/env bash
# Render a markdown+LaTeX human report to a clean PDF:
#   markdown-it + KaTeX server-render -> self-contained HTML -> headless Chrome --print-to-pdf.
# Chrome handles the math (KaTeX) + fonts, so no LaTeX/TeX engine is needed here.
#
#   bash render_pdf.sh <report.md> <out.pdf> ["Title"]
#
# Prerequisites (see SKILL.md): a headless Chrome/Chromium binary (via
# DANUS_CHROME_BIN, Chrome/Chromium on PATH, or runtime/bin/chrome-report-wsl)
# and node (provisioned by scripts/bootstrap.sh). KaTeX CSS is vendored locally.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
# Load node (provisioned by bootstrap) + DANUS_CHROME_BIN from the single deployment env chain.
. "$HERE/../../../scripts/env.sh" >/dev/null 2>&1 || true
IN="${1:?usage: render_pdf.sh <report.md> <out.pdf> [title]}"
OUT="${2:?need <out.pdf>}"; TITLE="${3:-}"
[ -f "$IN" ] || { echo "render_pdf: input file not found: $IN" >&2; exit 2; }

CHROME="${DANUS_CHROME_BIN:-}"
if [ -z "$CHROME" ]; then
  CHROME="$(command -v google-chrome chromium chromium-browser google-chrome-stable 2>/dev/null | head -1 || true)"
fi
if [ -z "$CHROME" ] && [ -n "${DANUS_ROOT:-}" ] && [ -x "$DANUS_ROOT/runtime/bin/chrome-report-wsl" ]; then
  CHROME="$DANUS_ROOT/runtime/bin/chrome-report-wsl"
fi
if [ -z "$CHROME" ] || ! command -v "$CHROME" >/dev/null 2>&1; then
  echo "render_pdf: no Chrome binary ('${CHROME:-unset}') — set DANUS_CHROME_BIN or install Chrome/Chromium; see SKILL.md" >&2
  exit 3
fi

# Install node deps once (offline-friendly: only if the katex module is absent).
[ -d "$HERE/node_modules/katex" ] || (cd "$HERE" && npm install --no-fund --no-audit markdown-it katex >/dev/null 2>&1)
mkdir -p "$(dirname "$OUT")"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
node "$HERE/md2html.js" "$IN" "$TMP/r.html" "$TITLE"
# --virtual-time-budget + --run-all-compositor-stages-before-draw: let KaTeX finish
# laying out before the PDF snapshot, else formulas can render half-drawn.
rm -f "$OUT"
CHROME_RC=0
"$CHROME" --headless --disable-gpu --no-sandbox --print-to-pdf="$OUT" \
  --virtual-time-budget=25000 --run-all-compositor-stages-before-draw "file://$TMP/r.html" \
  >"$TMP/chrome.out" 2>"$TMP/chrome.err" || CHROME_RC=$?

SIZE="$(wc -c < "$OUT" 2>/dev/null || echo 0)"
HEADER="$(head -c 5 "$OUT" 2>/dev/null || true)"
if [ ! -s "$OUT" ] || [ "$HEADER" != "%PDF-" ]; then
  echo "render_pdf: FAIL — Chrome (rc=$CHROME_RC) did not produce a valid PDF at $OUT ($SIZE bytes)" >&2
  [ -s "$TMP/chrome.err" ] && tail -n 20 "$TMP/chrome.err" >&2
  exit 4
fi
echo "PDF -> $OUT ($SIZE bytes)"
