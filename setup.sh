#!/usr/bin/env bash
# Create .venv, install dependencies, and (unless --no-sync) build the mirror + index.
# Usage: ./setup.sh [--no-sync]
set -euo pipefail
cd "$(dirname "$0")"

PYTHON="${PYTHON:-}"
if [ -z "$PYTHON" ]; then
  for c in python3 python; do
    if command -v "$c" >/dev/null 2>&1; then PYTHON="$c"; break; fi
  done
fi
[ -n "$PYTHON" ] || { echo "error: Python 3.10+ not found (set PYTHON=/path/to/python)" >&2; exit 1; }
"$PYTHON" -c 'import sys; sys.exit(sys.version_info < (3, 10))' \
  || { echo "error: Python 3.10+ required (found $("$PYTHON" -V 2>&1))" >&2; exit 1; }

[ -d .venv ] || "$PYTHON" -m venv .venv
.venv/bin/python -m pip install --quiet --upgrade pip
.venv/bin/python -m pip install --quiet -r requirements.txt
echo "Dependencies installed in .venv"

if [ "${1:-}" != "--no-sync" ]; then
  echo "Building mirror and index (first run is slow, ~1 request/second)..."
  .venv/bin/python -m roku_docs.sync
fi

echo
echo "Register with Claude Code:"
echo "  claude mcp add roku-docs -- \"$PWD/run-server.sh\""
echo
echo "Web manager (search, sync, schedule, connect):"
echo "  ./run-web.sh   (or: make web)"
