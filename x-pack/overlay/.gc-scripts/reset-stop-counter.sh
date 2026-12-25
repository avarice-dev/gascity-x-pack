#!/usr/bin/env sh
# Claude Code PostToolUse hook: reset consecutive-stop budgets whenever the agent runs a tool.
set -eu

cat >/dev/null || true
SESS_KEY=$(printf '%s' "${GC_SESSION_ID:-${GC_SESSION_NAME:-default}}" | tr -c 'A-Za-z0-9_-' '_')
COUNTER_DIR="${GC_STOP_COUNTER_DIR:-${XDG_RUNTIME_DIR:-${GC_CITY:-/tmp}}/gc-stop-counters}"
rm -f "${COUNTER_DIR}/gc-stop-nudge-${SESS_KEY}"-* "${COUNTER_DIR}/gc-stop-city-${SESS_KEY}"*
exit 0
