#!/usr/bin/env bash
# Explicit live search readiness check. codex_cli uses Codex account tokens.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
. "$HERE/env.sh"
exec "$DANUS_NODE" --experimental-strip-types "$HERE/check-web-search.mjs" "$@"
