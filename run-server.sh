#!/usr/bin/env bash
# Start the MCP server over stdio. Use this path when registering with an MCP client.
cd "$(dirname "$0")" || exit 1
exec .venv/bin/python -m roku_docs.server "$@"
