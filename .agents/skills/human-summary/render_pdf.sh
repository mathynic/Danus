#!/usr/bin/env bash
# Render a markdown+LaTeX human report to a clean PDF:
#   markdown-it + KaTeX server-render -> self-contained HTML -> headless Chrome --print-to-pdf.
# Chrome handles the math (KaTeX) + fonts, so no LaTeX/TeX engine is needed here.
#
#   bash render_pdf.sh <report.md> <out.pdf> ["Title"]
#
# Prerequisites (see SKILL.md): a headless Chrome/Chromium binary (via
# DANUS_CHROME_BIN, Chrome/Chromium on PATH, runtime/bin/chrome-report-wsl,
# or Windows Chrome/Edge on WSL) and node (provisioned by scripts/bootstrap.sh).
# KaTeX CSS is vendored locally.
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
if [ -z "$CHROME" ] || [ ! -x "$CHROME" ] && ! command -v "$CHROME" >/dev/null 2>&1; then
  echo "render_pdf: no Chrome binary ('${CHROME:-unset}') — set DANUS_CHROME_BIN or install Chrome/Chromium; see SKILL.md" >&2
  exit 3
fi

# Install node deps once (offline-friendly: only if the katex module is absent).
[ -d "$HERE/node_modules/katex" ] || (cd "$HERE" && npm install --no-fund --no-audit markdown-it katex >/dev/null 2>&1)
mkdir -p "$(dirname "$OUT")"
TMP="$(mktemp -d)"
WIN_TMP=""
cleanup() {
  rm -rf "$TMP"
  if [ -n "$WIN_TMP" ]; then
    rm -rf "$WIN_TMP"
  fi
}
trap cleanup EXIT

node "$HERE/md2html.js" "$IN" "$TMP/r.html" "$TITLE"
# --virtual-time-budget + --run-all-compositor-stages-before-draw: let KaTeX finish
# laying out before the PDF snapshot, else formulas can render half-drawn.
rm -f "$OUT"
CHROME_RC=0
case "$CHROME" in
  *.exe|*.EXE)
    # Windows Chrome/Edge on WSL cannot reliably read/write Linux /tmp paths;
    # stage HTML and PDF under a Windows-native temp dir on /mnt/c and copy back.
    WIN_BASE="/mnt/c/Windows/Temp"
    [ -d "$WIN_BASE" ] && [ -w "$WIN_BASE" ] || WIN_BASE="$(cd "$(dirname "$OUT")" && pwd)"
    WIN_TMP="$(mktemp -d "$WIN_BASE/danus-pdf.XXXXXX")"
    cp "$TMP/r.html" "$WIN_TMP/r.html"
    WIN_HTML_URL="file:///$(wslpath -m "$WIN_TMP/r.html")"
    WIN_OUT_PDF="$(wslpath -w "$WIN_TMP/out.pdf")"
    "$CHROME" --headless=new --disable-gpu --no-sandbox --print-to-pdf="$WIN_OUT_PDF" \
      --virtual-time-budget=25000 --run-all-compositor-stages-before-draw "$WIN_HTML_URL" \
      >"$TMP/chrome.out" 2>"$TMP/chrome.err" || CHROME_RC=$?
    [ -f "$WIN_TMP/out.pdf" ] && cp "$WIN_TMP/out.pdf" "$OUT"
    ;;
  *)
    "$CHROME" --headless --disable-gpu --no-sandbox --print-to-pdf="$OUT" \
      --virtual-time-budget=25000 --run-all-compositor-stages-before-draw "file://$TMP/r.html" \
      >"$TMP/chrome.out" 2>"$TMP/chrome.err" || CHROME_RC=$?
    ;;
esac

SIZE="$(wc -c < "$OUT" 2>/dev/null || echo 0)"
HEADER="$(head -c 5 "$OUT" 2>/dev/null || true)"
if [ ! -s "$OUT" ] || [ "$HEADER" != "%PDF-" ]; then
  echo "render_pdf: FAIL — Chrome (rc=$CHROME_RC) did not produce a valid PDF at $OUT ($SIZE bytes)" >&2
  [ -s "$TMP/chrome.err" ] && tail -n 20 "$TMP/chrome.err" >&2
  exit 4
fi
echo "PDF -> $OUT ($SIZE bytes)"
