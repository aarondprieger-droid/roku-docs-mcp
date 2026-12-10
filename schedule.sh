#!/usr/bin/env bash
# Installs (or removes) a weekly cron job that runs refresh.sh.
# Usage:
#   ./schedule.sh                 # Sundays at 03:00
#   ./schedule.sh 1 4             # day-of-week (0=Sun..6=Sat) and hour: Mondays at 04:00
#   ./schedule.sh --remove
set -euo pipefail

repo="$(cd "$(dirname "$0")" && pwd)"
marker="# roku-docs-mcp refresh"

existing="$(crontab -l 2>/dev/null | grep -vF "$marker" || true)"

if [ "${1:-}" = "--remove" ]; then
    printf '%s\n' "$existing" | sed '/^$/d' | crontab -
    echo "Removed roku-docs-mcp cron job."
    exit 0
fi

day="${1:-0}"
hour="${2:-3}"

if [ ! -x "$repo/.venv/bin/python" ]; then
    echo "No .venv found in $repo. Run ./setup.sh first." >&2
    exit 1
fi
chmod +x "$repo/refresh.sh"

{
    [ -n "$existing" ] && printf '%s\n' "$existing"
    echo "0 $hour * * $day $repo/refresh.sh $marker"
} | crontab -

echo "Installed: 0 $hour * * $day $repo/refresh.sh"
echo "Verify with: crontab -l   (output goes to data/sync.log)"
