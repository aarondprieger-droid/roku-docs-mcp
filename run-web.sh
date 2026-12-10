#!/usr/bin/env bash
# Starts the Roku Docs MCP Manager web UI (http://127.0.0.1:8787).
cd "$(dirname "$0")" && exec .venv/bin/python -m roku_docs.web "$@"
