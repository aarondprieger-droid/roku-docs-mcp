#!/usr/bin/env bash
# Incremental sync, appending output to data/sync.log. Suitable for cron or launchd.
cd "$(dirname "$0")" || exit 1
mkdir -p data
export ROKU_DOCS_TRIGGER="${ROKU_DOCS_TRIGGER:-scheduled}"
.venv/bin/python -m roku_docs.sync "$@" >> data/sync.log 2>&1
