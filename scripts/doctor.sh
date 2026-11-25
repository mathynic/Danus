#!/usr/bin/env bash
# Health check: config, runtime, Pi, search selection, and services. Read-only.
set -uo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
. "$HERE/../scripts/env.sh"
ok(){ printf '  \033[32mok\033[0m   %s\n' "$1"; }
no(){ printf '  \033[31mFAIL\033[0m %s\n' "$1"; }
wn(){ printf '  \033[33mwarn\033[0m %s\n' "$1"; }
echo "== Danus doctor =="
echo "DANUS_ROOT=$DANUS_ROOT"
[ -f "$DANUS_ROOT/config/danus.env" ] && ok "config/danus.env present" || wn "config/danus.env missing (copy from .example)"
[ -f "$DANUS_ROOT/config/pi.env" ] && ok "config/pi.env present" || wn "config/pi.env missing (copy from .example, review role assignments)"
[ -n "${DANUS_PY:-}" ] && [ -x "$DANUS_PY" ] && ok "python: $DANUS_PY" || no "no python (run bootstrap.sh)"
"$DANUS_PY" -c 'from danus._mcp import FastMCP' 2>/dev/null && ok "python dep: mcp" || no "python dep: mcp missing or incompatible"
"$DANUS_PY" -c 'import pdfminer' 2>/dev/null && ok "python dep: pdfminer.six (PDF paper extraction)" || wn "pdfminer.six missing (read_paper_source PDF fallback degraded)"
(cd / && "$DANUS_PY" -c 'import danus' 2>/dev/null) && ok "python pkg: danus (importable from any cwd)" || no "danus package not installed in the venv — worker MCP gateway and bin/ wrappers fail off the repo root (run bootstrap.sh)"
"$DANUS_PY" -c 'import fastapi, uvicorn, pydantic' 2>/dev/null && ok "python deps: fastapi/uvicorn/pydantic" || no "verify-service deps missing"
"$DANUS_PY" -c 'import openai' 2>/dev/null && ok "python dep: openai (gpt_pro consult)" || wn "openai missing (gpt_pro consult disabled)"
"$DANUS_PY" -c 'import anthropic' 2>/dev/null && ok "python dep: anthropic (claude_api consult)" || wn "anthropic missing (claude_api consult disabled)"
if [ -n "${DANUS_NODE:-}" ] && [ -x "${DANUS_NODE:-/nonexist}" ]; then ok "node: $DANUS_NODE"; else wn "node not provisioned"; fi
PI_VERSION="$("$DANUS_ROOT/bin/pi" --version 2>/dev/null || true)"
[ "$PI_VERSION" = "${DANUS_PI_VERSION:-}" ] && ok "pi: $PI_VERSION" || no "Pi wrapper/version mismatch (expected ${DANUS_PI_VERSION:-unset}, found ${PI_VERSION:-unavailable}; run bootstrap.sh)"
bash "$DANUS_ROOT/scripts/check-pi.sh" >/dev/null 2>&1 && ok "Pi providers/models ready" || no "Pi provider/model check failed (bash scripts/check-pi.sh)"
case "${DANUS_WEB_SEARCH_BACKEND:-}" in
  codex_cli|mwmbl|searxng|brave) ok "web search configured: $DANUS_WEB_SEARCH_BACKEND" ;;
  off|"") no "web search is required (set DANUS_WEB_SEARCH_BACKEND; run scripts/check-web-search.sh)" ;;
  *) no "unknown web-search backend: $DANUS_WEB_SEARCH_BACKEND" ;;
esac
if "$DANUS_ROOT/bin/codex" --version >/dev/null 2>&1; then
  ok "codex researcher/rollback CLI: $("$DANUS_ROOT/bin/codex" --version 2>/dev/null)"
elif [ "${DANUS_WEB_SEARCH_BACKEND:-}" = "codex_cli" ]; then
  no "codex_cli search selected but Codex CLI wrapper is unavailable (run bootstrap.sh)"
else
  wn "Codex CLI unavailable (only needed for codex_cli search or legacy rollback)"
fi
if [ -f "$DANUS_ROOT/config/codex.env" ]; then
  bash "$DANUS_ROOT/scripts/check-codex.sh" >/dev/null 2>&1 \
    && ok "legacy Codex backend reachable" \
    || wn "legacy Codex backend check failed (optional unless using rollback path)"
fi
case "$(danus_verify_health)" in
  ours)    ok "verify service up :$VERIFY_PORT (ours)" ;;
  foreign) no "verify port :$VERIFY_PORT answered by a FOREIGN process — another deployment holds this port; set a distinct VERIFY_PORT/DASHBOARD_PORT in config/danus.env (fact_submit would post to the wrong verifier)" ;;
  stale)   wn "verify service down :$VERIFY_PORT (stale pidfile; scripts/services.sh up verify)" ;;
  *)       wn "verify service down :$VERIFY_PORT (scripts/services.sh up verify)" ;;
esac
# write-paper PDF render (soft): TEX_ENGINE override, else pdflatex on PATH.
TEX="${TEX_ENGINE:-pdflatex}"
command -v "$TEX" >/dev/null 2>&1 && ok "latex: $TEX ($($TEX --version 2>/dev/null | head -1))" || wn "no $TEX on PATH (write-paper PDF render needs it; set TEX_ENGINE or install TeX)"
# human-summary PDF render (soft): DANUS_CHROME_BIN, else chrome/chromium on PATH.
CHROME="${DANUS_CHROME_BIN:-}"; [ -z "$CHROME" ] && CHROME="$(command -v chromium chromium-browser google-chrome google-chrome-stable 2>/dev/null | head -1)"
{ [ -n "$CHROME" ] && [ -x "$CHROME" ]; } && ok "chrome: $CHROME (human-summary PDF)" || wn "no Chrome/Chromium (human-summary PDF render needs it; set DANUS_CHROME_BIN or install)"
echo "consult transport: $DANUS_CONSULT_TRANSPORT"
echo "done."
