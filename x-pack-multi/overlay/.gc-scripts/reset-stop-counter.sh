#!/usr/bin/env sh
# Dual-provider PostToolUse hook: reset consecutive-stop budgets whenever the agent runs a tool.
set -eu

INPUT=$(cat || true)
SESS_KEY=$(printf '%s' "${GC_SESSION_ID:-${GC_SESSION_NAME:-default}}" | tr -c 'A-Za-z0-9_-' '_')
COUNTER_DIR="${XDG_RUNTIME_DIR:-${GC_CITY:-/tmp}}/gc-stop-counters"
rm -f "${COUNTER_DIR}/gc-stop-nudge-${SESS_KEY}"-* "${COUNTER_DIR}/gc-stop-city-${SESS_KEY}"

if [ -n "$INPUT" ]; then
  IS_AGY=$(printf '%s' "$INPUT" | jq -r '
    if (.hookEventName != null or .toolCall != null) then "1" else "0" end
  ' 2>/dev/null || echo "0")
  if [ "$IS_AGY" = "1" ]; then
    printf '{}\n'
  fi
fi
exit 0
